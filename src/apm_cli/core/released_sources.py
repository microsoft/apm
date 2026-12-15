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


def _record_path(project_root: Path, user_scope: bool) -> Path:
    """Where the record lives; raises ``CheckoutError`` for a checkout marker not followed."""
    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    if not user_scope:
        from apm_cli.core.git_checkout import find_git_checkout
        from apm_cli.utils.paths import portable_relpath, spelling_key

        checkout = find_git_checkout(project_root)
        if checkout is not None:
            folder = spelling_key(portable_relpath(checkout.project, checkout.worktree))
            key = hashlib.sha256(folder.encode("utf-8")).hexdigest()[:24]
            return checkout.git_dir / "apm" / "released-sources" / f"{key}.json"
    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    state, _identity = materialization_evidence_paths(project_root, scope)
    return state.parent / "released" / state.name


def load_released(project_root: Path, *, user_scope: bool) -> frozenset[str] | None:
    """The released source paths (resolved absolute), or ``None`` when the record cannot be read."""
    from apm_cli.core.git_checkout import CheckoutError

    try:
        text = _record_path(project_root, user_scope).read_text(encoding="utf-8")
    except FileNotFoundError:
        return frozenset()
    except (OSError, ValueError, CheckoutError):  # unreadable, not UTF-8, or not followed
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("version") != _VERSION:
        return None
    released = data.get("released")
    if not isinstance(released, list):
        return None
    if not all(isinstance(path, str) and path for path in released):
        return None
    base = Path(project_root).resolve()
    return frozenset((base / path).as_posix() for path in released)  # an absolute one stays


def _write(project_root: Path, paths: Iterable[str], *, user_scope: bool) -> bool:
    """Write the record holding exactly *paths*; ``False`` when its location is not followed."""
    from apm_cli.core.git_checkout import CheckoutError
    from apm_cli.utils.atomic_io import atomic_write_text
    from apm_cli.utils.paths import portable_relpaths

    try:
        target = _record_path(project_root, user_scope)
    except CheckoutError:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    entries = sorted(set(portable_relpaths([Path(path) for path in paths], Path(project_root))))
    data = {"version": _VERSION, "released": entries}
    atomic_write_text(
        target, json.dumps(data, indent=2, sort_keys=True) + "\n", new_file_mode=0o600
    )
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
        from apm_cli.integration.cleanup import rebuild_released_record_from_receipts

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


def warn_unreadable(project_root: Path, user_scope: bool, diagnostics=None) -> None:
    """Name an unreadable record and its recovery once per command (fail closed, not silent)."""
    from apm_cli.core.git_checkout import CheckoutError
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import RELEASED_RECORD_RECOVERY

    try:
        path = _record_path(project_root, user_scope)
    except CheckoutError:
        path = Path(project_root) / ".git"
    memo = invocation_memo("released_sources")
    if memo is not None:
        if memo.get(("warned", str(path))):
            return
        memo[("warned", str(path))] = True
    message = f"{path} could not be read; {RELEASED_RECORD_RECOVERY}"
    if diagnostics is not None:
        diagnostics.warn(message)
    else:
        from apm_cli.utils.console import _rich_warning

        _rich_warning(message, symbol="warning")
