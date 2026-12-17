"""Upgrade oracles U1 to U4 (#5515 O17; design: release-proof-design.md, lane 2).

Each oracle returns a list of findings; an empty list is a pass. Lock fields are
named as ``apm audit --ci`` names them (``<key>``, ``dependencies[].<key>``,
``deployments[].<key>``) and are compared modulo :data:`ALLOWLIST`, the
reviewed deltas in ``allowed_deltas.yaml``.
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from apm_cli.utils.yaml_io import load_yaml

HERE = Path(__file__).resolve().parent
ALLOWLIST_PATH = HERE / "allowed_deltas.yaml"
LAW = "upgrade.previous_release_state_accepted"
_LOCK = "apm.lock.yaml"
_MANIFEST = "apm.yml"
_REFUSAL = re.compile(r"cannot certify .*? records fields this\s+APM does not know: (.+?)\. ", re.S)
_VERSION_REFUSAL = "Unsupported lockfile version"
# APM's own bookkeeping (receipts keyed by path, the per-checkout installation
# id, lifecycle locks): not a frozen surface. U3 and U4 prove each release
# still reads the other's records; their bytes are not compared.
# Each pattern is anchored to its owning root: a deployed file whose name merely
# contains a record word is still compared.
RECORDS = (
    "home/.apm/deployment-receipts/*",
    "home/.apm/verdict.key",
    "home/.apm/verdicts/*.json",
    "home/.apm-local/*",
    "project/.apm-local/*",
    "home/.apm/.apm-lifecycle.lock",
    "project/.apm-lifecycle.lock",
)
# The writer stamp: a fresh control is written by the candidate, the upgraded
# lock keeps the producer's stamp (U1 requires that).
_CONTROL_ONLY_FIELDS = frozenset({"apm_version"})


@dataclass(frozen=True)
class Delta:
    reason: str
    release: str
    field: str | None = None
    path: str | None = None
    additive_lock_field: bool = False
    review: str = ""


def load_allowlist(path: Path = ALLOWLIST_PATH) -> tuple[Delta, ...]:
    data = load_yaml(path) or {}
    return tuple(Delta(**row) for row in data.get("deltas") or [])


ALLOWLIST = load_allowlist()


@dataclass(frozen=True)
class Incompatibility:
    """A documented reverse break: one producer series, world and back-step."""

    producer: str
    world: str
    step: str
    refusal: str
    docs: str
    reason: str
    release: str
    review: str
    remove_when: str

    def applies(self, producer: str, world: str) -> bool:
        return producer.startswith(self.producer) and world == self.world


def load_incompatibilities(path: Path = ALLOWLIST_PATH) -> tuple[Incompatibility, ...]:
    data = load_yaml(path) or {}
    return tuple(Incompatibility(**row) for row in data.get("incompatibilities") or [])


INCOMPATIBILITIES = load_incompatibilities()


def documented_refusal(step: Any, known: Incompatibility) -> list[str]:
    """The documented refusal must reproduce: exit 1 with its text, never a silent pass."""
    if step.returncode == 1 and known.refusal in step.output:
        return []
    return [
        f"U4a documented incompatibility ({known.review}, {known.docs}) did not reproduce: "
        f"'{known.step}' exit {step.returncode}: {step.output[-800:]}"
    ]


def _allowed_paths(allowlist: tuple[Delta, ...]) -> tuple[str, ...]:
    return tuple(delta.path for delta in allowlist if delta.path)


def _allowed_fields(allowlist: tuple[Delta, ...]) -> frozenset[str]:
    return frozenset(delta.field for delta in allowlist if delta.field)


def _drop_fields(lock: Any, fields: frozenset[str]) -> Any:
    """*lock* without the allowlisted fields, in audit naming."""
    if not isinstance(lock, dict):
        return lock
    kept = {key: value for key, value in lock.items() if key not in fields}
    for rows in ("dependencies", "deployments"):
        if isinstance(kept.get(rows), list):
            kept[rows] = [
                {k: v for k, v in row.items() if f"{rows}[].{k}" not in fields}
                if isinstance(row, dict)
                else row
                for row in kept[rows]
            ]
    return kept


def _is_lock(key: str) -> bool:
    return key.rsplit("/", 1)[-1] == _LOCK


def _is_manifest(key: str) -> bool:
    return key.rsplit("/", 1)[-1] == _MANIFEST


def _semantic_lock(raw: bytes, fields: frozenset[str], root: str | None) -> Any:
    text = raw.decode("utf-8")
    if root:
        text = text.replace(root, "<ROOT>")
    return _drop_fields(yaml.safe_load(text), fields)


def _normalized(raw: bytes, root: str | None) -> bytes:
    return raw.replace(root.encode(), b"<ROOT>") if root else raw


def compare_states(
    before: Mapping[str, bytes],
    after: Mapping[str, bytes],
    *,
    allowlist: tuple[Delta, ...] = ALLOWLIST,
    before_root: str | None = None,
    after_root: str | None = None,
    ignore_fields: frozenset[str] = frozenset(),
) -> list[str]:
    """Every difference between two states outside the allowlist.

    Lockfiles compare as YAML documents without allowlisted fields; every other
    file compares by bytes, and absolute world roots are normalized first.
    """
    globs = (*RECORDS, *_allowed_paths(allowlist))
    fields = _allowed_fields(allowlist) | ignore_fields
    findings: list[str] = []
    for key in sorted(set(before) | set(after)):
        if any(fnmatch.fnmatchcase(key, glob) for glob in globs):
            continue
        if key not in after:
            findings.append(f"removed: {key}")
            continue
        if key not in before:
            findings.append(f"added: {key}")
            continue
        if _is_lock(key):
            old = _semantic_lock(before[key], fields, before_root)
            new = _semantic_lock(after[key], fields, after_root)
            if old != new:
                findings.append(f"lock changed: {key}: {_lock_diff(old, new)}")
        elif _normalized(before[key], before_root) != _normalized(after[key], after_root):
            findings.append(f"bytes changed: {key}")
    return findings


def _lock_diff(old: Any, new: Any) -> str:
    if not (isinstance(old, dict) and isinstance(new, dict)):
        return "document shape"
    keys = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    return ", ".join(keys)


def u1_no_churn(
    producer_state: Mapping[str, bytes], candidate_state: Mapping[str, bytes]
) -> list[str]:
    """U1: the candidate's ``apm install`` on the producer's state changes nothing unreviewed."""
    findings = [
        f"U1 manifest bytes changed: {key}"
        for key in producer_state
        if _is_manifest(key) and candidate_state.get(key) != producer_state[key]
    ]
    findings += [f"U1 {item}" for item in compare_states(producer_state, candidate_state)]
    return findings


def u1_command_state(
    args: tuple[str, ...], producer_after: Mapping[str, bytes], candidate_after: Mapping[str, bytes]
) -> list[str]:
    """U1 per command: the candidate leaves the state the producer's own run of *args* leaves.

    Both start from the same bytes; a command that rewrites the lock stamps its
    own writer version, so only ``apm_version`` may differ beyond the allowlist.
    """
    label = " ".join(args)
    return [
        f"U1 '{label}' {item}"
        for item in compare_states(
            producer_after, candidate_after, ignore_fields=_CONTROL_ONLY_FIELDS
        )
    ]


def u2_control_equality(
    upgraded: Mapping[str, bytes], control: Mapping[str, bytes], *, roots: tuple[str, str]
) -> list[str]:
    """U2: the upgraded state equals a fresh install by the candidate."""
    return [
        f"U2 {item}"
        for item in compare_states(
            control,
            upgraded,
            before_root=roots[1],
            after_root=roots[0],
            ignore_fields=_CONTROL_ONLY_FIELDS,
        )
    ]


def _json_shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _json_shape(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        shapes = {json.dumps(_json_shape(item), sort_keys=True) for item in value}
        return sorted(shapes)
    return type(value).__name__


def _oracle_errors(run: Any) -> list[str]:
    return [
        f"U3 '{' '.join(args)}' output oracle under {run.engine.label}: {step.oracle_error}"
        for args, step in run.steps.items()
        if step.oracle_error
    ]


def _audit_refused(candidate: Any) -> list[str]:
    audit = candidate.steps.get(("audit", "--ci"))
    if audit is None or audit.returncode == 0:
        return []
    return [f"U3 'audit --ci' exit {audit.returncode}: {audit.output[-800:]}"]


def u3_candidate(candidate: Any) -> list[str]:
    """The U3 findings on the candidate's run alone: its output oracle and a clean audit."""
    return _oracle_errors(candidate) + _audit_refused(candidate)


