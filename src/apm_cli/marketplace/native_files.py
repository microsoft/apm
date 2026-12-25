"""Stage local marketplace plugin outputs before the catalog is written."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from ..bundle.plugin_exporter import export_plugin_bundle, plugin_staging_inputs
from ..bundle.plugin_layout import PLUGIN_ROOT_DIRS
from ..core.plugin_manifest import PLUGIN_ECOSYSTEM_PATHS
from ..core.scope import manifest_file
from ..deps.lockfile import LockFile, resolve_lockfile_path_for_read
from ..models.apm_package import APMPackage
from ..utils.atomic_io import atomic_copy_if_unchanged, lstat_identity
from ..utils.path_security import ensure_path_within, has_symlink_component, is_link_stat
from .migration import ConfigSource, detect_config_source, load_marketplace_config

if TYPE_CHECKING:
    from ..core.build_orchestrator import BuildOptions
    from ..core.command_logger import CommandLogger


_RESOURCE_PREFIXES = tuple(f"{folder}/" for folder in PLUGIN_ROOT_DIRS)
_RECORD = "marketplace-native.json"
_FILES = ("plugin.json", ".mcp.json", "hooks.json", PLUGIN_ECOSYSTEM_PATHS["claude"])


def _regular(path: Path) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if is_link_stat(info) or not path.is_file():
        raise ValueError(f"Expected a regular file at {path}")
    return path.read_bytes()


def _native_name(name: str) -> bool:
    return name in _FILES or (
        name.startswith(_RESOURCE_PREFIXES)
        and not any(c in name for c in ("\\", ":", "\0"))
        and all(part not in ("", ".", "..") for part in name.split("/"))
    )


def _ownership(path: Path) -> dict[str, dict[str, str]]:
    raw = _regular(path)
    if raw is None:
        return {}
    try:
        record = json.loads(raw)
        if isinstance(record, dict) and set(record) == {"apm-native-v1"}:
            entries = record["apm-native-v1"]
            if isinstance(entries, dict) and all(
                isinstance(hashes, dict)
                and all(_native_name(name) for name in hashes)
                and all(isinstance(v, str) and len(v) == 64 for v in hashes.values())
                for hashes in entries.values()
            ):
                return entries
    except ValueError:
        pass
    raise ValueError(f"Cannot overwrite authored file {path}")


def _staging_inputs(root: Path) -> set[Path] | None:
    """Include exporter metadata and generated destinations even with explicit includes."""
    manifest = manifest_file(root)
    includes = APMPackage.from_apm_yml(manifest).includes
    if not isinstance(includes, list):
        # Without includes, hook resources may refer to arbitrary project files.
        return None
    paths = {root / name.replace("\\", "/") for name in includes}
    paths.update(root / name for name in (*_FILES, ".lsp.json", "apm_modules", "apm.lock.yaml"))
    lock_path = resolve_lockfile_path_for_read(root, read_only=True)
    paths.add(lock_path)
    paths.update(plugin_staging_inputs(root, includes, LockFile.read(lock_path)))
    paths.add(manifest)
    return paths


def _render(root: Path, owned: dict[str, str]) -> dict[str, tuple[bytes, int]]:
    # The exporter reads manifests, hooks and MCP configuration as inputs.
    # Hide our own outputs so changes to the sources survive a second pack.
    with TemporaryDirectory() as temp:
        source = Path(temp) / "source" / root.name

        inputs = _staging_inputs(root)

        def ignore(folder, names):
            parent = Path(folder)
            excluded = {".git", ".venv", "node_modules"}
            for name in names:
                path = parent / name
                if (
                    name in excluded
                    or path.relative_to(root).as_posix() in owned
                    or (
                        inputs is not None
                        and not any(
                            path.is_relative_to(p) or p.is_relative_to(path) for p in inputs
                        )
                    )
                ):
                    excluded.add(name)
                elif is_link_stat(path.lstat()):
                    raise ValueError(f"Cannot stage linked plugin input {path}")
                elif (
                    path == root / ".apm"
                    and path.is_dir()
                    and set(path.iterdir()) == {path / _RECORD}
                ):
                    # A state-only directory must not suppress the root plugin layout.
                    excluded.add(name)
            return excluded

        shutil.copytree(root, source, ignore=ignore, symlinks=True)
        result = export_plugin_bundle(source, Path(temp) / "out")
        bundle = result.bundle_path
        files = [bundle / name for name in _FILES if (bundle / name).is_file()]
        # Include the exported script tree, including sibling resources and
        # package.json files generated for JavaScript module resolution.
        if (bundle / "hooks.json").is_file():
            files.extend(sorted(p for p in (bundle / "hooks").rglob("*") if p.is_file()))
            # Only publish resources selected by the exporter, not unrelated skills.
            # Root scripts outside the deployed layouts already run in place.
            files.extend(
                bundle / name
                for name in result.hook_files
                if name.startswith(_RESOURCE_PREFIXES) and not name.startswith("hooks/")
            )
        generated = {}
        for path in files:
            name = path.relative_to(bundle).as_posix()
            if not _native_name(name):
                raise ValueError(f"Invalid exported hook path {name}")
            data = path.read_bytes()
            if name not in _FILES and _regular(source / name) == data:
                # A native hook can already live at its final path.
                continue
            generated[name] = (data, path.stat().st_mode & 0o777)
        return generated


def _reserve(reserved: set[Path], path: Path) -> None:
    """Every output is a file, so none may be another output's directory."""
    for other in reserved:
        if path == other:
            raise ValueError(f"Multiple writers for {path}")
        if path.is_relative_to(other) or other.is_relative_to(path):
            raise ValueError(f"Multiple writers for overlapping paths: {path} and {other}")
    reserved.add(path)


