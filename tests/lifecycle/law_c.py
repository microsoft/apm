"""Law C: a refusal writes nothing, at any exit code (1.0 tag hold, rock R9).

A refusal is a non-zero exit, or an ``[x]`` line at exit 0. After one, every
observed root is byte-identical: the project (its ``.git/apm`` overlay record
and ``.git/info/exclude`` included), HOME and APM_HOME. There is no failure
bookkeeping exemption (receipts, logs and ``.apm-local`` count). Only
per-process files, git's own internals and a requested ``-o`` report are
exempt; ``tests/lifecycle/oracles.py`` adds the I7-X1/I7-X2 contract writes.

Two callers judge it: ``oracles`` (law ``C`` in ``check_cross_cutting`` and
``check_obligation``) and ``driver.run``, which guards every command any
lifecycle world runs (team worlds included). This module has no other
lifecycle dependency, so a seed replay can lay it over a pre-fix tree.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot

ENV = "APM_LIFECYCLE_LAW_C"
_REFUSED_AT_ZERO = re.compile(r"^\s*\[x\]", re.M)
# Per-process files any command may touch: the operation lock, the version check,
# the device id; never user or APM state.
PER_PROCESS_NAMES = frozenset({".apm-lifecycle.lock", "last_version_check", "device-id"})
# The entrypoint verdict store (#6295) is judged, not exempt (QL): a refusal may remove
# or invalidate an entry (fail-safe), never add or change one a later run could replay.
_VERDICT_STORE = ("verdicts", "verdict.key")
# APM's own state under .git; everything else there is git's.
_GIT_APM_STATE = (".git/apm", ".git/info/exclude")

Capture = Mapping[str, ArtifactSnapshot]


class LawCViolation(AssertionError):
    """A refusing command wrote durable state."""


def enabled() -> bool:
    return os.environ.get(ENV, "1") != "0"


def refused(result: CommandResult | None) -> bool:
    if result is None:
        return False
    return result.returncode != 0 or bool(_REFUSED_AT_ZERO.search(result.stdout + result.stderr))


def _within(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def _verdict_store(root_id: str, path: str) -> bool:
    if root_id in ("home", "user"):
        return any(_within(path, f".apm/{store}") for store in _VERDICT_STORE)
    return root_id == "apm_home" and any(_within(path, store) for store in _VERDICT_STORE)


def exempt(root_id: str, path: str, report: str | None = None, change: str = "changed") -> bool:
    """A per-process file, git's own internals, the report the command was asked for, or
    a verdict-store removal (*change* is ``added``, ``removed`` or ``changed``)."""
    if path.rsplit("/", 1)[-1] in PER_PROCESS_NAMES:
        return True
    if _verdict_store(root_id, path):
        return change == "removed"
    if (path == ".git" or path.startswith(".git/")) and not any(
        _within(path, keep) or _within(keep, path) for keep in _GIT_APM_STATE
    ):
        return True
    return report is not None and root_id == "project" and path == report


def writes(before: Capture, after: Capture) -> list[tuple[str, str, str]]:
    """Every raw entry change, ``(root id, path, added|removed|changed)``."""
    changed: list[tuple[str, str, str]] = []
    for root_id, earlier in before.items():
        later = after.get(root_id)
        if later is None:
            continue
        diff = earlier.diff(later)
        for kind, paths in (
            ("added", diff.added),
            ("removed", diff.removed),
            ("changed", diff.changed),
        ):
            changed.extend((root_id, path, kind) for path in sorted(paths))
    return changed


def unexempt(
    before: Capture,
    after: Capture,
    report: str | None = None,
    allowed: frozenset[str] = frozenset(),
) -> list[str]:
    """Law C's findings: ``root:path`` for every write no exemption covers."""
    return [
        f"{root_id}:{path}"
        for root_id, path, change in writes(before, after)
        if not exempt(root_id, path, report, change) and f"{root_id}:{path}" not in allowed
    ]


def _inside(path: Path, other: Path) -> bool:
    try:
        path.resolve().relative_to(other.resolve())
    except ValueError:
        return False
    return True


def world_roots(world) -> dict[str, Path]:
    """The roots Law C watches for a driver world: project, HOME, APM_HOME."""
    roots: dict[str, Path] = {}
    project = getattr(world, "project", None)
    if project is not None:
        roots["project"] = Path(project)
    env = getattr(world, "env", {}) or {}
    home = getattr(world, "home", None) or env.get("HOME")
    if home and not any(_inside(Path(home), root) for root in roots.values()):
        roots["home"] = Path(home)
    apm_home = getattr(world, "apm_home", None) or env.get("APM_HOME")
    if apm_home and not any(_inside(Path(apm_home), root) for root in roots.values()):
        roots["apm_home"] = Path(apm_home)
    return roots


def capture(roots: Mapping[str, Path]) -> dict[str, ArtifactSnapshot]:
    return {root_id: ArtifactSnapshot.capture(path) for root_id, path in roots.items()}


def message(op: str, result: CommandResult, found: Iterable[str]) -> str:
    listed = list(found)
    more = f" (+{len(listed) - 12} more)" if len(listed) > 12 else ""
    return f"refused {op} (exit {result.returncode}) wrote {listed[:12]}{more}"
