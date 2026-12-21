"""Tests for git-semver wiring in the install resolve phase and drift detection.

Covers issue #1488:

- ``_maybe_resolve_git_semver`` correctly routes git-source semver-range deps
  through ``GitSemverResolver`` and falls back to lockfile replay when the
  constraint is unchanged.
- ``drift.detect_ref_change`` does not report drift when the manifest
  carries a semver range and the lockfile holds the resolved tag, as long
  as the constraint matches the locked constraint.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.git_semver_resolver import GitSemverResolution
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.transport_selection import (
    ProtocolPreference,
    TransportAttempt,
    TransportPlan,
    TransportSelector,
)
from apm_cli.drift import detect_ref_change
from apm_cli.install.helpers.ref_reuse import is_git_semver_resolution_eligible
from apm_cli.install.phases.resolve import _maybe_resolve_git_semver
from apm_cli.marketplace.ref_resolver import RemoteRef
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = pytest.mark.unit


def _make_dep_ref(*, reference="^1.2.0", source="github", is_local=False, artifactory_prefix=None):
    """Build a minimal git-source DependencyReference for tests."""
    return DependencyReference(
        host="github.com",
        repo_url="acme/widget",
        reference=reference,
        source=source,
        is_local=is_local,
        artifactory_prefix=artifactory_prefix,
    )


class _StopAtSelect(Exception):
    """Raised by a fake transport selector once it has seen the candidate URL."""


class TestMaybeResolveGitSemver:
    @pytest.mark.parametrize(
        ("source", "is_local", "artifactory_prefix", "reference", "expected"),
        [
            ("git", False, None, "^1.2.0", True),
            (None, False, None, "~1.2.0", True),
            ("registry", False, None, "^1.2.0", False),
            ("git", True, None, "^1.2.0", False),
            ("git", False, "proxy", "^1.2.0", False),
            ("git", False, None, "v1.2.0", False),
        ],
    )
    def test_git_semver_eligibility_is_source_aware(
        self, source, is_local, artifactory_prefix, reference, expected
    ):
        dep = _make_dep_ref(
            source=source,
            is_local=is_local,
            artifactory_prefix=artifactory_prefix,
            reference=reference,
        )

        assert is_git_semver_resolution_eligible(dep) is expected

    def test_returns_none_for_local_dep(self):
        dep = _make_dep_ref(is_local=True)
        assert (
            _maybe_resolve_git_semver(dep_ref=dep, existing_lockfile=None, update_refs=False)
            is None
        )

    def test_returns_none_for_registry_dep(self):
        dep = _make_dep_ref(source="registry")
        assert (
            _maybe_resolve_git_semver(dep_ref=dep, existing_lockfile=None, update_refs=False)
            is None
        )

    def test_returns_none_for_proxy_dep(self):
        dep = _make_dep_ref(artifactory_prefix="my-prefix")
        assert (
            _maybe_resolve_git_semver(dep_ref=dep, existing_lockfile=None, update_refs=False)
            is None
        )

    def test_returns_none_for_literal_ref(self):
        dep = _make_dep_ref(reference="v1.2.3")
        assert (
            _maybe_resolve_git_semver(dep_ref=dep, existing_lockfile=None, update_refs=False)
            is None
        )

    def test_returns_none_for_none_ref(self):
        dep = _make_dep_ref(reference=None)
        assert (
            _maybe_resolve_git_semver(dep_ref=dep, existing_lockfile=None, update_refs=False)
            is None
        )

    def test_exact_release_for_same_identity_different_constraint_falls_through(self):
        dep = _make_dep_ref(reference="^1.2.0")
        selected = MagicMock(resolved_tag="v2.0.0")
        with patch("apm_cli.install.helpers.ref_reuse.replay_locked_git_semver") as replay:
            resolution = _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=False,
                exact_releases={dep.get_identity(): selected},
            )
        replay.assert_called_once_with(dep, None)
        assert resolution is replay.return_value

    def test_lockfile_replay_on_unchanged_constraint(self):
        """When lockfile already records the same constraint, replay without network."""
        dep = _make_dep_ref(reference="^1.2.0")
        lockfile = LockFile()
        lockfile.dependencies[dep.get_unique_key()] = LockedDependency(
            host="github.com",
            repo_url="acme/widget",
            source="github",
            resolved_ref="v1.5.3",
            resolved_commit="a" * 40,
            version="1.5.3",
            constraint="^1.2.0",
            resolved_tag="v1.5.3",
            resolved_at="2025-01-15T12:00:00Z",
        )

        # Patch RefResolver / GitSemverResolver so any accidental network
        # call would blow up the test loudly.
        with patch("apm_cli.marketplace.ref_resolver.RefResolver") as rr_mock:
            resolution = _maybe_resolve_git_semver(
                dep_ref=dep, existing_lockfile=lockfile, update_refs=False
            )
            assert rr_mock.called is False

        assert isinstance(resolution, GitSemverResolution)
        assert resolution.constraint == "^1.2.0"
        assert resolution.resolved_tag == "v1.5.3"
        assert resolution.resolved_version == "1.5.3"
        assert resolution.resolved_sha == "a" * 40

    def test_fresh_resolution_when_update_refs(self):
        """With --update, ignore lockfile and call out to RefResolver."""
        dep = _make_dep_ref(reference="^1.2.0")
        lockfile = LockFile()
        lockfile.dependencies[dep.get_unique_key()] = LockedDependency(
            host="github.com",
            repo_url="acme/widget",
            source="github",
            resolved_ref="v1.5.3",
            resolved_commit="a" * 40,
            version="1.5.3",
            constraint="^1.2.0",
            resolved_tag="v1.5.3",
            resolved_at="2025-01-15T12:00:00Z",
        )

        fresh = GitSemverResolution(
            constraint="^1.2.0",
            resolved_version="1.6.0",
            resolved_tag="v1.6.0",
            resolved_sha="b" * 40,
            matched_pattern="v{version}",
            resolved_at="2025-02-01T00:00:00Z",
        )
        with patch("apm_cli.deps.git_semver_resolver.GitSemverResolver") as resolver_cls:
            instance = MagicMock()
            instance.resolve.return_value = fresh
            resolver_cls.return_value = instance

            resolution = _maybe_resolve_git_semver(
                dep_ref=dep, existing_lockfile=lockfile, update_refs=True
            )

        assert resolution is fresh

    def test_ado_resolution_routes_canonical_remote_url(self):
        """ADO semver listing must reuse DependencyReference's URL owner."""
        dep = DependencyReference.parse(
            "https://dev.azure.com/apm-org/apm-project/_git/widget#^1.2.0"
        )
        fresh = GitSemverResolution(
            constraint="^1.2.0",
            resolved_version="1.6.0",
            resolved_tag="v1.6.0",
            resolved_sha="b" * 40,
            matched_pattern="v{version}",
            resolved_at="2025-02-01T00:00:00Z",
        )
        with patch("apm_cli.deps.git_semver_resolver.GitSemverResolver") as resolver_cls:
            instance = MagicMock()
            instance.resolve.return_value = fresh
            resolver_cls.return_value = instance

            resolution = _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=True,
            )

        assert resolution is fresh
        instance.resolve.assert_called_once_with(
            owner_repo="apm-org/apm-project/widget",
            package_name="widget",
            constraint="^1.2.0",
            remote_url="https://dev.azure.com/apm-org/apm-project/_git/widget",
        )

    def test_prefer_ssh_selects_rewrite_candidate_for_ssh_transport(self):
        """Semver ref discovery must use the same SSH candidate as clone: under --ssh a
        scheme-less dependency's port is an HTTPS port, so the probe takes the host's
        default SSH port (#7304). A declared ssh:// port is kept, see
        test_explicit_ssh_preserves_custom_user_and_port."""
        dep = _make_dep_ref(reference="^1.2.0")
        dep.ssh_user = "deploy"
        dep.port = 2222
        selector = MagicMock()
        selector.select.return_value = TransportPlan(
            attempts=[
                TransportAttempt(
                    scheme="ssh",
                    use_token=False,
                    label="SSH",
                )
            ],
            strict=True,
        )

        with (
            patch("apm_cli.marketplace.ref_resolver.RefResolver") as ref_resolver_cls,
            patch("apm_cli.deps.git_semver_resolver.GitSemverResolver"),
        ):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=True,
                transport_selector=selector,
                protocol_pref=ProtocolPreference.SSH,
            )

        assert selector.select.call_args.kwargs["candidate_url"] == (
            "deploy@github.com:acme/widget.git"
        )
        assert ref_resolver_cls.call_args.kwargs["transport_scheme"] == "ssh"

    def test_explicit_ssh_preserves_custom_user_and_port(self):
        """An explicit SSH dependency keeps its original SSH connection details."""
        dep = DependencyReference.parse("ssh://deploy@github.com:2222/acme/widget#^1.2.0")
        selector = MagicMock()
        selector.select.return_value = TransportPlan(
            attempts=[
                TransportAttempt(
                    scheme="ssh",
                    use_token=False,
                    label="SSH",
                )
            ],
            strict=True,
        )

        with (
            patch("apm_cli.marketplace.ref_resolver.RefResolver") as ref_resolver_cls,
            patch("apm_cli.deps.git_semver_resolver.GitSemverResolver"),
        ):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=True,
                transport_selector=selector,
            )

        assert selector.select.call_args.kwargs["candidate_url"] == (
            "ssh://deploy@github.com:2222/acme/widget.git"
        )
        assert ref_resolver_cls.call_args.kwargs["transport_scheme"] == "ssh"
        assert ref_resolver_cls.call_args.kwargs["ssh_user"] == "deploy"
        assert ref_resolver_cls.call_args.kwargs["port"] == 2222

    def test_ado_prefer_ssh_uses_ado_candidate_and_selected_transport(self):
        """ADO shorthand honors SSH preference without routing through HTTPS."""
        dep = DependencyReference.parse(
            "https://dev.azure.com/apm-org/apm-project/_git/widget#^1.2.0"
        )
        dep.explicit_scheme = None
        selector = MagicMock()
        selector.select.return_value = TransportPlan(
            attempts=[
                TransportAttempt(
                    scheme="ssh",
                    use_token=False,
                    label="SSH",
                )
            ],
            strict=True,
        )

        with (
            patch("apm_cli.marketplace.ref_resolver.RefResolver") as ref_resolver_cls,
            patch("apm_cli.deps.git_semver_resolver.GitSemverResolver"),
        ):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=True,
                transport_selector=selector,
                protocol_pref=ProtocolPreference.SSH,
            )

        assert selector.select.call_args.kwargs["candidate_url"] == (
            "git@ssh.dev.azure.com:v3/apm-org/apm-project/widget"
        )
        assert ref_resolver_cls.call_args.kwargs["transport_scheme"] == "ssh"

    def test_a_visualstudio_com_org_prefers_the_services_ssh_endpoint(self):
        """#7288: a <org>.visualstudio.com dependency's SSH candidate is the Services v3
        form on ssh.dev.azure.com, as before the server fix."""
        dep = DependencyReference.parse(
            "https://contoso.visualstudio.com/apm-project/_git/widget#^1.2.0"
        )
        dep.explicit_scheme = None
        selector = MagicMock()
        # Stop at the transport choice: the candidate is decided, nothing is resolved.
        selector.select.side_effect = _StopAtSelect

        with pytest.raises(_StopAtSelect):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=True,
                transport_selector=selector,
                protocol_pref=ProtocolPreference.SSH,
            )

        candidate = selector.select.call_args.kwargs["candidate_url"]
        assert candidate == f"git@ssh.dev.azure.com:v3/{dep.ado_organization}/apm-project/widget"

    def test_https_to_ssh_rewrite_preserves_requested_url_for_git(self):
        """Git must apply an HTTPS-to-SSH rewrite, including custom SSH details."""
        dep = _make_dep_ref(reference="^1.2.0")
        requested_url = "https://github.com/acme/widget.git"
        effective_url = "ssh://git@github.com:443/acme/widget.git"
        rewrite_resolver = MagicMock()
        rewrite_resolver.resolve.side_effect = lambda candidate: (
            effective_url if candidate == requested_url else None
        )
        rewrite_resolver.has_exact_rule.return_value = True
        selector = TransportSelector(rewrite_resolver)
        semver_resolver = MagicMock()

        with (
            patch("apm_cli.marketplace.ref_resolver.RefResolver") as ref_resolver_cls,
            patch(
                "apm_cli.deps.git_semver_resolver.GitSemverResolver",
                return_value=semver_resolver,
            ),
        ):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=True,
                transport_selector=selector,
                protocol_pref=ProtocolPreference.HTTPS,
            )

        assert ref_resolver_cls.call_args.kwargs.get("transport_scheme", "https") == "https"
        rewrite_resolver.resolve.assert_called_once_with(requested_url)
        semver_resolver.resolve.assert_called_once_with(
            owner_repo="acme/widget",
            package_name="widget",
            constraint="^1.2.0",
            remote_url=requested_url,
        )

    def test_lockfile_replay_skipped_when_constraint_changed(self):
        """If the manifest constraint differs from the locked constraint,
        replay is skipped and a fresh resolution kicks in."""
        dep = _make_dep_ref(reference="^2.0.0")  # manifest bumped
        lockfile = LockFile()
        lockfile.dependencies[dep.get_unique_key()] = LockedDependency(
            host="github.com",
            repo_url="acme/widget",
            source="github",
            resolved_ref="v1.5.3",
            resolved_commit="a" * 40,
            version="1.5.3",
            constraint="^1.2.0",  # stale
            resolved_tag="v1.5.3",
            resolved_at="2025-01-15T12:00:00Z",
        )

        fresh = GitSemverResolution(
            constraint="^2.0.0",
            resolved_version="2.1.0",
            resolved_tag="v2.1.0",
            resolved_sha="c" * 40,
            matched_pattern="v{version}",
            resolved_at="2025-02-01T00:00:00Z",
        )
        with patch("apm_cli.deps.git_semver_resolver.GitSemverResolver") as resolver_cls:
            instance = MagicMock()
            instance.resolve.return_value = fresh
            resolver_cls.return_value = instance

            resolution = _maybe_resolve_git_semver(
                dep_ref=dep, existing_lockfile=lockfile, update_refs=False
            )

        assert resolution is fresh

    def test_virtual_subdir_range_uses_subpath_package_name(self):
        dep = DependencyReference(
            host="github.com",
            repo_url="acme/monorepo",
            reference="^0.1.0",
            source="git",
            is_virtual=True,
            virtual_path="packages/pkg-a",
        )
        rr_instance = MagicMock()
        rr_instance.list_remote_refs.return_value = [
            RemoteRef(name="refs/tags/pkg-a-v0.1.0", sha="a" * 40),
            RemoteRef(name="refs/tags/pkg-b-v9.9.9", sha="b" * 40),
        ]

        with patch("apm_cli.marketplace.ref_resolver.RefResolver", return_value=rr_instance):
            resolution = _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=False,
            )

        assert isinstance(resolution, GitSemverResolution)
        assert resolution.resolved_tag == "pkg-a-v0.1.0"
        assert resolution.resolved_version == "0.1.0"
        assert resolution.matched_pattern == "{name}-v{version}"

    def test_prefixed_range_like_ref_raises_instead_of_literal_fallback(self):
        dep = _make_dep_ref(reference="~pkg-a-v0.1.0")

        with pytest.raises(ValueError, match="Invalid semver range"):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=False,
            )


