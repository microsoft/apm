"""A clone's personal files, claimed from its overlay receipt (#6608).

A personal harness's deployment records live in the per-clone overlay receipt
(``install/overlay_state.py``, in this clone's git dir), not in
``apm.lock.yaml``, so the lock never claims them and the session's
:meth:`baseline` would refuse APM's own personal copy as unmanaged. The overlay
receipt is APM's record of those writes. A path's own installation receipt is
claimed for this run only when the lock does not claim it (a lock claim always
wins), its active owner and content hash are exactly the overlay entry's, and
the file still holds those bytes: an edited file stays the user's. A frozen
replay claims nothing.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any


def adopt_personal_receipts(
    session: Any,
    claims: Mapping[str, tuple],
    targets: Sequence[Any],
    kept: set[str] | None = None,
    refused: set[str] | None = None,
    *,
    promoted: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """Claim *claims* (project-relative path -> (owner, ``sha256:`` digest, stat token,
    verified_at)); return the lock values claimed, with their skill folders. They
    rebind to the committed claims after the lockfile commits.

    The bytes are proven without hashing when the file still shows the token the
    overlay recorded with its digest and that token had aged out of the racy window
    (:mod:`apm_cli.utils.stat_token`); otherwise the file is hashed once. A locked
    path whose receipted copy the developer edited is bound and added to *kept*;
    with *kept* ``None`` it is left unbound and added to *refused*.
    """
    from apm_cli.install.deployed_paths import deployed_path_entry, skill_dir_entry

    from .deployment_rebind import rebind_to_lock

    if session is None or not claims or session.verify_only:
        return frozenset()
    adopted: set[str] = set()
    folders: dict[str, bool] = {}
    recorded: set[str] = set()
    for key, record in session._records.items():
        physical = session._destinations.get(key)
        if physical is None:
            continue
        try:
            value = deployed_path_entry(Path(physical), session.root, targets)
        except (RuntimeError, ValueError):
            continue
        recorded.add(value)
        claim = claims.get(value)
        locked = session._claims.get(value)
        # A path the lock already claims is adopted only while this installation holds
        # no valid binding for it: a teammate's lock for a harness that joined the team,
        # whose locked output this clone's receipt proves byte-identical (R11, #6608).
        if claim is None or (
            locked
            and session._bindings.get(key) == [record.active_owner, session._claim_signature(value)]
        ):
            continue
        owner, content_hash, stamp, verified_at = claim
        if record.active_owner != owner or record.content_hash != content_hash:
            continue
        path = Path(physical)
        held = _token_holds(path, stamp, verified_at) or session._holds(path, record)
        if locked and not any(_same_claim(entry, owner, content_hash) for entry in locked):
            # The lock claims the path for another owner or other bytes: it wins (#5955 (4)).
            # An unedited copy is APM's own write, a baseline the deploy may replace; an
            # edited one keeps today's refusal or warning.
            if not held or not rebind_to_lock(session, key, value, record, locked):
                continue
        elif held or (locked and kept is not None):
            # An edited copy of a locked path is still this clone's write: bound, the
            # deploy sees the edit and keeps it, never an unprovable baseline. Without
            # *kept* (unmanaged_files: deny) it stays unbound and the install refuses.
            session._claims[value] = locked or [record]
            session._bindings[key] = [owner, session._claim_signature(value)]
            session._migrated[key], session._dirty = value, True
        if held:
            adopted.add(value)
        elif locked and _not_absent(path):
            if kept is not None:
                kept.add(value)
            elif refused is not None:
                refused.add(value)  # deny: unbound, and its refusal names the policy
        # A skill folder is APM's while each receipted member in it is unedited or gone
        # (a gone member is redeployed); one edited member keeps the folder the user's.
        for folder in skill_dir_entry(path, session.root, record.locator.target, targets):
            folders[folder] = folders.get(folder, True) and (held or not _not_absent(path))
    # A promoted harness's files are the team install's to adopt (#6608 F4), never here.
    _adopt_unrecorded(session, claims, targets, recorded | promoted, adopted, folders)
    return frozenset(adopted | {folder for folder, apm in folders.items() if apm})


def _adopt_unrecorded(session, claims, targets, recorded, adopted, folders) -> None:
    """A receipted personal file this installation holds no ledger record for (the
    empty-team migration handed it over from the lock): bytes equal to its receipt
    prove it APM's own write, so the deploy may update it after a version bump; an
    edited one stays the developer's and keeps its folder theirs (#6972, J34 step 23).
    A path the lock claims, or one outside the project, is never adopted here.
    cost: one read and hash per receipted file with no ledger record (the migration
    handover shape only); none when every claim has a record."""
    from apm_cli.install.deployed_paths import skill_dir_entry
    from apm_cli.utils.content_hash import canonical_digest
    from apm_cli.utils.path_security import PathTraversalError, ensure_path_within

    for value, (owner, content_hash, stamp, verified_at) in claims.items():
        if value in recorded or session._claims.get(value):
            continue
        path = Path(session.root) / value
        try:  # a malformed receipt row never points outside the project
            ensure_path_within(path, Path(session.root))
        except PathTraversalError:
            continue
        try:
            held = _token_holds(path, stamp, verified_at) or (
                path.is_file()
                and not path.is_symlink()
                and f"sha256:{canonical_digest(path.read_bytes())}" == content_hash
            )
        except OSError:
            held = False
        if held:
            try:  # the receipt is the evidence of that earlier write: bind it
                session.record({path: content_hash}, targets, owner, evidence_only=True)
            except ValueError:  # no selected target writes there: nothing to adopt
                held = False
            else:
                from apm_cli.utils.realpath import resolve_path

                key = session._physical_keys[resolve_path(path).as_posix()]
                session._claims[value] = [session._records[key]]  # as the bound loop above
                session._bindings[key] = [owner, session._claim_signature(value)]
                session._migrated[key] = value
                adopted.add(value)
        for target in targets:
            for folder in skill_dir_entry(path, session.root, target.name, targets):
                folders[folder] = folders.get(folder, True) and (held or not _not_absent(path))


def _not_absent(path: Path) -> bool:
    """Only a missing entry is gone: one that cannot be examined is kept as the user's."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        pass
    return True


