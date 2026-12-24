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
_PACKAGE_PARTS = (".apm", "hooks")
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
        bool(_repository_parts(folder)) or any(True for _ in _executables_below(folder, read))
    )


def _unread_below(owner: Path, read: ReadPackage) -> list[tuple[Path, str]]:
    """What :func:`unread_packages` names below *owner*.

    A repository named ``hooks`` can make the scan see hooks where the walk finds
    none. It is named too, so skipping *owner* never looks like an all-clear.
    """
    found = list(_executables_below(owner, read))
    parts = _repository_parts(owner)
    if found or not parts or not read(owner).has_executables:
        return found
    return [(part, "cannot be checked without apm.lock.yaml") for part in parts]


def _may_hold_packages(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* is not known to be a package itself.

    ``.apm/`` and ``hooks/`` alone prove little: each can be an ``owner/.apm`` or
    ``owner/hooks`` repository. Beside another folder with executables they do not
    count, so approve asks for the lockfile instead of hiding that folder.
    """
    if folder.is_symlink() or (
        folder.parent.name == "_local" and not _LOCAL_SLOT.fullmatch(folder.name)
    ):
        return False
    if _has_package_root_file(folder, read):
        return False
    return (
        bool(_repository_parts(folder))
        or not _has_package_parts(folder)
        or any(True for _ in _executables_below(folder, read, apart=_PACKAGE_PARTS))
    )


def _has_package_root_file(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* holds a file only a package root has, judged without walking it.

    A walk would credit an ``owner/`` folder with the skills of its repositories.
    """
    return (
        manifest_file(folder).exists()
        or (folder / "SKILL.md").is_file()
        or (
            any((folder / name).is_file() for name in _PLUGIN_MANIFESTS)
            and read(folder).native_plugin
        )
    )


def _repository_parts(folder: Path) -> list[Path]:
    """The ``.apm`` and ``hooks`` folders in *folder* that are repositories so named.

    A repository has its own manifest, ``SKILL.md`` or plugin manifest, or the pin
    install writes at a package root. It proves an owner with or without executables.
    So does its own ``.apm/``, or a ``hooks/hooks/`` with hook files: a package has
    neither.
    """
    from ..install.cache_pin import MARKER_FILENAME

    root_files = ("SKILL.md", *_PLUGIN_MANIFESTS, MARKER_FILENAME)
    return [
        part
        for part in (folder / name for name in _PACKAGE_PARTS)
        if part.is_dir()
        and (
            manifest_file(part).exists()
            or any((part / name).is_file() for name in root_files)
            or (part / ".apm").is_dir()
            or (part.name == "hooks" and any((part / "hooks").glob("*.json")))
        )
    ]


def _has_package_parts(folder: Path) -> bool:
    """Whether *folder* has its own ``.apm/`` or hook files, not a repository so named."""
    repositories = _repository_parts(folder)
    return any(
        part.is_dir()
        and part not in repositories
        and (part.name == ".apm" or any(part.glob("*.json")))
        for part in (folder / name for name in _PACKAGE_PARTS)
    )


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
                or _has_package_parts(current)
                or (current / "bin").is_dir()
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
