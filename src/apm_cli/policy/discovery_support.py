"""Helpers of :mod:`apm_cli.policy.discovery`, kept here so that module stays under the length cap.

Re-exported by :mod:`apm_cli.policy.discovery`; behaviour is unchanged.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

import yaml

from ..utils.yaml_io import load_yaml_str
from .schema import ApmPolicy

if TYPE_CHECKING:
    from .attribution import RuleOrigins


@dataclass
class PolicyFetchResult:
    """Result of a policy fetch attempt.

    The ``outcome`` field takes one of the 11 discovery outcomes in the
    closed set ``policy.outcome_routing.POLICY_DISCOVERY_OUTCOMES``; the
    routing owner (``policy/outcome_routing.py``) decides how each is
    handled, and an outcome outside the set fails closed:

    * ``found``               -- valid policy, enforce per ``enforcement``
    * ``absent``              -- no policy published (404 / empty repo)
    * ``cached_stale``        -- served from cache past TTL on refresh failure
    * ``cache_miss_fetch_fail`` -- no cache, fetch failed
    * ``malformed``           -- YAML valid but schema invalid
    * ``disabled``            -- ``--no-policy`` / ``APM_POLICY_DISABLE=1``
    * ``garbage_response``    -- 200 OK but body is not valid YAML
    * ``no_git_remote``       -- cannot determine org from git remote
    * ``empty``               -- valid policy with no actionable rules
    * ``hash_mismatch``       -- ``policy.hash`` pin in apm.yml does not match
                                 the fetched policy bytes (always blocks)
    * ``incomplete_chain``    -- an ancestor or ``extends:`` parent policy
                                 could not be resolved (always blocks)

    ``absent``, ``no_git_remote``, ``empty``, ``malformed``,
    ``cache_miss_fetch_fail`` and ``garbage_response`` block only when the
    project sets ``policy.fetch_failure_default: block``.
    """

    policy: ApmPolicy | None = None
    source: str = ""  # "org:contoso/.github", "file:/path", "url:https://..."
    cache_ref: str | None = field(default=None, repr=False)
    cached: bool = False  # True if served from cache
    error: str | None = None  # Error message if fetch failed

    # -- Outcome-matrix fields (W1-cache-redesign) --
    cache_age_seconds: int | None = None  # Age of cache entry in seconds
    cache_stale: bool = False  # True if cache was served past TTL
    fetch_error: str | None = None  # Network/parse error on refresh attempt
    outcome: str = ""  # See docstring for valid values
    warnings: list[str] = field(default_factory=list)
    not_found: bool = field(default=False, repr=False)
    # Diagnostic for an ``absent`` auto-discovery whose cause may be a
    # masked private-repo 404 (#3754). Data only: CommandLogger renders it
    # in verbose output, ``apm policy status`` and fail-closed errors.
    discovery_hint: str | None = None
    # One row per composed policy layer, admin first (#3703 slice 3): each has
    # ``layer``, ``source`` and ``state``; ``apm policy status`` lists them.
    layers: tuple[dict[str, str], ...] = field(default=(), repr=False)

    # -- Hash-pin fields (#827 supply-chain hardening) --
    # raw_bytes_hash is the canonical "<algo>:<hex>" digest of the leaf policy
    # (served bytes off the wire for URL/repository sources; content with line
    # endings normalized to LF for local files). Persisted to the cache so
    # subsequent cached reads can verify against the pin without re-fetching.
    raw_bytes_hash: str | None = None
    expected_hash: str | None = None  # The pin that was checked, if any

    # -- GitLab ancestry composition fields (#2753) --
    # ancestry_parents: discovered ancestor-namespace policies (nearest first)
    # that the chain owner composes under this leaf; None outside a nested
    # GitLab discovery walk. chain_sources: ordered (root first), redacted
    # sources of the composed effective policy. subgroup_scoped: a policy
    # below the top-level group participates, so the resolved chain is
    # surfaced at default verbosity.
    ancestry_parents: list[PolicyFetchResult] | None = field(default=None, repr=False)
    chain_sources: list[str] = field(default_factory=list)
    subgroup_scoped: bool = False
    # Explicit --policy composition (#1925): see policy/explicit_source.py.
    unavailable_sources: list[PolicyFetchResult] = field(default_factory=list)
    explicit: bool = False
    # Attribution evidence for this exact composition (#6000); ``None`` when
    # unproven (legacy cache entry, merged without evidence).
    rule_origins: RuleOrigins | None = field(default=None, repr=False)

    @property
    def found(self) -> bool:
        return self.policy is not None


def _strip_source_prefix(src: str) -> str:
    """Strip 'org:' / 'url:' / 'file:' prefix from a PolicyFetchResult.source."""
    return src.removeprefix("org:").removeprefix("url:").removeprefix("file:")


def _redact_policy_ref(ref: str) -> str:
    """Return a credential-free policy reference for persistence and output."""
    if ref.startswith("file:"):
        # A local policy path: '#' and '?' are part of its filename (#6135).
        return ref
    prefix = "url:" if ref.startswith("url:") else ""
    bare_ref = ref.removeprefix(prefix)
    try:
        parts = urlsplit(bare_ref)
    except (TypeError, ValueError):
        return f"{prefix}<redacted-url>"
    if parts.scheme in ("http", "https") and not parts.netloc:
        # An http(s) ref without '//' has no parseable authority: never show it.
        return f"{prefix}<redacted-url>"
    if not parts.netloc and not bare_ref.startswith("//"):
        # A relative ref (a redirect Location) keeps its path only (#5990).
        return f"{prefix}{bare_ref.split('#', 1)[0].split('?', 1)[0]}"
    # A URL with an authority: the scheme is case-insensitive (urlsplit lowers
    # it), and everything up to the last '@' of the netloc is user information.
    try:
        host = parts.hostname or ""
        port = parts.port
    except (TypeError, ValueError):
        return f"{prefix}<redacted-url>"

    if not host:
        return f"{prefix}<redacted-url>"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port is not None else host
    safe_url = urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    return f"{prefix}{safe_url}"


def _expand_policy_path(ref: str) -> Path:
    """Expand ``~`` in a policy ref; an unknown ``~user`` stays literal."""
    try:
        return Path(ref).expanduser()
    except RuntimeError:
        return Path(ref)


POLICY_FLAG: ContextVar[str] = ContextVar("apm_policy_flag", default="--policy")


@contextmanager
def policy_flag_scope(flag: str) -> Iterator[None]:
    """Bind the running command's policy flag for refusal messages (#7402 review)."""
    token = POLICY_FLAG.set(flag)
    try:
        yield
    finally:
        POLICY_FLAG.reset(token)


