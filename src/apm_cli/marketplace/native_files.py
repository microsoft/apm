"""Stage local marketplace plugin outputs before the catalog is written."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from ..bundle.plugin_exporter import export_plugin_bundle
from ..core.scope import manifest_file
from ..utils.atomic_io import atomic_copy_if_unchanged, lstat_identity
from ..utils.path_security import is_link_stat
from .migration import ConfigSource, detect_config_source, load_marketplace_config

_RECORD = ".apm-native-files.json"
_FILES = ("plugin.json", ".mcp.json", "hooks.json", ".claude-plugin/plugin.json")


def _regular(path: Path) -> bytes | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if is_link_stat(info) or not path.is_file():
        raise ValueError(f"Expected a regular file at {path}")
    return path.read_bytes()


def _ownership(path: Path) -> dict[str, str]:
    raw = _regular(path)
    if raw is None:
        return {}
    try:
        record = json.loads(raw)
        if isinstance(record, dict) and set(record) == {"apm-native-v1"}:
            hashes = record["apm-native-v1"]
            if (
                isinstance(hashes, dict)
                and hashes.keys() <= set(_FILES)
                and all(isinstance(v, str) and len(v) == 64 for v in hashes.values())
            ):
                return hashes
    except ValueError:
        pass
    raise ValueError(f"Cannot overwrite authored file {path}")


def _render(root: Path, owned: dict[str, str]) -> dict[str, bytes]:
    # The exporter reads manifests, hooks and MCP configuration as inputs.
    # Hide our own outputs so changes to the sources survive a second pack.
    with TemporaryDirectory() as temp:
        source = Path(temp) / "source" / root.name

        def ignore(folder, names):
            parent = Path(folder)
            excluded = {".git", ".venv", "node_modules", _RECORD}
            for name in names:
                path = parent / name
                if path.relative_to(root).as_posix() in owned:
                    excluded.add(name)
                elif name not in excluded and is_link_stat(path.lstat()):
                    raise ValueError(f"Cannot stage linked plugin input {path}")
            return excluded

        shutil.copytree(root, source, ignore=ignore, symlinks=True)
        bundle = export_plugin_bundle(source, Path(temp) / "out").bundle_path
        return {name: (bundle / name).read_bytes() for name in _FILES if (bundle / name).is_file()}


@dataclass
class NativePlan:
    writes: list[tuple[Path, bytes, tuple | None]] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    drift: list[str] = field(default_factory=list)

    def add(self, root: Path, check: bool) -> None:
        record = root / _RECORD
        identity = lstat_identity(record)
        owned = _ownership(record)
        generated = _render(root, owned)
        for name, data in generated.items():
            path = root / name
            expected = lstat_identity(path)
            old = _regular(path)
            if check:
                if old is None:
                    self.notices.append(
                        f"Missing generated file {path}. Run pack --marketplace all to publish it."
                    )
                elif name in owned and old != data:
                    self.drift.append(f"Generated file differs: {path}")
                continue
            if old is not None and hashlib.sha256(old).hexdigest() != owned.get(name):
                raise ValueError(f"Cannot overwrite authored or edited file {path}")
            if old != data:
                self.writes.append((path, data, expected))
            owned[name] = hashlib.sha256(data).hexdigest()
        if not check:
            raw = (json.dumps({"apm-native-v1": owned}, sort_keys=True, indent=2) + "\n").encode()
            if raw != _regular(record):
                self.writes.append((record, raw, identity))

    def publish(self) -> None:
        with TemporaryDirectory() as temp:
            stage = Path(temp) / "file"
            for path, data, identity in self.writes:
                path.parent.mkdir(exist_ok=True)
                stage.write_bytes(data)
                if not atomic_copy_if_unchanged(stage, path, identity):
                    raise ValueError(f"File changed while packing: {path}")


def prepare_native_files(project: Path, check: bool) -> NativePlan:
    plan = NativePlan()
    if detect_config_source(project) == ConfigSource.NONE:
        return plan
    config = load_marketplace_config(project, warn_callback=lambda _: None)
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
            plan.add(root, check)
    return plan
