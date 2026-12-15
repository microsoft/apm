"""Released local sources: never proven APM's by a render again (#6553, #6571).

A legacy folder the migration keeps because a declared local source sits inside it
retires that source's deployment receipts. Once the user undeclares the source,
its unchanged bytes may still equal what the locked versions render, so the render
fallback would prove them APM's and a later cleanup would delete them. This record
outlives the command: every path released this way is kept from render-based
authorization for good (a new receipt, written when APM deploys there again,
still proves its own bytes).

The record sits beside the installation's receipt state, one JSON file per
project and scope: ``{"version": 1, "released": [<resolved POSIX path>, ...]}``.
An unreadable record fails closed: no render authorizes anything.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Iterable
from pathlib import Path

_VERSION = 1


def _record_path(project_root: Path, user_scope: bool) -> Path:
    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    state, _identity = materialization_evidence_paths(project_root, scope)
    return state.parent / "released" / state.name


def load_released(project_root: Path, *, user_scope: bool) -> frozenset[str] | None:
    """The released source paths, or ``None`` when the record cannot be read."""
    try:
        text = _record_path(project_root, user_scope).read_text(encoding="utf-8")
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
    released = data.get("released")
    if not isinstance(released, list):
        return None
    if not all(isinstance(path, str) for path in released):
        return None
    return frozenset(released)


def record_released(project_root: Path, paths: Iterable[Path], *, user_scope: bool) -> None:
    """Add *paths* (released local sources) to the project's record."""
    from apm_cli.utils.atomic_io import atomic_write_text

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
    target = _record_path(project_root, user_scope)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": _VERSION, "released": sorted(current | added)}
    atomic_write_text(
        target, json.dumps(data, indent=2, sort_keys=True) + "\n", new_file_mode=0o600
    )


def rewrite_released(project_root: Path, paths: Iterable[Path], *, user_scope: bool) -> None:
    """Replace the record with exactly *paths* (the fail-closed rebuild of an unreadable one)."""
    from apm_cli.utils.atomic_io import atomic_write_text

    target = _record_path(project_root, user_scope)
    target.parent.mkdir(parents=True, exist_ok=True)
    released = sorted({Path(path).resolve().as_posix() for path in paths})
    data = {"version": _VERSION, "released": released}
    atomic_write_text(
        target, json.dumps(data, indent=2, sort_keys=True) + "\n", new_file_mode=0o600
    )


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
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import RELEASED_RECORD_RECOVERY

    path = _record_path(project_root, user_scope)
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
