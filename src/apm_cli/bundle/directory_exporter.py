"""Publish a staged Claude bundle into a shared directory without deleting it."""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path
from typing import Any

from ..deps.lockfile import resolve_lockfile_path_for_read
from ..deps.lockfile_regular import read_lockfile_text
from ..utils.atomic_io import atomic_copy_if_unchanged, lstat_identity
from ..utils.helpers import plugin_json_candidates
from ..utils.path_security import is_link_stat
from ..utils.yaml_io import dump_yaml, load_yaml_str
from .formats import BundleFormat
from .packer import PackResult


def _destination(root: Path, relative: str) -> Path:
    """Resolve a bundle member without accepting links or non-directory parents."""
    name = Path(relative)
    if name.is_absolute() or ".." in name.parts or not name.parts:
        raise ValueError(f"Cannot overwrite invalid bundle path: {relative}")
    path = root / name
    for parent in (path, *path.parents):
        try:
            linked = is_link_stat(parent.lstat())
        except FileNotFoundError:
            linked = False
        if linked:
            raise ValueError(f"Cannot overwrite a linked path: {parent}")
        if parent != path and parent.exists() and not parent.is_dir():
            raise ValueError(f"Cannot overwrite a non-directory parent: {parent}")
    if path.exists() and not path.is_file():
        raise ValueError(f"Cannot overwrite a non-file: {path}")
    return path


def _inventory(data: Any) -> dict[str, str]:
    """Read plugin inventory evidence from the lock document."""
    pack = data.get("pack") if isinstance(data, dict) else None
    if not isinstance(pack, dict) or pack.get("format") != BundleFormat.CLAUDE_PLUGIN.lock_value:
        return {}
    files = pack.get("bundle_files")
    return files if isinstance(files, dict) else {}


def _previous_files(root: Path, preserved: set[str]) -> dict[str, tuple | None]:
    """Carry each identity observed before validating its recorded content into publication."""
    lock = _destination(root, "apm.lock.yaml")
    if not lock.exists():
        return {}
    try:
        data = load_yaml_str(read_lockfile_text(lock))
    except Exception:
        return {}
    files = _inventory(data)
    identities = {}
    for relative, digest in files.items():
        if not isinstance(relative, str) or not isinstance(digest, str):
            raise ValueError("Cannot overwrite an invalid bundle inventory")
        path = _destination(root, relative)
        identity = lstat_identity(path)
        identities[relative] = identity
        if relative in preserved or identity is None:
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Cannot overwrite modified generated file: {path}")
    return identities


def _publish(
    staged: Path,
    output: Path,
    source_paths: dict[str, Path],
    source_lock: Path,
    source_identity: tuple | None,
    *,
    dry_run: bool,
) -> None:
    """Preflight all collisions, preserving source primitives already at their destination."""
    preserved = {
        name
        for name, source in source_paths.items()
        if source.absolute() == (output / name).absolute()
    }
    previous = _previous_files(output, preserved)
    if lstat_identity(source_lock) != source_identity:
        raise ValueError(f"Cannot pack a concurrently changed source lockfile: {source_lock}")
    sources = {p.relative_to(staged).as_posix(): p for p in staged.rglob("*") if p.is_file()}
    planned = []
    for relative, source in sources.items():
        destination = _destination(output, relative)
        identity = previous.get(relative) if relative in previous else lstat_identity(destination)
        if destination.absolute() == source_lock.absolute():
            identity = source_identity
        if relative in preserved:
            if destination.read_bytes() != source.read_bytes():
                raise ValueError(f"Cannot overwrite source primitive: {destination}")
            continue
        if identity is not None:
            owned = relative in previous
            if relative == "apm.lock.yaml":
                owned = bool(previous) or (
                    destination.absolute() == source_lock.absolute() and source_identity is not None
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
    project_root = Path(project_root).resolve()
    source_lock = resolve_lockfile_path_for_read(project_root, read_only=True)
    source_identity = lstat_identity(source_lock)
    source_data = (
        load_yaml_str(read_lockfile_text(source_lock)) if source_identity is not None else None
    )
    generated = {
        path
        for path in plugin_json_candidates(project_root)
        if path.relative_to(project_root).as_posix() in _inventory(source_data)
    }
    with tempfile.TemporaryDirectory(prefix="apm-directory-") as temporary:
        result = export_claude_plugin_bundle(
            project_root=project_root,
            output_dir=Path(temporary),
            target=target,
            force=force,
            logger=logger,
            source_read_only=True,
            generated_manifests=generated,
        )
        if Path(output_dir).resolve() == project_root and isinstance(source_data, dict):
            staged_lock = result.bundle_path / "apm.lock.yaml"
            source_data["pack"] = load_yaml_str(read_lockfile_text(staged_lock))["pack"]
            dump_yaml(source_data, staged_lock)
        _publish(
            result.bundle_path,
            Path(output_dir),
            result.source_paths,
            source_lock,
            source_identity,
            dry_run=dry_run,
        )
        result.bundle_path = Path(output_dir)
        return result
