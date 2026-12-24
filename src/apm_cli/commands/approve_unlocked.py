"""What approve can read from ``apm_modules/`` when ``apm.lock.yaml`` is missing (#7756)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.remediation import LOCKFILE_MISSING
from apm_cli.core.scope import manifest_file

if TYPE_CHECKING:
    from ..security.executables import ExecutableDeclaration

    ReadPackage = Callable[[Path], ExecutableDeclaration]


def unlocked_packages_remedy(manifest: Path, install_command: str, read: ReadPackage) -> str | None:
    """The next step when ``apm.lock.yaml`` is missing for packages that need it (#7756).

    Without the lockfile the scan reads only packages directly under
    ``apm_modules/``. One in an ``owner/repo`` folder cannot be matched to the
    identity a grant names, so approve names the install that records it.
    """
    from ..deps.lockfile import get_lockfile_path

    apm_modules = manifest.parent / "apm_modules"
    if get_lockfile_path(manifest.parent).exists() or not apm_modules.is_dir():
        return None
    if not any(
        is_namespace(entry, read)
        for entry in apm_modules.iterdir()
        if entry.is_dir() and not entry.name.startswith(".") and entry.name != "_local"
    ):
        return None
    return (
        "apm.lock.yaml is missing, so the installed packages cannot be checked. "
        f"{LOCKFILE_MISSING.with_command(install_command).sentence()}"
    )


def is_namespace(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder* only holds packages (``owner/``), so no grant may name it."""
    return (
        not folder.is_symlink()
        and not _reads_as_package(folder, read)
        and _holds_unread_package(folder, read)
    )


def _reads_as_package(folder: Path, read: ReadPackage) -> bool:
    """Whether the scan reads *folder* itself as a package, judged without walking it.

    A walk would credit an ``owner/`` folder with the skills of its repositories.
    """
    return (
        manifest_file(folder).exists()
        or (folder / ".apm").is_dir()
        or (folder / "SKILL.md").is_file()
        or any((folder / "hooks").glob("*.json"))
        or read(folder).native_plugin
    )


def _holds_unread_package(folder: Path, read: ReadPackage) -> bool:
    """Whether a folder below *folder*, where the scan never looks, declares executables."""
    return any(
        read(child).has_executables or _holds_unread_package(child, read)
        for child in folder.iterdir()
        if child.is_dir() and not child.is_symlink() and child.name != ".git"
    )
