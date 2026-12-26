"""Whether a journaled path still holds only what APM put there (#4863, #5087).

Read by :func:`apm_cli.install.deploy_snapshot._decide` before replay restores
a unit: nothing, its prior state, the bytes APM sealed, or a write APM began
and never sealed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import stat
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.install.deploy_state import ABSENT as _ABSENT
from apm_cli.install.deploy_state import ensure_listable as _ensure_listable
from apm_cli.install.deploy_state import entry_matches_expected as _entry_matches_expected
from apm_cli.install.deploy_state import interrupted_staging as _interrupted_staging
from apm_cli.install.deploy_state import path_state as _state
from apm_cli.install.deploy_undo import drop_undo as drop_undo  # re-exported
from apm_cli.install.deploy_undo import run_undo as run_undo  # re-exported
from apm_cli.utils.path_security import PathTraversalError, unlink_in, user_link_policy_active

if TYPE_CHECKING:
    from apm_cli.install.deploy_snapshot import _Replay


def _holds_apm_state(unit: _Replay) -> bool:
    """Whether the path holds only what APM put there (see :func:`_decide`)."""
    _ensure_listable(unit.path)
    current = _state(unit.path)
    whole = unit.events.get("")
    sealed = whole[2] if isinstance(whole, tuple) else whole
    if current in (_ABSENT, unit.prior, sealed):
        return True
    if isinstance(whole, tuple):
        was_dir = "dir" in unit.prior or (isinstance(sealed, dict) and "dir" in sealed)
        if whole[1] == _ABSENT_EXPECTED and "dir" in current and was_dir:
            # A removal of a directory killed partway leaves part of the tree (#5087).
            return _dir_holds_apm_state(unit, current, sealed)
        if not _matches_expected(current, whole[1]):
            return False
        if "dir" not in current or whole[1] is None:
            return True
    if "dir" not in current:
        return False
    return _dir_holds_apm_state(unit, current, sealed)


_ABSENT_EXPECTED = "absent"


def _matches_expected(current: dict[str, Any], expected: str | None) -> bool:
    """A write APM began and never sealed left *current* (``None``: cannot tell)."""
    if expected is None:
        return True
    if expected == "dir":
        return "dir" in current
    return current.get("file") == expected


def _dir_holds_apm_state(unit: _Replay, current: Mapping[str, Any], whole: Any) -> bool:
    """The directory's own mode and every entry below it are prior or APM's."""
    prior = unit.prior.get("dir", {})
    sealed = whole.get("dir", {}) if isinstance(whole, dict) else {}
    modes = {unit.prior.get("mode"), whole.get("mode") if isinstance(whole, dict) else None}
    if modes != {None} and current.get("mode") not in modes:
        return False
    entries: Mapping[str, str] = current["dir"]
    known = {*prior, *sealed, *unit.events}
    accounted, unknown = _interrupted_staging(unit.events, entries, known, unit.path), set()
    for rel, fingerprint in entries.items():
        event = unit.events.get(rel)
        pending = isinstance(event, tuple)
        if fingerprint in (prior.get(rel), sealed.get(rel), event[2] if pending else event) or (
            pending and _entry_matches_expected(fingerprint, event[1])
        ):
            accounted.add(rel)
        elif rel not in prior and rel not in sealed and event is None:
            unknown.add(rel)
    # A directory with no evidence of its own is APM's when APM wrote below it.
    for rel in sorted(unknown, key=len, reverse=True):
        if entries[rel].startswith("dir:") and any(a.startswith(f"{rel}/") for a in accounted):
            accounted.add(rel)
    return accounted == set(entries)


# -- Units reached through a -g user link (#5578) ----------------------------
# A -g write through a config link the user owns journals the link (kind
# "symlink") and then its target, which may lie outside HOME and APM home. The
# target is persisted relative to that link (base "link", "link" holding the
# link's recorded text), so replay restores it only through the same link.


_REPOINTED = (
    "a link on this path now points elsewhere than at the interrupted install; "
    "point it back, or remove the kept journal"
)


class LinkRepointed(PathTraversalError):
    """A journaled path now resolves through a link pointing elsewhere: never followed."""


class LinkSettled(Exception):
    """A journaled link still reads as recorded: replay has nothing to restore there."""


def _direct_relative(path: Path, apm_home: Path, root: Path) -> tuple[str, str] | None:
    for base, directory in (("apm_home", apm_home), ("root", root)):
        for candidate, anchor in (
            (Path(path), Path(directory)),
            (Path(os.path.realpath(path)), Path(os.path.realpath(directory))),
        ):
            try:
                return base, candidate.relative_to(anchor).as_posix()
            except ValueError:
                continue
    return None


def _reaching_link(units: Iterable[Any], path: Path, apm_home: Path, root: Path):
    """``(link rel under the root, link unit)`` of a journaled link whose target is *path*."""
    real = os.path.realpath(path)
    for unit in units:
        if unit.kind != "symlink" or os.path.realpath(unit.path) != real:
            continue
        direct = _direct_relative(unit.path, apm_home, root)  # never recursive (#5648 CI)
        if direct is not None and direct[0] == "root":
            return direct[1], unit
    return None


def journal_relative(
    path: Path, apm_home: Path, root: Path, links: Sequence[Any]
) -> tuple[str, str]:
    """``(base, path)``: relative to the journaled link reaching *path*, else under APM home or
    the root.

    A -g write through a user's config link journals the link, then its target:
    the target is keyed by that link (replay restores it only through the same
    link) even when it also lies below the root, where no ledger row vouches for
    a dotfiles path. A path reached by no journaled link and under neither base
    is kept absolute, and replay refuses it. *links* are the journal's symlink
    units only (kept as recorded), so an install with none scans nothing (O(1)).
    """
    via = (
        _reaching_link(links, path, apm_home, root) if links and not os.path.islink(path) else None
    )
    if via:
        return "link", via[0]
    direct = _direct_relative(path, apm_home, root)
    return direct if direct is not None else ("root", str(path))


def unit_link(units: Iterable[Any], unit: Any, base: str, apm_home: Path, root: Path):
    """The ``link`` field of a unit's line: its own link text, or the link it is reached by."""
    if base != "link":
        return unit.link
    via = _reaching_link(units, unit.path, apm_home, root)
    return via[1].link if via else None