# The #6332 refusal line: a released producer's run that prints it is no reference.
RECREATED_ROOT_REFUSAL = "appears to have been recreated"


def unreferenced_candidate(
    baseline: Any, candidate: Any, producer_state: Mapping[str, bytes]
) -> list[str]:
    """Candidate-only checks for each later command the producer refused (#6332).

    Exit parity and per-command state compare with the producer's own run, so a
    refused run leaves the candidate's step unjudged. Instead: the candidate never
    refuses a recreated root, its ``install --frozen`` succeeds and leaves the
    producer's state (deployed files and lock) as U1 does for ``install``, and only
    ``update`` may rewrite apm.yml (revision pins).
    """
    findings = []
    for args, step in candidate.steps.items():
        before = baseline.steps.get(args)
        if args == ("install",) or before is None or RECREATED_ROOT_REFUSAL not in before.output:
            continue
        label = " ".join(args)
        if RECREATED_ROOT_REFUSAL in step.output:
            findings.append(
                f"U3 '{label}' the candidate refused a recreated root: {step.output[-800:]}"
            )
        elif args == ("install", "--frozen") and step.returncode != 0:
            findings.append(
                f"U3 '{label}' exit {step.returncode} under {candidate.engine.label} after "
                f"its install changed nothing: {step.output[-800:]}"
            )
        if args == ("install", "--frozen"):
            # It runs before update, on the state U1 holds install to: no write.
            findings += [
                f"U1 '{label}' {item}" for item in compare_states(producer_state, step.after)
            ]
        if args[0] != "update":
            findings += [
                f"U1 '{label}' manifest bytes changed: {key}"
                for key in producer_state
                if _is_manifest(key) and step.after.get(key) != producer_state[key]
            ]
    return findings