class TestDriftDetectRefChangeForSemver:
    """``detect_ref_change`` must not report drift when the manifest carries
    a semver range and the lockfile's recorded constraint is identical --
    even though ``dep_ref.reference`` (``^1.2.0``) differs from the locked
    ``resolved_ref`` (``v1.5.3``)."""

    def _locked(self, *, constraint, resolved_ref="v1.5.3"):
        return LockedDependency(
            host="github.com",
            repo_url="acme/widget",
            source="github",
            resolved_ref=resolved_ref,
            resolved_commit="a" * 40,
            version="1.5.3",
            constraint=constraint,
            resolved_tag=resolved_ref,
            resolved_at="2025-01-15T12:00:00Z",
        )

    def test_no_drift_when_constraint_unchanged(self):
        dep = _make_dep_ref(reference="^1.2.0")
        locked = self._locked(constraint="^1.2.0")
        assert detect_ref_change(dep, locked, update_refs=False) is False

    def test_drift_when_constraint_changed(self):
        dep = _make_dep_ref(reference="^2.0.0")
        locked = self._locked(constraint="^1.2.0")
        assert detect_ref_change(dep, locked, update_refs=False) is True

    def test_no_false_drift_against_literal_locked_tag(self):
        """The classic bug: ``^1.2.0`` != ``v1.5.3`` substring-comparison
        used to trip a false drift. With the new branch, equal constraint
        wins regardless of resolved_ref."""
        dep = _make_dep_ref(reference="^1.2.0")
        locked = self._locked(constraint="^1.2.0", resolved_ref="v1.5.3")
        assert detect_ref_change(dep, locked, update_refs=False) is False


