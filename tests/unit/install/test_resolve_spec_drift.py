"""Unit tests for spec-drift handling in the install pipeline.

Verifies the contract between the resolve/integrate phases and the
``detect_ref_change``/``build_download_ref`` helpers from ``drift.py``.
These tests exercise the helpers directly to confirm the contract
that the production call sites rely on.  For unit tests of the drift
helpers themselves, see ``tests/unit/test_drift_detection.py``.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field

import pytest

from apm_cli.deps.lockfile import LockedDependency
from apm_cli.drift import build_download_ref, detect_ref_change
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# Minimal stubs (same pattern as test_drift_detection.py)
# ---------------------------------------------------------------------------


@dataclass
class _LockedDep(LockedDependency):
    """Real locked source evidence with a convenient default identity."""

    repo_url: str = "owner/repo"


@dataclass
class _LockFile:
    """Minimal LockFile stand-in."""

    dependencies: dict[str, _LockedDep] = field(default_factory=dict)

    def get_dependency(self, key: str) -> _LockedDep | None:
        return self.dependencies.get(key)

    def get_all_dependencies(self):
        return list(self.dependencies.values())


def _dep(repo_url: str = "owner/repo", reference: str | None = None) -> DependencyReference:
    return DependencyReference(repo_url=repo_url, reference=reference)


# ---------------------------------------------------------------------------
# Tests: resolve-phase spec drift via detect_ref_change + build_download_ref
# ---------------------------------------------------------------------------


class TestResolvePhaseSpecDrift(unittest.TestCase):
    """Verify the spec-drift contract: when ref changes, the download ref
    should use the manifest ref (not the locked commit), and vice versa.

    For unit tests of the drift helpers themselves (added/removed/changed
    pins, orphans, config drift), see ``tests/unit/test_drift_detection.py``.
    These tests focus on the combined detect+build contract and the
    expected_hash_change_deps marking that the resolve and integrate
    phases rely on.
    """

    def test_spec_drift_uses_manifest_ref(self):
        """When manifest ref differs from lockfile, download should use manifest ref."""
        locked = _LockedDep(
            resolved_ref="v1.0.0",
            resolved_commit="aaa1111111111111111111111111111111111111",
        )
        lockfile = _LockFile(dependencies={"owner/repo": locked})
        dep = _dep(reference="v2.0.0")

        self.assertTrue(detect_ref_change(dep, locked))

        download_ref = build_download_ref(dep, lockfile, update_refs=False, ref_changed=True)
        self.assertEqual(download_ref.reference, "v2.0.0")

    def test_no_drift_uses_locked_commit(self):
        """When manifest ref matches lockfile, download should use locked commit."""
        locked = _LockedDep(
            resolved_ref="v1.0.0",
            resolved_commit="aaa1111111111111111111111111111111111111",
        )
        lockfile = _LockFile(dependencies={"owner/repo": locked})
        dep = _dep(reference="v1.0.0")

        self.assertFalse(detect_ref_change(dep, locked))

        download_ref = build_download_ref(dep, lockfile, update_refs=False, ref_changed=False)
        self.assertEqual(download_ref.reference, "aaa1111111111111111111111111111111111111")

    def test_first_install_no_lockfile(self):
        """First install (no lockfile) should use manifest ref directly."""
        dep = _dep(reference="v1.0.0")

        self.assertFalse(detect_ref_change(dep, None))

        download_ref = build_download_ref(dep, None, update_refs=False, ref_changed=False)
        self.assertEqual(download_ref.reference, "v1.0.0")

    def test_update_refs_bypasses_lock(self):
        """--update mode should always use manifest ref (regression test)."""
        locked = _LockedDep(
            resolved_ref="v1.0.0",
            resolved_commit="aaa1111111111111111111111111111111111111",
        )
        lockfile = _LockFile(dependencies={"owner/repo": locked})
        dep = _dep(reference="v1.0.0")

        self.assertFalse(detect_ref_change(dep, locked, update_refs=True))

        download_ref = build_download_ref(dep, lockfile, update_refs=True, ref_changed=False)
        self.assertEqual(download_ref.reference, "v1.0.0")


# ---------------------------------------------------------------------------
# Tests: expected_hash_change_deps marking
# ---------------------------------------------------------------------------


class TestExpectedHashChangeDeps(unittest.TestCase):
    """Verify that ref-changed deps are marked so content-hash validation
    doesn't treat legitimate re-resolution as a supply-chain attack.
    """

    def test_drift_marks_expected_hash_change(self):
        """When ref drifts, the dep key should be added to expected_hash_change_deps."""
        locked = _LockedDep(resolved_ref="v1.0.0", resolved_commit="aaa111")
        dep = _dep(reference="v2.0.0")

        ref_changed = detect_ref_change(dep, locked)
        self.assertTrue(ref_changed)

        expected_hash_change_deps: set[str] = set()
        if ref_changed:
            expected_hash_change_deps.add(dep.get_unique_key())

        self.assertIn("owner/repo", expected_hash_change_deps)

    def test_no_drift_does_not_mark(self):
        """When ref is unchanged, dep should NOT be in expected_hash_change_deps."""
        locked = _LockedDep(resolved_ref="v1.0.0", resolved_commit="aaa111")
        dep = _dep(reference="v1.0.0")

        ref_changed = detect_ref_change(dep, locked)
        self.assertFalse(ref_changed)

        expected_hash_change_deps: set[str] = set()
        if ref_changed:
            expected_hash_change_deps.add(dep.get_unique_key())

        self.assertNotIn("owner/repo", expected_hash_change_deps)


# ---------------------------------------------------------------------------
# Tests: --refresh flag wiring
# ---------------------------------------------------------------------------


class TestRefreshFlagWiring(unittest.TestCase):
    """Verify that --refresh triggers re-resolution of all refs."""

    def test_refresh_true_acts_like_update_refs(self):
        """When refresh=True, update_refs should be effectively True."""
        locked = _LockedDep(
            resolved_ref="v1.0.0",
            resolved_commit="aaa1111111111111111111111111111111111111",
        )
        lockfile = _LockFile(dependencies={"owner/repo": locked})
        dep = _dep(reference="v1.0.0")

        # Simulate: update_refs = ctx.update_refs or ctx.refresh
        update_refs = True  # refresh=True overrides update_refs=False

        download_ref = build_download_ref(dep, lockfile, update_refs=update_refs, ref_changed=False)
        self.assertEqual(download_ref.reference, "v1.0.0")

    def test_refresh_false_uses_lock(self):
        """When refresh=False and no drift, should use locked commit."""
        locked = _LockedDep(
            resolved_ref="v1.0.0",
            resolved_commit="aaa1111111111111111111111111111111111111",
        )
        lockfile = _LockFile(dependencies={"owner/repo": locked})
        dep = _dep(reference="v1.0.0")

        update_refs = False or False  # refresh=False

        download_ref = build_download_ref(dep, lockfile, update_refs=update_refs, ref_changed=False)
        self.assertEqual(download_ref.reference, "aaa1111111111111111111111111111111111111")


if __name__ == "__main__":
    unittest.main()


def test_update_fetches_a_package_at_the_commit_its_same_repo_children_got() -> None:
    """#5525: the resolver's update-time pin is the package's own fetch commit."""
    commit = "0123456789abcdef0123456789abcdef01234567"
    dep = DependencyReference(
        repo_url="acme/agents-marketplace",
        host="gitlab.com",
        virtual_path="plugins/guild",
        is_virtual=True,
        fetch_commit=commit,
    )
    for update_refs in (True, False):  # apm update, and install --refresh
        updated = build_download_ref(dep, None, update_refs=update_refs, ref_changed=False)
        assert updated.reference == commit
    assert dep.reference is None
    # Without a resolution-time pin the lock pin (or the selector) decides as before.
    dep.fetch_commit = None
    assert build_download_ref(dep, None, update_refs=False, ref_changed=False).reference is None


