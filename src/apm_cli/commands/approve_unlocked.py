"""What approve can read from ``apm_modules/`` when ``apm.lock.yaml`` is missing (#7756).

Without the lockfile nothing ties a folder to the identity a grant names, so approve
does not guess. A folder is a known package only in a shape install writes for one
package. Any other folder with executables needs the lockfile: ``--pending`` names it,
and approve and deny refuse. An unforeseen layout can cause a refusal, never a grant
or a silent all-clear.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.remediation import LOCKFILE_MISSING
from apm_cli.core.scope import manifest_file
from apm_cli.install.cache_pin import MARKER_FILENAME
from apm_cli.utils.console import ascii_safe
from apm_cli.utils.diagnostics import terminal_safe_text

if TYPE_CHECKING:
    from ..security.executables import ExecutableDeclaration

    ReadPackage = Callable[[Path], ExecutableDeclaration]

# ``_local/<slot>/<name>`` holds a local package that another local package declares.
_LOCAL_SLOT = re.compile(r"[0-9a-f]{12}")
_ROOT_FILES = ("SKILL.md", "plugin.json", MARKER_FILENAME)
_PLUGIN_FOLDERS = (".claude-plugin", ".codex-plugin")
# The folders directly in a package that the scan reads.
_PACKAGE_FOLDERS = (".apm", "bin", "hooks", "skills", *_PLUGIN_FOLDERS)


_UNCHECKED = "cannot be checked without apm.lock.yaml"


def unread_packages(manifest: Path, read: ReadPackage) -> list[str]:
    """Each folder with executables that is no known package, and what it declares.

    Empty with a lockfile: the scan then reads the packages it records.
    """
    from ..deps.lockfile import get_lockfile_path

    apm_modules = manifest.parent / "apm_modules"
    if get_lockfile_path(manifest.parent).exists() or not apm_modules.is_dir():
        return []
    local = apm_modules / "_local"
    entries = [entry for entry in sorted(apm_modules.iterdir()) if entry != local]
    held = local.is_dir() or local.is_symlink()
    if expands_local(local):
        entries += sorted(local.iterdir())
    # A _local the scan cannot read as the path-dependency folder (5046359719).
    unread = [f"_local: {_UNCHECKED}"] if held and not expands_local(local) else []
    return unread + [
        f"{_shown(folder.relative_to(apm_modules).as_posix())}: {found}"
        for entry in entries
        if entry.is_dir() and (entry.name.startswith(".") or not is_known_package(entry, read))
        for folder, found in _unread_in(entry, read)
    ]


def _shown(name: str) -> str:
    """A folder name as printable ASCII on one line: a control character in it, a tab
    included, prints as a ``\\xNN`` escape (#7898)."""
    return ascii_safe(terminal_safe_text(name).replace("\t", "\\x09"))


def expands_local(folder: Path) -> bool:
    """Whether ``apm_modules/_local`` reads as the folder of path dependencies: a folder in
    place holding no package-root file of its own (5046359719). One that cannot be read
    is not: approve names it unread (#7912)."""
    try:
        if not folder.is_dir() or folder.is_symlink() or _has_root_file(folder):
            return False
        with os.scandir(folder) as listing:
            next(listing, None)
    except OSError:
        return False
    return True


def unlocked_packages_remedy(install_command: str) -> str:
    """The install that records the packages :func:`unread_packages` names."""
    return (
        "apm.lock.yaml is missing, so the installed packages cannot be checked. "
        f"{LOCKFILE_MISSING.with_command(install_command).sentence()}"
    )


def is_known_package(folder: Path, read: ReadPackage) -> bool:
    """Whether *folder*, directly in ``apm_modules/`` or ``_local/``, is one package.

    ``_local/<name>`` always is. Install also writes a package with an ``alias:``
    directly in ``apm_modules/``: that needs a file only a package root has, since an
    owner folder holds nothing but repositories, and no other package in it.
    """
    if folder.is_symlink():
        return False  # read without apm.lock.yaml only as unread (5045549785)
    if folder.parent.name == "_local" and not _LOCAL_SLOT.fullmatch(folder.name):
        return True
    try:
        if not _has_root_file(folder):
            return False
        return not any(True for _ in _executables_below(folder, read, apart=_PACKAGE_FOLDERS)) and (
            not _holds_pinned_package(folder)
        )
    except OSError:  # the walk reports a folder that cannot be read
        return False


def _unread_in(folder: Path, read: ReadPackage) -> list[tuple[Path, str]]:
    """What declares executables in *folder*, itself included.

    Read as one package, *folder* can show executables the walk finds in none of its
    folders, such as the ``package.json`` of an ``owner/hooks`` repository. Those
    folders are named then.
    """
    if folder.is_symlink():
        return [(folder, _UNCHECKED)]
    found = list(_executables_below(folder, read))
    try:
        if found or not read(folder).has_executables:
            return found
    except OSError:
        return [(folder, "cannot be read")]
    parts = [folder / name for name in _PACKAGE_FOLDERS if (folder / name).is_dir()]
    return [(part, _UNCHECKED) for part in parts or [folder]]


def _executables_below(
    folder: Path, read: ReadPackage, *, apart: tuple[str, ...] = ()
) -> Iterator[tuple[Path, str]]:
    """Each folder below *folder* that declares executables, and what it declares.

    The folders directly in *folder* named in *apart* are left out.

    An explicit stack: no depth limit hides a package or ends in a RecursionError.
    A folder that cannot be read is reported, never taken as having none. A linked
    folder is read but not walked, so a link cannot loop.
    """
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            if current != folder and _may_declare_executables(current):
                declaration = read(current)
                if declaration.has_executables:
                    yield current, declaration.summary_line()
                    continue
            if current != folder and current.is_symlink():
                yield current, _UNCHECKED
                continue
            children = _child_folders(current, links=True)
        except OSError:
            yield current, "cannot be read"
            continue
        pending.extend(child for child in children if current != folder or child.name not in apart)


def _may_declare_executables(folder: Path) -> bool:
    """Whether *folder* has anything the scan reads executables from.

    ``skills/`` is left out: the walk reaches each skill in it and names that one.
    """
    return _has_root_file(folder) or any(
        (folder / name).is_dir() for name in _PACKAGE_FOLDERS if name != "skills"
    )


def _has_root_file(folder: Path) -> bool:
    return manifest_file(folder).is_file() or any((folder / name).is_file() for name in _ROOT_FILES)


def _holds_pinned_package(folder: Path) -> bool:
    """Whether install wrote the pin of another package anywhere below *folder*."""
    pending = _child_folders(folder)
    while pending:
        current = pending.pop()
        if (current / MARKER_FILENAME).is_file():
            return True
        pending.extend(_child_folders(current))
    return False


def _child_folders(folder: Path, *, links: bool = False) -> list[Path]:
    return [
        child
        for child in sorted(folder.iterdir(), reverse=True)
        if child.name != ".git" and child.is_dir() and (links or not child.is_symlink())
    ]
