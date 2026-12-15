"""Whether a journaled path still holds only what APM put there (#4863, #5087).

Read by :func:`apm_cli.install.deploy_snapshot._decide` before replay restores
a unit: nothing, its prior state, the bytes APM sealed, or a write APM began
and never sealed.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.install.deploy_state import ABSENT as _ABSENT
from apm_cli.install.deploy_state import ensure_listable as _ensure_listable
from apm_cli.install.deploy_state import entry_matches_expected as _entry_matches_expected
from apm_cli.install.deploy_state import interrupted_staging as _interrupted_staging
from apm_cli.install.deploy_state import path_state as _state
from apm_cli.utils.path_security import PathTraversalError, user_link_policy_active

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
    from apm_cli.utils.path_security import (
        PathTraversalError,
        has_symlink_component,
        owned_link_target,
    )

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
    target = owned_link_target(link)
    if target is None:
        raise PathTraversalError("a journaled link is no longer one -g writes through")
    if str(target) != line.get("resolved"):  # a hop swapped since: never followed
        raise LinkRepointed(_REPOINTED)
    return target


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
    if not Path(unit.path).is_relative_to(root) or not _through_link(unit.path, root):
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
    mtime and inode still changes the signature. Windows residual: there
    ``st_ctime_ns`` is the creation time, so such a rewrite keeps it; the
    ledger vouching that follows (and the racy guard) still applies.
    """
    from apm_cli.deps.lockfile import get_lockfile_path

    try:
        found = os.stat(get_lockfile_path(Path(workspace)))
    except (OSError, TypeError, ValueError):
        return None
    return [found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, found.st_ctime_ns]


class LockUnknown(Exception):
    """The lockfile's signature matches, but it may have changed in the same instant."""


def committed_unmarked(
    header: Mapping[str, Any],
    units: Sequence[Any],
    root: Path,
    ledger: Mapping[str, str | None],
    committed: Callable[[], str | None],
) -> bool:
    """Whether a journal was killed after its lockfile reached disk, before naming it (#6383).

    The lockfile is written before the journal's commit mark. ``False`` (roll
    back) only while the lockfile is exactly the one the journal opened with.
    ``True`` (settle) when it changed and records, with its hash, the bytes now
    at every journaled deploy-root file it claims (and at least one): that
    lockfile committed this deployment. Anything else raises
    :class:`LockUnknown`: replay then puts nothing back.
    """
    if "lock_stat" not in header:
        return False  # a journal from before #6383: replay as it did
    now = lock_stat(header.get("workspace"))
    if now == header["lock_stat"]:
        opened = header.get("opened_ns")
        # Racy stat (git's racy-index rule): a lockfile written in the same tick
        # the journal opened may have changed without its signature moving.
        if now is not None and (not isinstance(opened, int) or now[3] >= opened):
            raise LockUnknown("the lockfile may have changed as the interrupted install began")
        return False  # the lockfile the journal opened with: this install never committed
    if committed() is not None and _vouches(units, root, ledger):
        return True
    raise LockUnknown(
        "the lockfile changed after the interrupted install began and does not record what it "
        "deployed"
    )


def _vouches(units: Sequence[Any], root: Path, ledger: Mapping[str, str | None]) -> bool:
    """The ledger records the bytes now at every journaled deploy-root file it claims (>= 1)."""
    from apm_cli.install.deploy_snapshot import _inside
    from apm_cli.install.deploy_state import tree_hashes
    from apm_cli.utils.content_hash import compute_file_hash
    from apm_cli.utils.path_security import has_symlink_component

    vouched = False
    for line in units:
        rel = line.get("path") if isinstance(line, dict) and line.get("base") == "root" else None
        claimed = {
            key: digest
            for key, digest in ledger.items()
            if isinstance(rel, str) and (key == rel or key.startswith(f"{rel}/")) and digest
        }
        if not claimed:
            continue
        try:
            path = _inside(rel, root)
        except PathTraversalError:
            return False
        if path.is_symlink() or has_symlink_component(root, path.parent):
            return False
        if path.is_dir():
            current = {f"{rel}/{name}": digest for name, digest in tree_hashes(path).items()}
        else:
            current = {rel: compute_file_hash(path)} if path.is_file() else {}
        if any(current.get(key) != digest for key, digest in claimed.items()):
            return False
        vouched = True
    return vouched


def unfinished_deploy(
    store_parent: Path,
    root: Path,
    workspace: Path,
    ledger: Callable[[], Mapping[str, str | None]],
    committed: Callable[[], str | None],
) -> bool:
    """Whether a killed install left a deploy journal for *root* its lockfile never committed.

    The journal replay would roll back (#6383): no commit mark naming the
    lockfile on disk, and no new lockfile that vouches for what is deployed. A
    journal that cannot be read counts too: only an install entry handles it.
    """
    from apm_cli.install import deploy_snapshot as journal

    try:
        stores = sorted(store_parent.glob(f"{journal._STORE_PREFIX}*"))
    except OSError:
        return False
    ours = (os.path.realpath(root), os.path.realpath(workspace))
    for store in stores:
        if store.is_symlink() or not store.is_dir():
            continue
        if os.path.lexists(store / journal._RETAINED_MARKER):
            continue
        if not os.path.lexists(store / journal._MANIFEST) or journal._store_identity(store) != ours:
            continue
        try:
            header, body = journal._read_manifest(store, allow_group_home=True)
            lines, _seals, commit = journal._parse(body)
            if commit is not None and commit == committed():
                continue
            if commit is None and committed_unmarked(header, lines, root, ledger(), committed):
                continue
        except Exception:  # unreadable or unprovable: an install entry reports it
            return True
        return True
    return False