# True while the chain of the selected source resolves: its parents may not use
# Git-remote discovery, and its cache never shares with discovery.
_SELECTED_CHAIN: ContextVar[bool] = ContextVar("apm_selected_policy_chain", default=False)
# True only while that selected source itself resolves, so its refusal names
# the selection. Explicit sources reset it below, whatever the chain holds.
SELECTED_ORIGIN: ContextVar[bool] = ContextVar("apm_selected_policy_origin", default=False)


def selected_chain_tokens() -> tuple[Token[bool], Token[bool]]:
    """Mark the selected source resolving for discovery restriction and refusal origin."""
    return (_SELECTED_CHAIN.set(True), SELECTED_ORIGIN.set(True))


def reset_selected_chain(tokens: tuple[Token[bool], Token[bool]]) -> None:
    _SELECTED_CHAIN.reset(tokens[0])
    SELECTED_ORIGIN.reset(tokens[1])


@contextmanager
def explicit_origin_scope() -> Iterator[None]:
    """Resolve an explicit source: its refusal origin is its flag, never a selection."""
    token = SELECTED_ORIGIN.set(False)
    try:
        yield
    finally:
        SELECTED_ORIGIN.reset(token)


def raw_policy_fetch_error(status: int, url: str, safe_url: str, selected: bool) -> str:
    """The named refusal for a refused raw URL, or the bare HTTP line."""
    named = raw_policy_url_credential_refusal(
        status, url, safe_url, policy_flag=POLICY_FLAG.get(), selected=selected
    )
    return named or f"HTTP {status} fetching {safe_url}"


