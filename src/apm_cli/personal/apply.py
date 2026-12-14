"""Apply a planned selection and reset it; the only writers of personal copies.

Apply journals before it writes: the checkout record names every planned
file as ``applying`` first, so an interrupted apply is finished by the next
apply and fully undone by a reset. Reset reads only the checkout record: it
works offline and after the saved selection is deleted. It removes a file
only when its bytes still match the record, no other profile and no team
install claims it; everything else is kept and named.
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
    Record,
    file_digest,
    write_record,
)

# Fault seam for the interrupted-apply lifecycle test: ``kill`` ends the
# process right after the first personal file is written.
_FAULT_ENV = "APM_TEST_PERSONAL_APPLY"


def _journal(plan: Plan, record: Record, state: str) -> None:
    previous = record.profiles.get(plan.profile)
    files = {rel: digest for rel, (_src, digest) in plan.files().items()}
    if previous is not None and state == STATE_APPLYING:
        # Keep claims on the previous copy until the new one is written.
        files = {**previous.files, **files}
    record.profiles[plan.profile] = AppliedProfile(
        state=state,
        skills={s.name: AppliedSkill(source=s.source, dirs=dict(s.dirs)) for s in plan.skills},
        files=files,
    )
    write_record(plan.checkout, record)


def apply_plan(plan: Plan, record: Record) -> list[str]:
    """Write *plan*; returns the destination folders written."""
    from ..utils.atomic_io import atomic_copy

    project = plan.checkout.project
    previous = record.profiles.get(plan.profile)
    stale = set(previous.files) - set(plan.files()) if previous is not None else set()
    _journal(plan, record, STATE_APPLYING)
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
    tops = {d for s in previous.skills.values() for d in s.dirs} if previous else set()
    for rel in sorted(stale):
        path = project / rel
        if path.is_file() and not path.is_symlink():
            path.unlink()
            _prune_empty(project, path.parent, tops)
    _journal(plan, record, STATE_APPLIED)
    return [d for s in plan.skills for d in s.dirs]


def _prune_empty(project: Path, folder: Path, tops: set[str]) -> None:
    """Remove *folder* and its empty parents up to (and including) its skill folder."""
    top = next(
        (
            project / t
            for t in sorted(tops)
            if folder == project / t or (project / t) in folder.parents
        ),
        None,
    )
    if top is None:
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


def _claimed_by_team(project: Path) -> set[str]:
    try:
        from ..deps.lockfile import LockFile, get_lockfile_path
        from ..integration.skill_layout import recorded_deployed_paths

        lock = LockFile.read(get_lockfile_path(project))
    except Exception:
        return set()
    return set(recorded_deployed_paths(lock)) if lock is not None else set()


def _reset_one(
    project: Path, name: str, record: Record, team: set[str], result: ResetResult
) -> None:
    applied = record.profiles.pop(name)
    others = {rel for other in record.profiles.values() for rel in other.files}
    folders: set[str] = {d for s in applied.skills.values() for d in s.dirs}
    for rel, digest in sorted(applied.files.items()):
        path = project / rel
        if not os.path.lexists(path):
            continue
        if rel in team or rel in others:
            result.kept.append((rel, "also claimed by the team install or another profile"))
        elif path.is_symlink() or not path.is_file():
            result.kept.append((rel, "no longer the file this profile wrote"))
        elif file_digest(path) != digest:
            result.kept.append((rel, "edited since apply"))
        else:
            path.unlink()
            result.removed.append(rel)
            _prune_empty(project, path.parent, folders)
    for rel_dir in sorted(folders):
        folder = project / rel_dir
        if folder.is_dir() and not folder.is_symlink():
            _prune_empty(project, folder, folders)
            if folder.exists() and not any(k.startswith(rel_dir + "/") for k, _r in result.kept):
                result.kept.append((rel_dir, "holds files this profile did not write"))
    result.profiles.append(name)


def reset_profiles(checkout: Checkout, record: Record, names: list[str]) -> ResetResult:
    """Remove the unchanged copies of *names* and forget them in this checkout."""
    result = ResetResult()
    team = _claimed_by_team(checkout.project)
    for name in names:
        if name in record.profiles:
            _reset_one(checkout.project, name, record, team, result)
    write_record(checkout, record)
    return result


__all__ = ["ResetResult", "apply_plan", "reset_profiles"]
