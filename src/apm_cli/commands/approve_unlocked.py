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
_PLUGIN_FOLDERS = (".claude-plugin", ".codex-plugin")
# The folders in a package that alone can make the scan read executables from it.
_PACKAGE_PARTS = (".apm", "bin", "hooks")
# What an ``.apm/`` of a package holds itself.
_OWN_FOLDERS = {".apm": ("hooks", "skills", "extensions")}
# Every folder directly in a package that the scan reads.
_SCANNED_FOLDERS = (*_PACKAGE_PARTS, "skills", *_PLUGIN_FOLDERS)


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
        for folder, found in _unread_below(entry, read)
    ]


def unlocked_packages_remedy(install_command: str) -> str:
    """The install that records the packages :func:`unread_packages` names."""
    return (
        "apm.lock.yaml is missing, so the installed packages cannot be checked. "
        f"{LOCKFILE_MISSING.with_command(install_command).sentence()}"
    )


def is_namespace(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* only holds packages (``owner/``), so no grant may name it."""
    return _may_hold_packages(folder, read) and (
        _holds_repository(folder) or any(True for _ in _executables_below(folder, read))
    )


def _unread_below(owner: Path, read: ReadPackage) -> list[tuple[Path, str]]:
    """What :func:`unread_packages` names below *owner*.

    A repository named ``hooks`` or ``bin`` can make the scan see executables where
    the walk finds none. The folders it read are named then, so skipping *owner*
    never looks like an all-clear.
    """
    found = list(_executables_below(owner, read))
    if found or not _holds_repository(owner) or not read(owner).has_executables:
        return found
    scanned = [owner / name for name in _SCANNED_FOLDERS if (owner / name).is_dir()]
    return [(part, "cannot be checked without apm.lock.yaml") for part in scanned or [owner]]


def _may_hold_packages(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* is not known to be a package itself.

    Its own ``.apm/``, ``bin/``, ``hooks/`` or plugin folder proves little: each can be
    a repository so named. Beside other executables they do not count, so approve asks
    for the lockfile instead of hiding them. A folder that cannot be read may hold
    packages too: the walk reports it.
    """
    if folder.is_symlink() or (
        folder.parent.name == "_local" and not _LOCAL_SLOT.fullmatch(folder.name)
    ):
        return False
    try:
        if _has_package_root_file(folder, read):
            return False
        if _holds_repository(folder):
            return True
        if _has_plugin_folder(folder, read):
            own = _SCANNED_FOLDERS
        elif _has_package_parts(folder):
            own = _PACKAGE_PARTS
        else:
            return True
        walks = [(folder, own), *((folder / name, _OWN_FOLDERS.get(name, ())) for name in own)]
        return any(
            True
            for start, apart in walks
            if start.is_dir() and start.name != "skills"
            for _ in _executables_below(start, read, apart=apart)
        )
    except OSError:
        return True


def _has_package_root_file(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* holds a file only a package root has, judged without walking it.

    A walk would credit an ``owner/`` folder with the skills of its repositories.
    """
    from ..install.cache_pin import MARKER_FILENAME

    return (
        manifest_file(folder).is_file()
        or (folder / "SKILL.md").is_file()
        or (folder / MARKER_FILENAME).is_file()
        or ((folder / "plugin.json").is_file() and read(folder).native_plugin)
    )


def _has_plugin_folder(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* reads as a plugin through its ``.claude-plugin/`` or the like."""
    return (
        any((folder / name / "plugin.json").is_file() for name in _PLUGIN_FOLDERS)
        and read(folder).native_plugin
    )


def _holds_repository(folder: Path) -> bool:
    """Whether a folder directly in *folder* is a repository, so *folder* is an owner."""
    try:
        return any(
            _is_repository(child)
            for child in folder.iterdir()
            if child.name != ".git" and child.is_dir() and not child.is_symlink()
        )
    except OSError:  # the walk reports a folder that cannot be read
        return False


def _is_repository(folder: Path) -> bool:
    """Whether *folder* is a package root of its own, whatever its name.

    It has a manifest, ``SKILL.md``, plugin manifest or the pin install writes at a
    package root; or folders of its own that a part of a package does not have.
    """
    from ..install.cache_pin import MARKER_FILENAME

    return (
        manifest_file(folder).is_file()
        or (folder / "SKILL.md").is_file()
        or (folder / MARKER_FILENAME).is_file()
        or (folder.name not in _PLUGIN_FOLDERS and (folder / "plugin.json").is_file())
        or (folder / ".apm").is_dir()
        or (folder.name != ".apm" and _has_files(folder / "hooks", "*.json"))
        or (_has_files(folder / "bin", "*") and not (folder / "bin" / "SKILL.md").is_file())
    )


def _has_package_parts(folder: Path) -> bool:
    """Whether *folder* has its own ``.apm/``, ``bin/`` or hook files, not a repository's."""
    return any(
        part.is_dir()
        and not _is_repository(part)
        and (part.name == ".apm" or _has_files(part, "*.json" if part.name == "hooks" else "*"))
        for part in (folder / name for name in _PACKAGE_PARTS)
    )


def _has_files(folder: Path, pattern: str) -> bool:
    return any(path.is_file() for path in folder.glob(pattern))


def _executables_below(
    folder: Path, read: ReadPackage, *, apart: tuple[str, ...] = ()
) -> Iterator[tuple[Path, str]]:
    """Each folder below *folder* that declares executables, and what it declares.

    The folders directly in *folder* named in *apart* are left out.

    An explicit stack: no depth limit hides a package or ends in a RecursionError.
    A folder that cannot be read is reported, never taken as having none.
    """
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            if current != folder and (
                _has_package_root_file(current, read)
                or _has_plugin_folder(current, read)
                or _has_package_parts(current)
            ):
                declaration = read(current)
                if declaration.has_executables:
                    yield current, declaration.summary_line()
                    continue
            children = [
                child
                for child in sorted(current.iterdir(), reverse=True)
                if child.name != ".git"
                and not (current == folder and child.name in apart)
                and child.is_dir()
                and not child.is_symlink()
            ]
        except OSError:
            yield current, "cannot be read"
            continue
        pending.extend(children)
