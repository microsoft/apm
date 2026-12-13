"""Journal MCP client config writes at the deploy write seam (#4594, #4863).

MCP adapters write their native config files themselves. Each write is
bracketed: :func:`journal_config_write` creates the file's directory through
the seam and records the file (and the bytes APM is about to write) before
it changes, :func:`journal_config_written` reports
the finished write, so the install transaction can restore or keep the file.
Outside an install both record nothing.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from ...utils.diagnostics import printable_ascii_text

# Config paths already warned about in this process: one warning per file.
_RESTRICT_WARNED: set[str] = set()


def journal_config_write(config_path: Path, text: str, *, lf: bool = False) -> None:
    """Create an MCP config file's directory and record the file before APM writes it (#4594).

    The install transaction journals both at the deploy write seam, so a
    failed install restores the file. The directory is created through the
    seam, which seals its mode: replay keeps it when a user changes it
    (#5086). Outside an install this only creates the directory. *lf* says
    the writer turns CRLF into LF (a normalizing ``atomic_write_text``).
    """
    from ...integration.write_seam import mkdir, record_before_write
    from ...utils.content_hash import text_write_hash, text_write_size

    mkdir(config_path.parent, parents=True, exist_ok=True)
    # *text* is what APM is about to write: replay keeps any other bytes (#4863).
    record_before_write(
        config_path,
        follow=True,
        expected=text_write_hash(text, lf=lf),
        size=text_write_size(text, lf=lf),
    )


def journal_config_written(config_path: Path) -> None:
    """Report that APM finished writing an MCP config file, so the journal seals it (#4863)."""
    from ...integration.write_seam import record_after_write

    record_after_write(config_path, follow=True)


def note_resolved_value(adapter: Any, value: str) -> None:
    """Record that *adapter* put a value from the environment or a prompt into its config.

    The resolver that took the value from ``env_overrides``, ``os.environ`` or
    a prompt calls this; a registry default or a ``${VAR}`` reference never
    does, so the write path needs no text matching (#5822).
    """
    if value:
        adapter.__dict__["_stores_resolved_value"] = True


def stores_resolved_value(adapter: Any) -> bool:
    """Whether *adapter*'s config now holds a value resolved from the environment or a prompt."""
    return bool(adapter.__dict__.get("_stores_resolved_value"))


def registry_declared_values(server_info: dict) -> dict[str, set[str]]:
    """Each registry variable's declared ``value`` and ``default``, by name."""
    declared: dict[str, set[str]] = {}
    for package in server_info.get("packages") or ():
        if not isinstance(package, dict):
            continue
        for field in ("runtime_arguments", "package_arguments"):
            for argument in package.get(field) or ():
                variables = argument.get("variables") if isinstance(argument, dict) else None
                for name, info in (variables or {}).items():
                    values = (
                        {info.get(key) for key in ("value", "default")}
                        if isinstance(info, dict)
                        else set()
                    )
                    if values - {None, ""}:
                        declared.setdefault(name, set()).update(values - {None, ""})
    return declared


def restrict_config_after_resolved_write(config_path: Path) -> None:
    """Drop group and other permission bits from a config that now holds a resolved value.

    The single owner for #5822. Only a regular file the user owns changes: a
    symlink, another user's file and any non-regular file are left as they
    are, and another user's file is named in a warning instead. Each file is
    named once per process. Windows permissions are out of scope.
    """
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(config_path, flags)
    except OSError:
        return  # gone, unreadable, or a symlink (O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        mode = stat.S_IMODE(info.st_mode)
        if not stat.S_ISREG(info.st_mode) or not mode & 0o077:
            return
        if info.st_uid != os.geteuid():
            _warn_once(
                config_path,
                f"{printable_ascii_text(str(config_path))} holds a resolved environment value "
                f"and other users can read it (mode {mode:o}); it is not your file, so APM left "
                "its permissions unchanged",
            )
            return
        os.fchmod(fd, mode & ~0o077)
    finally:
        os.close(fd)
    _warn_once(
        config_path,
        f"{printable_ascii_text(str(config_path))} holds a resolved environment value; APM "
        f"removed group and other permissions (mode {mode:o} -> {mode & ~0o077:o})",
    )


def _warn_once(config_path: Path, message: str) -> None:
    key = str(config_path)
    if key in _RESTRICT_WARNED:
        return
    _RESTRICT_WARNED.add(key)
    from ...core.command_logger import library_logger

    library_logger().warning(message)
