"""Per-clone files of the personal harness overlay (#5955): git probes, the
overlay state file, the managed ``.git/info/exclude`` block and the personal
receipt with its retirement.

:mod:`apm_cli.install.harness_overlay` decides; this module keeps the files
those decisions are recorded in. The state file lives under the checkout's
own git dir through ``personal/store.py`` (its single owner); outside git
there is no state.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.install.overlay_choice import read_saved_choice as read_saved_choice  # re-exported
from apm_cli.install.overlay_exclude import BLOCK_END as BLOCK_END  # re-exported
from apm_cli.install.overlay_exclude import BLOCK_START as BLOCK_START  # re-exported
from apm_cli.install.overlay_exclude import (
    _rendered_exclude,
    block_patterns,
    exclude_pattern,
    name_unmatched_blocks,
)
from apm_cli.install.overlay_exclude import render_exclude as render_exclude  # re-exported
from apm_cli.install.overlay_lock_claims import LockUnreadableError, lock_claimed
from apm_cli.install.overlay_lock_claims import lock_claims as lock_claims  # re-exported
from apm_cli.install.overlay_lock_claims import lock_locators as lock_locators  # re-exported
from apm_cli.install.overlay_lock_claims import lock_owners as lock_owners  # re-exported
from apm_cli.install.overlay_state_file import (
    OverlayStateUnreadable,
    _read_state,
    _write_state,
    load_state,
    name_unreadable,
)
from apm_cli.install.overlay_withhold import exclude_bytes
from apm_cli.utils.pinned_delete import prune_empty_parents, retire_file

if TYPE_CHECKING:
    from apm_cli.core.git_checkout import MovedWorktreeError

_STATE_NAME = "harness-overlay"


def git_run(
    project_root: Path, *args: str, stdin: bytes | None = None
) -> subprocess.CompletedProcess[bytes] | None:
    """Run git in *project_root* with inert arguments; ``None`` when git cannot run."""
    from apm_cli.cache.cached_repo import inert_git_args
    from apm_cli.utils.git_env import get_git_executable, git_subprocess_env

    try:
        # The scrubbed env: an inherited GIT_INDEX_FILE / GIT_DIR / GIT_WORK_TREE never
        # redirects what this checkout tracks or excludes (#6608 9ZhD).
        return subprocess.run(
            [get_git_executable(), *inert_git_args(), "-C", str(project_root), *args],
            capture_output=True,
            check=False,
            timeout=30,
            env=git_subprocess_env(),
            input=stdin,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def tracked_or_all(project_root: Path, paths: Iterable[str]) -> frozenset[str]:
    """:func:`tracked_paths`, failing closed: when git cannot answer, every path counts
    as tracked (the team's), so nothing is selected, written or adopted as personal."""
    wanted = frozenset(paths)
    try:
        return tracked_paths(project_root, wanted)
    except TrackingUnknownError:
        return wanted


def tracked_if_known(project_root: Path, paths: Iterable[str]) -> frozenset[str]:
    """:func:`tracked_paths`, or none when git cannot answer: for a merged file whose
    withhold line names a tracked path, so an unknown state never claims it is tracked."""
    try:
        return tracked_paths(project_root, paths)
    except TrackingUnknownError:
        return frozenset()


def git_dir(project_root: Path) -> Path | None:
    """This worktree's own git dir, or ``None`` outside git."""
    done = git_run(project_root, "rev-parse", "--absolute-git-dir")
    if done is None or done.returncode != 0:
        return None
    return Path(done.stdout.decode("utf-8").strip())


# Characters of paths per `git ls-files` call: far below Windows' 32767-char command
# line, whatever the path lengths (`ls-files` reads no pathspec from stdin).
_LS_FILES_ARGV_CHARS = 8000


def _ls_files(project_root: Path, wanted: list[str]) -> set[str] | None:
    """Every path ``git ls-files -z -- <wanted>`` lists, in argv-bounded batches; ``None``
    outside git. A failed batch raises :class:`TrackingUnknownError` (FGRHM)."""
    listed: set[str] = set()
    batch: list[str] = []
    size = 0
    for index, path in enumerate(wanted):
        batch.append(path)
        size += len(path) + 1
        if index + 1 < len(wanted) and size + len(wanted[index + 1]) < _LS_FILES_ARGV_CHARS:
            continue
        done = git_run(project_root, "ls-files", "-z", "--", *batch)
        batch, size = [], 0
        if done is None:
            raise TrackingUnknownError("git could not run")
        if done.returncode != 0:
            if b"not a git repository" in done.stderr:
                return None
            raise TrackingUnknownError(f"git ls-files exited {done.returncode}")
        listed |= {item for item in done.stdout.decode("utf-8").split("\0") if item}
    return listed


def tracked_paths(project_root: Path, paths: Iterable[str]) -> frozenset[str]:
    """The subset of project-relative *paths* git tracks (one batched call). Raises
    :class:`TrackingUnknownError` when git cannot answer: "unknown" is never "nothing
    tracked" (#6608 8eWO), so no caller deletes or adopts on a failure."""
    wanted = sorted(set(paths))
    if not wanted:
        return frozenset()
    # Paths relative to the project, not the repository root: a project in a
    # monorepo subfolder compares like for like.
    listed = _ls_files(project_root, wanted)
    if listed is None:
        return frozenset()  # outside any repository nothing is tracked
    return tracked_among(wanted, listed)


def tracked_among(wanted, listed) -> frozenset[str]:
    """The *wanted* paths git *listed*: a file listed itself, or a folder holding a listed
    file (#6836 FWc7j). cost: the listed paths' folders are built once, then one set
    lookup per candidate (was a scan of every listed path per candidate)."""
    folders: set[str] = set()
    for item in listed:
        parts = item.split("/")[:-1]
        folders.update("/".join(parts[:end]) for end in range(1, len(parts) + 1))
    return frozenset(path for path in wanted if path in listed or path.rstrip("/") in folders)


class TrackingUnknownError(Exception):
    """Git could not report which files it tracks: never read as "nothing tracked"."""


def tracked_under(project_root: Path, roots: Iterable[str]) -> frozenset[str]:
    """Every file git tracks under the project-relative *roots* (one batched call).

    Raises :class:`TrackingUnknownError` (with the reason) when git cannot answer.
    """
    wanted = sorted({root.rstrip("/") for root in roots if root})
    if not wanted:
        return frozenset()
    listed = _ls_files(project_root, wanted)
    if listed is None:
        raise TrackingUnknownError("not a git repository")
    return frozenset(listed)


def state_path(project_root: Path, *, create: bool = False) -> Path | None:
    """This clone's one overlay state file, in its own git dir (it moves with the clone).

    It holds the saved choice, the once-per-clone hints and the receipt. Outside
    git there is no personal state at all: no file and no write under APM_HOME
    (#5955, I5). A link on its path, or a worktree moved without git (tracking unknown),
    raises :class:`OverlayStateUnreadable`, so only the personal layer is disabled (C3i).
    """
    from apm_cli.personal.store import ProfileError, checkout_state_file

    checkout = _checkout(project_root)
    moved = None if checkout is not None else _moved_worktree(project_root)
    if moved is not None:
        from apm_cli.core.git_checkout import ForeignGitDirError
        from apm_cli.utils.paths import nearest_git_entry

        found = nearest_git_entry(Path(project_root).resolve()) or Path(project_root)
        if isinstance(moved, ForeignGitDirError):
            raise OverlayStateUnreadable(found / ".git", str(moved), remedy=_FIX_GIT_FILE)
        raise OverlayStateUnreadable(found / ".git", _MOVED, remedy=_REPAIR)
    if checkout is None:
        return None
    try:
        return checkout_state_file(checkout, _STATE_NAME, create=create)
    except ProfileError as error:
        from apm_cli.core.git_checkout import checkout_state_file as state_file

        path = state_file(checkout.git_dir, _STATE_NAME, refuse_links=False)
        raise _unusable_path(path) from error


def _unusable_path(path: Path) -> OverlayStateUnreadable:
    """Why the state file's path was refused: a link on it, or a folder that cannot be
    examined (EACCES), which disables only the personal layer, never the install."""
    import stat

    for candidate in (path.parent, path):
        try:
            if stat.S_ISLNK(os.lstat(candidate).st_mode):
                return OverlayStateUnreadable(candidate, "a link, which APM never follows")
        except FileNotFoundError:
            continue
        except OSError as denied:
            return OverlayStateUnreadable(path, denied.strerror or str(denied))
    return OverlayStateUnreadable(path, "a link, which APM never follows")


def _checkout(project_root: Path):
    """This checkout, walked once per command without git; ``None`` outside git or on a link."""
    from apm_cli.personal.store import ProfileError, find_checkout

    try:
        return find_checkout(project_root)
    except ProfileError:
        return None


_MOVED = "this worktree was moved without git, so its link to the repository is broken"
_REPAIR = "run 'git worktree repair' (or move it back and use 'git worktree move'), then rerun"
_FIX_GIT_FILE = "correct or remove that .git file, then rerun"


def _moved_worktree(project_root: Path) -> MovedWorktreeError | None:
    """Why *project_root* is a linked worktree moved without git, or a ``.git`` file naming
    another Git directory: a checkout whose tracking is unknown, never "no git" (#6608
    C3i S2). No exclude edit, no receipt. ``None`` for any other checkout."""
    from apm_cli.core.git_checkout import MovedWorktreeError
    from apm_cli.personal.store import ProfileError, find_checkout

    try:
        find_checkout(project_root)
    except ProfileError as exc:
        return exc.__cause__ if isinstance(exc.__cause__, MovedWorktreeError) else None
    return None


def recognized_checkout(project_root: Path) -> bool:
    """Whether *project_root* is in a checkout with its own identity (not one moved
    without git): where git must be able to locate the exclude file."""
    return _checkout(project_root) is not None


def in_git_checkout(project_root: Path) -> bool:
    """Whether *project_root* is in a git checkout (read from ``.git``, no spawn); a
    worktree moved without git is one, its personal layer disabled by :func:`state_path`."""
    return _checkout(project_root) is not None or _moved_worktree(project_root) is not None


# --- .git/info/exclude: one APM-managed block per worktree (T5) -------------
# The block text lives in install/overlay_exclude.

# How the exclude file is named to the developer (the transcript renders it).
EXCLUDE_DISPLAY = ".git/info/exclude"


def _rev_parse(project_root: Path, *flags: str) -> Path | None:
    done = git_run(project_root, "rev-parse", *flags)
    if done is None or done.returncode != 0:
        return None
    text = done.stdout.decode("utf-8").strip()
    return (project_root / text).resolve() if text else None


def exclude_target(project_root: Path) -> tuple[Path, Path] | None:
    """``(info/exclude path, worktree root)``, or ``None`` outside git.

    The exclude file lives in the COMMON git dir: every worktree shares it, each with its
    own block. No checkout identity (a worktree moved without git) means no target.
    """
    if _checkout(project_root) is None:
        return None
    common = _rev_parse(project_root, "--git-common-dir")
    top = _rev_parse(project_root, "--show-toplevel")
    if common is None or top is None:
        return None
    return common / "info" / "exclude", top


def sync_exclude(
    project_root: Path,
    files: Iterable[str],
    located=None,
    rows: Mapping | None = None,
    keep: Iterable[str] = (),
) -> Path | None:
    """Set this worktree's managed block to exactly *files*; ``None`` outside git.

    *files* are paths relative to *project_root*; they are written relative to
    the worktree root. The file is rewritten only when its bytes change. Other
    projects' lines come from *rows*, the receipt about to be saved, if given.
    *keep* are block patterns a pre-write cover holds until its receipt publishes.
    """
    located = located or exclude_target(project_root)  # a run's pre-write cover keeps one
    if located is None:
        return None
    exclude, worktree = located
    existing, updated, previous = _rendered_exclude(project_root, files, located, rows, keep)
    name_unmatched_blocks(existing, worktree, previous, EXCLUDE_DISPLAY)
    if updated != existing:
        from apm_cli.utils.atomic_io import atomic_write_text

        exclude.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(exclude, updated, normalize_line_endings=False, errors="surrogateescape")
    return exclude


def exclude_current(project_root: Path, files: Iterable[str], state: dict | None = None) -> bool:
    """Whether this worktree's block already holds exactly *files*: the check
    :func:`sync_exclude` makes before writing, read-only. A replay needs it (FWc55):
    present files with a removed block are stageable. ``True`` outside git."""
    located = exclude_target(project_root)
    if located is None:
        return True
    try:
        existing, updated, _previous = _rendered_exclude(project_root, files, located, state=state)
    except (OSError, ValueError):
        return False
    return updated == existing


# --- Personal receipts: what APM wrote for your harness, and nothing else (T9) --

WITHHELD_EDITED = "the file there is not one APM wrote for you"


@dataclass(frozen=True)
class ReceiptEntry:
    harness: str
    sha256: str
    owner: str = ""  # the package that deployed it ("." for the project's own .apm/)
    shared: tuple[str, ...] = ()  # other personal harnesses using the same file
    # The file's stat token when its sha256 was taken, and the clock read before
    # that read (utils.stat_token): an unchanged, aged token proves the bytes.
    stamp: tuple[int, ...] = ()
    verified_at: int = 0

    @property
    def consumers(self) -> frozenset[str]:
        """Every personal harness that uses this file (a shared root such as .agents/skills)."""
        return frozenset((self.harness, *self.shared))


@dataclass(frozen=True)
class RetireResult:
    deleted: tuple[str, ...] = ()
    kept_edited: tuple[str, ...] = ()
    kept_unknown: tuple[str, ...] = ()  # kept: git cannot say what it tracks, or the
    unknown: str = ""  # exclude block cannot be saved; *unknown* is the reason (FXQej)
    kept_moved: tuple[str, ...] = ()  # its folder changed between the check and the delete
    kept_denied: tuple[str, ...] = ()  # the OS refused the delete (FU-6865a)
    lock: bool = False  # kept because apm.lock.yaml cannot be read, not because of git
    unsaved: OSError | None = None  # settled: the files retired, the receipt not saved (#7029)

    def unknown_lines(self) -> list[str]:
        """One kept line per file retirement kept for a reason other than an edit (#6608)."""
        from apm_cli.core.remediation import kept_note

        moved = "its folder changed while APM checked it"
        return (
            [kept_note(path, self.unknown) for path in self.kept_unknown]
            + [kept_note(path, moved) for path in self.kept_moved]
            + [
                kept_note(
                    path,  # a permission, a read-only filesystem or a held handle (Windows)
                    "the OS refused to delete it",
                    "Close any program that holds it open, or make it and its folder "
                    "writable, then run the install again.",
                )
                for path in self.kept_denied
            ]
        )


def _root_identity(project_root: Path) -> list:
    """(st_dev, st_ino) of the project folder plus (dev, ino) of this worktree's own
    git dir and of the common git dir; all must match. A new project or worktree that
    reuses a deleted one's folder inode differs in its git dirs, so it never inherits
    that receipt: a partial match loads nothing and retires nothing (fail closed)."""
    stat = project_root.resolve().stat()
    return [stat.st_dev, stat.st_ino, *_git_identity(project_root)]


def _git_identity(project_root: Path) -> list:
    """(dev, ino) of this worktree's own git dir and of the common git dir: linked
    worktrees share the common dir but never their own; a move keeps both inodes."""
    checkout = _checkout(project_root)
    if checkout is None:
        return []
    own = checkout.git_dir
    try:  # non-blocking and regular-only: a FIFO or device raises OSError, never hangs
        from apm_cli.utils.path_security import read_regular_file

        pointer = read_regular_file(own / "commondir").decode("utf-8").strip()
        common = (own / pointer).resolve() if pointer else own
    except OSError:
        common = own
    try:
        a, b = os.stat(own), os.stat(common)
    except OSError:
        return []
    return [[a.st_dev, a.st_ino], [b.st_dev, b.st_ino]]


def file_digest(path: Path) -> str | None:
    """The hex digest the lock and ledger record for a regular file (bytes read in binary
    mode, UTF-8 text CRLF-normalized: ``content_hash.canonical_digest``), or ``None``."""
    from apm_cli.utils.content_hash import canonical_digest

    if path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()  # sealed-source-exempt: a deployed output, not a package source
    return canonical_digest(data)


def _with_consumer(entry, harness: str, digest: str, owner: str, token=None):
    """*entry* (or a new one) with *harness* recorded as one more user of the file;
    *token* is the (stat token, verified_at) of *digest*, else *entry*'s own."""
    if entry is None:
        return ReceiptEntry(harness, digest, owner, (), *(token or ((), 0)))
    shared = tuple(sorted((entry.consumers | {harness}) - {entry.harness}))
    token = token or (entry.stamp, entry.verified_at)
    return ReceiptEntry(entry.harness, digest, entry.owner or owner, shared, *token)


def _without_consumers(entry, removed: set[str]):
    """*entry* without *removed* users; ``None`` when no personal harness uses it."""
    left = sorted(entry.consumers - removed)
    if not left:
        return None
    first = entry.harness if entry.harness in left else left[0]
    rest = tuple(n for n in left if n != first)
    return ReceiptEntry(first, entry.sha256, entry.owner, rest, entry.stamp, entry.verified_at)


def stamped_digest(path: Path) -> tuple[str | None, tuple[int, ...], int]:
    """:func:`file_digest` with the file's stat token and the clock read before it."""
    import time

    from apm_cli.utils.stat_token import stamp_of

    verified_at = time.time_ns()
    try:
        stamp = stamp_of(os.lstat(path))
    except OSError:
        return None, (), 0
    digest = file_digest(path)
    return digest, (stamp if digest is not None else ()), verified_at


def excluded_personal_files(project_root: Path) -> frozenset[str]:
    """This clone's receipted personal files that APM's managed ``.git/info/exclude``
    block keeps out of git and that still hold their receipted bytes (#5955 (c)).

    An audit may classify these as personal, never as unmanaged or unrecorded, and a
    receipt never makes a file count as locked. A file whose exclude line was removed
    (committable), whose bytes changed, or that the lock records does not qualify.
    """
    try:
        receipt = load_receipt(project_root)
    except OverlayStateUnreadable as error:  # named once; no file is proven personal
        name_unreadable(error)
        return frozenset()
    located = exclude_target(project_root) if receipt else None
    if located is None:
        return frozenset()
    exclude, worktree = located
    try:
        data = exclude_bytes(exclude)
        listed = block_patterns(data.decode("utf-8", "surrogateescape"), worktree)
        offset = project_root.resolve().relative_to(worktree).as_posix()
    except (OSError, UnicodeDecodeError, ValueError):
        return frozenset()
    locked = lock_claimed(project_root, receipt)  # a lock claim always wins: never personal
    candidates = sorted(
        name
        for name, entry in receipt.items()
        if name not in locked
        and exclude_pattern(name if offset == "." else f"{offset}/{name}") in listed
        and contained_file(project_root, name)
        and _bytes_held(project_root / name, entry)
    )
    from apm_cli.install.overlay_ignore import _effectively_ignored

    return _effectively_ignored(project_root, candidates)


def _bytes_held(path: Path, entry: ReceiptEntry, status=None) -> bool:
    """Whether *path* holds *entry*'s bytes: an aged, unchanged token (of *status*), else a hash."""
    from apm_cli.utils.stat_token import token_proves

    try:
        status = os.lstat(path) if status is None else status
    except OSError:
        return False
    if token_proves(path, status, entry.stamp, entry.verified_at):
        return True  # no hash
    try:
        return file_digest(path) == entry.sha256
    except OSError as error:  # not proven personal: named once, never aborting the run
        _name_unreadable_file(path, error)
        return False


def _name_unreadable_file(path: Path, error: OSError) -> None:
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.console import _rich_warning

    named = invocation_memo("overlay-unreadable-file")
    if named is not None and named.setdefault(os.fspath(path), False):
        return
    if named is not None:
        named[os.fspath(path)] = True
    why = f"it cannot be read ({error.strerror or error}), so it is not proven personal"
    _rich_warning(kept_note(path.as_posix(), why), symbol="warning")


def personal_claims(project_root: Path, personal: Iterable[str]) -> dict[str, tuple]:
    """This clone's receipt entries a current personal harness uses, as
    path -> (owner, ``sha256:`` digest, stat token, verified_at): the claims the
    deployment session may adopt.

    load_receipt only answers for this clone's identity (folder, git dir and
    common dir), so another clone's receipt never claims a file here.
    """
    current = set(personal)
    if not current:
        return {}
    return {
        name: (entry.owner, f"sha256:{entry.sha256}", entry.stamp, entry.verified_at)
        for name, entry in load_receipt(project_root).items()
        if entry.owner and entry.consumers & current
    }


def stash_promoted(project_root: Path, claims: Mapping[str, tuple], harness_of: Mapping) -> None:
    """Keep the claims of harnesses ``apm targets add`` promoted, for the next install (#6608 F4).

    The promotion drops their receipt entries at once (R6); the install that then
    deploys the harness for the team still needs each file's recorded digest to tell
    the developer's edit from APM's copy. Stored in this clone's overlay state only.
    """
    kept = dict((_read_state(project_root).get("promoted") or {}).get("files") or {})
    for path, (owner, digest, _stamp, _verified) in claims.items():
        kept[path] = {"harness": harness_of[path], "owner": owner, "digest": digest}
    if kept:
        _write_state(project_root, "promoted", {"files": kept})


def promoted_claims(project_root: Path, team: Iterable[str], *, defer=None) -> dict[str, tuple]:
    """The stashed claims of the team harnesses *team*; prune those it no longer holds
    (through *defer*, e.g. once an install commits: a refused one writes nothing)."""
    current = set(team)
    section = _read_state(project_root).get("promoted") or {}
    stashed = section.get("files") if isinstance(section, dict) else None
    if not isinstance(stashed, dict) or not stashed:
        return {}
    held = {
        path: entry
        for path, entry in stashed.items()
        if isinstance(entry, dict) and entry.get("harness") in current
    }
    if held != stashed:
        (defer or (lambda action: action()))(
            lambda: _write_state(project_root, "promoted", {"files": held})
        )
    return {path: (e.get("owner"), e.get("digest"), (), 0) for path, e in held.items()}


def contained_file(project_root: Path, relative: str) -> bool:
    """Whether *relative* stays inside the project with no linked folder or file on the way."""
    from apm_cli.utils.path_security import has_symlink_component

    path = project_root / relative
    return not has_symlink_component(project_root, path) and not path.is_symlink()


def personal_entries(project_root: Path, produced: Mapping[str, ReceiptEntry]) -> dict:
    """*produced* without the team's paths (git-tracked or recorded in the lock, e.g. a
    shared .agents/skills root) or one a link reaches: those are never personal."""
    tracked = tracked_or_all(project_root, produced) | lock_claimed(project_root, produced)
    return {
        path: entry
        for path, entry in produced.items()
        if path not in tracked and contained_file(project_root, path)
    }


def load_receipt(
    project_root: Path, *, state: dict | None = None, strict: bool = False
) -> dict[str, ReceiptEntry]:
    """The personal files APM wrote in this project, by project-relative path (from
    *state*, the sections already read, when given).

    A receipt recorded for another directory (a new project at a moved
    clone's old path) is ignored, so it can never delete that project's files.
    *strict*: a malformed row raises, never reads as none.
    """
    data = (_read_state(project_root) if state is None else state).get("receipt")
    if not isinstance(data, dict):
        return {}  # no receipt: no identity to prove, so no second checkout walk
    try:
        # By identity, not path: a moved clone keeps its receipt, while a new project
        # at a moved one's old path never inherits it, and two projects that swap
        # folders each keep their own (#6608).
        identity = _root_identity(project_root)
        recorded = _recorded_offset(project_root, data["roots"], identity)
        from apm_cli.install.overlay_rehome import owned_rows

        return {
            _entry_name(path, entry): ReceiptEntry(
                str(entry["harness"]),
                str(entry["sha256"]),
                str(entry.get("owner", "")),
                tuple(str(name) for name in entry.get("shared", ())),
                tuple(int(part) for part in entry.get("stamp", ())),
                int(entry.get("verified_at", 0)),
            )
            for path, entry in owned_rows(data, identity, recorded).items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        if strict:
            raise OverlayStateUnreadable(project_root, "a receipt row is malformed") from error
        return {}


def _recorded_offset(project_root: Path, roots: Mapping, identity: list[int]) -> str | None:
    """The worktree offset this project's identity last saved its receipt at, or None."""
    for root, ident in roots.items():
        if ident == identity:
            # The same directory (inode) under a moved clone: its current offset.
            recorded = _root_offset(project_root, root)
            return recorded if recorded is not None else _offset(project_root)
    if any(list(ident)[:2] == identity[:2] for ident in roots.values()):
        _warn_foreign_receipt(project_root)
    return None


def _warn_foreign_receipt(project_root: Path) -> None:
    """Fail closed: a receipt recorded at this folder's inode by another project (a
    reused inode, another worktree) is never applied; nothing it lists is retired.
    Named once per command, so a later command in the same process names it again."""
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.utils.console import _rich_warning

    key, warned = project_root.resolve().as_posix(), invocation_memo("overlay-foreign-receipt")
    if warned is not None and warned.setdefault(key, False):
        return
    if warned is not None:
        warned[key] = True

    _rich_warning(
        "Personal files recorded for another project at this folder were kept, not "
        "removed: this clone cannot prove APM wrote them for this project.",
        symbol="warning",
    )


def _owned_by(entry: Mapping, identity: list[int], offset: str) -> bool:
    """Whether a receipt entry is this project's: its identity, else (legacy) its offset."""
    if "root" in entry:
        return entry["root"] == identity
    return entry.get("project", ".") == offset


def _entry_name(path: str, entry: Mapping) -> str:
    """The project-relative name of an entry, under the offset it was saved at."""
    project = entry.get("project", ".")
    prefix = "" if project == "." else project + "/"
    return path[len(prefix) :] if path.startswith(prefix) else path


def _root_offset(project_root: Path, root: str) -> str | None:
    try:
        return Path(root).relative_to(_worktree_root(project_root)).as_posix()
    except ValueError:
        return None


def _worktree_root(project_root: Path) -> Path:
    """The working tree holding *project_root*: the nearest folder with a ``.git``."""
    from apm_cli.utils.paths import nearest_git_entry

    project = project_root.resolve()
    return nearest_git_entry(project) or project  # unexaminable is not absent


def personal_state_restored(project_root: Path):
    """This checkout's personal state restored when the work inside fails (FSN2O); the
    rollback owner is install/overlay_rollback."""
    from apm_cli.install.overlay_rollback import personal_state_restored as restored

    return restored(project_root)


def _moved_worktrees(
    project_root: Path, identity: list, worktree: Path, state: dict | None = None
) -> list[Path]:
    """The worktree roots this checkout's own receipt was saved under before a move:
    a recorded root whose identity is this checkout's live one (FQ6YE). A copy or a
    second clone has another identity, so the original's block is never taken."""
    data = (_read_state(project_root) if state is None else state).get("receipt")
    roots = data.get("roots") if isinstance(data, dict) else None
    if not isinstance(roots, dict) or not identity:
        return []
    parts = Path(_offset(project_root)).parts if _offset(project_root) != "." else ()
    moved = []
    for root, ident in roots.items():
        old = Path(root)
        if ident != identity or (parts and old.parts[-len(parts) :] != parts):
            continue
        old = Path(*old.parts[: len(old.parts) - len(parts)])
        if old != worktree:
            moved.append(old)
    return moved


def _offset(project_root: Path) -> str:
    """*project_root* relative to its working tree (``.`` at the top)."""
    return project_root.resolve().relative_to(_worktree_root(project_root)).as_posix()


def _receipt_files(project_root: Path, state: dict | None = None) -> dict:
    """Every project's receipt entries in this checkout, by worktree-relative path
    (*state*: the state file a caller already read, never a second read)."""
    data = (_read_state(project_root) if state is None else state).get("receipt")
    files = data.get("files") if isinstance(data, dict) else None
    return files if isinstance(files, dict) else {}


def _settled_token(entry: ReceiptEntry, recorded: object, *, refresh: bool) -> ReceiptEntry:
    """*entry* keeping the verification time already recorded for the same digest and
    stat token, so a converged install writes nothing (I2). With *refresh* (the receipt
    is written anyway) a racy recorded time gives way to this run's aged one."""
    from dataclasses import replace

    from apm_cli.utils.stat_token import token_upgrades

    if not entry.stamp or not isinstance(recorded, dict):
        return entry
    try:
        stamp = tuple(int(part) for part in recorded.get("stamp", ()))
        earlier = int(recorded.get("verified_at", 0))
    except (TypeError, ValueError):
        return entry
    if recorded.get("sha256") != entry.sha256:
        return entry
    if stamp != tuple(entry.stamp):
        # Same bytes, moved metadata: the recorded token stands (it no longer matches,
        # so the next adoption hashes) unless the receipt is written anyway.
        return entry if refresh else replace(entry, stamp=stamp, verified_at=earlier)
    upgrade = refresh and token_upgrades(stamp, earlier, entry.verified_at)
    return entry if upgrade else replace(entry, verified_at=earlier)


def _receipt_row(entry: ReceiptEntry, offset: str, identity: list) -> dict:
    return {
        "harness": entry.harness,
        "project": offset,
        "root": identity,
        "sha256": entry.sha256,
        **({"owner": entry.owner} if entry.owner else {}),
        **({"shared": sorted(entry.shared)} if entry.shared else {}),
        **({"stamp": list(entry.stamp), "verified_at": entry.verified_at} if entry.stamp else {}),
    }


def save_receipt(project_root: Path, files: Mapping[str, ReceiptEntry]) -> Path | None:
    """Record the personal files and keep the exclude block in step with them."""
    offset = _offset(project_root)
    prefix = "" if offset == "." else offset + "/"
    # Strict: a record named unreadable earlier in this command reads as no state, and
    # acting on that would rewrite the exclude block before the state write refuses (#6938).
    path = state_path(project_root)
    data = (load_state(path)[0] if path is not None else {}).get("receipt")
    roots = dict(data.get("roots", {})) if isinstance(data, dict) else {}
    identity = _root_identity(project_root)
    recorded = _recorded_offset(project_root, roots, identity)
    # Replace only this project's entries; one that swapped folders with it is re-homed.
    from apm_cli.install.overlay_rehome import receipt_payload, rehome_displaced

    orphans = data.get("orphans") if isinstance(data, dict) else None
    previous, roots, orphans = rehome_displaced(
        project_root,
        _receipt_files(project_root),
        roots,
        identity,
        recorded,
        offset,
        orphans,
        writing=bool(files),
    )
    merged, payload = receipt_payload(
        project_root, files, previous, roots, identity, recorded, offset, prefix, orphans
    )
    # The ignore block first: a receipt is never published beside personal files git
    # could stage; if the exclude write fails, nothing is published (FERjR).
    sync_exclude(project_root, files, rows=merged)
    return _write_state(project_root, "receipt", payload)


@contextmanager
def exclude_kept_on_failure(project_root: Path):
    """Restore .git/info/exclude byte for byte when the state write in the block fails.

    Law C (#6982): a retirement whose receipt cannot be saved leaves the exclude block
    as it was. Only a shrinking receipt uses this: its old lines name files already
    retired, so restoring them never exposes a personal file to git.
    """
    located = exclude_target(project_root)
    before = exclude_bytes(located[0]) if located is not None and located[0].is_file() else None
    try:
        yield
    except (OSError, OverlayStateUnreadable):
        if located is not None and before is not None and exclude_bytes(located[0]) != before:
            from apm_cli.utils.atomic_io import atomic_write_text

            text = before.decode("utf-8", "surrogateescape")
            atomic_write_text(
                located[0], text, normalize_line_endings=False, errors="surrogateescape"
            )
        raise


def retire_personal(
    project_root: Path, keep: Iterable[str], *, settled: bool = False
) -> RetireResult:
    """Remove personal files no longer wanted: only bytes APM recorded writing.

    A missing file leaves the receipt; an edited one is kept, named once and stays
    excluded. Emptied folders are pruned up to the root. A lock-recorded path is the
    team's: it leaves the receipt; a git-tracked one (force-added) keeps its claim
    (#6886). Neither is deleted. Nothing behind a link is read or deleted, nor anything
    when git cannot say what it tracks or the exclude block cannot be saved (FXQej): a
    personal failure never half-applies. *settled* (a committed command that exits 0):
    a receipt the state folder refuses is returned as ``unsaved`` and the exclude block
    keeps only the surviving entries, so the next run has nothing left to change (#7029);
    otherwise the block is restored byte for byte (Law C, a refused command).
    """
    from apm_cli.install.overlay_withhold import establish_exclude

    project_root = Path(os.path.realpath(project_root))  # once: a later swap is refused
    receipt = load_receipt(project_root)
    wanted = set(keep)
    held = tuple(sorted(name for name in receipt if name not in wanted))
    try:
        locked = lock_claimed(project_root, receipt, strict=True)
        tracked = tracked_paths(project_root, receipt) | locked
    except TrackingUnknownError as unknown:  # git cannot say what it tracks: delete nothing
        return RetireResult((), (), held, f"git could not say whether it is tracked ({unknown})")
    except LockUnreadableError as unknown:  # the lock cannot be read: delete nothing
        return RetireResult((), (), held, str(unknown), lock=True)
    if held and (refused := establish_exclude(project_root, remember=False)) is not None:
        return RetireResult((), (), held, refused)
    remaining: dict[str, ReceiptEntry] = {}
    deleted: list[str] = []
    edited: list[str] = []
    moved: list[str] = []
    denied: list[str] = []
    from apm_cli.install.overlay_rehome import keep_orphaned

    wanted |= keep_orphaned(project_root, set(receipt) - wanted - tracked)
    for name, entry in sorted(receipt.items()):
        if name in tracked:
            if name not in locked:  # force-added: the claim stays, so it is never an orphan
                remaining[name] = entry
            continue
        if name in wanted:
            remaining[name] = entry
            continue
        path = project_root / name
        if not contained_file(project_root, name):
            edited.append(name)
            remaining[name] = entry
            continue
        # Hashed and deleted inside the folder held from the root down (C3e, C3f).
        outcome = retire_file(project_root, name, entry.sha256)
        if outcome == "missing":
            continue
        if outcome != "deleted":
            {"edited": edited, "denied": denied}.get(outcome, moved).append(name)
            remaining[name] = entry
            continue
        deleted.append(name)
        prune_empty_parents(project_root, path.parent)
    unsaved = None
    if settled:  # no refusal: the deleted files' lines go, every survivor's line stays
        try:
            save_receipt(project_root, remaining)
        except OSError as error:
            unsaved = error
    else:
        with exclude_kept_on_failure(project_root):  # Law C: a failed save keeps the block
            save_receipt(project_root, remaining)
    return RetireResult(
        tuple(deleted),
        tuple(edited),
        kept_moved=tuple(moved),
        kept_denied=tuple(denied),
        unsaved=unsaved,
    )


def live_owners(lockfile) -> set[str]:
    """Every package *lockfile* still installs, in each spelling a receipt owner uses."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    if lockfile is None:
        return {"."}
    ledger = DeploymentLedgerCodec.from_lockfile(lockfile)
    alive = {".", *(o for r in ledger.records.values() for o in r.owners)}
    for key, dep in lockfile.dependencies.items():
        alive |= {
            n for n in (key, getattr(dep, "repo_url", None), getattr(dep, "local_path", None)) if n
        }
    return alive


def committed_live_owners(project_root: Path) -> set[str]:
    """:func:`live_owners` of the lockfile on disk (the committed one after a run)."""
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        return live_owners(LockFile.read(get_lockfile_path(project_root)))
    except Exception:
        return {"."}


def _lock_roots(project_root: Path) -> frozenset[str]:
    """Top-level project folders holding a file apm.lock.yaml records."""
    return frozenset(path.split("/", 1)[0] for path in lock_claims(project_root))


def _receipt_roots(project_root: Path) -> frozenset[str]:
    """Top-level project folders holding a file this installation's deployment receipts
    prove APM wrote, its bytes unchanged (the proof a lost lock leaves behind)."""
    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.utils.content_hash import compute_file_hash

    try:
        evidence = DeploymentEvidence.collect(
            project_root,
            user_scope=False,
            lockfile=None,
            lockfile_root=project_root,
            diagnostics=None,
            kept=(),
        )
    except Exception:  # unreadable receipts prove nothing
        return frozenset()
    base = project_root.resolve()
    roots: set[str] = set()
    for physical, digest in evidence.receipted_hashes().items():
        path = Path(physical)
        try:
            relative = path.relative_to(base)
            if relative.parts and path.is_file() and compute_file_hash(path) == digest:
                roots.add(relative.parts[0])
        except (ValueError, OSError):
            continue
    return frozenset(roots)


def promoted_harness(project_root: Path, path: str, team: Iterable[str]) -> str | None:
    """The team harness a promoted personal *path* belonged to: its receipt's consumer
    (kept until the install commits), else the ``apm targets add`` stash."""
    current = set(team)
    entry = load_receipt(project_root).get(path)
    if entry is not None and entry.consumers & current:
        return sorted(entry.consumers & current)[0]
    section = _read_state(project_root).get("promoted") or {}
    stashed = (section.get("files") or {}).get(path) if isinstance(section, dict) else None
    harness = stashed.get("harness") if isinstance(stashed, dict) else None
    return harness if harness in current else None


def name_shared_exclusion(ctx, added: list[str]) -> None:
    """Linked worktrees share one exclude file, so a newly excluded personal path is
    ignored in every other worktree too (#6608 FDbE3): never silent, one [!] line."""
    if not added or not getattr(ctx, "logger", None):
        return
    done = git_run(ctx.project_root, "worktree", "list", "--porcelain")
    if done is None or done.returncode != 0:
        return
    if done.stdout.decode("utf-8", "replace").count("worktree ") < 2:
        return
    verb = "is" if len(added) == 1 else "are"
    ctx.logger.warning(
        f"{', '.join(added)} {verb} also ignored in this repo's other worktrees "
        f"(they share {EXCLUDE_DISPLAY})."
    )
