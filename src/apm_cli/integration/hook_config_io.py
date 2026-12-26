"""Non-blocking reads and display names for hook config files (R122, R81).

Split from ``hook_ownership`` (file-length cap): the per-file hook target
reader, the regular-file byte read the ownership audit uses, and the one name
every hook config refusal prints. Every read goes through
``path_security.open_regular_file``, so a FIFO, socket or device is refused
instead of waited on.
"""

from __future__ import annotations

import os
from pathlib import Path

from apm_cli.utils.path_security import (
    NotRegularFileError,
    PathTraversalError,
    open_regular_file,
)


def regular_bytes(path: Path) -> bytes:
    """*path*'s bytes through the non-blocking owner: a FIFO raises instead of blocking."""
    with open_regular_file(path, follow_links=True) as handle:
        return handle.read()


def named_link(path: Path, shown: str) -> str:
    """*shown*, followed by `` -> <target>`` when *path* is a link (printable ASCII).

    A link refusal names both the link and where it points (#5587, #5578).
    """
    from apm_cli.utils.diagnostics import printable_ascii_text

    try:
        return printable_ascii_text(f"{shown} -> {os.readlink(path)}")
    except OSError:
        return printable_ascii_text(shown)


def shown_config_path(path: Path, project_root: Path | None, *, user_scope: bool) -> str:
    """A hook config path as every refusal names it, in printable ASCII (R81).

    The full path as the user spells it: ``~/...`` from the user deploy root
    (core/scope.py) at user scope, relative to *project_root* otherwise, else
    absolute. A link is named ``link -> target`` (#5587).
    """
    from apm_cli.core.scope import InstallScope, get_deploy_root
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.paths import relative_posix

    if user_scope:
        rest = relative_posix(path, get_deploy_root(InstallScope.USER))
        shown = f"~/{rest}" if rest else path.as_posix()
    else:
        rest = relative_posix(path, project_root) if project_root is not None else None
        shown = rest or path.as_posix()
    return named_link(path, shown) if path.is_symlink() else printable_ascii_text(shown)


def read_per_file_hook(path: Path, project_root: Path, *, user_scope: bool = False) -> bytes | None:
    """The bytes a per-file hook target (Copilot, Kiro) holds, or ``None`` when absent.

    Never blocks: read only through ``open_regular_file``, so a FIFO, socket,
    device or directory is refused by name instead of read or replaced
    (#5561). A link is followed to the regular file it names, as before;
    writing through it stays refused by the collision check.
    """
    from apm_cli.integration.hook_ownership import special_hook_config_refusal

    try:
        with open_regular_file(path, follow_links=True) as handle:
            return handle.read()
    except FileNotFoundError:
        return None
    except NotRegularFileError:
        reason = "is not a regular file"
    except OSError as exc:
        reason = f"could not be read ({exc.strerror or exc})"
    raise PathTraversalError(
        special_hook_config_refusal(
            path, project_root, reason, user_scope=user_scope, subject="write hooks to a file"
        )
    )
