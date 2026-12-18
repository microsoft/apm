"""Optional retained-patch evidence attached to a canonical lockfile dependency."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .lockfile import LockedDependency

_SHA256 = re.compile(r"sha256:[0-9a-f]{64}")


def is_sha256(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


@dataclass(frozen=True)
class LockedPatchEvidence:
    """Bind an exact artifact and prepared image to one dependency row."""

    package: str
    path: str
    hash: str
    image_hash: str
    skipped: bool = False

    @classmethod
    def from_lock_data(cls, data: object) -> LockedPatchEvidence:
        if not isinstance(data, dict) or not {"package", "path", "hash", "image_hash"} <= set(
            data
        ) <= {"package", "path", "hash", "image_hash", "skipped"}:
            raise ValueError("expected patch package, path, hash, and image_hash")
        if type(data.get("skipped", False)) is not bool:
            raise ValueError("patch skipped must be a boolean")
        return cls(**data)

    def to_lock_data(self) -> dict[str, str | bool]:
        return {
            "package": self.package,
            "path": self.path,
            "hash": self.hash,
            "image_hash": self.image_hash,
            **({"skipped": True} if self.skipped else {}),
        }

    def validate_for(self, dependency: LockedDependency) -> None:
        from apm_cli.models.patch_registration import patch_artifact_parts

        if self.package != dependency.get_unique_key():
            raise ValueError("patch package does not match canonical dependency identity")
        if (
            dependency.depth != 1
            or dependency.is_local_source
            or dependency.replacement is not None
        ):
            raise ValueError("patch evidence requires an original remote root dependency")
        if not isinstance(self.path, str):
            raise ValueError("patch path must be a project-relative .patch path")
        patch_artifact_parts(self.path)
        if not all(
            is_sha256(value) for value in (self.hash, self.image_hash, dependency.content_hash)
        ):
            raise ValueError("patch evidence requires SHA-256 artifact, image, and upstream hashes")


@dataclass(frozen=True)
class PreparedPatchEvidence:
    """Evidence from an actual image. It carries no deployment claims."""

    record: LockedPatchEvidence
    upstream_content_hash: str

    def bind(self, dependency: LockedDependency) -> LockedDependency:
        """Bind to a matching upstream row without modifying its hash or ledger."""
        self.record.validate_for(dependency)
        if dependency.content_hash != self.upstream_content_hash:
            raise ValueError("prepared patch upstream hash does not match the lockfile row")
        if dependency.patch is not None and dependency.patch != self.record:
            raise ValueError("prepared patch conflicts with the lockfile row")
        return replace(dependency, patch=self.record)
