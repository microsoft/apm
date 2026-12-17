"""Law C: a refusal writes nothing, at any exit code (1.0 tag hold, rock R9).

A refusal is a non-zero exit (QL: an ``[x]`` line at exit 0 is an output matter,
not a refusal: a command that exits 0 succeeded). After one, every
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
# Per-process files any command may touch: the operation lock, the version check,
# the device id; never user or APM state.
PER_PROCESS_NAMES = frozenset({".apm-lifecycle.lock", "last_version_check", "device-id"})
# The entrypoint verdict store (#6295) is judged, not exempt (QL): a refusal may remove
# or invalidate an entry (fail-safe), never add or change one a later run could replay.
_VERDICT_STORE = ("verdicts", "verdict.key")
# APM's own state under .git; everything else there is git's.
_GIT_APM_STATE = (".git/apm", ".git/info/exclude")
# APM's home and cache roots in HOME (QL A1): a run may create them, and their skeleton
# of folders, with ZERO files; one file under any of them is a write. ``.cache`` counts
# only as the parent of ``.cache/apm``. The world's APM cache root (``cache``) likewise.
_APM_HOME_DIRS = (".apm", ".apm-local", ".cache/apm")
_CACHE_PARENT = ".cache"
# Content-addressed caches (QL A2): an allowed source fetched before an unrelated refusal
# may leave entries; never when the refusal is a policy or egress denial.
_CONTENT_CACHES = ("git", "http_v1")
_SIGNALLED = 128
_DENIAL = re.compile(r"^\s*\[x\].*\b(polic(y|ies)|denied|blocked|egress)\b", re.I | re.M)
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
    code = result.returncode
    # A signal death (negative, or 128 + signal) is a kill, not a refusal: I7 and the
    # crash-recovery oracles judge what a killed command leaves behind.
    return code != 0 and 0 < code < _SIGNALLED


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


def _skeleton(entries: Mapping[str, str], folder: str) -> set[str]:
    """*folder* and every folder under it, when the tree holds zero files; else nothing."""
    if entries.get(folder) != "directory":
        return set()
    below = {path: kind for path, kind in entries.items() if path.startswith(folder + "/")}
    if any(kind != "directory" for kind in below.values()):
        return set()
    return {folder, *below}


def empty_apm_dirs(after: Capture) -> frozenset[str]:
    """``root:<dir>`` for each folder of an APM home or cache root whose tree has no file."""
    found: set[str] = set()
    home = after.get("home")
    if home is not None:
        entries = {entry.relative_path: entry.kind for entry in home.entries}
        skeleton = set().union(*(_skeleton(entries, folder) for folder in _APM_HOME_DIRS))
        under_cache = {path for path in entries if path.startswith(_CACHE_PARENT + "/")}
        # .cache/apm's empty skeleton and nothing else under .cache: never .cache alone.
        if entries.get(_CACHE_PARENT) == "directory" and under_cache and under_cache <= skeleton:
            skeleton.add(_CACHE_PARENT)
        found |= {f"home:{path}" for path in skeleton}
    cache = after.get("cache")
    if cache is not None:
        entries = {entry.relative_path: entry.kind for entry in cache.entries}
        tops = {path for path in entries if "/" not in path}
        found |= {f"cache:{path}" for top in tops for path in _skeleton(entries, top)}
    return frozenset(found)


def denial(result: CommandResult) -> bool:
    """The refusal is a policy or egress denial (an [x] line naming one)."""
    return bool(_DENIAL.search(result.stdout + result.stderr))


def content_cache(after: Capture) -> frozenset[str]:
    """``root:path`` of every content-addressed cache entry (QL A2), plus ``.cache`` and
    ``.cache/apm`` when everything under them is such an entry or empty skeleton."""
    found: set[str] = set()
    home = after.get("home")
    if home is not None:
        paths = {entry.relative_path for entry in home.entries}
        cached = {
            path
            for path in paths
            if any(_within(path, f".cache/apm/{cache}") for cache in _CONTENT_CACHES)
        }
        under = {path for path in paths if path.startswith(_CACHE_PARENT + "/")}
        if cached and under - {".cache/apm"} <= cached:
            cached |= {_CACHE_PARENT, ".cache/apm"}
        found |= {f"home:{path}" for path in cached}
    cache = after.get("cache")
    if cache is not None:
        found |= {
            f"cache:{entry.relative_path}"
            for entry in cache.entries
            if any(_within(entry.relative_path, name) for name in _CONTENT_CACHES)
        }
    return frozenset(found)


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
    result: CommandResult | None = None,
) -> list[str]:
    """Law C's findings: ``root:path`` for every write no exemption covers."""
    allowed = kept_contract(kept) | empty_apm_dirs(after)
    if result is not None and not denial(result):
        allowed |= content_cache(after)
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
