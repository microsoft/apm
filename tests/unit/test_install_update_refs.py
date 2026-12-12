"""Tests for --update ref resolution in download_callback and sequential loop.

Covers two code paths fixed in issue #548:

1. download_callback locked SHA bypass (install.py ~line 1268):
   When update_refs=True the callback MUST use dep_ref.reference (manifest ref)
   and MUST NOT pin to the old locked SHA from the lockfile.

2. already_resolved skip bypass (install.py ~line 1920):
   When update_refs=True the already_resolved flag MUST NOT unconditionally
   short-circuit the download.  Only lockfile_match (SHA comparison) may skip.
"""

from functools import partial

import pytest

from apm_cli.deps.lockfile import LockedDependency
from apm_cli.drift import should_force_ref_recheck
from apm_cli.install.phases._skip_logic import (
    _compute_skip_download,
    _should_use_locked_ref,
)
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# Both helpers are imported directly from the production module so that any
# change to the real condition immediately surfaces as a test failure.
# See issue #552 for the rationale.
# ---------------------------------------------------------------------------


# ===========================================================================
# TestDownloadCallbackUpdateRefs
# ===========================================================================


class TestDownloadCallbackUpdateRefs:
    """download_callback should use manifest ref when update_refs=True."""

    def test_callback_uses_locked_ref_normal_install(self):
        """Normal install: download_callback uses locked SHA for reproducibility.

        When update_refs=False and a locked ref exists, _should_use_locked_ref
        must return True so the download is pinned to the known commit SHA.
        """
        assert (
            _should_use_locked_ref(
                locked_ref="abc1234def5678901234567890abcdef01234567",
                update_refs=False,
            )
            is True
        )

    def test_callback_uses_manifest_ref_during_update(self):
        """--update: download_callback uses manifest ref, ignoring locked SHA.

        When update_refs=True, even if a locked ref exists, _should_use_locked_ref
        must return False so the download resolves against the manifest ref.
        Before the fix this returned True, silently locking to the stale SHA.
        """
        assert (
            _should_use_locked_ref(
                locked_ref="abc1234def5678901234567890abcdef01234567",
                update_refs=True,
            )
            is False
        )

    def test_callback_uses_manifest_ref_when_no_lockfile(self):
        """No lockfile: callback uses manifest ref regardless of update_refs.

        locked_ref is None when there is no lockfile or the dep is absent from
        it, so _should_use_locked_ref must return False in both modes.
        """
        assert _should_use_locked_ref(locked_ref=None, update_refs=False) is False
        assert _should_use_locked_ref(locked_ref=None, update_refs=True) is False

    def test_callback_uses_manifest_ref_when_locked_ref_empty_string(self):
        """Edge case: empty string locked_ref is falsy -- behaves like no lockfile."""
        assert _should_use_locked_ref(locked_ref="", update_refs=False) is False
        assert _should_use_locked_ref(locked_ref="", update_refs=True) is False

    @pytest.mark.parametrize(
        "locked_ref, update_refs, expected",
        [
            # locked ref present, normal install -> pin to locked SHA
            ("deadbeef" * 5, False, True),
            # locked ref present, update mode -> use manifest ref (the fix)
            ("deadbeef" * 5, True, False),
            # no locked ref, normal install -> use manifest ref
            (None, False, False),
            # no locked ref, update mode -> use manifest ref
            (None, True, False),
        ],
        ids=[
            "locked-normal",
            "locked-update",
            "no-lock-normal",
            "no-lock-update",
        ],
    )
    def test_locked_ref_matrix(self, locked_ref, update_refs, expected):
        """Parametrized truth table for _should_use_locked_ref."""
        assert _should_use_locked_ref(locked_ref, update_refs) is expected


# ===========================================================================
# TestAlreadyResolvedSkipLogic
# ===========================================================================


