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
# APM's home and cache roots in HOME (QL A1): a run may create them EMPTY; one file
# under any of them is a write. ``.cache`` counts only as the parent of ``.cache/apm``.
_APM_HOME_DIRS = (".apm", ".apm-local", ".cache/apm")
_CACHE_PARENT = ".cache"
# The I7-X2 contract (QL B): an install that kept a user edit records what it wrote in
# the lockfile and in a deployment receipt.
_KEPT_RECEIPTS = ".apm/deployment-receipts"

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


def empty_apm_dirs(after: Capture) -> frozenset[str]:
    """``home:<dir>`` for each APM home or cache root that holds no file at all."""
    home = after.get("home")
    if home is None:
        return frozenset()
    entries = {entry.relative_path: entry.kind for entry in home.entries}

    def empty(folder: str) -> bool:
        return entries.get(folder) == "directory" and not any(
            path.startswith(folder + "/") for path in entries
        )

    found = {folder for folder in _APM_HOME_DIRS if empty(folder)}
    under_cache = {path for path in entries if path.startswith(_CACHE_PARENT + "/")}
    # An empty .cache/apm and nothing else under .cache: never an empty .cache alone.
    if (
        entries.get(_CACHE_PARENT) == "directory"
        and ".cache/apm" in found
        and under_cache == {".cache/apm"}
    ):
        found.add(_CACHE_PARENT)
    return frozenset(f"home:{folder}" for folder in found)


def kept_contract(kept: frozenset[str] | None) -> frozenset[str]:
    """The I7-X2 contract writes as ``root:path``: none without a Kept line (None),
    else the files the install wrote (possibly none) and the lockfile recording them."""
    if kept is None:
        return frozenset()
    return frozenset({f"project:{path}" for path in kept} | {"project:apm.lock.yaml"})


def kept_receipt(root_id: str, path: str) -> bool:
    """The deployment receipt of a kept install's writes (part of its I7-X2 contract)."""
    if root_id == "home":
        return _within(path, _KEPT_RECEIPTS) or path == ".apm"
    return root_id == "apm_home" and _within(path, "deployment-receipts")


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
    kept: frozenset[str] | None = None,
) -> list[str]:
    """Law C's findings: ``root:path`` for every write no exemption covers."""
    allowed = kept_contract(kept) | empty_apm_dirs(after)
    return [
        f"{root_id}:{path}"
        for root_id, path, change in writes(before, after)
        if not exempt(root_id, path, report, change)
        and f"{root_id}:{path}" not in allowed
        and not (kept is not None and kept_receipt(root_id, path))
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
    """The violation text. *op* is the command name only: never its arguments, which
    may carry credentials the output tests must never see (QL A1)."""
    listed = list(found)
    more = f" (+{len(listed) - 12} more)" if len(listed) > 12 else ""
    return f"refused {op} (exit {result.returncode}) wrote {listed[:12]}{more}"
