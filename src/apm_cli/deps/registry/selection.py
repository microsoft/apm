"""Place the part of a registry archive that a dependency's ``path:`` selects.

A registry serves whole packages, so a virtual dependency's archive is
extracted aside and only the selected directory or file reaches the install
target, as the Git and proxy downloads do.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from ...models.dependency.reference import DependencyReference
from ...utils.file_ops import robust_copy_entry
from ...utils.path_security import ensure_path_within
from ..carried_license import RepositoryLicense, read_repository_license
from ..virtual_file import materialize_virtual_file_package
from .extractor import extract_archive


class SelectionNotFoundError(Exception):
    """The archive does not hold the directory or file that ``path:`` names."""


def extract_selection(
    dep_ref: DependencyReference,
    subpath: str,
    archive_bytes: bytes,
    expected_digest: str,
    target_path: Path,
    *,
    content_type: str | None,
) -> tuple[str, RepositoryLicense | None]:
    """Verify the archive, then write its *subpath* into *target_path*.

    Returns the archive's sha256 and, for a selected directory, the licence it
    inherits from the rest of the package. The digest covers the whole archive.
    """
    from ...config import get_apm_temp_dir

    with tempfile.TemporaryDirectory(dir=get_apm_temp_dir()) as temp_dir:
        package_root = Path(temp_dir) / "package"
        package_root.mkdir()
        digest = extract_archive(
            archive_bytes, expected_digest, package_root, content_type=content_type
        )
        selected = package_root / subpath
        ensure_path_within(selected, package_root)
        if dep_ref.is_virtual_file():
            if not selected.is_file():
                raise SelectionNotFoundError(f"file {subpath!r} not found")
            materialize_virtual_file_package(
                dep_ref, target_path, selected.name, selected.read_bytes()
            )
            return digest, None
        if not selected.is_dir():
            raise SelectionNotFoundError(f"directory {subpath!r} not found")
        for entry in selected.iterdir():
            robust_copy_entry(entry, target_path / entry.name)
        return digest, read_repository_license(package_root, subpath)