class TestAlreadyResolvedSkipLogic:
    """Sequential loop should not let already_resolved bypass downloads during --update."""

    # --- already_resolved gate ---

    def test_already_resolved_skips_normal_install(self):
        """Normal install: already_resolved=True causes skip_download=True.

        When update_refs=False a package already fetched by the BFS callback
        does not need to be downloaded again in the sequential loop.
        """
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=False,
                update_refs=False,
                already_resolved=True,
                lockfile_match=False,
            )
            is True
        )

    def test_already_resolved_no_skip_during_update(self):
        """--update: already_resolved=True does NOT cause skip_download=True.

        When update_refs=True the BFS may have used an outdated ref. The
        sequential loop must redo SHA comparison (lockfile_match path) rather
        than blindly accepting the cached fetch from the callback.
        Bug before fix: (already_resolved) without not update_refs guard.
        """
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=False,
                update_refs=True,
                already_resolved=True,
                lockfile_match=False,
            )
            is False
        )

    # --- lockfile_match is the correct skip path during --update ---

    def test_lockfile_match_still_skips_during_update(self):
        """--update: lockfile_match=True causes skip_download=True.

        SHA comparison confirmed the remote ref resolves to the same commit
        already checked out, so downloading again would be wasteful.
        """
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=False,
                update_refs=True,
                already_resolved=False,
                lockfile_match=True,
            )
            is True
        )

    def test_lockfile_match_skips_even_with_already_resolved_during_update(self):
        """--update: lockfile_match=True skips regardless of already_resolved.

        When both flags are True in update mode, lockfile_match still wins and
        skip_download is True -- no content change was detected.
        """
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=False,
                update_refs=True,
                already_resolved=True,
                lockfile_match=True,
            )
            is True
        )

    # --- ref_changed veto (#2481) ---

    def test_ref_changed_vetoes_cacheable_skip(self):
        """Manifest ref drift beats the pinned-ref cache-reuse clause.

        A commit-pinned dep is ``is_cacheable``, so before #2481 a plain
        install reused whatever bytes already sat at ``install_path`` even
        after the user bumped ``ref:`` in apm.yml.
        """
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=True,
                update_refs=False,
                already_resolved=False,
                lockfile_match=False,
                ref_changed=True,
            )
            is False
        )

    def test_ref_changed_vetoes_already_resolved_skip(self):
        """Manifest ref drift beats the BFS-callback cache-reuse clause.

        The callback materialises to the canonical ``<org>/<repo>`` path, so
        for an aliased dep ``already_resolved`` says nothing about the bytes at
        ``apm_modules/<alias>`` that the integration loop actually reads.
        """
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=False,
                update_refs=False,
                already_resolved=True,
                lockfile_match=False,
                ref_changed=True,
            )
            is False
        )

    def test_ref_changed_defaults_false_preserving_legacy_calls(self):
        """Omitting ``ref_changed`` keeps the pre-#2481 skip behaviour."""
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=True,
                update_refs=False,
                already_resolved=False,
                lockfile_match=False,
            )
            is True
        )

    # --- is_cacheable gate ---

    def test_cacheable_skips_normal_install(self):
        """Normal install: is_cacheable=True (tag/commit ref) causes skip.

        Every other skip reason is held off, so flipping is_cacheable alone
        must flip the decision.
        """
        decide = partial(
            _compute_skip_download,
            install_path_exists=True,
            update_refs=False,
            already_resolved=False,
            lockfile_match=False,
            ref_changed=False,
        )
        assert decide(is_cacheable=True) is True
        assert decide(is_cacheable=False) is False

    def test_cacheable_no_skip_during_update(self):
        """--update: is_cacheable alone does NOT cause skip_download=True.

        Even pinned tag refs must be re-resolved when the user explicitly
        requests an update; the is_cacheable guard is gated on not update_refs.
        """
        assert (
            _compute_skip_download(
                install_path_exists=True,
                is_cacheable=True,
                update_refs=True,
                already_resolved=False,
                lockfile_match=False,
            )
            is False
        )

    # --- install_path existence gate ---

    def test_skip_when_path_not_exists(self):
        """When install_path doesn't exist, skip_download is always False.

        No combination of flags can skip a package that has never been
        installed; the outer install_path.exists() guard prevents it.
        """
        assert (
            _compute_skip_download(
                install_path_exists=False,
                is_cacheable=True,
                update_refs=False,
                already_resolved=True,
                lockfile_match=True,
            )
            is False
        )

    def test_skip_when_path_not_exists_regardless_of_flags(self):
        """Exhaustive check: install_path_exists=False always yields False.

        Iterates every combination of the remaining four boolean flags to
        confirm the outer guard is unconditional.
        """
        for is_cacheable in (True, False):
            for update_refs in (True, False):
                for already_resolved in (True, False):
                    for lockfile_match in (True, False):
                        result = _compute_skip_download(
                            install_path_exists=False,
                            is_cacheable=is_cacheable,
                            update_refs=update_refs,
                            already_resolved=already_resolved,
                            lockfile_match=lockfile_match,
                        )
                        assert result is False, (
                            f"Expected False when install_path_exists=False "
                            f"(is_cacheable={is_cacheable}, update_refs={update_refs}, "
                            f"already_resolved={already_resolved}, "
                            f"lockfile_match={lockfile_match})"
                        )

    def test_no_flags_set_no_skip(self):
        """All boolean inputs False: skip_download must be False."""
        assert (
            _compute_skip_download(
                install_path_exists=False,
                is_cacheable=False,
                update_refs=False,
                already_resolved=False,
                lockfile_match=False,
            )
            is False
        )

    # --- parametrized truth table ---

    @pytest.mark.parametrize(
        (
            "install_path_exists",
            "is_cacheable",
            "update_refs",
            "already_resolved",
            "lockfile_match",
            "expected",
        ),
        [
            # path missing -> never skip
            (False, True, False, True, True, False),
            (False, False, False, False, False, False),
            # normal install: each individual skip condition fires
            (True, True, False, False, False, True),  # is_cacheable
            (True, False, False, True, False, True),  # already_resolved
            (True, False, False, False, True, True),  # lockfile_match
            # update mode: only lockfile_match may skip
            (True, True, True, False, False, False),  # is_cacheable gated
            (True, False, True, True, False, False),  # already_resolved gated (the fix)
            (True, False, True, False, True, True),  # lockfile_match still works
            (True, True, True, True, False, False),  # both gated, no lockfile_match
            (True, True, True, True, True, True),  # all True -> lockfile_match wins
        ],
        ids=[
            "path-missing-all-true",
            "all-false",
            "normal-cacheable",
            "normal-already-resolved",
            "normal-lockfile-match",
            "update-cacheable-gated",
            "update-already-resolved-gated",
            "update-lockfile-match-wins",
            "update-both-gated-no-match",
            "update-all-true",
        ],
    )
    def test_skip_download_truth_table(
        self,
        install_path_exists,
        is_cacheable,
        update_refs,
        already_resolved,
        lockfile_match,
        expected,
    ):
        """Parametrized truth table covering key combinations of skip_download inputs."""
        result = _compute_skip_download(
            install_path_exists=install_path_exists,
            is_cacheable=is_cacheable,
            update_refs=update_refs,
            already_resolved=already_resolved,
            lockfile_match=lockfile_match,
        )
        assert result is expected


