"""Publish export-patch artifacts before committing their root registrations."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm_cli.core.command_logger import CommandLogger
from apm_cli.models.manifest_io import check_manifest_text, load_manifest
from apm_cli.models.patch_registration import (
    PatchRegistration,
    checked_patch_path,
    checked_root_manifest,
    parse_registrations,
    read_patch_artifact,
    validate_root_patch_registrations,
)
from apm_cli.utils.atomic_io import atomic_write_text
from apm_cli.utils.path_security import read_regular_file
from apm_cli.utils.yaml_io import (
    load_yaml_roundtrip_str,
    yaml_roundtrip_for,
)


@dataclass
class PatchPublication:
    root: Path
    directory: Path
    original: bytes
    manifest: Any
    registrations: dict[str, PatchRegistration]
    originals: dict[str, bytes]

    @classmethod
    def prepare(cls, root: Path, directory: Path) -> PatchPublication:
        """Snapshot the consumer manifest before replay starts."""
        root = root.resolve()
        directory = directory if directory.is_absolute() else root / directory
        if not directory.is_relative_to(root):
            raise ValueError("--keep --out must be inside the project")
        checked_patch_path(root, (directory / "preview.patch").relative_to(root).as_posix())
        path = checked_root_manifest(root)
        original = read_regular_file(path)
        manifest = load_yaml_roundtrip_str(check_manifest_text(path, original.decode("utf-8")))
        originals: dict[str, bytes] = {}
        registrations = validate_root_patch_registrations(root, manifest, snapshot=originals)
        return cls(
            root,
            directory,
            original,
            manifest,
            {entry.package: entry for entry in registrations},
            originals,
        )

    def _assert_manifest_current(self) -> Path:
        path = checked_root_manifest(self.root)
        if read_regular_file(path) != self.original:
            raise ValueError("apm.yml changed during export. Review the changes and retry.")
        return path

    def _plan(
        self, patches: dict[str, str], filenames: dict[str, str], logger: CommandLogger
    ) -> dict[str, bytes]:
        proposed: dict[str, bytes] = {}
        claimed = {entry.path.casefold() for entry in self.registrations.values()}
        for key, text in sorted(patches.items()):
            existing = self.registrations.get(key)
            content = text.encode("utf-8")
            if existing is not None:
                if self.originals[existing.path] != content:
                    raise ValueError(
                        f"{key} already has a different retained patch. "
                        "Export without --keep to a separate "
                        "directory to save the diff."
                    )
                logger.progress(f"Already retained {key} in {existing.path}")
                continue
            path = self._destination(filenames[key], content, claimed)
            claimed.add(path.casefold())
            proposed[path] = content
            self.manifest.setdefault("patches", []).append({"package": key, "path": path})
        return proposed

    def _destination(self, name: str, content: bytes, claimed: set[str]) -> str:
        path = (self.directory / name).relative_to(self.root).as_posix()
        if self._available(path, content, claimed):
            return path
        package, _, ref = name.rpartition("@")
        digest = hashlib.sha256(content).hexdigest()[:12]
        path = (self.directory / f"{package}-{digest}@{ref}").relative_to(self.root).as_posix()
        if not self._available(path, content, claimed):
            raise ValueError(
                f"Retained patch filename collision at {path!r}. Choose another --out."
            )
        return path

    def _available(self, path: str, content: bytes, claimed: set[str]) -> bool:
        target = checked_patch_path(self.root, path)
        return path.casefold() not in claimed and (
            not target.exists()
            or (target.is_file() and read_patch_artifact(self.root, path) == content)
        )

    def publish(
        self,
        patches: dict[str, str],
        filenames: dict[str, str],
        logger: CommandLogger,
        *,
        dry_run: bool,
    ) -> None:
        """Validate the full plan before writing and commit the manifest last."""
        self._assert_manifest_current()
        proposed = self._plan(patches, filenames, logger)
        validate_root_patch_registrations(
            self.root, self.manifest, proposed=self.originals | proposed
        )
        self._check_current({})
        if dry_run:
            for path in proposed:
                logger.progress(f"would write and register {path}")
            logger.success(f"Dry run: would register {len(proposed)} patch file(s).")
            return
        if not proposed:
            return
        rendered = yaml_roundtrip_for(self._assert_manifest_current(), self.manifest)
        for path, content in proposed.items():
            _publish_artifact(self.root, path, content)
        self._commit_manifest(rendered, proposed)
        for path in proposed:
            logger.progress(f"wrote and registered {path}")
        logger.success(f"Registered {len(proposed)} retained patch file(s) in apm.yml.")

    def _check_current(self, proposed: dict[str, bytes]) -> bool:
        for path, expected in (self.originals | proposed).items():
            if read_patch_artifact(self.root, path) != expected:
                raise ValueError(f"Patch {path!r} changed during export. Review and retry.")
        self._assert_manifest_current()
        return True

    def _commit_manifest(self, rendered: str, proposed: dict[str, bytes]) -> None:
        if b"\r\n" in self.original:
            rendered = rendered.replace("\r\n", "\n").replace("\n", "\r\n")
        atomic_write_text(
            self._assert_manifest_current(),
            rendered,
            normalize_line_endings=False,
            before_publish=lambda: self._check_current(proposed),
        )


def _publish_artifact(root: Path, path: str, content: bytes) -> None:
    target = checked_patch_path(root, path)
    if target.exists():
        if read_patch_artifact(root, path) != content:
            raise ValueError(f"Patch destination {path!r} changed. Review and retry.")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target = checked_patch_path(root, path)
    atomic_write_text(
        target,
        content.decode("utf-8"),
        normalize_line_endings=False,
        create_only=True,
        before_publish=lambda: checked_patch_path(root, path) == target,
    )


def guard_plain_export(root: Path, directory: Path, filenames: dict[str, str]) -> None:
    """Keep a plain export from replacing a registered patch, even for another owner."""
    if not directory.is_relative_to(root):
        return
    from apm_cli.core.scope import manifest_file

    data = load_manifest(manifest_file(root))
    if not isinstance(data, dict) or "patches" not in data:
        return
    claimed = {entry.path.casefold() for entry in parse_registrations(data["patches"])}
    for name in filenames.values():
        path = (directory / name).relative_to(root).as_posix()
        if path.casefold() in claimed:
            raise ValueError(f"{path} is registered in apm.yml. Choose another --out directory.")