def raw_policy_url_credential_refusal(
    status: int,
    url: str,
    safe_url: str,
    *,
    policy_flag: str = "--policy",
    selected: bool = False,
) -> str | None:
    """Name a refused private raw policy URL and both ways to authenticate it."""
    if status not in (401, 403):
        return None
    try:
        parts = urlsplit(url)
        has_explicit_credential = parts.username is not None or parts.password is not None
    except ValueError:
        return None
    if has_explicit_credential:
        return None
    if selected:
        return (
            f"HTTP {status} fetching {safe_url}: "
            "private raw policy URL with no explicit credential; "
            "raw policy URLs send no ambient credentials, so put an "
            "explicit credential in this URL."
        )
    return (
        f"HTTP {status} fetching {safe_url}: "
        "private raw policy URL with no explicit credential; "
        "raw policy URLs send no ambient credentials, so put an "
        f"explicit credential in this URL, or pass a forge source (owner/repo) "
        f"with the {policy_flag} option"
    )


def _masked_private_policy_hint(org: str, repo: str) -> str:
    """Explain a possibly masked 404 on a private policy repo (#3754).

    Worded without credential keywords followed by a value, so the secret
    redaction filter leaves it readable.
    """
    return (
        f"{org}/{repo} returned 404. GitHub also returns 404 when the credential "
        "cannot read a private repository; if your org publishes policy there, "
        f"grant Contents: read on {org}/{repo}."
    )


@dataclass
class _CacheEntry:
    """Internal representation of a cached policy read."""

    policy: ApmPolicy
    source: str
    age_seconds: int
    stale: bool  # True if past TTL (but within MAX_STALE_TTL)
    chain_refs: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    fingerprint: str = ""
    raw_bytes_hash: str = ""  # "<algo>:<hex>" (served bytes URL/repo; LF-normalized local) (#827)
    rule_origins: RuleOrigins | None = None  # bound attribution evidence (#6000)


def _github_candidate_refs(
    org: str, host: str, candidates: tuple[str, ...], other_host: bool
) -> tuple[str, ...]:
    """Cache refs of the GitHub org policy candidates (none for other hosts)."""
    if other_host:
        return ()
    from ._remote import github_policy_refs

    return tuple(github_policy_refs(org, host, candidates))


def _cache_key(repo_ref: str) -> str:
    """Generate a deterministic cache filename from repo ref."""
    return hashlib.sha256(repo_ref.encode()).hexdigest()[:16]


def _policy_fingerprint(serialized: str) -> str:
    """Compute a fingerprint of a serialized policy."""
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:32]


def with_admin_layer(discover):
    """Discovery's chain entry composed beneath the admin layer (#3703 slice 2).

    :mod:`admin_source` loads on the first call, not at import, which keeps it out of
    the install verb's import budget; the composition itself is its ``with_admin_layer``.
    """
    import functools

    @functools.wraps(discover)
    def lazy(project_root, **options):
        from .admin_source import with_admin_layer as compose

        return compose(discover)(project_root, **options)

    return lazy


def merged_outcome(merged: ApmPolicy, outcomes: tuple[str | None, ...]) -> str:
    """The outcome of a tighten-only merge of layers: judged on the merged policy,
    never on one layer, so a deny in any layer is never reported as empty."""
    if "cached_stale" in outcomes:
        return "cached_stale"
    return "empty" if _is_policy_empty(merged) else "found"


