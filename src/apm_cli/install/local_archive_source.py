"""A local dependency declared by the path of an ``apm pack`` bundle archive (#6823).

``apm install ./bundle.zip`` declares the archive the way ``apm install ./bundle``
declares the folder. Every reader of the dependency reads the archive's extracted
bundle root, which the local-bundle detector extracts through the archive guard
(:mod:`apm_cli.utils.archive`) once per archive content and process; the image under
``apm_modules/_local`` is then written from that root exactly as from a folder.
"""

from __future__ import annotations

import atexit
import hashlib
import shutil
from pathlib import Path

from ..bundle.local_bundle import names_bundle_archive

_EXTRACTED: dict[tuple[Path, str], Path] = {}


def is_local_archive(path: Path) -> bool:
    """Whether *path* names a bundle archive rather than a single-file primitive."""
    return names_bundle_archive(path)


def local_source_root(path: Path) -> Path:
    """*path*, or its extracted bundle root when it names a bundle archive: the
    directory every content reader of a local dependency reads."""
    return extracted_archive_root(path) if path.is_file() and is_local_archive(path) else path


def _digest(archive: Path) -> str:
    """The archive's sha256, streamed: memory stays one chunk whatever its size.

    cost: one sequential read of the archive per install, before the guard extracts it.
    """
    digest = hashlib.sha256()
    with archive.open("rb") as handle:  # sealed-source-exempt: keys the extraction only
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extracted_archive_root(archive: Path) -> Path:
    """The extracted bundle root of *archive*; a changed archive extracts again.

    Raises:
        ValueError: *archive* is not an APM bundle archive, or the archive guard
            refused a member (path traversal, a link, an oversized entry).
    """
    from apm_cli.bundle.local_bundle import detect_local_bundle

    key = (archive, _digest(archive))
    root = _EXTRACTED.get(key)
    if root is not None and root.is_dir():
        return root
    info = detect_local_bundle(archive)
    if info is None or info.source_dir is None:
        raise ValueError(
            f"{archive.name} is not an APM bundle archive (no plugin.json at its root). "
            "Declare a bundle archive, or the folder that holds plugin.json."
        )
    if info.temp_dir is not None:
        atexit.register(shutil.rmtree, info.temp_dir, True)
    _EXTRACTED[key] = Path(info.source_dir)
    return _EXTRACTED[key]
