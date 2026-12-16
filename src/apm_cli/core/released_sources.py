"""Released local sources: never proven APM's by a render again (#6553, #6571).

A legacy folder the migration keeps because a declared local source sits inside it
retires that source's deployment receipts. Once the user undeclares the source,
its unchanged bytes may still equal what the locked versions render, so the render
fallback would prove them APM's and a later cleanup would delete them. This record
outlives the command: every path released this way is kept from render-based
authorization for good (a new receipt, written when APM deploys there again,
still proves its own bytes).

A project's record lives in its checkout's own Git directory (the checkout owner,
:func:`apm_cli.core.git_checkout.find_git_checkout`), one file per project folder in the
work tree: ``<git-dir>/apm/released-sources/<key>.json``. Moving the checkout or
cleaning ignored files keeps it; a fresh clone starts with none, so it holds no
release it did not make. Outside Git and under ``-g`` the record sits beside the
installation's receipt state instead. Entries inside the project are project-relative
(POSIX), others resolved absolute: ``{"version": 1, "released": [<path>, ...]}``.
An unreadable record, or a ``.git`` that is not followed, fails closed: no render
authorizes anything.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

_VERSION = 1
_writes = 0  # records written by this process: a cached snapshot older than this reloads


def record_writes() -> int:
    """How many records this process has written (a snapshot's staleness check)."""
    return _writes


def _record_path(project_root: Path, user_scope: bool, *, create: bool = False) -> Path:
    """Where the record is written; raises ``CheckoutError`` for a checkout marker not followed.

    With *create*, a checkout's record folder is made through the store's private-folder
    owner (0700)."""
    if not user_scope:
        from apm_cli.core.git_checkout import CheckoutError, find_git_checkout
        from apm_cli.utils.paths import portable_relpath, spelling_key

        checkout = find_git_checkout(project_root)
        if checkout is not None:
            from apm_cli.personal.store import ProfileError, checkout_state_file

            folder = spelling_key(portable_relpath(checkout.project, checkout.worktree))
            key = hashlib.sha256(folder.encode("utf-8")).hexdigest()[:24]
            try:  # the per-clone state folder's one owner; a link on its path fails closed
                return checkout_state_file(checkout, "released-sources", create=create, key=key)
            except ProfileError as exc:
                raise CheckoutError(str(exc)) from exc
    return _state_record(project_root, user_scope)


def _state_record(project_root: Path, user_scope: bool) -> Path:
    """The record beside the installation's receipt state (outside Git, and under -g)."""
    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    state, _identity = materialization_evidence_paths(project_root, scope)
    return state.parent / "released" / state.name


def _readable_record(project_root: Path, user_scope: bool) -> Path:
    """The record to read: the checkout's own, or -- until it is first written -- the one a
    project kept beside the receipt state before 'git init' made it a checkout."""
    record = _record_path(project_root, user_scope)
    if user_scope or record.exists() or _roots_path(record).exists():
        return record
    earlier = _state_record(project_root, user_scope)
    if earlier != record and (earlier.exists() or _roots_path(earlier).exists()):
        return earlier
    return record


def _read_paths(path: Path, key: str, project_root: Path) -> frozenset[str] | None:
    """The resolved paths a record file lists under *key*; ``None`` when unreadable."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return frozenset()
    except (OSError, ValueError):  # unreadable, or not UTF-8 (UnicodeDecodeError)
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("version") != _VERSION:
        return None
    listed = data.get(key)
    if not isinstance(listed, list) or not all(isinstance(p, str) and p for p in listed):
        return None
    base = Path(project_root).resolve()
    return frozenset((base / entry).as_posix() for entry in listed)  # an absolute one stays


def _roots_path(record: Path) -> Path:
    return record.with_name(f"{record.stem}.roots.json")


def load_released(project_root: Path, *, user_scope: bool) -> frozenset[str] | None:
    """The released source paths (resolved absolute), or ``None`` when the record cannot be read."""
    from apm_cli.core.git_checkout import CheckoutError

    try:
        record = _readable_record(project_root, user_scope)
    except CheckoutError:  # a checkout marker not followed
        return None
    return _read_paths(record, "released", project_root)


def recorded_roots(project_root: Path, *, user_scope: bool) -> frozenset[str] | None:
    """Every deployment root the record was written under (kept beside it, so an unreadable
    record still names them), or ``None`` when that list cannot be read."""
    from apm_cli.core.git_checkout import CheckoutError

    try:
        record = _readable_record(project_root, user_scope)
    except CheckoutError:
        return None
    return _read_paths(_roots_path(record), "roots", project_root)


def roots_listed(project_root: Path, *, user_scope: bool) -> bool:
    """Whether a roots list sits beside the record (a record this version wrote)."""
    from apm_cli.core.git_checkout import CheckoutError

    try:
        return _roots_path(_readable_record(project_root, user_scope)).is_file()
    except CheckoutError:
        return False


def _write_list(target: Path, key: str, paths: Iterable[str], project_root: Path) -> None:
    from apm_cli.utils.atomic_io import atomic_write_text
    from apm_cli.utils.paths import portable_relpaths

    entries = sorted(set(portable_relpaths([Path(path) for path in paths], Path(project_root))))
    data = {"version": _VERSION, key: entries}
    atomic_write_text(
        target, json.dumps(data, indent=2, sort_keys=True) + "\n", new_file_mode=0o600
    )


def _write(project_root: Path, paths: Iterable[str], *, user_scope: bool) -> bool:
    """Write the record holding exactly *paths*, and add this scope's deployment roots to
    the roots kept beside it; ``False`` when its location is not followed."""
    from apm_cli.core.git_checkout import CheckoutError
    from apm_cli.integration.released_rebuild import deployment_roots

    try:
        target = _record_path(project_root, user_scope, create=True)
    except CheckoutError:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)  # the receipt-state form (no checkout)
    # Carry the roots of the record read so far (a pre-'git init' one included).
    earlier = _read_paths(
        _roots_path(_readable_record(project_root, user_scope)), "roots", project_root
    )
    if earlier is not None:  # an unreadable list stays as it is: a rebuild then fails closed
        current = deployment_roots(project_root, user_scope=user_scope, skip_unavailable=True)
        current = [root for root in current or [] if root.exists()]  # only roots that hold files
        roots = earlier | {Path(root).as_posix() for root in current}
        _write_list(_roots_path(target), "roots", roots, project_root)
    _write_list(target, "released", paths, project_root)
    global _writes
    _writes += 1
    return True


def record_released(project_root: Path, paths: Iterable[Path], *, user_scope: bool) -> None:
    """Add *paths* (released local sources) to the project's record."""
    added = {Path(path).resolve().as_posix() for path in paths}
    if not added:
        return
    current = load_released(project_root, user_scope=user_scope)
    if current is None:
        # Never overwrite an unreadable record with a partial set (it would drop every
        # tombstone): rebuild it fail-closed first; if that fails, keep the file as it is.
        from apm_cli.integration.released_rebuild import rebuild_released_record_from_receipts

        if not rebuild_released_record_from_receipts(project_root, user_scope=user_scope):
            return
        current = load_released(project_root, user_scope=user_scope)
        if current is None:
            return
    if added <= current:
        return
    _write(project_root, current | added, user_scope=user_scope)


def rewrite_released(project_root: Path, paths: Iterable[Path], *, user_scope: bool) -> bool:
    """Replace the record with exactly *paths* (the fail-closed rebuild of an unreadable one);
    whether it was written."""
    return _write(project_root, (str(path) for path in paths), user_scope=user_scope)


def is_released(released: frozenset[str] | None, physical: Path) -> bool:
    """Whether *physical* lies at or below a released source (always, when unreadable)."""
    if released is None:
        return True
    if not released:
        return False
    from apm_cli.utils.paths import spelling_key

    # Caseless, as one folder on a case-insensitive volume; elsewhere it only over-protects.
    keys = _caseless(released)
    key = spelling_key(physical.resolve().as_posix())
    while key not in keys:  # O(path depth) lookups, however large a rebuilt record is
        parent = key.rsplit("/", 1)[0]
        if parent == key or not parent:
            return False
        key = parent
    return True


@functools.lru_cache(maxsize=8)
def _caseless(released: frozenset[str]) -> frozenset[str]:
    from apm_cli.utils.paths import spelling_key

    return frozenset(spelling_key(entry) for entry in released)


def warn_unreadable(
    project_root: Path, user_scope: bool, diagnostics=None, *, missing_root: Path | None = None
) -> None:
    """Name an unreadable record and its recovery once per command (fail closed, not silent).

    With *missing_root* (a root the record was written under, gone now) no install rebuilds
    it, so the way out is named instead: restore that root, or remove the record.
    """
    from apm_cli.core.git_checkout import CheckoutError
    from apm_cli.core.invocation_memo import invocation_memo

    refused = None
    try:
        path = _readable_record(project_root, user_scope)
    except CheckoutError as exc:  # a link on the checkout's path: no install rebuilds it
        path, refused = Path(project_root) / ".git", str(exc)
    memo = invocation_memo("released_sources")
    if memo is not None:
        if memo.get(("warned", str(path))):
            return
        memo[("warned", str(path))] = True
    from apm_cli.core.remediation import (
        RELEASED_RECORD_MISSING_ROOT,
        RELEASED_RECORD_RECOVERY,
        RELEASED_RECORD_RECOVERY_USER,
        RELEASED_RECORD_REFUSED,
    )

    if refused is not None:
        message = f"{refused} {RELEASED_RECORD_REFUSED}"
    elif missing_root is not None:
        way_out = RELEASED_RECORD_MISSING_ROOT.format(root=missing_root, record=path)
        message = f"{path} could not be read; {way_out}"
    else:
        recovery = RELEASED_RECORD_RECOVERY_USER if user_scope else RELEASED_RECORD_RECOVERY
        message = f"{path} could not be read; {recovery}"
    if diagnostics is not None:
        diagnostics.warn(message)
    else:
        from apm_cli.utils.console import _rich_warning

        _rich_warning(message, symbol="warning")
