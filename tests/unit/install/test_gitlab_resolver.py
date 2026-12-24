"""Unit tests for apm_cli.install.gitlab_resolver."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.unit


class TestTryResolveGitlabDirectShorthand:
    """Tests for _try_resolve_gitlab_direct_shorthand."""

    def test_returns_none_when_not_gitlab_shorthand(self) -> None:
        """Non-shorthand strings return None immediately."""
        from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

        with patch(
            "apm_cli.install.gitlab_resolver.DependencyReference"
            ".split_gitlab_direct_shorthand_parts",
            return_value=None,
        ):
            result = _try_resolve_gitlab_direct_shorthand("github.com/owner/repo", MagicMock())
        assert result is None

    def test_returns_none_when_no_boundary_candidate_validates(self) -> None:
        """When no boundary candidate passes validation, return None."""
        from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

        mock_dep_ref = MagicMock()

        with (
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".split_gitlab_direct_shorthand_parts",
                return_value=("gitlab.com", ["owner", "repo"], "main"),
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".iter_gitlab_direct_shorthand_boundary_candidates",
                return_value=[("owner/repo", "")],
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference.from_gitlab_shorthand_probe",
                return_value=mock_dep_ref,
            ),
            patch(
                "apm_cli.install.gitlab_resolver._validate_package_exists",
                return_value=False,
            ),
        ):
            result = _try_resolve_gitlab_direct_shorthand("gitlab.com/owner/repo", MagicMock())
        assert result is None

    def test_returns_first_valid_candidate(self) -> None:
        """Returns the first candidate that passes validation."""
        from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

        candidate_a = MagicMock(name="candidate_a")
        candidate_b = MagicMock(name="candidate_b")

        boundary_candidates = [("owner/repo", ""), ("owner/repo/sub", "")]
        probe_results = [candidate_a, candidate_b]

        with (
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".split_gitlab_direct_shorthand_parts",
                return_value=("gitlab.com", ["owner", "repo"], None),
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".iter_gitlab_direct_shorthand_boundary_candidates",
                return_value=iter(boundary_candidates),
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference.from_gitlab_shorthand_probe",
                side_effect=probe_results,
            ),
            patch(
                "apm_cli.install.gitlab_resolver._validate_package_exists",
                return_value=True,
            ),
        ):
            result = _try_resolve_gitlab_direct_shorthand("gitlab.com/owner/repo", MagicMock())
        assert result is candidate_a

    def test_skips_failed_candidates_and_returns_second(self) -> None:
        """Skips non-validating candidates and returns the next one that validates."""
        from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

        candidate_a = MagicMock(name="candidate_a")
        candidate_b = MagicMock(name="candidate_b")

        boundary_candidates = [("owner/repo", ""), ("owner/repo/sub", "")]
        probe_results = [candidate_a, candidate_b]
        # First fails, second succeeds
        validate_results = [False, True]

        with (
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".split_gitlab_direct_shorthand_parts",
                return_value=("gitlab.com", ["owner", "repo"], None),
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".iter_gitlab_direct_shorthand_boundary_candidates",
                return_value=iter(boundary_candidates),
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference.from_gitlab_shorthand_probe",
                side_effect=probe_results,
            ),
            patch(
                "apm_cli.install.gitlab_resolver._validate_package_exists",
                side_effect=validate_results,
            ),
        ):
            result = _try_resolve_gitlab_direct_shorthand("gitlab.com/owner/repo", MagicMock())
        assert result is candidate_b

    def test_creates_auth_resolver_when_none_provided(self) -> None:
        """When auth_resolver is None, AuthResolver() is instantiated."""
        from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

        with (
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".split_gitlab_direct_shorthand_parts",
                return_value=None,
            ),
            patch("apm_cli.install.gitlab_resolver.AuthResolver") as mock_auth_cls,
        ):
            _try_resolve_gitlab_direct_shorthand("gitlab.com/owner/repo", None)
        mock_auth_cls.assert_called_once()

    def test_verbose_flag_forwarded_to_validate(self) -> None:
        """verbose=True is passed through to _validate_package_exists."""
        from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

        mock_dep_ref = MagicMock()

        with (
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".split_gitlab_direct_shorthand_parts",
                return_value=("gitlab.com", ["owner", "repo"], None),
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".iter_gitlab_direct_shorthand_boundary_candidates",
                return_value=[("owner/repo", "")],
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference.from_gitlab_shorthand_probe",
                return_value=mock_dep_ref,
            ),
            patch(
                "apm_cli.install.gitlab_resolver._validate_package_exists",
                return_value=True,
            ) as mock_validate,
        ):
            _try_resolve_gitlab_direct_shorthand("gitlab.com/owner/repo", MagicMock(), verbose=True)
        call_kwargs = mock_validate.call_args[1]
        assert call_kwargs.get("verbose") is True

    def test_strict_ssh_connection_failure_names_its_cause_once(self) -> None:
        """When every candidate's SSH probe fails to connect, each one is still probed
        (an insteadOf may route them apart) and the first cause is one per-package
        ValueError (#7448)."""
        from apm_cli.install.errors import SshProbeConnectionError
        from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

        cause = "SSH connection for gitlab.com failed: connection refused"
        with (
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".split_gitlab_direct_shorthand_parts",
                return_value=("gitlab.com", ["group", "repo", "skill"], None),
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference"
                ".iter_gitlab_direct_shorthand_boundary_candidates",
                return_value=[("group/repo/skill", ""), ("group/repo", "skill")],
            ),
            patch(
                "apm_cli.install.gitlab_resolver.DependencyReference.from_gitlab_shorthand_probe",
                side_effect=[MagicMock(name="a"), MagicMock(name="b")],
            ),
            patch("apm_cli.install.gitlab_resolver.identity_policy_refuses", return_value=False),
            patch(
                "apm_cli.install.gitlab_resolver._validate_package_exists",
                side_effect=[
                    SshProbeConnectionError(cause),
                    SshProbeConnectionError("SSH connection for gitlab.com failed: timed out"),
                ],
            ) as mock_validate,
            pytest.raises(ValueError, match="connection refused") as raised,
        ):
            _try_resolve_gitlab_direct_shorthand("gitlab.com/group/repo/skill", MagicMock())
        assert str(raised.value) == cause
        assert mock_validate.call_count == 2