def u3_exit_parity(baseline: Any, candidate: Any) -> list[str]:
    """U3: each command exits as under the producer; audit is clean; list JSON keeps its shape."""
    findings = _oracle_errors(baseline) + _oracle_errors(candidate)
    absent = {args for args, step in baseline.steps.items() if _absent_in_producer(step)}
    for args, step in candidate.steps.items():
        before = baseline.steps.get(args)
        if before is not None and args not in absent and before.returncode != step.returncode:
            findings.append(
                f"U3 '{' '.join(args)}' exit {step.returncode} under {candidate.engine.label}, "
                f"{before.returncode} under {baseline.engine.label}: {step.output[-800:]}"
            )
    findings += _audit_refused(candidate)
    listing = ("list", "--format", "json")
    if listing in candidate.steps and listing in baseline.steps and listing not in absent:
        findings += _list_shape(baseline.steps[listing].stdout, candidate.steps[listing].stdout)
    return findings


def _absent_in_producer(step: Any) -> bool:
    """A usage error (click exit 2): the command or flag is newer than the producer."""
    return step.returncode == 2 and "Usage:" in step.output


def _list_shape(old: str, new: str) -> list[str]:
    try:
        before, after = json.loads(old), json.loads(new)
    except json.JSONDecodeError as error:
        return [f"U3 'list --format json' is not JSON: {error}"]
    findings = []
    if isinstance(before, dict) and before.get("schema_version") != after.get("schema_version"):
        findings.append(
            f"U3 list schema_version {after.get('schema_version')!r} != "
            f"{before.get('schema_version')!r}"
        )
    if not _shape_contains(_json_shape(before), _json_shape(after)):
        findings.append("U3 'list --format json' payload shape changed")
    return findings


def _shape_contains(old: Any, new: Any) -> bool:
    """Whether *new* keeps every key path of *old* with the same JSON type (rule (e),
    QL 07:20): an additive superset under one schema_version is compatible, while a
    removed or retyped key is not. List elements compare the same way: each element
    shape of *old* is kept, possibly with keys added, by some element of *new*, and
    every element of *new* extends some element shape of *old*."""
    if isinstance(old, dict):
        return isinstance(new, dict) and all(
            key in new and _shape_contains(shape, new[key]) for key, shape in old.items()
        )
    if isinstance(old, list):
        if not isinstance(new, list):
            return False
        before = [json.loads(shape) for shape in old]
        after = [json.loads(shape) for shape in new]
        # Each old element shape is kept by some new element, and (#6608 8eXy) every new
        # element extends some old shape: one unchanged element never masks a retyped or
        # removed key in another. An empty old list constrains nothing.
        return all(any(_shape_contains(shape, other) for other in after) for shape in before) and (
            not before
            or all(any(_shape_contains(shape, other) for shape in before) for other in after)
        )
    return old == new