def test_a_cached_tag_copy_is_not_reused_once_resolution_moved_its_commit(tmp_path) -> None:
    """#5525: a stale tagged copy must not pass the tag-cache shortcut."""
    from unittest.mock import MagicMock

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.context import InstallContext
    from apm_cli.install.phases.integrate import _resolve_download_strategy
    from apm_cli.models.dependency.types import GitReferenceType, ResolvedReference

    locked, moved = "a" * 40, "b" * 40
    dep = DependencyReference(
        repo_url="acme/agents-marketplace",
        host="gitlab.com",
        reference="v1",
        virtual_path="plugins/guild",
        is_virtual=True,
        fetch_commit=moved,
    )
    lock = LockFile()
    row = LockedDependency.from_dependency_ref(dep, locked, 1, None)
    lock.add_dependency(row)
    (tmp_path / "apm.yml").write_text("name: app\n")
    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    ctx.existing_lockfile = lock
    ctx.update_refs = False
    ctx.logger = None
    ctx.downloader = MagicMock()
    ctx.downloader.resolve_git_reference.return_value = ResolvedReference(
        "v1", GitReferenceType.TAG, moved, "v1"
    )
    install_path = tmp_path / "apm_modules" / "acme" / "agents-marketplace" / "plugins" / "guild"
    install_path.mkdir(parents=True)

    _resolved, skip_download, _locked, ref_changed = _resolve_download_strategy(
        ctx, dep, install_path
    )
    assert (skip_download, ref_changed) == (False, True)
    assert dep.get_unique_key() in ctx.expected_hash_change_deps


def test_an_established_diamond_pick_is_fetched_by_its_commit_without_a_lock_row() -> None:
    """#6797 (Copilot drift:926): on a first install there is no lock row; a diamond pick
    is still fetched by its own commit, so a tag that moved after selection never
    serves another tree."""
    dep = DependencyReference.parse("org/shared#^1.2.0")
    dep.reference = "v1.4.2"
    dep.range_pick, dep.range_tag, dep.range_sha = "1.4.2", "v1.4.2", "c" * 40

    download = build_download_ref(dep, None, update_refs=False, ref_changed=False)

    assert download.reference == "c" * 40
    assert download.repo_url == "org/shared"