def link_unit_target(line: Mapping[str, Any], root: Path, inside: Callable[[Any, Path], Path]):
    """The file a ``base: link`` unit restores: the target of the same link, still the user's.

    The link must sit where it was, read exactly as journaled, have no linked
    parent below the root, and remain one ``-g`` writes through (the user owns
    it, its hops and its target, and it reaches no APM or package tree).
    """
    from apm_cli.utils.path_security import PathTraversalError, has_symlink_component

    link = link_inside(inside)(line.get("path"), root)
    recorded = line.get("link")
    if (
        line.get("ancestors")
        or not isinstance(recorded, str)
        or has_symlink_component(root, link.parent)
        or not link.is_symlink()
        or os.readlink(link) != recorded
    ):
        raise PathTraversalError("a journaled link changed since the interrupted install")
    target = _journaled_link_target(link)
    if target is None:
        raise PathTraversalError("a journaled link is no longer one -g writes through")
    if str(target) != line.get("resolved"):  # a hop swapped since: never followed
        raise LinkRepointed(_REPOINTED)
    return target


def _journaled_link_target(link: Path) -> Path | None:
    """The file *link* reaches as owned_link_target judges it, bound to its directory
    where the platform can hold one; ``None`` when it is no longer followed."""
    from apm_cli.utils.path_security import owned_link_target, publish_sites_supported

    if not publish_sites_supported():
        return owned_link_target(link)
    from apm_cli.utils.atomic_io import borrowed_link_site

    try:
        with borrowed_link_site(link, followed=False) as site:
            return site.target
    except OSError:
        return None