def _durable(state: Mapping[str, bytes]) -> dict[str, bytes]:
    return {
        key: raw
        for key, raw in state.items()
        if not any(fnmatch.fnmatchcase(key, glob) for glob in RECORDS)
    }


def _format_refusal(step: Any, before: Mapping[str, bytes] | None, *, advanced: bool) -> bool:
    """The documented unsupported-format refusal: the lock format advanced, exit 1, no writes.

    "No writes" is byte equality of every durable file: a reformatted lock or a
    changed allowlisted field is a write.
    """
    return (
        advanced
        and step.returncode == 1
        and _VERSION_REFUSAL in step.output
        and (before is None or _durable(before) == _durable(step.after))
    )


def u4a_frozen_tolerance(
    step: Any, *, lock_version_advanced: bool, before: Mapping[str, bytes] | None = None
) -> list[str]:
    """U4a: the producer's ``install --frozen`` on the candidate's state passes or refuses as documented.

    A pass must leave every durable file byte for byte: a frozen install that
    exits 0 while rewriting the candidate's lock (dropping fields it does not
    know) or damaging a deployed file is a finding. *step.after* is captured
    before the lane restores the state, which the later audit probe never sees.
    """
    if step.returncode == 0:
        return _durable_writes("U4a producer 'install --frozen'", step, before)
    if _format_refusal(step, before, advanced=lock_version_advanced):
        return []
    return [f"U4a producer 'install --frozen' exit {step.returncode}: {step.output[-800:]}"]


def _durable_writes(label: str, step: Any, before: Mapping[str, bytes] | None) -> list[str]:
    """Every durable file a passing downgrade probe changed, added or removed.

    A probe on consistent state writes nothing: the lock, the manifest and every
    deployed file keep the candidate's bytes. Records stay out (RECORDS).
    *step.after* is captured before the lane restores the state.
    """
    if before is None:
        return [f"{label} exit 0: no candidate state to compare to"]
    old, new = _durable(before), _durable(step.after)
    return [
        f"{label} exit 0 but "
        f"{'removed' if key not in new else 'added' if key not in old else 'rewrote'} {key}"
        for key in sorted(set(old) | set(new))
        if old.get(key) != new.get(key)
    ]


def refused_fields(output: str) -> list[str] | None:
    """The lock fields a ``cannot certify`` refusal names, or ``None`` when it is not one."""
    match = _REFUSAL.search(output)
    if match is None:
        return None
    return [name.strip() for name in match.group(1).replace("\n", " ").split(",")]


def u4b_audit_certification(
    step: Any,
    *,
    allowlist: tuple[Delta, ...] = ALLOWLIST,
    lock_version_advanced: bool = False,
    before: Mapping[str, bytes] | None = None,
) -> list[str]:
    """U4b: the producer's ``audit --ci`` passes, or refuses only on reviewed additive fields.

    When the lock format advanced, the producer cannot read the lock at all and
    reports the unsupported-version refusal instead of unknown fields; that
    documented, no-write refusal is allowed under the same condition as U4a.
    """
    if step.returncode == 0:
        # A pass is credited only when the audit left every durable byte: the
        # later probes run on restored state and never see what it changed.
        return [] if before is None else _durable_writes("U4b producer 'audit --ci'", step, before)
    if _format_refusal(step, before, advanced=lock_version_advanced):
        return []
    named = refused_fields(step.output) if step.returncode == 1 else None
    if named is None:
        return [f"U4b producer 'audit --ci' exit {step.returncode}: {step.output[-800:]}"]
    additive = {delta.field for delta in allowlist if delta.additive_lock_field}
    unreviewed = [name for name in named if name not in additive]
    if unreviewed:
        return [f"U4b producer cannot certify unreviewed lock fields: {', '.join(unreviewed)}"]
    if before is not None and _durable(before) != _durable(step.after):
        # The refusal says "Nothing was changed": any durable byte that moved is a write.
        return ["U4b producer 'audit --ci' refused on reviewed fields but changed durable state"]
    return []