def _same_claim(entry: Any, owner: str, content_hash: str) -> bool:
    recorded = getattr(entry, "content_hash", None)
    return getattr(entry, "active_owner", None) == owner and recorded in (None, content_hash)


def _token_holds(path: Path, stamp: tuple[int, ...], verified_at: int) -> bool:
    """Whether *path* still shows the aged stat token its digest was recorded with."""
    from apm_cli.utils.stat_token import stamp_of, trusted

    if not trusted(stamp, verified_at):
        return False
    try:
        return stamp_of(os.lstat(path)) == tuple(stamp)
    except OSError:
        return False


_DENY_REFUSED = "_deny_refused_personal"


def deny_edit_refusal(path: str) -> str:
    """The one refusal line for an edited file ``unmanaged_files: deny`` will not keep (#6608).

    Both refusal branches render it (a skill conflict at preflight, and the deploy's
    overwrite gate for any other file), so the line itself names the path and policy.
    """
    return (
        f"Refused {path}: you edited it since APM deployed it, and policy "
        "unmanaged_files: deny does not let the team's install keep an edited file."
    )


def refuse_personal_edits(session: Any, paths: set[str]) -> None:
    """Mark this clone's edited personal copies that deny leaves unbound: on *session*
    and for the whole install (an instruction's gate holds another session)."""
    if not paths:
        return
    if session is not None:
        refused = getattr(session, _DENY_REFUSED, frozenset())
        setattr(session, _DENY_REFUSED, refused | frozenset(paths))
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_DENY_REFUSED)
    if memo is not None:
        memo.update(dict.fromkeys(paths, True))


def personal_edit_refusal(session: Any, claim: str) -> str | None:
    """The deny refusal for *claim* when this install marked it, else ``None``."""
    from apm_cli.core.invocation_memo import invocation_memo

    refused = set(getattr(session, _DENY_REFUSED, frozenset()) if session is not None else ())
    refused |= set(invocation_memo(_DENY_REFUSED) or ())
    claim = claim.replace("\\", "/")
    return deny_edit_refusal(claim) if claim in refused else None


_TRACKED_PERSONAL = "personal-tracked-outputs"
_WRITER: ContextVar[tuple[str, ...]] = ContextVar("apm_personal_writer", default=())


@contextmanager
def writing_for(*targets: str) -> Iterator[None]:
    """Name the harnesses whose files the enclosed deploy writes (#6608 F-E): the
    tracked-file keep is the writer's, never the path's. A skills root several targets
    share is a personal write only when every one of them is personal."""
    token = _WRITER.set(tuple(targets))
    try:
        yield
    finally:
        _WRITER.reset(token)