def journaled_link(
    line: Mapping[str, Any], root: Path, inside: Callable[[Any, Path], Path]
) -> Path | None:
    """The link a ``base: link`` unit was written through, else ``None``."""
    from apm_cli.utils.path_security import publish_sites_supported

    if line.get("base") != "link" or not publish_sites_supported():
        return None
    return link_inside(inside)(line.get("path"), root)


def apply_through_link(unit: Any, data: bytes) -> None:
    """Put a ``base: link`` unit's journaled bytes back through its link (#5578).

    The link is judged again and the bytes are published in the directory that
    verdict judged, only while it is still the target the journal resolved;
    the bytes must re-hash as journaled. Anything else raises ``OSError``.
    """
    from apm_cli.install.journal_modes import for_destination
    from apm_cli.utils.atomic_io import borrowed_link_site, publish_bytes_at_site
    from apm_cli.utils.content_hash import content_hash_of_bytes

    if unit.kind != "file" or not isinstance(unit.mode, int):
        raise OSError("a journaled link restores only a regular file")
    if {"": content_hash_of_bytes(data)} != unit.expected:
        raise OSError("restored bytes do not re-hash to the recorded hash")
    with borrowed_link_site(unit.link, followed=False) as site:
        if site.target != unit.path:
            raise OSError(_REPOINTED)
        publish_bytes_at_site(site, data, for_destination(unit.path, unit.mode, unit.copy))


def read_no_follow(path: Path) -> bytes:
    """The bytes of regular file *path*, refusing a symbolic link."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)  # sealed-source-exempt: a copy in APM's own snapshot store
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return handle.read()


def link_inside(inside: Callable[[Any, Path], Path]) -> Callable[[Any, Path], Path]:
    """*inside* for a journaled link: its directory is contained, never its target.

    Containment resolves a path, and a link's target may lie outside the root
    (a dotfiles link): the link itself is the root path its directory names.
    """
    from apm_cli.utils.path_security import PathTraversalError

    def contained(rel: Any, root: Path) -> Path:
        if not isinstance(rel, str) or "/" not in rel:
            parent, name = root, rel
        else:
            head, name = rel.rsplit("/", 1)
            parent = inside(head, root)
        if not isinstance(name, str) or name in ("", ".", "..") or "\\" in name:
            raise PathTraversalError(f"journal path {rel!r} is not a canonical link path")
        return parent / name

    return contained


def link_unchanged(path: Path, line: Mapping[str, Any]) -> bool:
    """Whether the journaled link *path* still reads exactly as recorded."""
    recorded = line.get("link")
    return isinstance(recorded, str) and path.is_symlink() and os.readlink(path) == recorded


def link_fields(units: Iterable[Any], unit: Any, base: str, apm_home: Path, root: Path) -> dict:
    """A unit line's ``link`` field; a ``base: link`` line also records where it resolved."""
    fields: dict[str, Any] = {"link": unit_link(units, unit, base, apm_home, root)}
    # Only -g writes through links; any other unit replays against its lexical
    # place under the root (require_same_resolution), so it records nothing (perf).
    if base == "link" or (
        base == "root" and user_link_policy_active() and _through_link(unit.path, root)
    ):
        # Where the write landed through a link: replay restores there or nowhere.
        fields["resolved"] = os.path.realpath(unit.path)
    return fields