class TestMaybeResolveGitSemverAuthThreading:
    """Regression-trap for the auth-blocking panel finding on PR #1496.

    The git-semver resolution path runs ``git ls-remote`` against the
    dep's remote BEFORE the clone step. Without these tests, the
    ls-remote call would silently bypass ``AuthResolver`` and rely on
    the host's git credential helper -- which is absent in CI
    environments (GitHub Actions, ADO pipelines, containers) where
    ``GITHUB_APM_PAT`` / ``ADO_APM_PAT`` are the only token source.
    Private-repo semver-range deps would then fail with a cryptic
    ``repository not found`` instead of using the configured token.
    """

    def test_token_threaded_into_ref_resolver_when_auth_resolver_supplied(self):
        """When an auth_resolver is passed, its per-dep token must reach RefResolver."""
        dep = _make_dep_ref(reference="^1.2.0")

        # Mock auth_resolver that returns a known token for this dep.
        auth_ctx = MagicMock()
        auth_ctx.token = "ghp_testtoken_abc123"
        auth_resolver = MagicMock()
        auth_resolver.resolve_for_dep.return_value = auth_ctx

        # Capture the kwargs RefResolver receives.
        with (
            patch("apm_cli.marketplace.ref_resolver.RefResolver") as rr_cls,
            patch("apm_cli.deps.git_semver_resolver.GitSemverResolver"),
        ):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=False,
                auth_resolver=auth_resolver,
            )

        auth_resolver.resolve_for_dep.assert_called_once_with(dep)
        rr_cls.assert_called_once()
        _, kwargs = rr_cls.call_args
        assert kwargs.get("token") == "ghp_testtoken_abc123", (
            "RefResolver must receive the token resolved from AuthResolver "
            "so ls-remote against private repos uses the configured PAT "
            "instead of relying on the system git credential helper."
        )
        assert kwargs.get("host") == "github.com"

    def test_no_auth_resolver_passes_none_token(self):
        """Backward-compat: callers that don't supply auth_resolver still work."""
        dep = _make_dep_ref(reference="^1.2.0")

        with (
            patch("apm_cli.marketplace.ref_resolver.RefResolver") as rr_cls,
            patch("apm_cli.deps.git_semver_resolver.GitSemverResolver"),
        ):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=False,
            )

        rr_cls.assert_called_once()
        _, kwargs = rr_cls.call_args
        assert kwargs.get("token") is None

    def test_auth_resolver_exception_falls_back_to_unauth(self):
        """If AuthResolver raises, ls-remote falls back to unauth path.

        The downstream clone will surface the real auth error with its
        own actionable diagnostic, so swallowing the exception here is
        safe and avoids double-reporting.
        """
        dep = _make_dep_ref(reference="^1.2.0")

        auth_resolver = MagicMock()
        auth_resolver.resolve_for_dep.side_effect = RuntimeError("auth lookup failed")

        with (
            patch("apm_cli.marketplace.ref_resolver.RefResolver") as rr_cls,
            patch("apm_cli.deps.git_semver_resolver.GitSemverResolver"),
        ):
            _maybe_resolve_git_semver(
                dep_ref=dep,
                existing_lockfile=None,
                update_refs=False,
                auth_resolver=auth_resolver,
            )

        rr_cls.assert_called_once()
        _, kwargs = rr_cls.call_args
        assert kwargs.get("token") is None

    def test_lockfile_replay_path_skips_auth_resolution(self):
        """Replay path must not call auth_resolver -- no network, no token needed."""
        dep = _make_dep_ref(reference="^1.2.0")
        lockfile = LockFile()
        lockfile.dependencies[dep.get_unique_key()] = LockedDependency(
            host="github.com",
            repo_url="acme/widget",
            source="github",
            resolved_ref="v1.5.3",
            resolved_commit="a" * 40,
            version="1.5.3",
            constraint="^1.2.0",
            resolved_tag="v1.5.3",
            resolved_at="2025-01-15T12:00:00Z",
        )

        auth_resolver = MagicMock()
        resolution = _maybe_resolve_git_semver(
            dep_ref=dep,
            existing_lockfile=lockfile,
            update_refs=False,
            auth_resolver=auth_resolver,
        )

        assert isinstance(resolution, GitSemverResolution)
        auth_resolver.resolve_for_dep.assert_not_called()


