"""Publish a staged Claude bundle into a shared directory without deleting it."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any

from ..deps.lockfile import LockFile
from ..utils.atomic_io import atomic_copy_if_unchanged, lstat_identity
from ..utils.yaml_io import load_yaml
from .formats import BundleFormat
from .packer import PackResult


def _destination(root: Path, relative: str) -> Path:
    """Resolve a bundle member without accepting links or non-directory parents."""
    name = Path(relative)
    if name.is_absolute() or ".." in name.parts or not name.parts:
        raise ValueError(f"Cannot overwrite invalid bundle path: {relative}")
    path = root / name
    for parent in (path, *path.parents):
        if parent.is_symlink():
            raise ValueError(f"Cannot overwrite a linked path: {parent}")
        if parent != path and parent.exists() and not parent.is_dir():
            raise ValueError(f"Cannot overwrite a non-directory parent: {parent}")
    if path.exists() and not path.is_file():
        raise ValueError(f"Cannot overwrite a non-file: {path}")
    return path


def _previous_files(root: Path, preserved: set[str]) -> dict[str, str]:
    """Read the previous plugin inventory only when every recorded file is unchanged."""
    lock = _destination(root, "apm.lock.yaml")
    if not lock.exists():
        return {}
    try:
        data = load_yaml(lock)
    except Exception:
        return {}
    pack = data.get("pack") if isinstance(data, dict) else None
    if not isinstance(pack, dict) or pack.get("format") != BundleFormat.CLAUDE_PLUGIN.lock_value:
        return {}
    files = pack.get("bundle_files")
    if not isinstance(files, dict) or not files:
        return {}
    for relative, digest in files.items():
        if not isinstance(relative, str) or not isinstance(digest, str):
            raise ValueError("Cannot overwrite an invalid bundle inventory")
        path = _destination(root, relative)
        if relative in preserved or not path.exists():
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Cannot overwrite modified generated file: {path}")
    return files


def _publish(
    staged: Path, output: Path, project: Path, source_paths: dict[str, Path], *, dry_run: bool
) -> None:
    """Preflight all collisions, preserving source primitives already at their destination."""
    preserved = {
        name
        for name, source in source_paths.items()
        if source.absolute() == (output / name).absolute()
    }
    previous = _previous_files(output, preserved)
    sources = {p.relative_to(staged).as_posix(): p for p in staged.rglob("*") if p.is_file()}
    planned = []
    for relative, source in sources.items():
        destination = _destination(output, relative)
        identity = lstat_identity(destination)
        if relative in preserved:
            if destination.read_bytes() != source.read_bytes():
                raise ValueError(f"Cannot overwrite source primitive: {destination}")
            continue
        if identity is not None:
            owned = relative in previous
            if relative == "apm.lock.yaml":
                owned = bool(previous) or (
                    output.resolve() == project.resolve() and LockFile.read(destination) is not None
                )
            if not owned:
                raise ValueError(f"Cannot overwrite unrelated file: {destination}")
            if destination.read_bytes() == source.read_bytes():
                continue
        planned.append((source, destination, identity))
    if dry_run:
        return
    for source, destination, identity in sorted(
        planned, key=lambda item: item[1].name == "apm.lock.yaml"
    ):
        _destination(output, destination.relative_to(output).as_posix())
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not atomic_copy_if_unchanged(source, destination, identity):
            raise ValueError(f"Cannot overwrite concurrently changed file: {destination}")


def export_directory_bundle(
    project_root: Path,
    output_dir: Path,
    *,
    target: str | list[str] | None = None,
    archive: bool = False,
    dry_run: bool = False,
    force: bool = False,
    logger: Any = None,
) -> PackResult:
    """Render the unchanged plugin format privately, then publish to the exact output path."""
    from .claude_plugin_exporter import export_claude_plugin_bundle

    if archive:
        raise ValueError("--format directory cannot be combined with --archive")
    with tempfile.TemporaryDirectory(prefix="apm-directory-") as temporary:
        result = export_claude_plugin_bundle(
            project_root=project_root,
            output_dir=Path(temporary),
            target=target,
            force=force,
            logger=logger,
        )
        _publish(
            result.bundle_path,
            Path(output_dir),
            Path(project_root),
            result.source_paths,
            dry_run=dry_run,
        )
        result.bundle_path = Path(output_dir)
        return result