@dataclass
class NativePlan:
    project: Path
    writes: list[tuple[Path, bytes, tuple | None]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    drift: list[str] = field(default_factory=list)
    modes: dict[Path, int] = field(default_factory=dict)

    def validate_destination(self, path: Path) -> None:
        ensure_path_within(path, self.project)
        if has_symlink_component(self.project, path, raise_on_error=True):
            raise ValueError(f"Cannot publish through a linked path: {path}")
        # A command-scoped link check may predate staging. Recheck the live path.
        if path.resolve() != self.project / path.relative_to(self.project):
            raise ValueError(f"Destination changed while packing: {path}")

    def add(self, root: Path, check: bool, reserved: set[Path], owned: dict[str, str]) -> None:
        generated = _render(root, owned)
        for name, (data, mode) in generated.items():
            path = root / name
            self.validate_destination(path)
            _reserve(reserved, path)
            expected = lstat_identity(path)
            old = _regular(path)
            changed = old != data or (
                name not in _FILES and (path.stat().st_mode & 0o111) != (mode & 0o111)
            )
            if check:
                if old is None:
                    self.notices.append(
                        f"Missing generated file {path}. Run pack --marketplace all to publish it."
                    )
                elif name in owned and changed:
                    self.drift.append(f"Generated file differs: {path}")
                continue
            if old is not None and hashlib.sha256(old).hexdigest() != owned.get(name):
                raise ValueError(f"Cannot overwrite authored or edited file {path}")
            if changed:
                self.writes.append((path, data, expected))
                self.modes[path] = mode
            owned[name] = hashlib.sha256(data).hexdigest()

    def publish(self) -> None:
        # Refuse a changed plan before publishing even the first plugin file.
        for path, _, _ in self.writes:
            self.validate_destination(path)
        with TemporaryDirectory() as temp:
            for index, (path, data, identity) in enumerate(self.writes):
                stage = Path(temp) / str(index)
                self.validate_destination(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                stage.write_bytes(data)
                if path in self.modes:
                    stage.chmod(self.modes[path])
                self.validate_destination(path)
                if not atomic_copy_if_unchanged(stage, path, identity):
                    raise ValueError(f"File changed while packing: {path}")


def prepare_native_files(options: BuildOptions, check: bool, logger: CommandLogger) -> NativePlan:
    from ..bundle.pack_policy import pack_policy_preflight
    from ..core.plugin_manifest import project_manifest_ecosystems
    from ..models.manifest_targets import manifest_target_restriction
    from ..utils.yaml_io import load_yaml
    from .output_profiles import MARKETPLACE_OUTPUTS, resolve_effective_output_path

    project = options.project_root.resolve()
    plan = NativePlan(project)
    if detect_config_source(project) == ConfigSource.NONE:
        return plan
    config = load_marketplace_config(project, warn_callback=lambda _: None)
    active = [
        name
        for name in config.outputs
        if options.marketplace_formats is None or name in options.marketplace_formats
    ]
    if not active:
        return plan

    reserved: set[Path] = set()
    for name in active:
        if name in MARKETPLACE_OUTPUTS:
            output = resolve_effective_output_path(
                config, MARKETPLACE_OUTPUTS[name], project, options.marketplace_path_overrides
            )
            _reserve(reserved, ensure_path_within(output, project))
    if options.apm_yml_path.is_file():
        targets = manifest_target_restriction(
            load_yaml(options.apm_yml_path) or {}, options.apm_yml_path
        )
        for ecosystem in project_manifest_ecosystems(targets, options.bundle_format):
            _reserve(reserved, project / PLUGIN_ECOSYSTEM_PATHS[ecosystem])

    record = project / ".apm" / _RECORD
    plan.validate_destination(record)
    _reserve(reserved, record)
    identity = lstat_identity(record)
    entries = _ownership(record)
    seen = set()
    for entry in config.packages:
        if not entry.is_local:
            continue
        root = project / entry.source
        if root in seen:
            continue
        seen.add(root)
        if (
            not root.resolve().is_relative_to(project.resolve())
            or root.resolve() != project.resolve() / entry.source
        ):
            raise ValueError(f"Invalid local plugin path {root}")
        if manifest_file(root).is_file():
            plan.notices.extend(pack_policy_preflight(root, logger))
            key = "./" if root == project else "./" + root.relative_to(project).as_posix()
            plan.add(root, check, reserved, entries.setdefault(key, {}))
    if not check and plan.writes:
        raw = (json.dumps({"apm-native-v1": entries}, sort_keys=True, indent=2) + "\n").encode()
        if raw != _regular(record):
            plan.writes.append((record, raw, identity))
    return plan
