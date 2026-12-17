"""Per-clone files of the personal harness overlay (#5955): git probes, the
overlay state file, the managed ``.git/info/exclude`` block and the personal
receipt with its retirement.

:mod:`apm_cli.install.harness_overlay` decides; this module keeps the files
those decisions are recorded in. The state file lives under the checkout's
own git dir through ``personal/store.py`` (its single owner); outside git
there is no state.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from apm_cli.install.overlay_exclude import BLOCK_END as BLOCK_END  # re-exported
from apm_cli.install.overlay_exclude import BLOCK_START as BLOCK_START  # re-exported
from apm_cli.install.overlay_exclude import (
    block_patterns,
    exclude_pattern,
    name_unmatched_blocks,
    render_exclude,
)
from apm_cli.install.overlay_state_file import (
    OverlayStateUnreadable,
    _read_state,
    _write_state,
    name_unreadable,
)
from apm_cli.install.overlay_withhold import exclude_bytes
from apm_cli.utils.pinned_delete import prune_empty_parents, retire_file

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
    """Every path ``git ls-files -z -- <wanted>`` lists, in argv-bounded batches.

    ``None`` outside any repository; raises :class:`TrackingUnknownError` when any
    batch fails, so a partial answer is never read as complete (FGRHM).
    """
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
    """The subset of project-relative *paths* git tracks (one batched call).

    Raises :class:`TrackingUnknownError` when git cannot answer: "unknown" is never
    "nothing tracked" (#6608 8eWO), so no caller deletes or adopts on a failure.
    """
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
    if checkout is None and _moved_worktree(project_root):
        from apm_cli.utils.paths import nearest_git_entry

        found = nearest_git_entry(Path(project_root).resolve()) or Path(project_root)
        raise OverlayStateUnreadable(found / ".git", _MOVED, remedy=_REPAIR)
    if checkout is None:
        return None
    try:
        return checkout_state_file(checkout, _STATE_NAME, create=create)
    except ProfileError as error:
        from apm_cli.core.git_checkout import checkout_state_file as state_file

        path = state_file(checkout.git_dir, _STATE_NAME, refuse_links=False)
        linked = next((p for p in (path.parent, path) if p.is_symlink()), path)
        raise OverlayStateUnreadable(linked, "a link, which APM never follows") from error


def read_saved_choice(project_root: Path) -> tuple[str, ...] | None:
    """The saved personal harnesses, ``()`` for a saved "none", or ``None`` when unset."""
    harnesses = _read_state(project_root).get("choice")
    if not isinstance(harnesses, list) or not all(isinstance(h, str) for h in harnesses):
        return None
    return tuple(dict.fromkeys(harnesses))


def _checkout(project_root: Path):
    """This checkout, walked once per command without git; ``None`` outside git or on a link."""
    from apm_cli.personal.store import ProfileError, find_checkout

    try:
        return find_checkout(project_root)
    except ProfileError:
        return None


_MOVED = "this worktree was moved without git, so its link to the repository is broken"
_REPAIR = "run 'git worktree repair' (or move it back and use 'git worktree move'), then rerun"


def _moved_worktree(project_root: Path) -> bool:
    """Whether *project_root* is a linked worktree moved without git: a checkout whose
    tracking is unknown, never "no git" (#6608 C3i S2). No exclude edit, no receipt."""
    from apm_cli.core.git_checkout import MovedWorktreeError
    from apm_cli.personal.store import ProfileError, find_checkout

    try:
        find_checkout(project_root)
    except ProfileError as exc:
        return isinstance(exc.__cause__, MovedWorktreeError)
    return False


def recognized_checkout(project_root: Path) -> bool:
    """Whether *project_root* is in a checkout with its own identity (not one moved
    without git): where git must be able to locate the exclude file."""
    return _checkout(project_root) is not None


def in_git_checkout(project_root: Path) -> bool:
    """Whether *project_root* is in a git checkout (read from ``.git``, no spawn); a
    worktree moved without git is one, its personal layer disabled by :func:`state_path`."""
    return _checkout(project_root) is not None or _moved_worktree(project_root)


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


def sync_exclude(project_root: Path, files: Iterable[str], located=None) -> Path | None:
    """Set this worktree's managed block to exactly *files*; ``None`` outside git.

    *files* are paths relative to *project_root*; they are written relative to
    the worktree root. The file is rewritten only when its bytes change.
    """
    located = located or exclude_target(project_root)  # a run's pre-write cover keeps one
    if located is None:
        return None
    exclude, worktree = located
    existing, updated, previous = _rendered_exclude(project_root, files, located)
    name_unmatched_blocks(existing, worktree, previous, EXCLUDE_DISPLAY)
    if updated != existing:
        from apm_cli.utils.atomic_io import atomic_write_text

        exclude.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(exclude, updated, normalize_line_endings=False, errors="surrogateescape")
    return exclude


def exclude_current(project_root: Path, files: Iterable[str]) -> bool:
    """Whether this worktree's block already holds exactly *files*: the check
    :func:`sync_exclude` makes before writing, read-only. A replay needs it (FWc55):
    present files with a removed block are stageable. ``True`` outside git."""
    located = exclude_target(project_root)
    if located is None:
        return True
    try:
        existing, updated, _previous = _rendered_exclude(project_root, files, located)
    except (OSError, ValueError):
        return False
    return updated == existing


def _rendered_exclude(project_root: Path, files: Iterable[str], located) -> tuple[str, str, list]:
    """The exclude file's text now, its text with this worktree's block set to *files*,
    and the worktree roots this checkout was saved under before a move."""
    exclude, worktree = located
    offset = project_root.resolve().relative_to(worktree).as_posix()
    # Every project in this worktree keeps its own lines in the one block, by
    # identity: another identity at this same folder (a reused inode) keeps its own.
    identity = _root_identity(project_root)
    others = [
        path
        for path, entry in _receipt_files(project_root).items()
        if not _owned_by(entry, identity, offset)
    ]
    rooted = sorted({*others, *(path if offset == "." else f"{offset}/{path}" for path in files)})
    try:  # no newline translation, no decode loss: foreign bytes keep every byte (FERjR)
        data = exclude_bytes(exclude)  # a linked info folder or file is refused (FN7M0)
        existing = data.decode("utf-8", errors="surrogateescape")
    except FileNotFoundError:
        existing = ""
    previous = _moved_worktrees(project_root, identity, worktree)
    return existing, render_exclude(existing, worktree, rooted, previous), previous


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
    kept_unknown: tuple[str, ...] = ()  # kept because git could not say what it tracks
    unknown: str = ""
    kept_moved: tuple[str, ...] = ()  # its folder changed between the check and the delete

    def unknown_lines(self) -> list[str]:
        """One kept line per file retirement kept for a reason other than an edit (#6608)."""
        from apm_cli.core.remediation import kept_note

        return [
            kept_note(path, f"git could not say whether it is tracked ({self.unknown})")
            for path in self.kept_unknown
        ] + [kept_note(path, "its folder changed while APM checked it") for path in self.kept_moved]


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
    try:
        pointer = (own / "commondir").read_text(encoding="utf-8")
        pointer = pointer.strip()
        common = (own / pointer).resolve() if pointer else own
    except OSError:
        common = own
    try:
        a, b = os.stat(own), os.stat(common)
    except OSError:
        return []
    return [[a.st_dev, a.st_ino], [b.st_dev, b.st_ino]]


def file_digest(path: Path) -> str | None:
    """sha256 of a regular file, or ``None`` when it is absent or not a regular file."""
    if path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()  # sealed-source-exempt: a deployed output, not a package source
    return hashlib.sha256(data).hexdigest()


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
    locked = lock_claims(project_root)  # a lock claim always wins: never personal
    candidates = sorted(
        name
        for name, entry in receipt.items()
        if name not in locked
        and exclude_pattern(name if offset == "." else f"{offset}/{name}") in listed
        and contained_file(project_root, name)
        and _bytes_held(project_root / name, entry)
    )
    return _effectively_ignored(project_root, candidates)


def _effectively_ignored(project_root: Path, candidates: list[str]) -> frozenset[str]:
    """The *candidates* git itself ignores (#6608 _heD): an exclude line is not proof, as
    a ``.gitignore`` negation or a force-added (tracked) path keeps it while git stages
    the file. Any failure counts none."""
    rules = ignore_rules(project_root, candidates) or {}
    return frozenset(name for name in candidates if not stageable_rule(rules.get(name)))


def stageable_rule(rule: tuple[str, str, str] | None) -> bool:
    """Whether git would stage a path whose last matching ignore *rule* this is."""
    return rule is None or not rule[2] or rule[2].startswith("!")


def ignore_rules(project_root: Path, candidates: list[str]) -> dict | None:
    """Git's last matching ignore rule ``(source, line, pattern)`` for each candidate,
    empty fields when none matches or git tracks it; ``None`` when git cannot say.
    One batched ``check-ignore`` per invocation and candidate set (#6608 _heD, C3d)."""
    if not candidates:
        return {}
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("overlay-check-ignore")
    key = (os.fspath(project_root), tuple(candidates))
    if memo is not None and key in memo:
        return memo[key]
    # The paths go through stdin, NUL-separated: no command-line limit (Windows argv).
    stdin = b"".join(name.encode("utf-8") + b"\0" for name in candidates)
    done = git_run(project_root, "check-ignore", "--stdin", "-z", "-v", "-n", stdin=stdin)
    found: dict | None = None  # unknown: the checks report the files
    if done is not None and done.returncode in (0, 1):
        fields = done.stdout.decode("utf-8", errors="replace").split("\0")
        found = {fields[i + 3]: tuple(fields[i : i + 3]) for i in range(0, len(fields) - 3, 4)}
    if memo is not None:
        memo[key] = found
    return found


def _bytes_held(path: Path, entry: ReceiptEntry) -> bool:
    """Whether *path* still holds *entry*'s bytes: an aged, unchanged stat token, else a hash."""
    from apm_cli.utils.stat_token import stamp_of, trusted

    try:
        status = os.lstat(path)
    except OSError:
        return False
    if trusted(entry.stamp, entry.verified_at) and stamp_of(status) == tuple(entry.stamp):
        return True
    return file_digest(path) == entry.sha256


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


def promoted_claims(project_root: Path, team: Iterable[str]) -> dict[str, tuple]:
    """The stashed claims of the team harnesses *team*; prune those it no longer holds."""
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
        _write_state(project_root, "promoted", {"files": held})
    return {path: (e.get("owner"), e.get("digest"), (), 0) for path, e in held.items()}


def contained_file(project_root: Path, relative: str) -> bool:
    """Whether *relative* stays inside the project with no linked folder or file on the way."""
    from apm_cli.utils.path_security import has_symlink_component

    path = project_root / relative
    return not has_symlink_component(project_root, path) and not path.is_symlink()


def lock_locators(project_root: Path) -> tuple:
    """The locator of every deployment apm.lock.yaml records (path and harness)."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        lock = LockFile.read(get_lockfile_path(project_root))
    except Exception:
        return ()
    if lock is None:
        return ()
    ledger = DeploymentLedgerCodec.from_lockfile(lock)
    return tuple(record.locator for record in ledger.records.values())


def lock_owners(project_root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """The registry harnesses apm.lock.yaml's records name (aliases canonical), and the
    top-level roots of records that name none (an older lock's shared-root paths)."""
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.integration.targets import KNOWN_TARGETS

    locators = lock_locators(project_root)
    owners = {canonical_target_token(loc.target) for loc in locators} & set(KNOWN_TARGETS)
    legacy = {loc.value.split("/", 1)[0] for loc in locators if loc.target == UNATTRIBUTED_TARGET}
    return frozenset(owners), frozenset(legacy)


def lock_claims(project_root: Path) -> frozenset[str]:
    """Every path apm.lock.yaml records: the team's files, whichever harness wrote them."""
    return frozenset(locator.value for locator in lock_locators(project_root))


def personal_entries(project_root: Path, produced: Mapping[str, ReceiptEntry]) -> dict:
    """*produced* without the team's paths (git-tracked or recorded in the lock, e.g. a
    shared .agents/skills root) or one a link reaches: those are never personal."""
    tracked = tracked_or_all(project_root, produced) | lock_claims(project_root)
    return {
        path: entry
        for path, entry in produced.items()
        if path not in tracked and contained_file(project_root, path)
    }


def load_receipt(project_root: Path) -> dict[str, ReceiptEntry]:
    """The personal files APM wrote in this project, by project-relative path.

    A receipt recorded for another directory (a new project at a moved
    clone's old path) is ignored, so it can never delete that project's files.
    """
    data = _read_state(project_root).get("receipt")
    if not isinstance(data, dict):
        return {}  # no receipt: no identity to prove, so no second checkout walk
    try:
        # By identity, not path: a moved clone keeps its receipt, while a new project
        # at a moved one's old path never inherits it, and two projects that swap
        # folders each keep their own (#6608).
        identity = _root_identity(project_root)
        recorded = _recorded_offset(project_root, data["roots"], identity)
        if recorded is None:
            return {}
        return {
            _entry_name(path, entry): ReceiptEntry(
                str(entry["harness"]),
                str(entry["sha256"]),
                str(entry.get("owner", "")),
                tuple(str(name) for name in entry.get("shared", ())),
                tuple(int(part) for part in entry.get("stamp", ())),
                int(entry.get("verified_at", 0)),
            )
            for path, entry in data["files"].items()
            if _owned_by(entry, identity, recorded)
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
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


_WARNED_FOREIGN: set[str] = set()


def _warn_foreign_receipt(project_root: Path) -> None:
    """Fail closed: a receipt recorded at this folder's inode by another project (a
    reused inode, another worktree) is never applied; nothing it lists is retired."""
    key = project_root.resolve().as_posix()
    if key in _WARNED_FOREIGN:
        return
    _WARNED_FOREIGN.add(key)
    from apm_cli.utils.console import _rich_warning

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


@contextmanager
def personal_state_restored(project_root: Path) -> Iterator[None]:
    """This checkout's personal state (its overlay state file and exclude file) restored
    byte-for-byte when the work inside fails, so a half-applied promotion never lands
    alone (#6608 FSN2O). A linked file is never written through: it was refused."""
    located = exclude_target(project_root)
    try:
        state = state_path(project_root)
    except OverlayStateUnreadable:  # a linked record is refused, never restored through
        state = None
    files = [p for p in (state, located and located[0]) if p]
    before: dict[Path, bytes | None] = {}
    for path in (p for p in files if not p.is_symlink() and not _linked_parent(p)):
        if path.exists() and not path.is_file():
            continue  # a FIFO or folder there is never ours to restore or remove
        data = path.read_bytes() if path.is_file() else None  # sealed-source-exempt: own state
        before[path] = data
    try:
        yield
    except BaseException:
        for path, data in before.items():
            if _linked_parent(path):
                continue  # linked since the snapshot: never written through
            if data is None:
                path.unlink(missing_ok=True)
                continue
            _restore(path, data)
        raise


def _linked_parent(path: Path) -> bool:
    """Whether *path*'s folder is a link (or cannot be examined): never written into."""
    from apm_cli.utils.path_security import is_link_stat

    try:
        return is_link_stat(os.lstat(path.parent))
    except OSError:
        return True


def _restore(path: Path, data: bytes) -> None:
    """Put *data* at *path* through an unpredictable, exclusively created sibling
    (mkstemp: O_CREAT|O_EXCL, never an existing name or link), then replace (FWc5e)."""
    import tempfile

    handle, staged = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".restore", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        os.replace(staged, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(staged)
        raise


def _moved_worktrees(project_root: Path, identity: list, worktree: Path) -> list[Path]:
    """The worktree roots this checkout's own receipt was saved under before a move:
    a recorded root whose identity is this checkout's live one (FQ6YE). A copy or a
    second clone has another identity, so the original's block is never taken."""
    data = _read_state(project_root).get("receipt")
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


def _receipt_files(project_root: Path) -> dict:
    """Every project's receipt entries in this checkout, by worktree-relative path."""
    data = _read_state(project_root).get("receipt")
    files = data.get("files") if isinstance(data, dict) else None
    return files if isinstance(files, dict) else {}


def _settled_token(entry: ReceiptEntry, recorded: object, *, refresh: bool) -> ReceiptEntry:
    """*entry* keeping the verification time already recorded for the same digest and
    stat token, so a converged install writes nothing (I2). With *refresh* (the receipt
    is written anyway) a racy recorded time gives way to this run's aged one."""
    from dataclasses import replace

    from apm_cli.utils.stat_token import trusted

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
    upgrade = refresh and not trusted(stamp, earlier) and trusted(stamp, entry.verified_at)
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
    data = _read_state(project_root).get("receipt")
    roots = dict(data.get("roots", {})) if isinstance(data, dict) else {}
    identity = _root_identity(project_root)
    recorded = _recorded_offset(project_root, roots, identity)
    # Replace only this project's entries: another project's stay, even at this offset.
    previous = _receipt_files(project_root)
    merged = {
        path: entry
        for path, entry in previous.items()
        if not _owned_by(entry, identity, offset if recorded is None else recorded)
    }
    unchanged = merged.copy()
    for name, entry in files.items():
        unchanged[prefix + name] = _receipt_row(
            _settled_token(entry, previous.get(prefix + name), refresh=False), offset, identity
        )
    refresh = unchanged != previous  # the receipt is written anyway: settle racy tokens
    for name, entry in files.items():
        entry = _settled_token(entry, previous.get(prefix + name), refresh=refresh)
        merged[prefix + name] = _receipt_row(entry, offset, identity)
    roots = {root: ident for root, ident in roots.items() if ident != identity}
    if files:
        # An empty receipt claims no root: another identity's root at this folder (a
        # reused inode) keeps its receipt, never overwritten by an empty save.
        roots[project_root.resolve().as_posix()] = identity
    live = {entry.get("project", ".") for entry in merged.values()}
    payload = {
        # A project whose receipt is empty leaves the map; the others keep theirs.
        "roots": {
            root: identity
            for root, identity in sorted(roots.items())
            if root == project_root.resolve().as_posix() or _root_offset(project_root, root) in live
        },
        "files": dict(sorted(merged.items())),
    }
    # The ignore block first: a receipt is never published beside personal files git
    # could stage; if the exclude write fails, nothing is published (FERjR).
    sync_exclude(project_root, files)
    return _write_state(project_root, "receipt", payload)


def retire_personal(project_root: Path, keep: Iterable[str]) -> RetireResult:
    """Remove personal files no longer wanted: only bytes APM recorded writing.

    A missing file just leaves the receipt. An edited file is kept, named once
    and stays excluded from git. Folders emptied by a removal are pruned up to
    the project root. A git-tracked or lock-recorded path is the team's: it
    leaves the receipt and is never deleted. A path reached through a linked folder is never read
    or deleted, so nothing outside the project is touched.
    """
    # Resolved once, before every check: the pinned open then refuses only a later swap.
    project_root = Path(os.path.realpath(project_root))
    receipt = load_receipt(project_root)
    wanted = set(keep)
    try:
        tracked = tracked_paths(project_root, receipt) | lock_claims(project_root)
    except TrackingUnknownError as unknown:  # git cannot say what it tracks: delete nothing
        held = tuple(sorted(name for name in receipt if name not in wanted))
        return RetireResult((), (), held, str(unknown))
    remaining: dict[str, ReceiptEntry] = {}
    deleted: list[str] = []
    edited: list[str] = []
    moved: list[str] = []
    for name, entry in sorted(receipt.items()):
        if name in tracked:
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
            (edited if outcome == "edited" else moved).append(name)
            remaining[name] = entry
            continue
        deleted.append(name)
        prune_empty_parents(project_root, path.parent)
    save_receipt(project_root, remaining)
    return RetireResult(tuple(deleted), tuple(edited), kept_moved=tuple(moved))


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


def retire_uninstalled(project_root: Path, lockfile) -> list[str]:
    """Retire the personal files of packages *lockfile* no longer installs (uninstall
    removes what install deployed, personal outputs included); returns one kept
    note per edited file left in place."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.core.scope import is_user_scope_root

    if is_user_scope_root(project_root):
        return []  # user scope selects no personal harness, so it holds no receipt
    alive = live_owners(lockfile)
    receipt = load_receipt(project_root)
    keep = {path for path, entry in receipt.items() if not entry.owner or entry.owner in alive}
    if keep == set(receipt):
        return []
    result = retire_personal(project_root, keep)
    return [
        kept_note(
            f"your edited personal file {path}",
            "APM did not write its bytes",
            "Delete it yourself if you no longer need it.",
        )
        for path in result.kept_edited
    ] + result.unknown_lines()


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
