"""Verified package image selection for read-only LSP and MCP discovery."""

from __future__ import annotations

import hashlib
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.scope import manifest_file
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.models.patch_registration import is_link_or_reparse
from apm_cli.utils.content_hash import compute_native_bundle_hash
from apm_cli.utils.path_security import ensure_path_within

if TYPE_CHECKING:
    from collections.abc import Mapping

    from apm_cli.deps.patch_evidence import PreparedPatchEvidence


class ServiceSourceError(ValueError):
    """A service reader could not verify an effective package source."""


@dataclass(frozen=True)
class EffectiveServiceSource:
    path: Path
    evidence: PreparedPatchEvidence | LockedDependency
    storage_root: Path | None = None

    @property
    def package(self) -> str:
        if isinstance(self.evidence, LockedDependency):
            return self.evidence.get_unique_key()
        return self.evidence.record.package

    def __post_init__(self) -> None:
        """Bind service reads to the actual prepared image, including file modes."""
        try:
            self._verify_image()
        except (OSError, ValueError) as exc:
            raise ServiceSourceError(f"{self.package}: {exc}") from exc

    def _verify_image(self) -> None:
        info = self.path.lstat()
        if not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
            raise ValueError("expected a regular image directory")
        if isinstance(self.evidence, LockedDependency):
            from apm_cli.deps.carried_license import carried_license_paths
            from apm_cli.native_plugins.layout import checked_prepared_path
            from apm_cli.utils.content_hash import verify_package_hash

            row = self.evidence
            if (
                row.patch is not None
                or row.is_local_source
                or row.replacement is not None
                or not row.content_hash_framed
                or not row.content_hash
                or not verify_package_hash(
                    checked_prepared_path(self.path),
                    row.content_hash,
                    framed=True,
                    exclude=carried_license_paths(row.carried_licenses),
                )
            ):
                raise ValueError("upstream service source differs from verified evidence")
            return
        if compute_native_bundle_hash(self.path) != self.evidence.record.image_hash:
            raise ValueError("image fingerprint differs from prepared evidence")

    def persistent(self, modules_dir: Path, *, publish: bool) -> EffectiveServiceSource:
        """Bind service discovery to a durable, verified package image."""
        if isinstance(self.evidence, LockedDependency):
            self.manifest(self.package)
            return self
        from apm_cli.native_plugins.layout import prepared_generation_path, publish_prepared_payload

        record = self.evidence.record
        self.manifest(record.package)
        identity = hashlib.sha256(record.package.encode("utf-8")).hexdigest()
        image = record.image_hash.removeprefix("sha256:")
        destination = prepared_generation_path(
            modules_dir, Path(".apm-patch-services") / identity / image / "payload"
        )
        if publish and not destination.exists():
            publish_prepared_payload(
                destination,
                self.path,
                lambda staging: EffectiveServiceSource(staging, self.evidence).manifest(
                    record.package
                ),
            )
        return EffectiveServiceSource(destination, self.evidence, storage_root=modules_dir)

    def runtime_path(
        self, value: str | None, modules_dir: Path, *, directory: bool = False
    ) -> str | None:
        """Resolve explicit package-relative runtime references inside a durable image."""
        from apm_cli.models.patch_registration import portable_patch_parts

        if not value or not value.startswith(("./", ".\\")):
            return value
        key = self.package
        try:
            parts = portable_patch_parts(value[2:].replace("\\", "/"))
            root = self.persistent(self.storage_root or modules_dir, publish=False).path
            current = root
            for part in parts:
                current /= part
                mode = current.lstat()
                if is_link_or_reparse(mode):
                    raise ValueError("linked runtime path")
            expected = stat.S_ISDIR if directory else stat.S_ISREG
            if not expected(mode.st_mode):
                raise ValueError("unexpected runtime path type")
            return str(ensure_path_within(current, root))
        except (OSError, ValueError) as exc:
            raise ServiceSourceError(f"{key}: cannot verify package-relative runtime path") from exc

    def manifest(self, key: str, dependency: LockedDependency | None = None) -> Path:
        try:
            if key != self.package:
                raise ValueError("canonical package identity differs from prepared evidence")
            if dependency is not None:
                if isinstance(self.evidence, LockedDependency):
                    if (
                        dependency.patch is not None
                        or dependency.get_unique_key() != self.package
                        or dependency.content_hash != self.evidence.content_hash
                    ):
                        raise ValueError("upstream service ownership differs from the lockfile")
                else:
                    self.evidence.bind(dependency)
            self._verify_image()
            path = manifest_file(self.path)
            try:
                info = path.lstat()
            except FileNotFoundError:
                # The verified image can be a manifest-less skill package.
                # Discovery retains the normal package-kind rules for absence.
                return path
            if not stat.S_ISREG(info.st_mode) or is_link_or_reparse(info):
                raise ValueError("effective manifest must be a regular file")
            return ensure_path_within(path, self.path)
        except (OSError, ValueError) as exc:
            raise ServiceSourceError(
                f"Cannot read effective service source for {key}: {exc}"
            ) from exc


