"""What approve can read from ``apm_modules/`` when ``apm.lock.yaml`` is missing (#7756)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.remediation import LOCKFILE_MISSING
from apm_cli.core.scope import manifest_file

if TYPE_CHECKING:
    from ..security.executables import ExecutableDeclaration

    ReadPackage = Callable[[Path], ExecutableDeclaration]

# ``_local/<slot>/<name>`` holds a local package that another local package declares.
_LOCAL_SLOT = re.compile(r"[0-9a-f]{12}")
_PLUGIN_MANIFESTS = ("plugin.json", ".codex-plugin/plugin.json", ".claude-plugin/plugin.json")


def unread_packages(manifest: Path, read: ReadPackage) -> list[str]:
    """Each installed folder with executables that needs the missing lockfile (#7756).

    Without the lockfile the scan reads only packages directly under
    ``apm_modules/``. One in an ``owner/repo`` folder cannot be matched to the
    identity a grant names, so each line names its folder and what it declares.
    """
    from ..deps.lockfile import get_lockfile_path

    apm_modules = manifest.parent / "apm_modules"
    if get_lockfile_path(manifest.parent).exists() or not apm_modules.is_dir():
        return []
    local = apm_modules / "_local"
    entries = [entry for entry in sorted(apm_modules.iterdir()) if entry != local]
    if local.is_dir():
        entries += sorted(local.iterdir())
    return [
        f"{folder.relative_to(apm_modules).as_posix()}: {found}"
        for entry in entries
        if entry.is_dir() and not entry.name.startswith(".") and _may_hold_packages(entry, read)
        for folder, found in _executables_below(entry, read)
    ]


def unlocked_packages_remedy(install_command: str) -> str:
    """The install that records the packages :func:`unread_packages` names."""
    return (
        "apm.lock.yaml is missing, so the installed packages cannot be checked. "
        f"{LOCKFILE_MISSING.with_command(install_command).sentence()}"
    )


def is_namespace(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* only holds packages (``owner/``), so no grant may name it."""
    return _may_hold_packages(folder, read) and any(True for _ in _executables_below(folder, read))


def _may_hold_packages(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* is not a package itself, judged without walking it."""
    if folder.is_symlink() or _reads_as_package(folder, read):
        return False
    return folder.parent.name != "_local" or bool(_LOCAL_SLOT.fullmatch(folder.name))


def _reads_as_package(folder: Path, read: ReadPackage) -> bool:
    """Whether the scan reads *folder* itself as a package, judged without walking it.

    A walk would credit an ``owner/`` folder with the skills of its repositories,
    and an ``owner/.apm`` or ``owner/hooks`` repository is not a part of ``owner``.
    """
    parts = [part for part in (folder / ".apm", folder / "hooks") if part.is_dir()]
    own = {part.name for part in parts if not manifest_file(part).exists()}
    return (
        manifest_file(folder).exists()
        or ".apm" in own
        or (folder / "SKILL.md").is_file()
        or ("hooks" in own and any((folder / "hooks").glob("*.json")))
        or (
            any((folder / name).is_file() for name in _PLUGIN_MANIFESTS)
            and read(folder).native_plugin
        )
    )


def _executables_below(folder: Path, read: ReadPackage) -> Iterator[tuple[Path, str]]:
    """Each folder below *folder* that declares executables, and what it declares.

    An explicit stack: no depth limit hides a package or ends in a RecursionError.
    A folder that cannot be read is reported, never taken as having none.
    """
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            if current != folder and (
                _reads_as_package(current, read) or (current / "bin").is_dir()
            ):
                declaration = read(current)
                if declaration.has_executables:
                    yield current, declaration.summary_line()
                    continue
            children = [
                child
                for child in sorted(current.iterdir(), reverse=True)
                if child.name != ".git" and child.is_dir() and not child.is_symlink()
            ]
        except OSError:
            yield current, "cannot be read"
            continue
        pending.extend(children)