def test_save_exact_discards_prior_range_metadata():
    dep = _make_dep_ref(reference="^2.0.0")
    dep.range_constraint = "^1.0.0"
    dep.range_pick = "1.0.0"
    dep.range_sha = "a" * 40
    dep.range_tag = "v1.0.0"
    dep.skill_subset = ["find-skills"]
    with patch("apm_cli.install.helpers.ref_reuse.get_shared_ref_resolver") as resolver:
        resolver.return_value.list_remote_refs.return_value = [
            RemoteRef(name="refs/tags/v2.1.0", sha="b" * 40)
        ]
        release = _maybe_resolve_git_semver(
            dep_ref=dep, existing_lockfile=None, update_refs=True, save_exact=True
        )
    assert release.constraint == "^2.0.0"
    assert release.resolved_tag == "v2.1.0"
    assert release.resolved_sha == "b" * 40
    assert dep.skill_subset == ["find-skills"]


@pytest.mark.parametrize("sha", ["", "abc1234", "z" * 40, "a" * 40 + " "])
def test_save_exact_rejects_invalid_sha_before_recording(sha):
    from apm_cli.install.save_exact import select_release

    dep = _make_dep_ref()
    selected = {}
    with patch("apm_cli.install.save_exact.maybe_resolve_git_semver") as resolve:
        resolve.return_value.resolved_sha = sha
        with pytest.raises(ValueError, match="stable Git release"):
            select_release(dep, [], selected, None, None, None, MagicMock(), None)
    assert not selected
    assert dep.reference == "^1.2.0"
