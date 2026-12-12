"""Tests for the registry-resolver wiring in ``install/phases/resolve.py``.

Covers:
- ``_lockfile_has_registry_deps`` helper
- ``ctx.registry_resolver`` is constructed when apm.yml has a registries:
  block OR the lockfile carries registry-sourced entries
- ``ctx.registry_resolver`` is left ``None`` for projects without either
- The download_callback dispatch logic — direct call against the inner
  closure is awkward, so we exercise it via a focused fake-resolver test
"""

from __future__ import annotations

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.phases.resolve import (
    _lockfile_has_registry_deps,
    _require_package_registry_feature_if_needed,
)
from tests.utils.config_cache import config_cache_for

pytestmark = pytest.mark.unit


def _set_package_registry(monkeypatch, enabled: bool):
    import apm_cli.config as _conf

    monkeypatch.setattr(
        _conf,
        "_config_cache",
        config_cache_for({"experimental": {"registries": enabled}}),
    )


class TestLockfileHasRegistryDeps:
    def test_none_lockfile_returns_false(self):
        assert _lockfile_has_registry_deps(None) is False

    def test_empty_lockfile_returns_false(self):
        assert _lockfile_has_registry_deps(LockFile()) is False

    def test_only_git_deps_returns_false(self):
        lock = LockFile()
        lock.add_dependency(
            LockedDependency(
                repo_url="acme/foo",
                resolved_commit="abc123",
                host="github.com",
            )
        )
        assert _lockfile_has_registry_deps(lock) is False

    def test_only_local_deps_returns_false(self):
        lock = LockFile()
        lock.add_dependency(
            LockedDependency(
                repo_url="_local/x",
                source="local",
                local_path="./x",
            )
        )
        assert _lockfile_has_registry_deps(lock) is False

    def test_one_registry_dep_returns_true(self):
        lock = LockFile()
        lock.add_dependency(
            LockedDependency(
                repo_url="acme/foo",
                resolved_commit="abc",
                host="github.com",
            )
        )
        lock.add_dependency(
            LockedDependency(
                repo_url="acme/bar",
                source="registry",
                resolved_url="https://r/v1/.../download",
                resolved_hash="sha256:abc",
                version="1.0.0",
            )
        )
        assert _lockfile_has_registry_deps(lock) is True


class TestPackageRegistryExperimentalGate:
    def test_no_registry_need_does_not_require_flag(self, monkeypatch):
        _set_package_registry(monkeypatch, enabled=False)
        assert _require_package_registry_feature_if_needed({}, None) is False

    def test_registries_block_requires_flag(self, monkeypatch):
        _set_package_registry(monkeypatch, enabled=False)
        with pytest.raises(ValueError, match="apm experimental enable registries"):
            _require_package_registry_feature_if_needed(
                {"corp": "https://corp.example.com/apm"},
                None,
            )

    def test_lockfile_registry_dep_requires_flag(self, monkeypatch):
        _set_package_registry(monkeypatch, enabled=False)
        lock = LockFile()
        lock.add_dependency(
            LockedDependency(
                repo_url="acme/x",
                source="registry",
                resolved_url="https://r/x",
                resolved_hash="sha256:x",
                version="1.0.0",
            )
        )
        with pytest.raises(ValueError, match="apm experimental enable registries"):
            _require_package_registry_feature_if_needed({}, lock)

    def test_registry_need_allowed_when_flag_enabled(self, monkeypatch):
        _set_package_registry(monkeypatch, enabled=True)
        assert (
            _require_package_registry_feature_if_needed(
                {"corp": "https://corp.example.com/apm"},
                None,
            )
            is True
        )


class TestRegistryLockfileReplay:
    """Phase 1 download_callback: registry T5 — honor lockfile on apm install."""

    def _make_locked_dep(self, version="1.2.0"):
        return LockedDependency(
            repo_url="acme/web-skills",
            source="registry",
            version=version,
            resolved_url=(
                f"https://reg.example.com/apm/v1/packages/acme/web-skills"
                f"/versions/{version}/download"
            ),
            resolved_hash="sha256:" + "a" * 64,
        )

    def _make_lockfile(self, version="1.2.0"):
        lock = LockFile()
        lock.add_dependency(self._make_locked_dep(version))
        return lock

    def test_replay_skipped_when_range_no_longer_covers_locked_version(self):
        """If the manifest range was bumped past the locked version, replay is skipped."""
        from apm_cli.deps.lockfile import LockFile
        from apm_cli.drift import detect_ref_change
        from apm_cli.models.dependency.reference import DependencyReference

        locked = self._make_locked_dep("1.2.0")
        lock = LockFile()
        lock.add_dependency(locked)

        # Manifest was bumped to ^2.0.0 — no longer covers locked 1.2.0
        dep_ref = DependencyReference(
            repo_url="acme/web-skills",
            reference="^2.0.0",
            source="registry",
            registry_name="corp-main",
        )

        _locked_reg = lock.get_dependency(dep_ref.get_unique_key())
        ref_changed = detect_ref_change(dep_ref, _locked_reg, update_refs=False)
        assert ref_changed is True  # range no longer covers locked version


class TestRegistryResolutionFlowsToLockfile:
    """End-to-end: a fake registry install captures resolved_url/hash into the lockfile."""

    def test_installed_package_carries_resolution_to_locked_dependency(self):
        # This test exercises the from_dependency_ref + InstalledPackage chain
        # without spinning up the full install pipeline. The wiring already
        # has resolver-level e2e tests; this one just confirms the data
        # flows through InstalledPackage correctly to the LockFile.
        from apm_cli.deps.installed_package import InstalledPackage
        from apm_cli.deps.registry.resolver import RegistryResolution
        from apm_cli.models.dependency.reference import DependencyReference

        dep = DependencyReference(
            repo_url="acme/web",
            reference="^1.2.0",
            source="registry",
            registry_name="corp",
        )
        resolution = RegistryResolution(
            resolved_url="https://corp.example.com/apm/v1/packages/acme/web/versions/1.2.3/download",
            resolved_hash="sha256:" + "a" * 64,
            version="1.2.3",
        )
        pkg = InstalledPackage(
            dep_ref=dep,
            resolved_commit=None,
            depth=1,
            resolved_by=None,
            registry_resolution=resolution,
        )

        # Mock dependency_graph not actually needed for from_installed_packages
        # without a real graph — pass a lightweight stub.
        class _StubGraph:
            pass

        lock = LockFile.from_installed_packages([pkg], _StubGraph())
        locked = lock.get_dependency("acme/web")
        assert locked.source == "registry"
        assert locked.resolved_url == resolution.resolved_url
        assert locked.resolved_hash == "sha256:" + "a" * 64
        assert locked.version == "1.2.3"

        # And the lockfile bumps to v2 on emit.
        yaml_out = lock.to_yaml()
        assert "lockfile_version: '2'" in yaml_out
