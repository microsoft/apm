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
    claim_key,
    file_digest,
    write_record,
)

# Fault seam for the interrupted-apply lifecycle test: ``kill`` ends the
# process right after the first personal file is written.
_FAULT_ENV = "APM_TEST_PERSONAL_APPLY"
_EDITED = "edited since apply"
_LINKED = "a link sits on its path"
_CLAIMED = "also claimed by the team install or another profile"
_UNREADABLE = "cannot be read, so it is not proven unchanged"
_CHANGED = "changed after it was checked"
_LINKED_LATE = "a link appeared on its path after it was checked"


def _baselines(previous: AppliedProfile | None) -> dict[str, list[str]]:
    """Every digest a file of *previous* may still have on disk."""
    if previous is None:
        return {}
    merged = {rel: list(digests) for rel, digests in previous.previous.items()}
    for rel, digest in previous.files.items():
        if digest not in merged.setdefault(rel, []):
            merged[rel].append(digest)
    return merged


@dataclass
class _Retained:
    """Stale copies not proven gone, each with every digest the profile accepted for it."""

    digests: dict[str, list[str]]
    previous: AppliedProfile | None


def _accepted_digests(previous: AppliedProfile, rel: str) -> list[str]:
    """Every digest *previous* accepts for *rel*: its file entry and its baselines."""
    digests = [previous.files[rel]] if rel in previous.files else []
    return digests + [d for d in previous.previous.get(rel, ()) if d not in digests]


