"""Retired APM render shapes: the one owner of the stale-render audit decision (#6382).

A newer APM can render a deployed file differently from the release that wrote
it (the flat Copilot hook shape of #6162). ``apm audit --ci`` reports such a
file as *stale*, not drift, only when BOTH hold:

* its lock content hash matches its bytes, and
* its bytes equal what a retired renderer in :data:`RETIRED_RENDERS` produces
  from the same locked inputs the drift replay rendered.

A hash match alone never proves anything: one commit can edit a file and its
lock hash together. Everything else stays a failing drift.

The drift replay records each renderer's inputs while it renders
(:func:`note_render_inputs`, a no-op outside a replay); a retired render runs
only for a drifted file whose lock hash matches, so a clean project renders
nothing extra. :data:`RETIRED_RENDERS` is add-only: an entry, once released,
is never edited or removed (``tests/unit/install/test_retired_renders.py``).
"""

from __future__ import annotations

import copy
import json
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.drift import DriftFinding

STALE_KIND = "stale"
STALE_CHECK = "stale-render"


@dataclass(frozen=True)
class RenderInputs:
    """What one renderer saw for one deployed file, captured during the replay."""

    target: str
    primitive: str
    values: Mapping[str, Any]


@dataclass(frozen=True)
class RetiredRender:
    """One render shape a released APM wrote and a later release replaced."""

    id: str
    target: str
    primitive: str
    # The first release that no longer writes this shape, and the change that retired it.
    retired_in: str
    retired_by: str
    render: Callable[[Mapping[str, Any]], str]


def _copilot_hooks_nested_groups(values: Mapping[str, Any]) -> str:
    """The Copilot hook file APM wrote before #6162: Claude's nested groups, events renamed."""
    payload = copy.deepcopy(dict(values["payload"]))
    hooks = copy.deepcopy(values["hooks"])
    event_map = values["event_map"]
    if isinstance(hooks, dict):
        renamed: dict[str, Any] = {}
        for raw_event_name, entries in hooks.items():
            event_name = event_map.get(raw_event_name, raw_event_name)
            if event_name in renamed and isinstance(renamed[event_name], list):
                if isinstance(entries, list):
                    renamed[event_name].extend(entries)
                    continue
            renamed[event_name] = entries
        payload["hooks"] = renamed
    payload.setdefault("version", 1)
    return json.dumps(payload, indent=2) + "\n"


# Add-only. Never edit or remove a released entry; append a new one.
RETIRED_RENDERS: tuple[RetiredRender, ...] = (
    RetiredRender(
        id="copilot-hooks-nested-groups",
        target="copilot",
        primitive="hooks",
        retired_in="0.41.0",
        retired_by="#6162",
        render=_copilot_hooks_nested_groups,
    ),
)

# Scratch root -> {absolute rendered path -> inputs}, filled only during a replay.
_CAPTURES: dict[str, dict[str, RenderInputs]] = {}


def begin_capture(scratch_root: Path) -> None:
    """Record renderer inputs for files the replay renders under *scratch_root*."""
    _CAPTURES[str(scratch_root)] = {}


def note_render_inputs(target: str, primitive: str, path: Path, **values: Any) -> None:
    """Keep *values* for *path* when a replay renders it; a no-op anywhere else.

    Only targets and primitives a retired render covers are kept. The values
    are kept as given: the caller must not mutate them after this call.
    """
    if not _CAPTURES or not any(
        entry.target == target and entry.primitive == primitive for entry in RETIRED_RENDERS
    ):
        return
    key = str(path)
    for root, store in _CAPTURES.items():
        if key.startswith(root + os.sep):
            store[key] = RenderInputs(target, primitive, dict(values))
            return


def render_retired(entry: RetiredRender, inputs: RenderInputs) -> str:
    """Render *inputs* in *entry*'s retired shape (counted by the perf harness)."""
    return entry.render(inputs.values)


def _locked_hash_matches(path: str, deployment_root: Path, lock: LockFile) -> bool:
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.core.deployment_state import LocatorKind
    from apm_cli.utils.content_hash import compute_file_hash

    expected = [
        record.content_hash
        for record in DeploymentLedgerCodec.from_lockfile(lock).records.values()
        if record.active_owner
        and record.locator.kind == LocatorKind.PROJECT_RELATIVE
        and record.locator.value == path
        and record.content_hash
    ]
    file_path = deployment_root / path
    if len(expected) != 1 or file_path.is_symlink() or not file_path.is_file():
        return False
    return compute_file_hash(file_path) == expected[0]


def _is_retired_render(inputs: RenderInputs, deployed: bytes) -> bool:
    """Whether *deployed* is a retired render, compared as the drift diff compares."""
    from apm_cli.utils.normalization import _normalize

    deployed = _normalize(deployed)
    return any(
        _normalize(render_retired(entry, inputs).encode("utf-8")) == deployed
        for entry in RETIRED_RENDERS
        if entry.target == inputs.target and entry.primitive == inputs.primitive
    )


def mark_stale(
    findings: Iterable[DriftFinding],
    scratch_root: Path,
    deployment_root: Path,
    lock: LockFile,
) -> list[DriftFinding]:
    """Re-kind each ``modified`` finding a retired renderer proves stale."""
    captured = _CAPTURES.get(str(scratch_root.resolve()), {})
    marked: list[DriftFinding] = []
    for finding in findings:
        inputs = (
            captured.get(str(scratch_root.resolve() / finding.path))
            if finding.kind == "modified"
            else None
        )
        if (
            inputs is not None
            and _locked_hash_matches(finding.path, deployment_root, lock)
            and _is_retired_render(inputs, (deployment_root / finding.path).read_bytes())
        ):
            finding = replace(finding, kind=STALE_KIND, inline_diff="")
        marked.append(finding)
    return marked


def _refresh() -> Any:
    from apm_cli.core.remediation import STALE_RENDER_REFRESH

    return STALE_RENDER_REFRESH


def split_stale(findings: Iterable[DriftFinding]) -> tuple[list[DriftFinding], list[str]]:
    """Drift findings without stale ones, and one report line per stale file."""
    drift: list[DriftFinding] = []
    stale: list[str] = []
    for finding in findings:
        if finding.kind == STALE_KIND:
            stale.append(f"{finding.path}: rendered by an older apm; {_refresh().clause()}")
        else:
            drift.append(finding)
    return drift, stale


def stale_check(lines: list[str]) -> Any:
    """The warned ``stale-render`` check for *lines*, or ``None`` when there are none."""
    if not lines:
        return None
    from apm_cli.policy.models import CheckResult

    return CheckResult(
        name=STALE_CHECK,
        passed=True,
        warned=True,
        message=f"{len(lines)} file(s) rendered by an older apm",
        details=list(lines),
        remediations=(_refresh(),),
    )
