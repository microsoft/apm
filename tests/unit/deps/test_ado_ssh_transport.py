"""Unit tests for Azure DevOps Services SSH transport selection (#7307)."""

from __future__ import annotations

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.deps import github_downloader_validation as gdv
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.transport_selection import ProtocolPreference
from apm_cli.install import repository_access, validation
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-LAW-outcome.transport_parity",
        "P-LAW-outcome.status_matches_state",
    ),
]


@pytest.mark.parametrize(
    ("spec", "expected_ssh"),
    [
        (
            "dev.azure.com/acmeorg/proj/_git/tools",
            "git@ssh.dev.azure.com:v3/acmeorg/proj/tools",
        ),
        (
            "acmeorg.visualstudio.com/proj/_git/tools",
            "git@ssh.dev.azure.com:v3/acmeorg/proj/tools",
        ),
    ],
    ids=["dev_azure", "visualstudio"],
)
def test_persistent_cache_remote_honors_ssh_pref_for_ado(
    spec: str,
    expected_ssh: str,
) -> None:
    dep_ref = DependencyReference.parse(spec)
    https_url = "https://dev.azure.com/acmeorg/proj/_git/tools"

    ssh_dl = GitHubPackageDownloader(
        auth_resolver=AuthResolver(),
        protocol_pref=ProtocolPreference.SSH,
    )
    default_dl = GitHubPackageDownloader(auth_resolver=AuthResolver())

    assert ssh_dl._persistent_cache_remote(dep_ref, https_url) == expected_ssh
    assert default_dl._persistent_cache_remote(dep_ref, https_url) == https_url


def test_ado_build_validation_attempts_respects_ssh_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ADO_APM_PAT", raising=False)
    monkeypatch.delenv("AZURE_DEVOPS_EXT_PAT", raising=False)
    dep_ref = DependencyReference.parse("dev.azure.com/acmeorg/proj/_git/tools")

    strict_dl = GitHubPackageDownloader(
        auth_resolver=AuthResolver(),
        protocol_pref=ProtocolPreference.SSH,
        allow_fallback=False,
    )
    strict_attempts = gdv._build_validation_attempts(strict_dl, dep_ref, lambda _m: None)
    assert [(a.label, a.url) for a in strict_attempts] == [
        ("SSH", "git@ssh.dev.azure.com:v3/acmeorg/proj/tools")
    ]

    fallback_dl = GitHubPackageDownloader(
        auth_resolver=AuthResolver(),
        protocol_pref=ProtocolPreference.SSH,
        allow_fallback=True,
    )
    fallback_attempts = gdv._build_validation_attempts(fallback_dl, dep_ref, lambda _m: None)
    assert len(fallback_attempts) == 2
    assert fallback_attempts[0].label == "SSH"
    assert fallback_attempts[0].url == "git@ssh.dev.azure.com:v3/acmeorg/proj/tools"
    assert fallback_attempts[1].url.startswith("https://")


def test_ado_virtual_subdir_uses_clone_root_probe_only_on_ssh() -> None:
    subdir_ref = DependencyReference.parse("dev.azure.com/acmeorg/proj/_git/tools/skills/s1")
    assert validation._uses_clone_root_probe(subdir_ref, protocol_pref=ProtocolPreference.SSH)
    assert not validation._uses_clone_root_probe(subdir_ref, protocol_pref=ProtocolPreference.HTTPS)


def test_ado_ssh_probe_failure_reason_names_ssh() -> None:
    dep_ref = DependencyReference.parse("dev.azure.com/acmeorg/proj/_git/tools")
    reason = repository_access.probe_failure_reason(
        dep_ref,
        "dev.azure.com/acmeorg/proj/_git/tools",
        AuthResolver(),
        verbose=False,
        protocol_pref=ProtocolPreference.SSH,
    )
    assert "git ls-remote over SSH failed" in reason
    assert "ADO_APM_PAT" not in reason


def test_cache_remote_returns_ssh_for_ado_when_ssh_selected() -> None:
    from apm_cli.deps.cache_remote import cache_remote

    dep_ref = DependencyReference.parse("dev.azure.com/acmeorg/proj/_git/tools")
    assert (
        cache_remote(dep_ref, AuthResolver(), ProtocolPreference.SSH)
        == "git@ssh.dev.azure.com:v3/acmeorg/proj/tools"
    )
    assert (
        cache_remote(dep_ref, AuthResolver(), ProtocolPreference.HTTPS)
        == dep_ref.to_github_url()
    )
