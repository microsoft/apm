"""Apply a planned selection and reset it; the only writers of personal copies.

Apply journals before it writes: the checkout record names every planned
file as ``applying`` first, keeping the digests of any copy it replaces, so
an interrupted apply is finished by the next apply and fully undone by a
reset. Reset reads only the checkout record: it works offline and after the
saved selection is deleted. A file is removed only when its bytes match what
the profile wrote, no link sits on its path, and no team install or other
profile claims it; everything else is kept and named. When the team lockfile
exists but cannot be read, nothing is removed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .plan import Plan
from .store import (
    STATE_APPLIED,
    STATE_APPLYING,
    AppliedProfile,
    AppliedSkill,
    Checkout,
    ProfileError,
    Record,
    file_digest,
    write_record,
)

# Fault seam for the interrupted-apply lifecycle test: ``kill`` ends the
# process right after the first personal file is written.
_FAULT_ENV = "APM_TEST_PERSONAL_APPLY"
_EDITED = "edited since apply"
_LINKED = "a link sits on its path"
_CLAIMED = "also claimed by the team install or another profile"


def _baselines(previous: AppliedProfile | None) -> dict[str, list[str]]:
    """Every digest a file of *previous* may still have on disk."""
    if previous is None:
        return {}
    merged = {rel: list(digests) for rel, digests in previous.previous.items()}
    for rel, digest in previous.files.items():
        if digest not in merged.setdefault(rel, []):
            merged[rel].append(digest)
    return merged


def _journal(plan: Plan, record: Record, state: str, baselines: dict[str, list[str]]) -> None:
    record.profiles[plan.profile] = AppliedProfile(
        state=state,
        skills={s.name: AppliedSkill(source=s.source, dirs=dict(s.dirs)) for s in plan.skills},
        files={rel: digest for rel, (_src, digest) in plan.files().items()},
        previous=baselines if state == STATE_APPLYING else {},
    )
    write_record(plan.checkout, record)


def claimed_by_team(project: Path) -> set[str]:
    """Paths the team lockfile records; refuses when an existing lockfile cannot be read."""
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..integration.skill_layout import recorded_deployed_paths

    path = get_lockfile_path(project)
    if not os.path.lexists(path):
        return set()
    try:
        lock = LockFile.read(path)
    except Exception as exc:
        raise ProfileError(
            f"The team lockfile cannot be read ({exc}); nothing was removed."
        ) from exc
    if lock is None:
        raise ProfileError("The team lockfile cannot be read; nothing was removed.")
    return set(recorded_deployed_paths(lock))


def _removable(project: Path, rel: str, applied: AppliedProfile, claimed: set[str]) -> str | None:
    """None when *rel* may be removed, else the reason it is kept."""
    from ..utils.path_security import has_symlink_component

    path = project / rel
    if has_symlink_component(project, path):
        return _LINKED
    if rel in claimed:
        return _CLAIMED
    if not path.is_file():
        return "no longer the file this profile wrote"
    if not applied.unchanged(rel, file_digest(path)):
        return _EDITED
    return None


def apply_plan(plan: Plan, record: Record) -> tuple[list[str], list[tuple[str, str]]]:
    """Write *plan*; returns the destination folders written and the files kept."""
    from ..utils.atomic_io import atomic_copy
    from ..utils.paths import SpellingAliasIndex

    project = plan.checkout.project
    previous = record.profiles.get(plan.profile)
    claimed = claimed_by_team(project) if previous is not None else set()
    others = {
        rel for name, a in record.profiles.items() if name != plan.profile for rel in a.paths()
    }
    stale = sorted(set(previous.paths()) - set(plan.files())) if previous is not None else []
    _journal(plan, record, STATE_APPLYING, _baselines(previous))
    written = 0
    for rel, (src, digest) in sorted(plan.files().items()):
        dest = project / rel
        if dest.is_file() and not dest.is_symlink() and file_digest(dest) == digest:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        atomic_copy(src, dest)
        written += 1
        if written == 1 and os.environ.get(_FAULT_ENV) == "kill":
            os._exit(1)
    kept: list[tuple[str, str]] = []
    tops = {d for s in previous.skills.values() for d in s.dirs} if previous else set()
    spellings = SpellingAliasIndex(plan.files())
    for rel in stale:
        if not os.path.lexists(project / rel):
            continue
        alias = spellings.alias(rel, project)
        if alias is not None:
            # One entry under two spellings (case-insensitive folder): it is a
            # planned live file; adopt the planned spelling, never remove it.
            os.replace(project / rel, project / alias)
            continue
        reason = _removable(project, rel, previous, claimed | others)
        if reason is not None:
            kept.append((rel, reason))
            continue
        (project / rel).unlink()
        _prune_empty(project, (project / rel).parent, tops)
    _journal(plan, record, STATE_APPLIED, {})
    return [d for s in plan.skills for d in s.dirs], kept


def _prune_empty(project: Path, folder: Path, tops: set[str]) -> None:
    """Remove *folder* and its empty parents up to (and including) its skill folder."""
    from ..utils.path_security import has_symlink_component

    top = next(
        (
            project / t
            for t in sorted(tops)
            if folder == project / t or (project / t) in folder.parents
        ),
        None,
    )
    if top is None or has_symlink_component(project, folder):
        return
    current = folder
    while True:
        try:
            current.rmdir()
        except OSError:
            return
        if current == top:
            return
        current = current.parent


@dataclass
class ResetResult:
    removed: list[str] = field(default_factory=list)
    kept: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)
    profiles: list[str] = field(default_factory=list)


def _reset_one(
    project: Path, name: str, record: Record, claimed: set[str], result: ResetResult
) -> None:
    from ..utils.path_security import has_symlink_component

    applied = record.profiles.pop(name)
    others = {rel for other in record.profiles.values() for rel in other.paths()}
    folders: set[str] = {d for s in applied.skills.values() for d in s.dirs}
    for rel in applied.paths():
        if not os.path.lexists(project / rel):
            continue
        reason = _removable(project, rel, applied, claimed | others)
        if reason is not None:
            result.kept.append((rel, reason))
            continue
        (project / rel).unlink()
        result.removed.append(rel)
        _prune_empty(project, (project / rel).parent, folders)
    for rel_dir in sorted(folders):
        folder = project / rel_dir
        if has_symlink_component(project, folder) or not folder.is_dir():
            if os.path.lexists(folder):
                result.kept.append((rel_dir, _LINKED))
            continue
        _prune_empty(project, folder, folders)
        if folder.exists() and not any(k.startswith(rel_dir + "/") for k, _r in result.kept):
            result.kept.append((rel_dir, "holds files this profile did not write"))
    result.profiles.append(name)


def reset_profiles(checkout: Checkout, record: Record, names: list[str]) -> ResetResult:
    """Remove the unchanged copies of *names* and forget them in this checkout."""
    result = ResetResult()
    claimed = claimed_by_team(checkout.project)
    for name in names:
        if name in record.profiles:
            _reset_one(checkout.project, name, record, claimed, result)
    write_record(checkout, record)
    return result


__all__ = ["ResetResult", "apply_plan", "claimed_by_team", "reset_profiles"]