def _journal(
    plan: Plan,
    record: Record,
    state: str,
    baselines: dict[str, list[str]],
    retained: _Retained | None = None,
) -> None:
    skills = {s.name: AppliedSkill(source=s.source, dirs=dict(s.dirs)) for s in plan.skills}
    files = {rel: digest for rel, (_src, digest) in plan.files().items()}
    kept = {rel: d for rel, d in (retained.digests if retained else {}).items() if rel not in files}
    if retained is not None and retained.previous is not None:
        # A retained copy keeps the folder it lives in, so reset can retry and prune it.
        for name, entry in retained.previous.skills.items():
            for rel_dir, targets in entry.dirs.items():
                if name in skills and any(rel.startswith(rel_dir + "/") for rel in kept):
                    skills[name].dirs.setdefault(rel_dir, targets)
    record.profiles[plan.profile] = AppliedProfile(
        state=state,
        skills=skills,
        files={**{rel: d[0] for rel, d in kept.items()}, **files},
        previous=baselines
        if state == STATE_APPLYING
        else {r: d for r, d in kept.items() if len(d) > 1},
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


def claim_keys(claims: set[str]) -> set[str]:
    """Normalized keys of claimed paths, file and folder claims alike."""
    return {key for claim in claims if (key := claim_key(claim))}


def is_claimed(rel: str, keys: set[str]) -> bool:
    """Whether *rel* or any folder above it is claimed, in any letter case.

    Caseless on every volume: on a case-sensitive one a case-variant claim
    only keeps a file that could have been removed, never the reverse.
    """
    parts = rel.split("/")
    return any(claim_key("/".join(parts[:end])) in keys for end in range(1, len(parts) + 1))


def _removable(project: Path, rel: str, applied: AppliedProfile, keys: set[str]) -> str | None:
    """None when *rel* may be removed, else the reason it is kept."""
    from ..utils.path_security import has_symlink_component

    path = project / rel
    if has_symlink_component(project, path):
        return _LINKED
    if is_claimed(rel, keys):
        return _CLAIMED
    if not path.is_file():
        return "no longer the file this profile wrote"
    try:
        digest = file_digest(path)
    except OSError:
        return _UNREADABLE
    if not applied.unchanged(rel, digest):
        return _EDITED
    return None


def _changed_since_planning(project: Path, plan: Plan, rel: str) -> bool:
    """Whether *rel* crosses a link or is no longer the entry planning judged."""
    from ..utils.atomic_io import lstat_identity
    from ..utils.path_security import has_symlink_component

    path = project / rel
    return has_symlink_component(project, path) or lstat_identity(path) != plan.baseline.get(rel)


def _refuse_changed(plan: Plan, rel: str, written: int) -> ProfileError:
    from ..core.remediation import PROFILE_APPLY_AGAIN

    done = "nothing was written" if not written else "the copies written so far are recorded"
    return ProfileError(
        f"Refused to apply profile '{plan.profile}'; {done}:\n"
        f"  - {rel}: changed after it was checked; it was kept.\n"
        + PROFILE_APPLY_AGAIN.bind(name=plan.profile).sentence()
    )


def apply_plan(plan: Plan, record: Record) -> tuple[list[str], list[tuple[str, str]]]:
    """Write *plan*; returns the destination folders written and the files kept.

    Every destination must still be the entry planning judged (same identity, no
    link on its path): checked for all files before anything is written, and
    again for each file as it is published through its folder's descriptor.
    """
    from ..utils.atomic_io import atomic_copy_if_unchanged
    from ..utils.paths import SpellingAliasIndex

    project = plan.checkout.project
    previous = record.profiles.get(plan.profile)
    claimed = claimed_by_team(project) if previous is not None else set()
    others = {
        rel for name, a in record.profiles.items() if name != plan.profile for rel in a.paths()
    }
    stale = sorted(set(previous.paths()) - set(plan.files())) if previous is not None else []
    changed = next(
        (rel for rel in sorted(plan.files()) if _changed_since_planning(project, plan, rel)), None
    )
    if changed is not None:
        raise _refuse_changed(plan, changed, 0)
    _journal(plan, record, STATE_APPLYING, _baselines(previous))
    written = 0
    for rel, (src, digest) in sorted(plan.files().items()):
        dest = project / rel
        if dest.is_file() and not dest.is_symlink() and file_digest(dest) == digest:
            continue
        if _has_link_above(project, dest):
            raise _refuse_changed(plan, rel, written)
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = plan.snapshots[src]
        if not atomic_copy_if_unchanged(src, dest, plan.baseline.get(rel), data=data):
            raise _refuse_changed(plan, rel, written)
        written += 1
        if written == 1 and os.environ.get(_FAULT_ENV) == "kill":
            os._exit(1)
    kept: list[tuple[str, str]] = []
    keys = claim_keys(claimed | others)
    tops = {d for s in previous.skills.values() for d in s.dirs} if previous else set()
    spellings = SpellingAliasIndex(plan.files())
    retained: dict[str, list[str]] = {}  # stale copies not proven gone: recorded for a retry
    for rel in stale:
        presence = _presence(project / rel)
        if presence == "absent":
            continue
        if presence == "unknown":
            kept.append((rel, _UNREADABLE))
            retained[rel] = _accepted_digests(previous, rel)
            continue
        alias = spellings.alias(rel, project)
        if alias is not None:
            # One entry under two spellings (case-insensitive folder): it is a
            # planned live file; adopt the planned spelling, never remove it.
            os.replace(project / rel, project / alias)
            continue
        reason, judged = _judge(project, rel, previous, keys)
        if reason is None:
            reason = _remove(project, rel, judged)
        if reason is not None:
            kept.append((rel, reason))
            if _retried(reason):
                retained[rel] = _accepted_digests(previous, rel)
            continue
        _prune_empty(project, (project / rel).parent, tops, keys)
    _journal(plan, record, STATE_APPLIED, {}, _Retained(retained, previous))
    return [d for s in plan.skills for d in s.dirs], kept


def _has_link_above(project: Path, path: Path) -> bool:
    from ..utils.path_security import has_symlink_component

    return has_symlink_component(project, path.parent)


def _prune_empty(
    project: Path, folder: Path, tops: set[str], keys: frozenset | set = frozenset()
) -> None:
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
        if is_claimed(current.relative_to(project).as_posix(), set(keys)):
            return  # a folder the team (or another profile) claims stays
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
    incomplete: list[str] = field(default_factory=list)  # kept, still recorded, retried


_RETRY = frozenset({_UNREADABLE, _CHANGED, _LINKED_LATE})


def _retried(reason: str) -> bool:
    """Whether a kept file stays recorded so the next run retries it."""
    return reason in _RETRY or reason.startswith("could not be removed")


def _reset_decisions(
    project: Path, names: list[str], record: Record, claimed: set[str]
) -> list[tuple[str, list[tuple[str, str | None, tuple | None]]]]:
    """Preflight: judge every recorded file of *names* before anything is removed.

    Each file is read once here and never again; a file that cannot be read
    is kept, named, and retried by the next reset.
    """
    others = {
        rel for other, a in record.profiles.items() if other not in names for rel in a.paths()
    }
    keys = claim_keys(claimed | others)
    judged: dict[str, tuple[str | None, tuple | None]] = {}  # one decision per path
    decisions = []
    for name in names:
        verdicts = []
        for rel in record.profiles[name].paths():
            if rel not in judged:
                presence = _presence(project / rel)
                if presence == "unknown":
                    judged[rel] = (_UNREADABLE, None)  # not proven gone: kept, retried
                elif presence == "present":
                    judged[rel] = _judge(project, rel, record.profiles[name], keys)
            if rel in judged:
                verdicts.append((rel, *judged[rel]))
        decisions.append((name, verdicts))
    return decisions


def _presence(path: Path) -> str:
    """``present``, ``absent`` (ENOENT only) or ``unknown`` (any other lstat failure)."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except OSError:
        return "unknown"
    return "present"


def _identity(path: Path) -> tuple | None:
    """What makes this the inspected file (the publish owner's identity); None if unreadable."""
    from ..utils.atomic_io import entry_identity

    try:
        return entry_identity(os.lstat(path))
    except OSError:
        return None


def _judge(
    project: Path, rel: str, applied: AppliedProfile, keys: set[str]
) -> tuple[str | None, tuple | None]:
    """One preflight verdict plus the identity of the file it judged."""
    before = _identity(project / rel)
    reason = _removable(project, rel, applied, keys)
    if reason is None and (before is None or _identity(project / rel) != before):
        return _CHANGED, None
    return reason, before


def _remove(project: Path, rel: str, judged: tuple | None) -> str | None:
    """Unlink one judged file once, only if it is still the file the preflight read.

    No second content read: the path must still cross no link and name the same
    file (device, inode, size, change time); otherwise it is kept for a retry.
    A file already gone has reached the goal.
    """
    from ..utils.path_security import has_symlink_component

    path = project / rel
    presence = _presence(path)
    if presence != "present":
        return None if presence == "absent" else _UNREADABLE
    if has_symlink_component(project, path):
        return _LINKED_LATE
    if _identity(path) != judged:
        return _CHANGED
    from ..utils.atomic_io import unlink_if_unchanged

    try:
        if unlink_if_unchanged(path, judged) is False:
            return _CHANGED
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"could not be removed ({exc.strerror or exc})"
    return None


def _reset_one(
    project: Path,
    name: str,
    verdicts: list[tuple[str, str | None, tuple | None]],
    record: Record,
    keys: set[str],
    result: ResetResult,
    done: dict[str, str | None],
) -> None:
    from ..utils.path_security import has_symlink_component

    applied = record.profiles.pop(name)
    folders: set[str] = {d for s in applied.skills.values() for d in s.dirs}
    retry: list[str] = []
    for rel, reason, judged in verdicts:
        first = rel not in done
        if first:
            done[rel] = _remove(project, rel, judged) if reason is None else reason
        outcome = done[rel]
        if outcome is not None:
            if first:
                result.kept.append((rel, outcome))
            if _retried(outcome):
                retry.append(rel)
            continue
        if first:
            result.removed.append(rel)
            _prune_empty(project, (project / rel).parent, folders, keys)
    for rel_dir in sorted(folders):
        folder = project / rel_dir
        if has_symlink_component(project, folder) or not folder.is_dir():
            if os.path.lexists(folder):
                result.kept.append((rel_dir, _LINKED))
            continue
        _prune_empty(project, folder, folders, keys)
        if folder.exists() and not any(k.startswith(rel_dir + "/") for k, _r in result.kept):
            result.kept.append((rel_dir, "holds files this profile did not write"))
    if retry:
        # Keep ownership of what a rerun must retry; edits are released.
        record.profiles[name] = AppliedProfile(
            state=applied.state,
            skills=applied.skills,
            files={rel: d for rel, d in applied.files.items() if rel in retry},
            previous={rel: d for rel, d in applied.previous.items() if rel in retry},
        )
        result.incomplete.extend(retry)
    result.profiles.append(name)


def reset_profiles(checkout: Checkout, record: Record, names: list[str]) -> ResetResult:
    """Remove the unchanged copies of *names* and forget them in this checkout.

    A preflight judges every file first; then each removal that fails is kept,
    reported and left recorded, so the reset never stops half-way and a rerun
    retries it.
    """
    result = ResetResult()
    claimed = claimed_by_team(checkout.project)
    names = [name for name in names if name in record.profiles]
    decisions = _reset_decisions(checkout.project, names, record, claimed)
    others = {
        rel for other, a in record.profiles.items() if other not in names for rel in a.paths()
    }
    keys = claim_keys(claimed | others)
    done: dict[str, str | None] = {}
    for name, verdicts in decisions:
        _reset_one(checkout.project, name, verdicts, record, keys, result, done)
    write_record(checkout, record)
    return result


__all__ = ["ResetResult", "apply_plan", "claimed_by_team", "reset_profiles"]
