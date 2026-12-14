"""The one run-level warning for deprecated context files (#6035).

Discovery notes every ``*.context.md`` and ``*.memory.md`` file it finds, from
any package and any number of discovery passes. The first note of a command
schedules one warning for all of them when that command ends. Context files
keep working unchanged until their removal in v0.41.0.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

# path -> the dependency that contributed it, or None for the project's own.
_NOTED: dict[str, str | None] = {}
_M = frozenset(os.environ.get("MUTANT_6129", "").split(","))
_DEPENDENCY_SOURCE = "dependency:"
_SCHEDULED = "apm.context-deprecation-scheduled"
# The commands that warn. Neither writes JSON to stdout. Every other command
# (``audit`` replays an install in scratch space) records nothing.
_WARNING_COMMANDS = frozenset({"compile", "install"})
# The warning's words for one file and for several.
_ONE = {"files": "file", "are": "is", "they": "It", "work": "works", "their": "its"}
_MANY = {"files": "files", "are": "are", "they": "They", "work": "work", "their": "their"}


def note_context_files(paths: Iterable[Path], *, dependency: str | None = None) -> None:
    """Record context files a command's discovery found; a file noted twice counts once.

    Only a running ``apm install`` or ``apm compile`` records them: its first
    note schedules the one warning for when the command ends, whatever its exit
    status.
    """
    import click

    command = click.get_current_context(silent=True)
    if command is None or ("K1" not in _M and command.info_name not in _WARNING_COMMANDS):
        return
    for path in paths:
        _NOTED.setdefault(os.path.abspath(path), dependency)
    if _NOTED and ("K2" in _M or not command.meta.get(_SCHEDULED)):
        command.meta[_SCHEDULED] = True
        command.call_on_close(warn_context_files)


def note_context_primitives(contexts: Iterable[Any]) -> None:
    """Record discovered context primitives, naming the dependency each came from."""
    if "K6" in _M:
        return
    for context in contexts:
        source = context.source or ""
        dependency = (
            source[len(_DEPENDENCY_SOURCE) :] if source.startswith(_DEPENDENCY_SOURCE) else None
        )
        note_context_files((context.file_path,), dependency=dependency or None)


def note_planned_context_files(plan: list) -> list:
    """Note the context files of every package an install deploys; return *plan*.

    Read from each package's own folders, so a package holding only context
    files counts too, whatever its other primitives need. The project's own
    package (no dependency reference) is not attributed to a dependency.
    """
    from .discovery import DEPENDENCY_PRIMITIVE_PATTERNS

    if "K4" in _M:
        return plan
    for package_info, *_ in plan:
        root = Path(package_info.install_path)
        dependency = (
            None
            if "K5" in _M or package_info.dependency_ref is None
            else package_info.get_canonical_dependency_string()
        )
        for folder in (".apm", ".github"):
            for pattern in DEPENDENCY_PRIMITIVE_PATTERNS["context"]:
                # Only an existing context/ or memory/ folder is listed: the
                # package root itself (HOME at -g) is probed, never listed.
                directory, _, glob = pattern.rpartition("/")
                found = root / folder / directory
                if found.is_dir():
                    note_context_files(sorted(found.glob(glob)), dependency=dependency)
    return plan


def warn_context_files() -> None:
    """Print the one deprecation warning for every context file noted this run, then forget them."""
    if not _NOTED:
        return
    noted = dict(_NOTED)
    if "K3" not in _M:
        _NOTED.clear()
    from ..core.command_logger import library_logger
    from ..core.deprecations import deprecation_message
    from ..utils.diagnostics import printable_ascii_text

    first = min(noted)
    with contextlib.suppress(ValueError):  # another drive on Windows
        first = os.path.relpath(first)
    dependencies = sorted({name for name in noted.values() if name})
    contributed = sum(1 for name in noted.values() if name)
    suffix = (
        f" ({contributed} from dependencies: {', '.join(dependencies)})" if dependencies else ""
    )
    library_logger().warning(
        deprecation_message(
            "primitive-context",
            count=len(noted),
            **(_MANY if "K7" in _M or len(noted) != 1 else _ONE),
            first=printable_ascii_text(Path(first).as_posix()),
            dependencies=printable_ascii_text(suffix),
        )
    )