def _link_below(path: Path, root: Path) -> bool:
    """Whether a symlink lies on *path* below *root* (lstat; ancestors once per command).

    A link at or above *root* resolves the same for the unit and the root, so it
    cannot redirect the unit. A wrongly absent record fails closed: replay then
    requires the lexical place and keeps a re-pointed unit (require_same_resolution).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    try:
        rel = Path(os.path.abspath(path)).relative_to(os.path.abspath(root))
    except ValueError:
        return True  # not lexically under the root: let realpath decide
    if os.path.islink(path):
        return True
    memo = invocation_memo("deploy-link-ancestors")
    current = Path(os.path.abspath(root))
    for part in rel.parts[:-1]:
        current = current / part
        key = str(current)
        linked = memo.get(key) if memo is not None else None
        if linked is None:
            linked = os.path.islink(current)
            if memo is not None:
                memo[key] = linked
        if linked:
            return True
    return False


def _through_link(path: Path, root: Path) -> bool:
    from apm_cli.core.invocation_memo import invocation_memo

    if not _link_below(path, root):
        return False  # no link on the chain: lexical replay re-verifies it (0 realpath)
    direct = _direct_relative(path, root, root)
    if not direct:
        return False
    memo = invocation_memo("deploy-root-realpath")  # one realpath per root per command
    real_root = memo.get(str(root)) if memo is not None else None
    if real_root is None:
        real_root = os.path.realpath(root)
        if memo is not None:
            memo[str(root)] = real_root
    return os.path.realpath(path) != os.path.normpath(os.path.join(real_root, direct[1]))


def resolved_unit(unit: Any, root: Path | None) -> Any:
    """*unit* with where a ``-g`` write through a link below *root* lands (live rollback).

    Live rollback restores a unit only while it still resolves there, so a link
    re-pointed between the write and a failed install's rollback is never
    written through (#5648); units off a link record nothing (perf).
    """
    from dataclasses import replace

    if root is None or not user_link_policy_active():
        return unit
    # A unit outside the deploy root (a relocated harness root, #7229) always records
    # where it lands, so rollback never acts through a folder changed since the write.
    if Path(unit.path).is_relative_to(root) and not _through_link(unit.path, root):
        return unit
    return replace(unit, resolved=os.path.realpath(unit.path))


def repointed(unit: Any) -> str | None:
    """The kept reason when *unit* no longer resolves where it was written, else ``None``."""
    recorded = getattr(unit, "resolved", None)
    if recorded is not None and os.path.realpath(unit.path) != recorded:
        return f"kept: {_REPOINTED}"
    return None


def vacated_ancestors(units: Iterable[Any], crosses_link: Callable[[Path], bool]) -> list:
    """Directories rollback created that it may remove: none of a re-pointed unit's."""
    return [
        a
        for unit in units
        if not repointed(unit)
        for a in unit.absent_ancestors
        if not crosses_link(a)
    ]


def require_same_resolution(line: Mapping[str, Any], path: Path, root: Path) -> None:
    """A deploy-root unit must resolve where it did at the write (#5648, RT-HK TOCTOU).

    A unit written through a -g user link recorded its resolved file; any other
    resolves lexically under the root. A link re-pointed since is never followed.
    """

    if line.get("kind") == "symlink":
        return
    recorded = line.get("resolved")
    if recorded is None:
        recorded = os.path.normpath(os.path.join(os.path.realpath(root), str(line.get("path"))))
    if os.path.realpath(path) != recorded:
        raise LinkRepointed(_REPOINTED)


def unvouched_link_reason(path: Path, metadata: bool) -> str:
    """Why a journaled link replay cannot settle is kept: re-pointed, or not vouched for."""
    if not metadata and path.is_symlink():  # the same link, now pointing elsewhere (I9)
        return _REPOINTED
    return "the deployment ledger cannot vouch for a symbolic link"


def settle_link(path: Path, line: Mapping[str, Any], metadata: bool) -> None:
    """Raise :class:`LinkSettled` when a journaled deploy-root link still reads as recorded."""
    if not metadata and link_unchanged(path, line):
        raise LinkSettled


def lock_stat(workspace: Any) -> list[int] | None:
    """The lockfile's ``[dev, inode, size, mtime_ns, ctime_ns]``: one stat, no read (#6383).

    A commit replaces the file (a new inode), so replay can tell it changed. On
    POSIX ``utime`` cannot set ctime, so an in-place rewrite that keeps size,
    mtime and inode still changes the signature. On Windows ``st_ctime_ns`` is
    the creation time, so such a rewrite keeps it: there the journal also
    records the lockfile's digest (:func:`opened_lock`).
    """
    from apm_cli.deps.lockfile import get_lockfile_path

    try:
        found = os.stat(get_lockfile_path(Path(workspace)))
    except (OSError, TypeError, ValueError):
        return None
    return [found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns]


# Windows reports a file's creation time as st_ctime_ns, not the time it last changed.
_CTIME_IS_CREATION = os.name == "nt"


def opened_lock(workspace: Any, *, ctime_is_creation: bool = _CTIME_IS_CREATION) -> dict:
    """The header fields by which replay knows the lockfile a deploy journal opened with.

    Its stat signature (:func:`lock_stat`); where ctime is the creation time that
    signature survives a same-size in-place rewrite with its mtime set back, so there
    the sha256 of its bytes too: one hash per journal, only on that platform. An
    unreadable lockfile records an empty digest, which never settles as unchanged.
    """
    fields: dict[str, Any] = {"lock_stat": lock_stat(workspace)}
    if ctime_is_creation:
        try:
            fields["lock_digest"] = lock_digest(workspace)
        except LockUnknown:
            fields["lock_digest"] = ""
    return fields


class LockUnknown(Exception):
    """The lockfile cannot be shown to be the one a journal opened with or committed."""


class LedgerUnavailable(Exception):
    """The deployment ledger exists but cannot be read; replay proves nothing."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(reason)
        self.issue = (str(path), reason)


MARK_KEYS = ("commit", "intent", "abort")
PRIOR_LOCK = "lock.prior"  # an aborted commit's copy of the lockfile it replaced


def lockfile_identity(text: str) -> str:
    """Identify a lockfile by content: other line endings keep the on-disk identity."""
    import yaml

    from apm_cli.deps.lockfile_container import parse_lockfile_text
    from apm_cli.utils.yaml_io import load_yaml_str

    try:
        try:  # Owner's memoized parse; refused or non-JSON-native text keeps the old identity.
            canonical = json.dumps(parse_lockfile_text(text), sort_keys=True)
        except Exception:
            canonical = json.dumps(load_yaml_str(text), sort_keys=True, default=str)
    except (yaml.YAMLError, ValueError, TypeError, RecursionError):
        canonical = text.replace("\r\n", "\n")
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_lockfile(path: Path, workspace: Path) -> bool:
    """Whether *path* is the lockfile of *workspace*."""
    from apm_cli.deps.lockfile import get_lockfile_path

    return os.path.abspath(path) == os.path.abspath(get_lockfile_path(Path(workspace)))


def lock_digest(workspace: Any) -> str | None:
    """sha256 of the exact bytes of *workspace*'s lockfile; ``None`` when there is none."""
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.deps.lockfile_regular import read_lockfile_bytes

    try:
        data = read_lockfile_bytes(get_lockfile_path(Path(workspace)))
    except FileNotFoundError:
        return None
    except (OSError, TypeError, ValueError) as exc:
        raise LockUnknown(f"the lockfile cannot be read: {exc}") from None
    return hashlib.sha256(data).hexdigest()


def take_mark(line: Mapping[str, Any], marks: dict[str, Any]) -> bool:
    """Keep a ``commit``, ``intent`` or ``abort`` line in *marks*; ``False`` for a write event."""
    for key in MARK_KEYS:
        if key in line:
            prior = line.get("prior")
            if not isinstance(line[key], str) or not isinstance(prior, str | None):
                raise ValueError(f"journal manifest holds a malformed {key} mark")
            marks[key] = dict(line) if key == "abort" else line[key]
            return True
    return False


def abort_line(intent: str | None, workspace: Path, prior: bytes | None) -> dict:
    """The ``abort`` line of a failed commit, written after the store's copy of *prior* (#6383).

    It names the lockfile the commit wrote (sha256 of its bytes) and the one it
    replaced (``prior``; ``None`` when there was none).
    """
    written = intent or lock_digest(workspace)
    digest = hashlib.sha256(prior).hexdigest() if prior is not None else None
    return {"abort": written, "prior": digest}


def aborted_commit(header: Mapping[str, Any], abort: Mapping[str, Any], store: Path):
    """``(put the lockfile back?, its prior bytes)`` of a rollback a kill cut short (#6383).

    The lockfile must be the one the failed commit wrote, or the one it replaced
    (already put back); anything else raises :class:`LockUnknown`.
    """

    recorded, prior = abort.get("prior"), None
    if recorded is not None:
        try:
            prior = read_no_follow(store / PRIOR_LOCK)
        except OSError as exc:
            raise LockUnknown(f"the journal copy of the lockfile is unreadable: {exc}") from None
        if hashlib.sha256(prior).hexdigest() != recorded:
            raise LockUnknown("the journal copy of the lockfile does not match its hash")
    now = lock_digest(header.get("workspace"))
    if now == abort["abort"]:
        return True, prior
    if now == recorded:
        return False, prior
    raise LockUnknown(
        "the lockfile is neither the one the interrupted install wrote nor the one it replaced"
    )


def put_back_lock(workspace: Any, prior: bytes | None) -> None:
    """Put the lockfile an aborted commit replaced back, byte for byte (or remove it)."""
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.deps.lockfile_write_authority import forget_lockfile_read, restore_lockfile_bytes

    path = get_lockfile_path(Path(workspace))
    if prior is not None:
        restore_lockfile_bytes(path, prior)
        return
    with contextlib.suppress(FileNotFoundError):
        unlink_in(None, path)
    forget_lockfile_read(path)


_SECOND = 1_000_000_000
_COARSE_WINDOW = 2 * _SECOND  # FAT and exFAT stamp mtime in 2-second steps


def _racy(now: list[int], opened: Any) -> bool:
    """Whether the lockfile may have changed without its signature moving (#6383).

    git's racy-index rule: a lockfile stamped as the journal opened, or later,
    is never trusted. A filesystem whose stamps are whole seconds (mtime and
    ctime both) truncates a later write to before the opening, so there any
    stamp within two seconds of it is racy too. Nanosecond stamps keep the
    strict rule.
    """
    if not isinstance(opened, int):
        return True
    mtime, ctime = now[3], now[4]
    if mtime % _SECOND == 0 and ctime % _SECOND == 0:
        return max(mtime, ctime) > opened - _COARSE_WINDOW
    return max(mtime, ctime) >= opened  # ctime too: a restored mtime cannot hide a rewrite


def settles(
    header: Mapping[str, Any],
    marks: Mapping[str, Any],
    committed: Callable[[], str | None],
    *,
    ctime_is_creation: bool = _CTIME_IS_CREATION,
) -> bool:
    """Whether a killed install's lockfile reached disk (#6383): settle, never roll back.

    ``True`` when the lockfile holds exactly the bytes the journal named before
    the write (``intent``) or after it (``commit``). ``False`` (roll back) only
    while the lockfile is exactly the one the journal opened with: its stat
    signature, and where ctime is the creation time its digest as well. Anything
    else raises :class:`LockUnknown`: replay then puts nothing back.
    """
    commit, intent = marks.get("commit"), marks.get("intent")
    if commit is not None or intent is not None:
        if lock_digest(header.get("workspace")) in {commit, intent} - {None}:
            return True
        if commit is not None and commit == committed():  # a commit named by identity
            return True
    if "lock_stat" not in header:
        return False  # a journal from before #6383: replay as it did
    now = lock_stat(header.get("workspace"))
    if now == header["lock_stat"]:
        if now is not None and _racy(now, header.get("opened_ns")):
            raise LockUnknown("the lockfile may have changed as the interrupted install began")
        if ctime_is_creation and "lock_digest" in header:
            if lock_digest(header.get("workspace")) != header["lock_digest"]:
                raise LockUnknown("the lockfile was rewritten in place after the install began")
        return False  # the lockfile the journal opened with: this install never committed
    raise LockUnknown(
        "the lockfile changed after the interrupted install began and is not the one it wrote"
    )


def ledger_hashes(apm_dir: Path, *prior: bytes | None) -> dict[str, str | None]:
    """Each deployed path the lockfile in *apm_dir* claims, mapped to its recorded hash.

    *prior*, when given, holds the bytes of the lockfile to read instead of the one
    on disk (``None``: no lockfile): the one a failed commit replaced (#6383).
    """
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.deps.lockfile_regular import decode_lockfile_bytes

    path = get_lockfile_path(apm_dir)
    try:
        if not prior:
            lockfile = LockFile.read(path)
        elif prior[0] is None:
            lockfile = None
        else:
            text = decode_lockfile_bytes(prior[0])
            lockfile = DeploymentLedgerCodec.adopt_lockfile_rows(LockFile.from_yaml(text), path)
    except Exception as exc:
        # Unreadable evidence is not "nothing claimed": replay keeps the journal.
        raise LedgerUnavailable(path, f"the lockfile cannot be read: {exc}") from None
    if lockfile is None:
        return {}
    ledger: dict[str, str | None] = dict.fromkeys(
        DeploymentLedgerCodec.legacy_deployed_file_claims(lockfile)
    )
    ledger.update(DeploymentLedgerCodec.deployed_file_hashes(lockfile))
    return ledger


def journal_vouched(rel: Any, kind: Any) -> bool:
    """A deploy-root unit no ledger claims that replay restores on journal-only integrity."""
    from apm_cli.install.local_bundle_pending import is_kept_sources_file

    return isinstance(rel, str) and is_kept_sources_file(rel, kind)


def unfinished_deploy(store_parent: Path, root: Path, workspace: Path) -> list[Path]:
    """The deploy journals for *root* a killed install left, whatever their marks.

    Only an install entry decides whether one settles or rolls back (#6383, #6649 G2):
    a reader never weighs commit evidence, so it never parses a lockfile. The caller
    asks whether each one's owner still runs.
    """
    from apm_cli.install import deploy_snapshot as journal
    from apm_cli.utils.path_security import entries_named, status_or_none

    try:  # only a missing folder holds no journal: an unlistable one is evidence (#6649)
        stores = entries_named(store_parent, journal._STORE_PREFIX)
    except OSError:
        return [store_parent]
    left: list[Path] = []
    for store in stores:
        # Replay's own filter (#6383): the stores replay would act on for this root.
        if store.is_symlink() or not store.is_dir():
            continue
        try:  # only a missing entry is absent: an unsearchable store stays evidence (#6649)
            retained = status_or_none(store / journal._RETAINED_MARKER) is not None
            journaled = status_or_none(store / journal._MANIFEST) is not None
        except OSError:
            left.append(store)
            continue
        if retained:
            continue
        if not journaled:
            continue  # an in-memory journal: replay reclaims it, nothing to stop for
        if journal._replays_for(store, root, workspace):
            left.append(store)
    return left


def restore_headline(issues: list[tuple[Path, str]]) -> str:
    """The headline over the paths a rollback left: their cause and one step (#7473).

    A path kept because a link on its way changed is not locked by a program, so it gets
    the kept-journal step rather than "close programs" advice.
    """
    from apm_cli.install.deploy_snapshot import RETAINED_COPIES_REASON

    retained = [path for path, why in issues if why == RETAINED_COPIES_REASON]
    left = [why for path, why in issues if path not in retained]
    if retained and left and all(why.startswith("kept: ") for why in left):
        from apm_cli.install.transaction_journal import kept_journal_remedy

        return (
            "Some deployed files were kept as they are: a symbolic link on their path stops "
            f"APM restoring them. {kept_journal_remedy(retained[0])}"
        )
    return (
        "Some deployed files could not be restored. Close programs using them, "
        "then copy them back from the retained pre-install copies before retrying."
    )


def report_deploy_restore(logger: Any, issues: list[tuple[Path, str]]) -> None:
    """Name each path a rollback could not restore and where its copies are kept."""
    if logger is None:
        return
    if not issues:
        logger.progress("Deployed files restored to their previous state.")
        return
    logger.warning(restore_headline(issues))
    for path, reason in issues:
        logger.warning(f"Deploy restore path {path}: {reason}")


_SETTLED = "replay-settled-commit"


def _settled_marker(apm_dir: Path) -> Path:
    """The marker a settled commit leaves until its install pass publishes (#7007):
    beside the deploy journals in APM_HOME, never in apm.yml, the lock or a receipt."""
    from apm_cli.core.scope import get_apm_home

    key = hashlib.sha256(os.path.realpath(apm_dir).encode("utf-8")).hexdigest()[:16]
    return get_apm_home() / "install-snapshots" / f"settled-{key}"


def _remember(settled: bool) -> None:
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_SETTLED)
    if memo is not None:
        memo["settled"] = settled