def team_row_under_personal_write(session: Any, value: str) -> bool:
    """Whether the enclosed deploy writes only for personal harnesses and the lockfile,
    the team's record, claims *value* (#7697: the lock wins). adopt_personal_receipts
    claims a personal-only path with this clone's own receipt record, so a claim no
    receipt record holds is the lock's."""
    if session is None or not personal_writer(*_WRITER.get()):
        return False
    # A receipt record is the session's record under its own locator key: one lookup
    # per claim, never a scan of every receipt (cost O(claims), not O(claims * receipts)).
    records = session._records
    return any(
        records.get(getattr(getattr(claim, "locator", None), "key", None)) is not claim
        for claim in session._claims.get(value, ())
    )


def personal_force_replaced(rel_path: str, target_path: Path | None = None) -> str | None:
    """The one line naming a file a personal harness's --force write replaces (#6608 J
    note 1): --force may overwrite an untracked file the developer wrote, never silently.
    Named once per file: a skill folder is named by its SKILL.md."""
    if not personal_writer(*_WRITER.get()):
        return None
    from apm_cli.core.invocation_memo import invocation_memo

    key = rel_path.replace(chr(92), "/")
    if target_path is not None and target_path.is_dir() and (target_path / "SKILL.md").is_file():
        key = f"{key}/SKILL.md"
    named = invocation_memo("personal-force-replaced")
    if named is not None:
        if key in named:
            return None
        named[key] = True
    return f"Replaced your {key} (--force)."


def line_break_personal_refusal(rel_path: str) -> str | None:
    """The one line for a personal file whose name holds CR or LF, else ``None`` (#6608
    FK1qS): such a name is no single exact exclude line, so a personal harness never
    writes it (split, its middle line would hide an unrelated file)."""
    if "\n" not in rel_path and "\r" not in rel_path:
        return None
    if not personal_writer(*_WRITER.get()):
        return None
    shown = rel_path.replace("\\", "/").replace("\r", "\\r").replace("\n", "\\n")
    return (
        f"Not writing {shown} for you: its name holds a line break, so APM cannot keep "
        "a personal copy of it out of commits. Rename the file in its package."
    )


def negated_personal_refusal(rel_path: str, target_path: Path) -> str | None:
    """The one line for a personal file a git ignore negation re-includes, else ``None``
    (#6608 C3d clause (e)): the exclude block cannot keep it out of git, so a personal
    harness never writes it. Asked before the write (install/overlay_ignore)."""
    if not personal_writer(*_WRITER.get()):
        return None
    key = rel_path.replace("\\", "/")
    parts = Path(key).parts
    if not parts or Path(key).is_absolute() or target_path.parts[-len(parts) :] != parts:
        return None
    from apm_cli.install.overlay_ignore import CANNOT_SAY, negating_rule

    rule = negating_rule(target_path.parents[len(parts) - 1], key)
    if rule is None:
        return None
    if rule == CANNOT_SAY:
        from apm_cli.core.invocation_memo import invocation_memo

        memo = invocation_memo(_TRACKED_PERSONAL)
        if memo is not None and (memo.get("unknown") is not None or memo.get("refused")):
            # Git itself cannot answer (absent, unreadable index): the tracking line
            # names the file once and withholds it (tracked_personal_refusal, F-E).
            return None
        return (
            f"Not writing {key} for you: git could not say whether an ignore rule "
            "re-includes it, so git might stage a personal copy. Run the install again "
            "once git check-ignore works."
        )
    return (
        f"Not writing {key} for you: {rule[0]}:{rule[1]}:{rule[2]} re-includes it, so git "
        "would stage a personal copy. Drop that negation to get the file."
    )


def tracked_mark(rel_path: str) -> bool:
    """Whether git tracks *rel_path* under this run's personal roots (the F-E marks)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_TRACKED_PERSONAL)
    return memo is not None and rel_path in memo.get("paths", ())


def personal_writer(*targets: str) -> bool:
    """Whether every one of *targets* is this install's personal harness (#6608 R5): its
    writes are named on the package's personal line, never counted as the team's."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_TRACKED_PERSONAL)
    return bool(targets) and memo is not None and set(targets) <= memo.get("writers", set())


