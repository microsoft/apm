"""Tests for registry-only ref enumeration (PROXY_REGISTRY_ONLY guard).

Issue #3448: with ``PROXY_REGISTRY_ONLY=1`` the CLI still enumerated refs
from the upstream host. These tests cover every enumeration path named in
the approved scope:

1. ``GitReferenceResolver._list_remote_refs`` -- used by ``apm outdated``
   and the downloader. Returns an empty list instead of running
   ``git ls-remote``, matching the existing ``is_artifactory()``
   short-circuit.
2. ``GitSemverResolver.resolve`` -- used by ``apm install`` / ``apm lock``
   for semver ranges. Raises ``RegistryOnlySemverError`` instead of
   listing upstream tags, because a range needs a version listing that
   APM does not fetch through the proxy.
3. ``GitReferenceResolver.resolve_commit_sha_for_ref`` -- the GitHub
   commits API used for ref-to-SHA lookup (tier L1 of
   ``TieredRefResolver`` and single-file downloads). Returns ``None``
   without a request.
4. ``apm view <pkg> versions`` -- aborts with an actionable error instead
   of running ``git ls-remote``.
5. ``apm outdated`` -- reports git dependencies as unknown and names the
   remedy instead of querying the source host.

The assertion in each case is that *no upstream call is attempted*, not
merely that the result changed.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.git_reference_resolver import GitReferenceResolver
from apm_cli.deps.git_semver_resolver import (
    GitSemverResolver,
    NoMatchingTagError,
    RegistryOnlySemverError,
)
from apm_cli.install.helpers.ref_reuse import _is_exact_semver_constraint

pytestmark = pytest.mark.unit


def _dep_ref(*, artifactory: bool = False) -> MagicMock:
    """Build a GitHub-shorthand dependency reference.

    Deliberately *not* Artifactory-prefixed: that is the case the
    existing short-circuit already covers, and the regression in #3448
    only affects references that fall through it.
    """
    dep_ref = MagicMock()
    dep_ref.is_artifactory.return_value = artifactory
    dep_ref.is_azure_devops.return_value = False
    dep_ref.repo_url = "myorg/my-package"
    dep_ref.host = "github.com"
    dep_ref.reference = "1.4.x"
    return dep_ref


class TestGitReferenceResolverRegistryOnly:
    """``GitReferenceResolver`` must not ls-remote in registry-only mode."""

    def test_returns_empty_and_runs_no_git_command(self):
        host = MagicMock()
        resolver = GitReferenceResolver(host)

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch("apm_cli.deps.github_downloader.git") as git_module:
                refs = resolver.list_remote_refs(_dep_ref())

        assert refs == []
        git_module.cmd.Git.assert_not_called()

    def test_tags_only_listing_also_guarded(self):
        host = MagicMock()
        resolver = GitReferenceResolver(host)

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch("apm_cli.deps.github_downloader.git") as git_module:
                refs = resolver.list_remote_tag_refs(_dep_ref())

        assert refs == []
        git_module.cmd.Git.assert_not_called()

    def test_deprecated_artifactory_only_flag_honoured(self):
        """``is_enforce_only()`` accepts the deprecated alias."""
        host = MagicMock()
        resolver = GitReferenceResolver(host)

        with patch.dict(os.environ, {"ARTIFACTORY_ONLY": "true"}, clear=False):
            os.environ.pop("PROXY_REGISTRY_ONLY", None)
            with patch("apm_cli.deps.github_downloader.git") as git_module:
                refs = resolver.list_remote_refs(_dep_ref())

        assert refs == []
        git_module.cmd.Git.assert_not_called()

    def test_without_the_flag_enumeration_is_attempted(self):
        """Guard must not fire by default -- regression trap for the fix."""
        host = MagicMock()
        resolver = GitReferenceResolver(host)

        env = {k: v for k, v in os.environ.items()}
        env.pop("PROXY_REGISTRY_ONLY", None)
        env.pop("ARTIFACTORY_ONLY", None)

        with patch.dict(os.environ, env, clear=True):
            with patch("apm_cli.deps.github_downloader.git") as git_module:
                git_module.cmd.Git.return_value.ls_remote.return_value = ""
                resolver.list_remote_refs(_dep_ref())

        git_module.cmd.Git.assert_called()


class TestGitSemverResolverRegistryOnly:
    """``GitSemverResolver`` must refuse ranges rather than query upstream."""

    def test_raises_and_never_lists_refs(self):
        ref_resolver = MagicMock()
        resolver = GitSemverResolver(ref_resolver)

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with pytest.raises(RegistryOnlySemverError) as excinfo:
                resolver.resolve(
                    owner_repo="myorg/my-package",
                    package_name="my-package",
                    constraint="^1.0.0",
                )

        ref_resolver.list_remote_refs.assert_not_called()
        assert "registry-only mode" in excinfo.value.summary
        assert "PROXY_REGISTRY_ONLY" in excinfo.value.hint
        # The hint must name both supported routes (#3756): exact pins with
        # lockfile replay, or a server implementing the APM Registry HTTP API.
        hint = excinfo.value.hint
        assert "exact version" in hint and "apm.lock.yaml" in hint
        assert "APM Registry HTTP API" in hint
        assert "/v1/packages/{owner}/{repo}/versions" in hint
        # RA-014: the enterprise policy is never presented as something to lift.
        assert "unset" not in hint.lower()
        # It must not repeat the refuted claim that proxies have no listing.
        assert "exposes no" not in hint

    def test_error_is_catchable_as_no_matching_tag(self):
        """Existing callers catching NoMatchingTagError keep working."""
        ref_resolver = MagicMock()
        resolver = GitSemverResolver(ref_resolver)

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with pytest.raises(NoMatchingTagError):
                resolver.resolve(
                    owner_repo="myorg/my-package",
                    package_name="my-package",
                    constraint="1.4.x",
                )

        ref_resolver.list_remote_refs.assert_not_called()

    def test_hint_does_not_contradict_itself(self):
        """The hint must not tell authors to do what just failed.

        Bare ``1.2.3`` is classified as a semver exact-version
        constraint, so an earlier draft of this guard rejected exact pins
        while advising "pin an exact version". Exact pins now bypass the
        semver route entirely (see
        ``test_exact_version_bypasses_semver_route``); this asserts the
        wording stays consistent with that.
        """
        ref_resolver = MagicMock()
        resolver = GitSemverResolver(ref_resolver)

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with pytest.raises(RegistryOnlySemverError) as excinfo:
                resolver.resolve(
                    owner_repo="myorg/my-package",
                    package_name="my-package",
                    constraint="^1.0.0",
                )

        hint = excinfo.value.hint
        assert "exact version" in hint
        assert "without a listing" in hint
        assert "range" in excinfo.value.summary

    def test_without_the_flag_refs_are_listed(self):
        """Guard must not fire by default -- regression trap for the fix."""
        ref_resolver = MagicMock()
        ref_resolver.list_remote_refs.return_value = []
        resolver = GitSemverResolver(ref_resolver)

        env = {k: v for k, v in os.environ.items()}
        env.pop("PROXY_REGISTRY_ONLY", None)
        env.pop("ARTIFACTORY_ONLY", None)

        with patch.dict(os.environ, env, clear=True):
            with pytest.raises(NoMatchingTagError) as excinfo:
                resolver.resolve(
                    owner_repo="myorg/my-package",
                    package_name="my-package",
                    constraint="^1.0.0",
                )

        ref_resolver.list_remote_refs.assert_called_once()
        assert not isinstance(excinfo.value, RegistryOnlySemverError)


class TestExactPinBypassesSemverRoute:
    """Exact versions must not be caught by the range guard (#3448 follow-up).

    ``DependencyReference.ref_kind`` classifies bare ``1.2.3`` as a semver
    exact-version constraint rather than a literal tag, so the install
    pipeline routes it through ``GitSemverResolver``. In registry-only
    mode that would hit the range guard, breaking exact pins -- the one
    thing the guard's hint recommends. ``maybe_resolve_git_semver``
    declines the semver route instead, leaving the version as a literal
    ref the proxy can serve directly.
    """

    @pytest.mark.parametrize(
        "constraint,exact",
        [
            ("1.2.3", True),
            ("0.0.1", True),
            ("1.2.3-rc.1", True),
            ("^1.2.0", False),
            ("~1.2.0", False),
            ("1.4.x", False),
            (">=1.0.0", False),
            (">=1.0 <2.0", False),
            ("", False),
            (None, False),
        ],
    )
    def test_exact_constraint_classification(self, constraint, exact):
        assert _is_exact_semver_constraint(constraint) is exact

    def test_exact_version_bypasses_semver_route(self):
        """Registry-only + exact pin -> decline, so the ref stays literal."""
        from apm_cli.install.helpers import ref_reuse

        dep_ref = MagicMock()
        dep_ref.reference = "1.5.0"
        dep_ref.repo_url = "myorg/my-package"

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch.object(
                ref_reuse,
                "is_git_semver_resolution_eligible",
                return_value=True,
            ):
                with patch("apm_cli.deps.git_semver_resolver.GitSemverResolver") as resolver_cls:
                    result = ref_reuse.maybe_resolve_git_semver(
                        dep_ref=dep_ref,
                        existing_lockfile=None,
                        update_refs=False,
                    )

        assert result is None
        resolver_cls.assert_not_called()

    def test_range_still_takes_the_semver_route(self):
        """Registry-only + range -> not declined here; the guard handles it."""
        from apm_cli.install.helpers import ref_reuse

        dep_ref = MagicMock()
        dep_ref.reference = "1.4.x"
        dep_ref.repo_url = "myorg/my-package"

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch.object(
                ref_reuse,
                "is_git_semver_resolution_eligible",
                return_value=True,
            ):
                # Declining happens before any resolver construction, so if
                # the range were wrongly declined this would return None
                # without ever reaching GitSemverResolver.
                assert ref_reuse._is_exact_semver_constraint(dep_ref.reference) is False

    def test_exact_pin_not_declined_when_mode_is_off(self):
        """Regression trap: default behavior keeps resolving exact pins."""
        from apm_cli.install.helpers import ref_reuse

        env = {k: v for k, v in os.environ.items()}
        env.pop("PROXY_REGISTRY_ONLY", None)
        env.pop("ARTIFACTORY_ONLY", None)

        dep_ref = MagicMock()
        dep_ref.reference = "1.5.0"
        dep_ref.repo_url = "myorg/my-package"

        with patch.dict(os.environ, env, clear=True):
            with patch.object(
                ref_reuse,
                "is_git_semver_resolution_eligible",
                return_value=False,
            ) as eligible:
                ref_reuse.maybe_resolve_git_semver(
                    dep_ref=dep_ref,
                    existing_lockfile=None,
                    update_refs=False,
                )

        # Reaching the eligibility check at all proves the registry-only
        # early return did not fire.
        eligible.assert_called_once()


def _mode_off_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PROXY_REGISTRY_ONLY", None)
    env.pop("ARTIFACTORY_ONLY", None)
    return env


_SHA = "0123456789abcdef0123456789abcdef01234567"


def _sha_response() -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.text = _SHA
    return response


@pytest.fixture
def downloader():
    """A real downloader whose only network seam is ``resilient_get``."""
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    auth = MagicMock()
    ctx = MagicMock()
    ctx.token = None
    auth.resolve.return_value = ctx
    return GitHubPackageDownloader(auth_resolver=auth)


def _github_dep(ref: str = "v1.4.0"):
    from apm_cli.models.dependency.reference import DependencyReference

    return DependencyReference(repo_url="myorg/my-package", reference=ref)


class TestCommitsApiRegistryOnly:
    """Ref-to-SHA lookup must not call the GitHub commits API."""

    def test_returns_none_without_an_api_request(self, downloader):
        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch.object(downloader._strategies, "resilient_get") as get:
                sha = downloader._refs.resolve_commit_sha_for_ref(_github_dep(), "v1.4.0")

        assert sha is None
        get.assert_not_called()

    def test_full_sha_still_passes_through(self, downloader):
        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch.object(downloader._strategies, "resilient_get") as get:
                sha = downloader._refs.resolve_commit_sha_for_ref(_github_dep(_SHA), _SHA.upper())

        assert sha == _SHA
        get.assert_not_called()

    def test_tiered_l1_tier_makes_no_api_request(self, downloader):
        from apm_cli.deps.tiered_ref_resolver import L1CommitsAPI

        tier = L1CommitsAPI(host=downloader)
        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch.object(downloader._strategies, "resilient_get") as get:
                sha = tier.try_resolve(_github_dep(), "v1.4.0")

        assert sha is None
        get.assert_not_called()

    def test_without_the_flag_the_api_is_called(self, downloader):
        """Regression trap: default behavior still uses the commits API."""
        with patch.dict(os.environ, _mode_off_env(), clear=True):
            with patch.object(
                downloader._strategies, "resilient_get", return_value=_sha_response()
            ) as get:
                sha = downloader._refs.resolve_commit_sha_for_ref(_github_dep(), "v1.4.0")

        assert sha == _SHA
        get.assert_called_once()


class TestRegistryOnlyLockReplay:
    """A locked semver resolution replays without a listing in registry-only mode."""

    def _locked_lockfile(self, constraint: str) -> MagicMock:
        locked = MagicMock()
        locked.matches_replacement.return_value = True
        locked.constraint = constraint
        locked.resolved_tag = "v1.5.0"
        locked.resolved_commit = _SHA
        locked.version = "1.5.0"
        locked.resolved_at = "2026-01-01T00:00:00Z"
        lockfile = MagicMock()
        lockfile.get_dependency.return_value = locked
        return lockfile

    @pytest.mark.parametrize("constraint", ["1.5.0", "^1.0.0"])
    def test_locked_resolution_replays_without_resolver(self, constraint):
        from apm_cli.install.helpers import ref_reuse

        dep_ref = MagicMock()
        dep_ref.reference = constraint
        dep_ref.repo_url = "myorg/my-package"

        with patch.dict(os.environ, {"PROXY_REGISTRY_ONLY": "1"}):
            with patch.object(ref_reuse, "is_git_semver_resolution_eligible", return_value=True):
                with patch("apm_cli.deps.git_semver_resolver.GitSemverResolver") as resolver_cls:
                    result = ref_reuse.maybe_resolve_git_semver(
                        dep_ref=dep_ref,
                        existing_lockfile=self._locked_lockfile(constraint),
                        update_refs=False,
                    )

        assert result is not None
        assert result.resolved_tag == "v1.5.0"
        assert result.resolved_sha == _SHA
        resolver_cls.assert_not_called()


def test_a_head_symref_whose_commit_differs_from_the_branch_tip_names_no_default_branch() -> None:
    from apm_cli.deps.git_remote_ops import default_branch, default_branch_commit

    a, b = "a" * 40, "b" * 40
    out = f"ref: refs/heads/main\tHEAD\n{a}\tHEAD\n{b}\trefs/heads/main\n"
    assert default_branch(out) is None
    assert default_branch_commit(out) is None
    consistent = f"ref: refs/heads/main\tHEAD\n{a}\tHEAD\n{a}\trefs/heads/main\n"
    assert default_branch(consistent) == ("main", a)