# ===========================================================================
# TestForceRefRecheck -- BFS callback early-return guard
# ===========================================================================


def _recheck_dep(
    *,
    is_local: bool,
    artifactory_prefix: str | None,
    ref_kind: str | None,
) -> DependencyReference:
    """Build a real reference for the canonical source/ref owner."""
    return DependencyReference(
        repo_url="org/pkg",
        is_local=is_local,
        source="local" if is_local else None,
        local_path="./pkg" if is_local else None,
        reference="^1.0.0" if ref_kind == "semver" else "stable",
        artifactory_prefix=artifactory_prefix,
    )


class TestForceRefRecheck:
    """BFS download callback must re-resolve semver deps on update.

    When install_path exists the callback short-circuits UNLESS
    ``should_force_ref_recheck`` is true. Regression guard for the bug where
    registry deps with semver constraints were excluded from re-resolution,
    causing 'apm update' to silently keep the old version even when a newer
    one satisfying the range was available.
    """

    def test_registry_semver_forces_resolve_on_update(self) -> None:
        """Registry dep with ^1.0.0 must re-resolve when update_refs=True."""
        assert (
            should_force_ref_recheck(
                _recheck_dep(
                    is_local=False,
                    artifactory_prefix=None,
                    ref_kind="semver",
                ),
                None,
                update_refs=True,
            )
            is True
        )

    def test_registry_semver_no_force_on_normal_install(self) -> None:
        """A dependency without lock provenance must re-resolve on plain install."""
        assert (
            should_force_ref_recheck(
                _recheck_dep(
                    is_local=False,
                    artifactory_prefix=None,
                    ref_kind="semver",
                ),
                None,
                update_refs=False,
            )
            is True
        )

    def test_git_semver_forces_resolve_on_update(self) -> None:
        """Git-source semver dep with a lock row still re-resolves on update.

        The same dep with a full commit pin is not rechecked while its lock row
        holds that commit, and is rechecked once the pin moves past it (#5895).
        """
        dep = _recheck_dep(is_local=False, artifactory_prefix=None, ref_kind="semver")
        locked = LockedDependency(
            repo_url="org/pkg",
            resolved_ref="v1.2.0",
            resolved_commit="b" * 40,
        )
        assert dep.source != "registry"
        assert dep.ref_kind == "semver"
        assert should_force_ref_recheck(dep, locked, update_refs=True) is True
        dep.reference = "B" * 40
        assert should_force_ref_recheck(dep, locked, update_refs=True) is False
        dep.reference = "a" * 40
        assert should_force_ref_recheck(dep, locked, update_refs=True) is True

    def test_registry_literal_ref_no_force(self) -> None:
        """Registry dep with a literal ref (e.g. 'stable') is never force-resolved."""
        dep = _recheck_dep(is_local=False, artifactory_prefix=None, ref_kind="literal")
        dep.source = "registry"
        assert (
            should_force_ref_recheck(
                dep,
                LockedDependency(repo_url="org/pkg", resolved_ref="stable"),
                update_refs=True,
            )
            is False
        )

    def test_git_mutable_ref_forces_resolve_on_update(self) -> None:
        """#3392: a branch-pinned Git dep is fetched during resolution on update,
        so its children come from the commit this update installs."""
        assert (
            should_force_ref_recheck(
                _recheck_dep(
                    is_local=False,
                    artifactory_prefix=None,
                    ref_kind="literal",
                ),
                LockedDependency(repo_url="org/pkg", resolved_ref="stable"),
                update_refs=True,
            )
            is True
        )

    @pytest.mark.parametrize(
        "field",
        [{"is_marketplace": True}, {"marketplace_name": "corp"}],
        ids=["marketplace", "marketplace-resolved"],
    )
    def test_marketplace_refs_keep_their_update_path(self, field) -> None:
        """Marketplace ranges are re-resolved later in update; fetching them
        during resolution would pin the stale selection."""
        dep = _recheck_dep(is_local=False, artifactory_prefix=None, ref_kind="literal")
        for name, value in field.items():
            setattr(dep, name, value)
        assert (
            should_force_ref_recheck(
                dep,
                LockedDependency(repo_url="org/pkg", resolved_ref="stable"),
                update_refs=True,
            )
            is False
        )

    def test_virtual_git_mutable_ref_forces_resolve_on_update(self) -> None:
        """#5895: a virtual Git package's new commit may add or drop children,
        so it is fetched during resolution like a whole-repository package."""
        dep = _recheck_dep(is_local=False, artifactory_prefix=None, ref_kind="literal")
        dep.is_virtual = True
        assert (
            should_force_ref_recheck(
                dep,
                LockedDependency(repo_url="org/pkg", resolved_ref="stable"),
                update_refs=True,
            )
            is True
        )

    def test_virtual_git_full_sha_pin_no_force_on_update(self) -> None:
        """#5895: a commit-pinned virtual package cannot move, so it is not refetched."""
        dep = _recheck_dep(is_local=False, artifactory_prefix=None, ref_kind="literal")
        dep.is_virtual = True
        dep.reference = "a" * 40
        assert (
            should_force_ref_recheck(
                dep,
                LockedDependency(repo_url="org/pkg", resolved_ref="a" * 40),
                update_refs=True,
            )
            is False
        )

    def test_virtual_file_has_no_manifest_to_refetch_on_update(self) -> None:
        """A single-file virtual package has no apm.yml, so it keeps its update path."""
        dep = DependencyReference.parse("org/pkg/prompts/review.prompt.md")
        assert dep.is_virtual_file()
        assert (
            should_force_ref_recheck(
                dep,
                LockedDependency(repo_url="org/pkg", resolved_ref="stable"),
                update_refs=True,
            )
            is False
        )

    def test_git_full_sha_pin_no_force_on_update(self) -> None:
        """A full commit pin cannot move, so update keeps the existing copy."""
        sha = "a" * 40
        assert (
            should_force_ref_recheck(
                DependencyReference(repo_url="org/pkg", reference=sha),
                LockedDependency(repo_url="org/pkg", resolved_ref=sha, resolved_commit=sha),
                update_refs=True,
            )
            is False
        )

    def test_full_sha_pin_moved_past_the_locked_commit_is_rechecked(self) -> None:
        """A same-repo child inherits its parent's new commit: its old lock row
        must not hide a manifest that changed between the two commits."""
        new, old = "a" * 40, "b" * 40
        assert (
            should_force_ref_recheck(
                DependencyReference(repo_url="org/pkg", reference=new),
                LockedDependency(repo_url="org/pkg", resolved_ref=old, resolved_commit=old),
                update_refs=True,
            )
            is True
        )

    def test_git_mutable_ref_no_force_on_plain_install(self) -> None:
        """Plain install still replays the locked commit without refetching."""
        assert (
            should_force_ref_recheck(
                _recheck_dep(
                    is_local=False,
                    artifactory_prefix=None,
                    ref_kind="literal",
                ),
                LockedDependency(repo_url="org/pkg", resolved_ref="stable"),
                update_refs=False,
            )
            is False
        )

    @pytest.mark.parametrize("update_refs", [True, False])
    def test_local_dep_always_rechecked(self, update_refs: bool) -> None:
        """#3401/#3501: local sources change without a ref moving, so the
        resolver must read the copy this run makes, not apm_modules."""
        assert (
            should_force_ref_recheck(
                _recheck_dep(
                    is_local=True,
                    artifactory_prefix=None,
                    ref_kind="semver",
                ),
                None,
                update_refs=update_refs,
            )
            is True
        )

    @pytest.mark.parametrize("update_refs", [True, False])
    def test_targeted_run_rechecks_only_selected_local_deps(self, update_refs: bool) -> None:
        """#3649: ``apm install PKG`` / ``apm update PKG`` must not re-read an
        unselected local package, whose apm.yml may be mid-edit."""
        dep = _recheck_dep(is_local=True, artifactory_prefix=None, ref_kind=None)
        recheck = partial(should_force_ref_recheck, dep, None, update_refs=update_refs)
        assert recheck(update_keys={"org/other"}) is False
        assert recheck(update_keys={dep.get_unique_key()}) is True

    def test_artifactory_dep_never_force_resolved(self) -> None:
        """Artifactory-proxied deps are excluded regardless of ref_kind."""
        assert (
            should_force_ref_recheck(
                _recheck_dep(
                    is_local=False,
                    artifactory_prefix="artifactory/github",
                    ref_kind="semver",
                ),
                None,
                update_refs=True,
            )
            is False
        )