def upstream_service_source(
    lock, modules_dir: Path, row: LockedDependency
) -> EffectiveServiceSource | None:
    """Recover upstream routing from an owned service command recorded in the lock."""
    if row.patch is not None or row.is_local_source or row.replacement is not None:
        return None
    key = row.get_unique_key()
    identity = hashlib.sha256(key.encode("utf-8")).hexdigest()
    managed = modules_dir / ".apm-patch-services" / identity
    for configs, provenance, owner, service in (
        (lock.mcp_configs, lock.mcp_config_provenance, key, "mcp"),
        (lock.lsp_configs, lock.lsp_config_provenance, f"package:{key}", "lsp"),
    ):
        for name, config in configs.items():
            command = config.get("command") if isinstance(config, dict) else None
            if provenance.get(name) == owner and isinstance(command, str):
                path = Path(command)
                if not path.is_absolute():
                    continue
                source = row.to_dependency_ref().get_install_path(modules_dir)
                if path.is_relative_to(managed):
                    return EffectiveServiceSource(source, row)
                if path.is_relative_to(source):
                    from apm_cli.models.apm_package import APMPackage

                    verified = EffectiveServiceSource(source, row)
                    package = APMPackage.from_apm_yml(verified.manifest(key), create_config=False)
                    declarations = (
                        package.get_mcp_dependencies()
                        if service == "mcp"
                        else package.get_lsp_dependencies()
                    )
                    if any(
                        dep.name == name
                        and isinstance(dep.command, str)
                        and dep.command.startswith(("./", ".\\"))
                        for dep in declarations
                    ):
                        return verified
    return None


def upstream_service_sources(lock, modules_dir: Path) -> dict[str, EffectiveServiceSource]:
    return {
        key: source
        for key, row in lock.dependencies.items()
        if (source := upstream_service_source(lock, modules_dir, row)) is not None
    }


def locked_persistent_service_source(
    modules_dir: Path, row: LockedDependency
) -> EffectiveServiceSource:
    from apm_cli.deps.patch_evidence import PreparedPatchEvidence
    from apm_cli.native_plugins.layout import prepared_generation_path

    patch = row.patch
    if patch is None:
        raise ServiceSourceError("missing prior retained service evidence")
    identity = hashlib.sha256(patch.package.encode("utf-8")).hexdigest()
    image = patch.image_hash.removeprefix("sha256:")
    path = prepared_generation_path(
        modules_dir, Path(".apm-patch-services") / identity / image / "payload"
    )
    return EffectiveServiceSource(path, PreparedPatchEvidence(patch, row.content_hash), modules_dir)


@dataclass(frozen=True)
class ServicePackageSources:
    claude_native_keys: frozenset[str] = frozenset()
    effective_sources: Mapping[str, EffectiveServiceSource] | None = None


def render_effective_mcp_paths(dependency, source: EffectiveServiceSource, modules_dir: Path):
    """Keep registry and remote transports intact while binding authored local paths."""
    from dataclasses import replace

    if not dependency.is_self_defined or dependency.transport != "stdio":
        return dependency
    args = dependency.args
    if isinstance(args, list):
        args = [source.runtime_path(arg, modules_dir) for arg in args]
    return replace(
        dependency,
        command=source.runtime_path(dependency.command, modules_dir),
        args=args,
        cwd=source.runtime_path(dependency.cwd, modules_dir, directory=True),
    )


def effective_service_manifest(
    key: str,
    dependency: LockedDependency | None,
    sources: Mapping[str, EffectiveServiceSource] | None,
) -> Path | None:
    """Return a verified manifest or explicitly refuse a missing locked image."""
    image = sources.get(key) if sources is not None else None
    if image is not None:
        return image.manifest(key, dependency)
    if dependency is not None and dependency.patch is not None:
        raise ServiceSourceError(f"Verified patched service source is unavailable for {key}")
    return None
