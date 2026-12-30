"""Policy attribution: which composed policy authored the rule a violation hit (#6000).

``apm audit --ci`` JSON adds ``checks[].policy_attribution`` to each check with
failed or warned policy violations: one row per triggering rule, naming the
positions of its authors in the report's redacted ``policy.chain`` (``[0]``
for a proven single ``policy.source``).

Two pieces of evidence meet here, and neither re-runs a check or reads a
message:

* :class:`RuleOrigins` -- each composed policy's authored value per rule,
  in composition order, taken from the policies the merge composes
  (:func:`single_origins`, :func:`compose_origins`) and persisted beside a
  cached composition, bound to it (:func:`origins_to_cache`,
  :func:`origins_from_cache`).
* :class:`RuleHit` -- recorded by a policy check on its
  :class:`~apm_cli.policy.models.CheckResult` while it builds a violation:
  the rule, the detail it explains, and the exact union entry, winning value
  or allow-list predicate that rejected the subject.

:func:`attribution_rows` joins them. Missing, ambiguous or mismatched
evidence yields ``unknown`` with no sources; ownership is never inferred
from severity or from a missing chain. :func:`text_attribution_suffixes`
surfaces the same join in human-readable output for multi-level chains
(#8109); JSON stays the authoritative channel.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from .schema import UnmanagedFilesPolicy

if TYPE_CHECKING:
    from .models import CheckResult
    from .schema import ApmPolicy

# Union-merged lists: a violation names an exact entry; its authors list it.
_ENTRY = "entry"
# Intersected (or "one of") lists: each list that alone excludes the subject.
_ALLOW = "allow"
# Escalated scalars and OR-merged booleans: authors of the winning value.
_VALUE = "value"


def _content_types_allow(policy: ApmPolicy) -> tuple[str, ...] | None:
    allow = (policy.manifest.content_types or {}).get("allow")
    if allow is None:
        return None
    return tuple(allow) if isinstance(allow, list | tuple) else (allow,)


# Rule key -> (value reader, built-in default). The keys are the policy
# schema's dotted field paths, as authored in apm-policy.yml.
_RULES: dict[str, tuple[Callable[[ApmPolicy], Any], Any]] = {
    "dependencies.allow": (lambda p: p.dependencies.allow, None),
    "dependencies.deny": (lambda p: p.dependencies.deny, None),
    "dependencies.require": (lambda p: p.dependencies.require, None),
    "dependencies.require_resolution": (
        lambda p: p.dependencies.require_resolution,
        "project-wins",
    ),
    "dependencies.max_depth": (lambda p: p.dependencies.max_depth, 50),
    "dependencies.require_pinned_constraint": (
        lambda p: p.dependencies.require_pinned_constraint,
        False,
    ),
    "mcp.allow": (lambda p: p.mcp.allow, None),
    "mcp.deny": (lambda p: p.mcp.deny, ()),
    "mcp.transport.allow": (lambda p: p.mcp.transport.allow, None),
    "mcp.self_defined": (lambda p: p.mcp.self_defined, "warn"),
    "mcp.trust_transitive": (lambda p: p.mcp.trust_transitive, None),
    "mcp.require_pinned_version": (lambda p: p.mcp.require_pinned_version, False),
    "compilation.target.allow": (lambda p: p.compilation.target.allow, None),
    "compilation.target.enforce": (lambda p: p.compilation.target.enforce, None),
    "compilation.strategy.enforce": (lambda p: p.compilation.strategy.enforce, None),
    "compilation.source_attribution": (lambda p: p.compilation.source_attribution, False),
    "manifest.required_fields": (lambda p: p.manifest.required_fields, ()),
    "manifest.scripts": (lambda p: p.manifest.scripts, "allow"),
    "manifest.content_types": (_content_types_allow, None),
    "manifest.require_explicit_includes": (
        lambda p: p.manifest.require_explicit_includes,
        False,
    ),
    "manifest.require_explicit_targets": (
        lambda p: p.manifest.require_explicit_targets,
        False,
    ),
    "unmanaged_files.action": (lambda p: p.unmanaged_files.action, None),
    "registry_source.require": (lambda p: p.registry_source.require, ()),
    "registry_source.allow_non_registry": (lambda p: p.registry_source.allow_non_registry, True),
    "marketplace.allow": (lambda p: p.marketplace.allow, None),
    "security.integrity.require_hashes": (
        lambda p: p.security.integrity.require_hashes,
        False,
    ),
    "executables.require": (lambda p: p.executables.require, ()),
}

RULE_KEYS = frozenset(_RULES)

# Effective values a silent policy's built-in produces beyond its default:
# ``mcp.trust_transitive`` AND-merges, so a silent ``None`` turns an authored
# ``true`` into ``false``.
_DEFAULT_OUTCOMES: dict[str, tuple[Any, ...]] = {"mcp.trust_transitive": (None, False)}


# -- Check-side evidence ----------------------------------------------------


@dataclass(frozen=True)
class RuleHit:
    """One rule that rejected (or warned about) one violation of a check.

    ``detail_index`` points into the check's ``details`` (``None`` for a
    check-level violation). ``entry`` is the exact union entry (``entry``
    kind) or the winning value (``value`` kind); ``excludes`` tells whether
    one authored allow list alone rejects the subject (``allow`` kind).
    """

    detail_index: int | None
    rule: str | None
    kind: str
    entry: Any = None
    excludes: Callable[[tuple[str, ...]], bool] | None = field(default=None, compare=False)


def entry_hit(detail_index: int | None, rule: str, entry: str) -> RuleHit:
    """A union-merged list entry (deny, require, required fields) triggered."""
    return RuleHit(detail_index, rule, _ENTRY, entry)


def allow_hit(
    detail_index: int | None, rule: str, excludes: Callable[[tuple[str, ...]], bool]
) -> RuleHit:
    """An allow list rejected the subject; *excludes* judges one authored list."""
    return RuleHit(detail_index, rule, _ALLOW, excludes=excludes)


def value_hit(detail_index: int | None, rule: str, value: Any) -> RuleHit:
    """An escalated scalar or OR-merged boolean, at its effective *value*, triggered."""
    return RuleHit(detail_index, rule, _VALUE, _normalize(value))


def value_hits(count: int, rule: str, value: Any) -> tuple[RuleHit, ...]:
    """One :func:`value_hit` per detail ``0..count-1``."""
    return tuple(value_hit(index, rule, value) for index in range(count))


# -- Composition-side evidence ------------------------------------------------


@dataclass(frozen=True)
class RuleOrigins:
    """Each composed policy's authored value per rule, in composition order.

    ``rules`` maps a rule key to ``(position, authored value)`` pairs for the
    policies that author it; a policy silent on a rule is absent from its
    pairs. ``size`` is the number of composed policies.
    """

    size: int
    rules: Mapping[str, tuple[tuple[int, Any], ...]]


def _normalize(value: Any) -> Any:
    if isinstance(value, list | tuple):
        return tuple(_normalize(item) for item in value)
    return value


def single_origins(policy: ApmPolicy | None) -> RuleOrigins | None:
    """Evidence for one freshly parsed policy; ``None`` when its authorship is unproven.

    Only the parser records which fields a document authored
    (:func:`~apm_cli.policy.parser.authored_paths`); a merged or
    cache-parsed policy carries none.
    """
    from .parser import authored_paths

    authored = authored_paths(policy)
    if policy is None or authored is None:
        return None
    return RuleOrigins(
        size=1,
        rules={
            key: ((0, _normalize(read(policy))),)
            for key, (read, _default) in _RULES.items()
            if key in authored
        },
    )


def compose_origins(levels: Sequence[RuleOrigins | None]) -> RuleOrigins | None:
    """Concatenate per-policy evidence in composition order (root first).

    Any level without single-policy evidence makes the whole composition
    unproven: positions would no longer match the chain.
    """
    if not levels or any(level is None or level.size != 1 for level in levels):
        return None
    rules: dict[str, list[tuple[int, Any]]] = {}
    for position, level in enumerate(levels):
        for key, pairs in level.rules.items():  # type: ignore[union-attr]
            rules.setdefault(key, []).extend((position, value) for _, value in pairs)
    return RuleOrigins(size=len(levels), rules={key: tuple(v) for key, v in rules.items()})


def extend_origins(
    base: RuleOrigins | None, added: RuleOrigins | None, *, added_size: int
) -> RuleOrigins | None:
    """Append *added* (one ``--policy-add`` layer of *added_size* policies) after *base*.

    Positions of *added* shift by ``base.size``, mirroring how the layer's
    sources follow the base in ``policy.chain``. Missing or mismatched
    evidence on either side leaves the whole composition unproven.
    """
    if base is None or added is None or added.size != added_size:
        return None
    rules: dict[str, list[tuple[int, Any]]] = {k: list(v) for k, v in base.rules.items()}
    for key, pairs in added.rules.items():
        rules.setdefault(key, []).extend((base.size + pos, value) for pos, value in pairs)
    return RuleOrigins(size=base.size + added.size, rules={k: tuple(v) for k, v in rules.items()})


def _jsonable(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    return value


def _binding(fingerprint: str, chain_refs: Sequence[str], payload: Mapping[str, Any]) -> str:
    document = json.dumps(
        {"fingerprint": fingerprint, "chain": list(chain_refs), **payload},
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(document.encode("utf-8")).hexdigest()


def origins_to_cache(
    origins: RuleOrigins | None, *, fingerprint: str, chain_refs: Sequence[str]
) -> dict | None:
    """Serialize *origins* for a cache sidecar, bound to its exact composition."""
    if origins is None or origins.size != len(chain_refs):
        return None
    payload = {
        "size": origins.size,
        "rules": {
            key: [[position, _jsonable(value)] for position, value in pairs]
            for key, pairs in sorted(origins.rules.items())
        },
    }
    return {**payload, "binding": _binding(fingerprint, chain_refs, payload)}


def origins_from_cache(
    payload: Any, *, fingerprint: str, chain_refs: Sequence[str]
) -> RuleOrigins | None:
    """Restore cached evidence; ``None`` for a legacy, malformed or mismatched entry."""
    if not isinstance(payload, Mapping) or not fingerprint:
        return None
    body = {"size": payload.get("size"), "rules": payload.get("rules")}
    if payload.get("binding") != _binding(fingerprint, chain_refs, body):
        return None
    size, rules = body["size"], body["rules"]
    if not isinstance(size, int) or size != len(chain_refs) or not isinstance(rules, Mapping):
        return None
    restored: dict[str, tuple[tuple[int, Any], ...]] = {}
    for key, pairs in rules.items():
        if key not in _RULES or not isinstance(pairs, list):
            return None
        entries = []
        for pair in pairs:
            if not (isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], int)):
                return None
            if not 0 <= pair[0] < size:
                return None
            entries.append((pair[0], _normalize(pair[1])))
        restored[key] = tuple(entries)
    return RuleOrigins(size=size, rules=restored)


# -- Join -------------------------------------------------------------------------


def _row(hit: RuleHit, basis: str, sources: Sequence[int] = ()) -> dict:
    return {
        "detail_index": hit.detail_index,
        "rule": hit.rule,
        "basis": basis,
        "sources": sorted(set(sources)),
    }


def _entry_row(hit: RuleHit, authored: Sequence[tuple[int, Any]]) -> dict:
    sources = [pos for pos, value in authored if hit.entry in (value or ())]
    return _row(hit, "direct", sources) if sources else _row(hit, "unknown")


def _allow_row(hit: RuleHit, authored: Sequence[tuple[int, Any]]) -> dict:
    lists = [(pos, value) for pos, value in authored if value is not None]
    if not lists or hit.excludes is None:
        return _row(hit, "unknown")
    sources = [pos for pos, value in lists if hit.excludes(value)]
    if sources:
        return _row(hit, "direct", sources)
    # No list alone rejects the subject: only their intersection does.
    return _row(hit, "joint", [pos for pos, _ in lists]) if len(lists) > 1 else _row(hit, "unknown")


def _value_row(hit: RuleHit, authored: Sequence[tuple[int, Any]]) -> dict:
    sources = [pos for pos, value in authored if value == hit.entry]
    if sources:
        return _row(hit, "direct", sources)
    # No policy authored the winning value: a silent policy's built-in won.
    if hit.rule is not None and hit.entry in _DEFAULT_OUTCOMES.get(
        hit.rule, (_RULES[hit.rule][1],)
    ):
        return _row(hit, "default")
    return _row(hit, "unknown")


_ROW_BUILDERS = {_ENTRY: _entry_row, _ALLOW: _allow_row, _VALUE: _value_row}


def _attribute(hit: RuleHit, origins: RuleOrigins | None) -> dict:
    build = _ROW_BUILDERS.get(hit.kind)
    if origins is None or hit.rule not in _RULES or build is None:
        return _row(hit, "unknown")
    return build(hit, origins.rules.get(hit.rule, ()))


def attribution_rows(check: CheckResult, origins: RuleOrigins | None) -> list[dict]:
    """The ``policy_attribution`` rows of one check, in violation then rule order."""
    hits = sorted(
        getattr(check, "rule_hits", ()),
        key=lambda hit: -1 if hit.detail_index is None else hit.detail_index,
    )
    return [_attribute(hit, origins) for hit in hits]


def report_origins(fetch_result: Any, policy_report: Mapping[str, Any]) -> RuleOrigins | None:
    """The evidence that maps onto this report's ``policy`` block, or ``None``.

    Positions must index the reported ``chain`` (or ``[0]`` for a single
    ``source`` with no chain); any other shape is unproven.
    """
    origins = getattr(fetch_result, "rule_origins", None)
    if origins is None or not policy_report.get("source"):
        return None
    chain = policy_report.get("chain")
    expected = len(chain) if chain else 1
    return origins if origins.size == expected else None


def text_attribution_suffixes(
    check: CheckResult, origins: RuleOrigins | None, chain: Sequence[str]
) -> dict[int | None, str]:
    """Human-readable `` (policy: <source>)`` suffixes per violation (#8109).

    Keyed by ``detail_index`` (``None`` for a check-level violation), for the
    install warnings and ``apm audit --ci`` text mode. Only a multi-level
    *chain* earns a suffix: with one policy the existing wording is already
    unambiguous, so single-level output stays byte-identical. Only
    ``direct`` rows name a source; ``joint``/``unknown``/``default`` stay in
    the JSON channel, where their full fidelity lives. *chain* entries are
    the report's redacted chain, and *origins* must index it exactly (the
    same join :func:`report_origins` proves for JSON), or nothing is named.
    """
    if origins is None or len(chain) <= 1 or origins.size != len(chain):
        return {}
    sources: dict[int | None, set[int]] = {}
    for row in attribution_rows(check, origins):
        if row["basis"] == "direct":
            sources.setdefault(row["detail_index"], set()).update(
                pos for pos in row["sources"] if 0 <= pos < len(chain)
            )
    return {
        index: f" (policy: {', '.join(chain[pos] for pos in sorted(positions))})"
        for index, positions in sources.items()
        if positions
    }


def attributed_text(
    check: CheckResult, origins: RuleOrigins | None, chain: Sequence[str]
) -> tuple[str, list[str]]:
    """*check*'s message and details with attribution suffixes (#8109).

    A check-level suffix lands on the message, a detail's on that detail;
    single-level chains return both unchanged.
    """
    suffixes = text_attribution_suffixes(check, origins, chain)
    details = [f"{d}{suffixes.get(i, '')}" for i, d in enumerate(check.details)]
    return check.message + suffixes.get(None, ""), details


def attach_policy_attribution(
    payload: dict, checks: Sequence[CheckResult], origins: RuleOrigins | None
) -> None:
    """Add ``policy_attribution`` to each JSON check whose violations carry rule hits.

    *payload* is ``CIAuditResult.to_json()`` for *checks* (same order).
    Clean, skipped and non-policy checks record no hits and gain no field.
    """
    for entry, check in zip(payload.get("checks", []), checks, strict=False):
        if getattr(check, "rule_hits", ()):
            entry["policy_attribution"] = attribution_rows(check, origins)


# -- unmanaged_files authorship (#7091, #7210) ----------------------------------
# The policy layer whose action an unmanaged-files rule carries, for the rule and
# each ancestor floor (#7084), is written only here and kept through the policy cache.


def with_floors(rule: UnmanagedFilesPolicy, floors: tuple) -> UnmanagedFilesPolicy:
    """A copy of *rule* carrying the ancestor floor chain (#7084); the one writer."""
    copy = replace(rule)
    if floors:
        object.__setattr__(copy, "floors", tuple(floors))
    if rule.origin:
        object.__setattr__(copy, "origin", rule.origin)
    return copy


def with_origin(rule: UnmanagedFilesPolicy, origin: str | None) -> UnmanagedFilesPolicy:
    """A copy of *rule* naming the policy layer that set its action (#7091); the one writer."""
    copy = with_floors(rule, rule.floors)
    if origin:
        object.__setattr__(copy, "origin", origin)
    return copy


def floors_to_cache(policy: ApmPolicy) -> list[dict]:
    """The unmanaged-files floor chain (#7084) as the cache sidecar records it."""
    return [
        {
            "action": f.action,
            "directories": list(f.directories or ()),
            "exclude": f.exclude,
            **({"source": f.origin} if f.origin else {}),
        }
        for f in policy.unmanaged_files.floors
    ]


def with_cached_floors(policy: ApmPolicy, raw: object) -> ApmPolicy:
    """Restore the floor chain a cached merged policy was written with (#7084)."""
    if not isinstance(raw, list) or not raw:
        return policy
    floors = tuple(
        with_origin(
            UnmanagedFilesPolicy(
                action=entry.get("action"),
                directories=tuple(entry.get("directories") or ()),
                exclude=None if entry.get("exclude") is None else tuple(entry["exclude"]),
            ),
            entry.get("source") if isinstance(entry.get("source"), str) else None,
        )
        for entry in raw
        if isinstance(entry, dict)
    )
    return _with_unmanaged(policy, with_floors(policy.unmanaged_files, floors))


def _with_unmanaged(policy: ApmPolicy, rule: UnmanagedFilesPolicy) -> ApmPolicy:
    """A copy of *policy* with *rule*, keeping the contract the parser recorded on it."""
    from .parser import policy_schema_pin, policy_schema_required, with_policy_contract

    copy = replace(policy, unmanaged_files=rule)
    return with_policy_contract(copy, policy_schema_pin(policy), policy_schema_required(policy))


def unmanaged_to_cache(policy: ApmPolicy) -> dict[str, Any]:
    """The cache sidecar fields for the unmanaged-files rule: its floors and the layer
    that set its own action, so a cached chain names it as a fresh one does (#7210)."""
    fields: dict[str, Any] = {}
    if floors := floors_to_cache(policy):
        fields["unmanaged_floors"] = floors
    if origin := policy.unmanaged_files.origin:
        fields["unmanaged_origin"] = origin
    return fields


def with_cached_unmanaged(policy: ApmPolicy, meta: Mapping[str, Any]) -> ApmPolicy:
    """Restore what :func:`unmanaged_to_cache` recorded. An entry written before the
    origin was kept names no policy, never a guessed one (#7210)."""
    policy = with_cached_floors(policy, meta.get("unmanaged_floors"))
    origin = meta.get("unmanaged_origin")
    if not isinstance(origin, str) or not origin:
        return policy
    return _with_unmanaged(policy, with_origin(policy.unmanaged_files, origin))