def note_settled_commit(apm_dir: Path) -> None:
    """Record that replay settled a committed journal for *apm_dir* (#7007), durably: a
    recovery run killed before its install pass publishes leaves the marker, so the
    next command still finishes the run. cost: one small synced write per settle."""
    from apm_cli.utils.atomic_io import atomic_write_text

    marker = _settled_marker(apm_dir)
    marker.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(marker, "settled\n")
    _remember(True)


def settle_commit_marker(header: Mapping) -> bool:
    """Persist a committed journal's settled marker BEFORE the journal goes (#7007), so a
    kill between the two still leaves a recovery record. A marker that cannot be written
    keeps the journal (False): the next command settles it again, and this command still
    finishes the run. cost: one small synced write per settle."""
    workspace = header.get("workspace")
    if not isinstance(workspace, str):
        return True
    try:
        note_settled_commit(Path(workspace))
    except OSError:
        _remember(True)
        return False
    return True


def recall_settled_commit(apm_dir: Path) -> None:
    """At a recovery entry: a marker left by an earlier settle means this command
    finishes that run too. cost: one lstat per command."""
    from apm_cli.utils.path_security import present

    if present(_settled_marker(apm_dir)):  # one that cannot be probed counts as present
        _remember(True)


def clear_settled_commit(apm_dir: Path) -> None:
    """Once this command's install pass has published its after-commit state, the
    settled run is finished: drop the marker. It runs after the lockfile committed, so a
    refused unlink (EACCES) keeps the marker rather than failing the command: the next
    command runs its install pass again, which converges. cost: one unlink when present."""
    if settled_commit_pending(apm_dir):
        with contextlib.suppress(OSError):
            unlink_in(None, _settled_marker(apm_dir))
        _remember(False)


def settled_commit_pending(apm_dir: Path) -> bool:
    """Whether a settled run for *apm_dir* is still owed its publish: the memo, or the
    durable marker itself when user code (a lifecycle script) forgot this command's memos
    (#7007). cost: one lstat when the memo says no."""
    from apm_cli.utils.path_security import present

    return settled_interrupted_commit() or present(_settled_marker(apm_dir))


def settled_interrupted_commit() -> bool:
    """Whether this command finishes a killed run whose lockfile had committed
    (#7007): its deployment stands, but its after-commit steps (the personal overlay
    receipt, served harnesses and revision note) never ran, so the command must run its
    install pass even when nothing else changed. cost: one memo read."""
    from apm_cli.core.invocation_memo import invocation_memo

    return bool((invocation_memo(_SETTLED) or {}).get("settled"))