def protect_tracked_personal(
    paths: Iterable[str],
    harnesses: Iterable[str],
    *,
    unknown: str | None = None,
    refused: str | None = None,
) -> None:
    """Mark the files git tracks where this install's personal *harnesses* deploy
    (#6608 F-E): no write for one of them goes over such a file, --force or not.
    *unknown* is why git could not say: then every existing file is kept (QL).
    *refused* is why the exclude block could not be established: then every personal
    destination is withheld, APM's own records too (FN7M0, FPpIu)."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_TRACKED_PERSONAL)
    if memo is not None:
        memo.setdefault("paths", set()).update(paths)
        memo.setdefault("writers", set()).update(harnesses)
        if unknown is not None:
            memo["unknown"] = unknown
        if refused is not None:
            memo["refused"] = refused


def exclude_refused() -> str | None:
    """Why this install could not keep its personal files out of git, else ``None``."""
    from apm_cli.core.invocation_memo import invocation_memo

    return (invocation_memo(_TRACKED_PERSONAL) or {}).get("refused")


def exclude_before_write(entries: Iterable[tuple[str, Path]]) -> None:
    """Cover each personal ``(project-relative path, destination)`` in the exclude
    block before its bytes are written (#6608 FPpIu). A block that cannot take them
    withholds this and every later personal write, named once. Team writes pass."""
    if not personal_writer(*_WRITER.get()) or exclude_refused() is not None:
        return
    from apm_cli.install.overlay_withhold import cover_personal

    batches: dict[Path, list[str]] = {}
    for rel_path, target_path in entries:
        key = rel_path.replace("\\", "/")
        parts = Path(key).parts
        if (
            not parts
            or Path(key).is_absolute()
            or "\n" in key
            or "\r" in key
            or target_path.parts[-len(parts) :] != parts
            or target_path.is_dir()
        ):
            continue  # a line-break name is refused by its own gate; a folder never listed
        batches.setdefault(target_path.parents[len(parts) - 1], []).append(key)
    for root, keys in batches.items():
        if (refused := cover_personal(root, keys)) is not None:
            from apm_cli.utils.console import _rich_warning

            protect_tracked_personal((), (), refused=refused)
            _rich_warning(f"Not writing your personal files: {refused}.")
            return


def tracked_personal_refusal(
    rel_path: str, target_path: Path | None = None, *, force: bool = False, managed: bool = False
) -> str | None:
    """The one line for a tracked file a personal harness's write keeps, else ``None``;
    ``""`` withholds a personal write the run already named (no exclude block).

    A team write keeps its own --force semantics. With no invocation scope the marks
    cannot exist, so the guard fails closed (QL): under --force it asks git directly.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_TRACKED_PERSONAL)
    key = rel_path.replace("\\", "/")
    # A tracked file deleted from the tree is still marked: its pending deletion is kept.
    present = target_path is None or target_path.exists()
    writers = memo.get("writers", set()) if memo is not None else set()
    refused = memo is not None and memo.get("refused") and set(_WRITER.get() or {""}) <= writers
    if refused and (memo.get("unknown") is None or not present):
        return ""  # no exclude block: the run named it once (FN7M0, FPpIu)
    if managed and memo is None:
        return None  # APM's own record: only a path git now tracks is refused (8eXZ)
    if memo is None:  # an absent path is probed too: a pending deletion is git's (FN7Lz)
        if not force or target_path is None or not _git_tracks(target_path):
            return None
    elif not (writer := _WRITER.get()) or not set(writer) <= memo.get("writers", set()):
        return None
    elif (reason := memo.get("unknown")) is not None:
        # An absent path may be a pending deletion, or a new file git cannot be asked to
        # ignore; APM's own record may have been force-added since: unknown tracking
        # withholds every such destination, records included (QL, FN7Lz, FT9Y9).
        held = "leaves existing files alone" if present else "writes no file git cannot vouch for"
        return (
            f"Not writing {key}: git could not report which files it tracks ({reason}), "
            f"so a personal harness {held}. Repair the git index (run `git status` to see "
            "the error), then re-run."
        )
    elif not _marked(memo["paths"], key):
        return None
    return (
        f"Not writing {key} for you: git tracks it, and a personal harness never "
        "writes over a tracked file, even with --force."
    )


def _marked(paths: set[str], key: str) -> bool:
    """*key* is a marked file, or a folder holding one (a skill's directory)."""
    folder = key.rstrip("/") + "/"
    return key in paths or any(path.startswith(folder) for path in paths)


def _git_tracks(path: Path) -> bool:
    """Whether git tracks *path* (one unmemoised probe; any doubt answers yes)."""
    import subprocess

    from apm_cli.cache.cached_repo import inert_git_args
    from apm_cli.utils.git_env import get_git_executable, git_subprocess_env

    base = path.parent  # an absent path is asked from its nearest existing folder
    while not base.is_dir() and base != base.parent:
        base = base.parent
    try:
        command = [get_git_executable(), *inert_git_args(), "-C", str(base)]
        done = subprocess.run(
            [*command, "ls-files", "-z", "--", path.relative_to(base).as_posix()],
            capture_output=True,
            check=False,
            timeout=30,
            env=git_subprocess_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if done.returncode != 0:
        # Outside any repository nothing is tracked; any other failure keeps the file.
        return b"not a git repository" not in done.stderr
    return bool(done.stdout)  # a clean answer naming nothing means untracked
