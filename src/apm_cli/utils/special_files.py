"""The one refusal of a path that is not a regular file (#5187, #7338).

Compile refuses such an output before reading it; install refuses such a
deployed path at the deploy snapshot, the one place every writer records a
file before writing it, since copying a FIFO blocks or fails.
"""

from __future__ import annotations

import os
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG

from apm_cli.utils.path_security import NotRegularFileError


class SpecialDeployPathError(NotRegularFileError):
    """A deployed path a writer would replace is a FIFO, socket or device (#7338)."""

    def __init__(self, message: str, path: Path) -> None:
        super().__init__(message)
        self.path = path


def special_file_refusal(shown: str, action: str = "compile", outcome: str = "read") -> str:
    """The refusal every path APM must not read or replace shows when it is not a regular file."""
    return (
        f"Refusing to {action}: {shown} is not a regular file "
        f"(a FIFO, socket, device or directory), so it was not {outcome}."
    )


def deploy_path_kind(path: Path, root: Path | None) -> str:
    """``absent``, ``symlink``, ``dir`` or ``file``: *path* as a writer finds it (#7338).

    One ``lstat``, never an open: a FIFO, socket or device is refused by name,
    since copying it blocks or fails. *root* spells the path as printed.
    """
    try:
        mode = os.lstat(path).st_mode
    except OSError:
        return "absent"
    if S_ISLNK(mode):
        return "symlink"
    if S_ISDIR(mode) or S_ISREG(mode):
        return "dir" if S_ISDIR(mode) else "file"
    from apm_cli.core.remediation import DEPLOYED_PATH_NOT_REGULAR
    from apm_cli.utils.diagnostics import printable_ascii_text
    from apm_cli.utils.paths import portable_relpath

    shown = path.as_posix()
    if root is not None and path.is_relative_to(root):
        shown = portable_relpath(path, root)
    refusal = special_file_refusal(printable_ascii_text(shown), "write", "replaced")
    raise SpecialDeployPathError(f"{refusal} {DEPLOYED_PATH_NOT_REGULAR.sentence()}", path)