def _is_policy_empty(policy: ApmPolicy) -> bool:
    """Return True only when the policy has no actionable restrictions."""
    return not any(
        (
            policy.fetch_failure != "warn",
            policy.dependencies.effective_deny,
            policy.dependencies.allow is not None,
            policy.dependencies.effective_require,
            policy.dependencies.require_resolution != "project-wins",
            policy.dependencies.max_depth != 50,
            policy.dependencies.require_pinned_constraint,
            policy.mcp.deny,
            policy.mcp.allow is not None,
            policy.mcp.transport.allow is not None,
            policy.mcp.self_defined != "warn",
            policy.mcp.trust_transitive is not None,
            policy.mcp.require_pinned_version,
            policy.compilation.target.allow is not None,
            policy.compilation.target.enforce is not None,
            policy.compilation.strategy.enforce is not None,
            policy.compilation.source_attribution,
            policy.manifest.required_fields,
            policy.manifest.scripts != "allow",
            policy.manifest.content_types is not None,
            policy.manifest.require_explicit_includes,
            policy.manifest.require_explicit_targets,
            policy.unmanaged_files.effective_action != "ignore",
            policy.unmanaged_files.directories is not None,
            policy.unmanaged_files.exclude is not None,
            policy.registry_source.require,
            not policy.registry_source.allow_non_registry,
            policy.marketplace.allow is not None,
            policy.security.audit.on_install is not None,
            policy.security.audit.external is not None,
            policy.security.audit.scanners is not None,
            policy.security.audit.fail_on_drift,
            policy.security.integrity.require_hashes,
            policy.bin_deploy.deny_all,
            policy.bin_deploy.deny,
            policy.executables.deny_all,
            policy.executables.deny,
            policy.executables.require,
            policy.executables.recommend,
            policy.executables.enforce,
        )
    )


def _detect_garbage(
    content: str | None,
    identifier: str,
    source_label: str,
    cache_entry: _CacheEntry | None,
) -> PolicyFetchResult | None:
    """Detect garbage responses (200 OK with non-YAML body).

    Returns a PolicyFetchResult if the content is garbage (stale fallback
    or garbage_response outcome), or None if the content looks parseable.
    """
    if content is None:
        return None

    try:
        raw_data = load_yaml_str(content)
    except yaml.YAMLError:
        msg = f"Response from {identifier} is not valid YAML"
        if cache_entry is not None:
            return PolicyFetchResult(
                policy=cache_entry.policy,
                source=cache_entry.source,
                cached=True,
                cache_stale=True,
                cache_age_seconds=cache_entry.age_seconds,
                fetch_error=msg,
                outcome="cached_stale",
                warnings=cache_entry.warnings,
            )
        return PolicyFetchResult(
            error=msg + " (possible captive portal or redirect)",
            source=source_label,
            fetch_error=msg,
            outcome="garbage_response",
        )

    if raw_data is not None and not isinstance(raw_data, dict):
        msg = f"Response from {identifier} is not a YAML mapping"
        if cache_entry is not None:
            return PolicyFetchResult(
                policy=cache_entry.policy,
                source=cache_entry.source,
                cached=True,
                cache_stale=True,
                cache_age_seconds=cache_entry.age_seconds,
                fetch_error=msg,
                outcome="cached_stale",
                warnings=cache_entry.warnings,
            )
        return PolicyFetchResult(
            error=msg,
            source=source_label,
            fetch_error=msg,
            outcome="garbage_response",
        )

    return None  # Not garbage -- proceed with normal parsing


def _unsupported_schema(error: str, source_label: str, exc: Exception) -> PolicyFetchResult:
    """The always-blocking result for a policy contract this APM cannot read (#6626)."""
    from .outcome_routing import UNSUPPORTED_SCHEMA_OUTCOME

    warnings = list(getattr(exc, "warnings", ()) or ())
    return PolicyFetchResult(
        error=error, source=source_label, outcome=UNSUPPORTED_SCHEMA_OUTCOME, warnings=warnings
    )
