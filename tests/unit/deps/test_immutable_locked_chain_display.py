"""The locked chain of a frozen requirement conflict masks a credential-shaped ref (#5950)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.apm_resolver import APMDependencyResolver
from apm_cli.deps.lockfile import LockedDependency, LockFile

from .test_immutable_requirement_conflicts import NEW, OLD, _manifest, _project

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-value-rendering")]


def test_frozen_locked_chain_masks_an_access_shaped_locked_ref(tmp_path: Path) -> None:
    _project(tmp_path, OLD, NEW)
    _manifest(tmp_path, "consumer", ["org/parent"])
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="org/parent", resolved_commit="c" * 40))
    lock.add_dependency(
        LockedDependency(
            repo_url="org/shared", resolved_ref="token=S3CRETVALUE0123", resolved_commit=OLD
        )
    )

    graph = APMDependencyResolver(existing_lockfile=lock, frozen=True).resolve_dependencies(
        tmp_path
    )

    errors = " ".join(graph.resolution_errors)
    assert "apm.lock.yaml -> org/shared@token=********" in errors
    assert "S3CRET" not in errors


def test_frozen_declared_chain_masks_an_access_shaped_parent_ref(tmp_path: Path) -> None:
    """#6818 review: the declared chain names each ancestor's ref, masked like the lock's."""
    _project(tmp_path, OLD, NEW)
    _manifest(tmp_path, "consumer", ["org/parent#token=S3CRETVALUE0123"])
    lock = LockFile()
    lock.add_dependency(
        LockedDependency(
            repo_url="org/parent", resolved_ref="token=S3CRETVALUE0123", resolved_commit="c" * 40
        )
    )
    lock.add_dependency(LockedDependency(repo_url="org/shared", resolved_commit=OLD))

    graph = APMDependencyResolver(existing_lockfile=lock, frozen=True).resolve_dependencies(
        tmp_path
    )

    errors = " ".join(graph.resolution_errors)
    assert "S3CRET" not in errors, errors
    assert "org/parent@token=********" in errors, errors