_PROBED = ("gitlab.com", "acme/tools", "skills/tools-skill")


@pytest.mark.parametrize(
    ("pref", "spec", "git"),
    [
        ("ssh", _PROBED, "gitlab.com/acme/tools"),
        ("https", _PROBED, "https://gitlab.com/acme/tools"),
        ("none", _PROBED, "https://gitlab.com/acme/tools"),
        ("ssh", "https://gitlab.com/acme/tools.git", "https://gitlab.com/acme/tools"),
        ("ssh", "git@gitlab.com:acme/tools.git", "git@gitlab.com:acme/tools.git"),
    ],
    ids=["ssh-probe", "https-probe", "no-preference-probe", "explicit-https", "explicit-ssh"],
)
def test_probed_entry_keeps_a_probed_shorthand_transport_free_under_ssh(
    pref: str, spec, git: str
) -> None:
    """Under an SSH preference a probed shorthand persists its shorthand ``git:`` value,
    so the run's preference reaches the download (#7772); any other preference or an
    explicit scheme keeps the entry the serializer wrote."""
    from apm_cli.deps.transport_selection import ProtocolPreference
    from apm_cli.install.gitlab_resolver import probed_entry
    from apm_cli.install.package_resolution import dependency_reference_to_yaml_entry
    from apm_cli.models.apm_package import DependencyReference

    if isinstance(spec, tuple):
        dep_ref = DependencyReference.from_gitlab_shorthand_probe(*spec, None)
    else:
        dep_ref = DependencyReference.parse(spec)
    entry = dependency_reference_to_yaml_entry(dep_ref)

    kept = probed_entry(dep_ref, True, ProtocolPreference.from_str(pref))

    assert kept == {**entry, "git": git}
    assert probed_entry(dep_ref, False, ProtocolPreference.SSH) == entry
    if isinstance(spec, tuple):
        reparsed = DependencyReference.parse_from_dict(kept)
        assert (reparsed.host, reparsed.repo_url, reparsed.virtual_path) == _PROBED


def test_probed_entry_leaves_an_artifactory_boundary_alone() -> None:
    """An Artifactory boundary probe is not a GitLab shorthand: its entry is unchanged."""
    from apm_cli.deps.transport_selection import ProtocolPreference
    from apm_cli.install.gitlab_resolver import probed_entry
    from apm_cli.install.package_resolution import dependency_reference_to_yaml_entry
    from apm_cli.models.apm_package import DependencyReference

    dep_ref = DependencyReference.from_artifactory_boundary_probe(
        "art.example.com", "artifactory/api/vcs/github", "acme", "tools", None, None
    )

    entry = probed_entry(dep_ref, True, ProtocolPreference.SSH)

    assert entry == dependency_reference_to_yaml_entry(dep_ref)
    assert entry["git"].startswith("https://art.example.com/artifactory/")


def test_every_boundary_candidate_is_probed_with_the_run_preference() -> None:
    """The run's protocol preference and fallback reach every boundary probe (#7772)."""
    from apm_cli.deps.transport_selection import ProtocolPreference
    from apm_cli.install.gitlab_resolver import _try_resolve_gitlab_direct_shorthand

    with (
        patch("apm_cli.install.gitlab_resolver.identity_policy_refuses", return_value=False),
        patch(
            "apm_cli.install.gitlab_resolver._validate_package_exists",
            side_effect=[False, True],
        ) as mock_validate,
    ):
        resolved = _try_resolve_gitlab_direct_shorthand(
            "gitlab.com/acme/tools/skills/tools-skill",
            MagicMock(),
            protocol_pref=ProtocolPreference.SSH,
            allow_protocol_fallback=True,
        )

    assert resolved is not None
    assert mock_validate.call_count == 2
    assert {
        (call.kwargs["protocol_pref"], call.kwargs["allow_protocol_fallback"])
        for call in mock_validate.call_args_list
    } == {(ProtocolPreference.SSH, True)}


def test_probed_entry_round_trips_a_nested_group_on_a_self_hosted_gitlab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A probed ``group/sub/proj`` boundary on a self-hosted GitLab is written
    transport-free under SSH and read back as the same project and path (#7772)."""
    from apm_cli.deps.transport_selection import ProtocolPreference
    from apm_cli.install.gitlab_resolver import probed_entry
    from apm_cli.models.apm_package import DependencyReference

    monkeypatch.setenv("GITLAB_HOST", "gitlab.corp.example")
    dep_ref = DependencyReference.from_gitlab_shorthand_probe(
        "gitlab.corp.example", "group/sub/proj", "skills/tools-skill", None
    )

    entry = probed_entry(dep_ref, True, ProtocolPreference.SSH)
    reparsed = DependencyReference.parse_from_dict(entry)

    assert entry == {"git": "gitlab.corp.example/group/sub/proj", "path": "skills/tools-skill"}
    assert (reparsed.host, reparsed.repo_url, reparsed.virtual_path) == (
        "gitlab.corp.example",
        "group/sub/proj",
        "skills/tools-skill",
    )
    assert reparsed.explicit_scheme is None
    assert reparsed.get_identity() == dep_ref.get_identity()
