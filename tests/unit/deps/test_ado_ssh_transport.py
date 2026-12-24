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
        "P-OWN-credential-origin-scope",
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
    # A synthetic PAT: the resolver never reaches the machine's Azure CLI.
    monkeypatch.setenv("ADO_APM_PAT", "LifecycleAdoSshUnitPat".ljust(52, "0"))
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
        cache_remote(dep_ref, AuthResolver(), ProtocolPreference.HTTPS) == dep_ref.to_github_url()
    )


class _RecordingResolver:
    """Records the scope ``try_with_fallback`` is asked to resolve credentials for."""

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def try_with_fallback(self, host, operation, **scope):
        self.calls.append({"host": host, **scope})
        return operation(None, {"GIT_TERMINAL_PROMPT": "0"})


class _Downloader:
    def __init__(self, resolver: _RecordingResolver) -> None:
        self.auth_resolver = resolver
        self.git_env: dict[str, str] = {}


def test_ado_https_probe_of_an_ssh_port_dependency_scopes_credentials_to_the_https_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ssh://host:PORT ADO dependency reaching the HTTPS probe resolves credentials
    for the HTTPS origin (default port), never the SSH port (#7253)."""
    monkeypatch.setenv("ADO_HOST", "ado.corp.test")
    dep_ref = DependencyReference.parse("ssh://git@ado.corp.test:2222/acmeorg/proj/tools")
    assert dep_ref.port == 2222
    resolver = _RecordingResolver()
    attempt = gdv.AttemptSpec(
        "ADO authenticated HTTPS (basic header)",
        "https://ado.corp.test/acmeorg/proj/_git/tools",
        {},
    )

    matched, winner = gdv._probe_ado_https_ref(
        _Downloader(resolver),
        dep_ref,
        attempt=attempt,
        ref="main",
        ref_lc="main",
        is_sha=False,
        run_remote=lambda *_a, **_k: "abc123\trefs/heads/main\n",
        log=lambda _m: None,
    )

    assert matched is True
    assert winner is not None and winner.url == attempt.url
    assert [call["port"] for call in resolver.calls] == [dep_ref.https_port]
    assert all(call["port"] != 2222 for call in resolver.calls)
    assert resolver.calls[0]["remote_url"] == attempt.url


@pytest.mark.parametrize(
    ("spec", "pref", "expected"),
    [
        ("dev.azure.com/acmeorg/proj/_git/tools", ProtocolPreference.SSH, "ssh"),
        ("acmeorg.visualstudio.com/proj/_git/tools", ProtocolPreference.SSH, "ssh"),
        ("dev.azure.com/acmeorg/proj/_git/tools", ProtocolPreference.NONE, "https"),
        ("dev.azure.com/acmeorg/proj/_git/tools", None, "https"),
        ("github.com/acme/tools", ProtocolPreference.SSH, "https"),
        ("gitlab.com/acme/tools", ProtocolPreference.SSH, "https"),
        ("ssh://git@gitlab.com/acme/tools.git", ProtocolPreference.NONE, "ssh"),
    ],
    ids=["ado-ssh", "vs-ssh", "ado-default", "ado-none", "github-ssh", "gitlab-ssh", "gl-url"],
)
def test_contact_scheme_moves_only_ado_shorthands_onto_ssh(spec, pref, expected) -> None:
    """The SSH preference moves the probe/cache scheme for Azure DevOps only; other
    hosts keep main's scheme (an explicit scheme, else HTTPS)."""
    from apm_cli.deps.transport_selection import contact_scheme

    assert contact_scheme(DependencyReference.parse(spec), pref) == expected


def test_non_ado_ssh_flag_keeps_the_https_cache_env_and_diagnostic() -> None:
    """--ssh on a GitLab shorthand keeps main's HTTPS cache remote and its
    not-accessible diagnostic; only Azure DevOps names the SSH probe."""
    from apm_cli.deps.cache_remote import cache_remote

    dep_ref = DependencyReference.parse("gitlab.com/acme/tools")
    assert cache_remote(dep_ref, AuthResolver(), ProtocolPreference.SSH) == dep_ref.to_github_url()
    reason = repository_access.probe_failure_reason(
        dep_ref,
        "gitlab.com/acme/tools",
        AuthResolver(),
        verbose=False,
        protocol_pref=ProtocolPreference.SSH,
    )
    assert "git ls-remote over SSH failed" not in reason


@pytest.mark.parametrize(
    ("spec", "host_env"),
    [
        ("ssh://git@gitlab.com/acme/tools.git", None),
        ("ssh://git@ado.corp.test/acmeorg/proj/tools", "ado.corp.test"),
    ],
    ids=["gitlab-ssh-url", "ado-server-ssh-url"],
)
def test_explicit_ssh_dependency_off_ado_services_keeps_mains_https_cache_env(
    monkeypatch: pytest.MonkeyPatch, spec: str, host_env: str | None
) -> None:
    """Off Azure DevOps Services, the default cache git env stays main's HTTPS env
    (use_ssh=False), even for an explicit ssh:// dependency under --ssh."""
    monkeypatch.setenv("GITLAB_APM_PAT", "glpat-" + "LifecycleCacheEnvParity".ljust(20, "0"))
    monkeypatch.setenv("ADO_APM_PAT", "LifecycleCacheEnvParityAdo".ljust(52, "0"))
    if host_env:
        monkeypatch.setenv("ADO_HOST", host_env)
    dep_ref = DependencyReference.parse(spec)
    dl = GitHubPackageDownloader(auth_resolver=AuthResolver(), protocol_pref=ProtocolPreference.SSH)
    https_url = dl._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)

    assert dl._cache_git_env(dep_ref) == dl._cache_git_env(dep_ref, remote_url=https_url)


def test_ado_server_shorthand_with_ssh_flag_keeps_mains_https_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An Azure DevOps Server shorthand under --ssh stays as on main (#7288 scope):
    HTTPS-only validation attempts, the canonical cache remote and HTTPS diagnostics."""
    from apm_cli.deps.cache_remote import cache_remote
    from apm_cli.deps.transport_selection import contact_scheme

    monkeypatch.setenv("ADO_HOST", "ado.corp.test")
    monkeypatch.delenv("ADO_APM_PAT", raising=False)
    dep_ref = DependencyReference.parse("ado.corp.test/acmeorg/proj/_git/tools")
    assert dep_ref.is_azure_devops()
    dl = GitHubPackageDownloader(
        auth_resolver=AuthResolver(),
        protocol_pref=ProtocolPreference.SSH,
        allow_fallback=False,
    )

    attempts = gdv._build_validation_attempts(dl, dep_ref, lambda _m: None)

    assert attempts, "expected the HTTPS validation attempt"
    assert all(a.url.startswith("https://ado.corp.test/") for a in attempts), attempts
    assert "SSH" not in [a.label for a in attempts]
    assert contact_scheme(dep_ref, ProtocolPreference.SSH) == "https"
    assert cache_remote(dep_ref, AuthResolver(), ProtocolPreference.SSH) == dep_ref.to_github_url()
    reason = repository_access.probe_failure_reason(
        dep_ref,
        "ado.corp.test/acmeorg/proj/_git/tools",
        AuthResolver(),
        verbose=False,
        protocol_pref=ProtocolPreference.SSH,
    )
    assert "git ls-remote over SSH failed" not in reason


def test_ado_services_https_port_shorthand_under_ssh_uses_the_default_ssh_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Services shorthand naming an HTTPS port (``dev.azure.com:8443/...``) under --ssh
    reaches SSH on its default port, as #7304 rules for other hosts; only the HTTPS
    attempt keeps 8443."""
    from apm_cli.deps.cache_remote import cache_remote

    monkeypatch.setenv("ADO_APM_PAT", "LifecycleAdoSshUnitPat".ljust(52, "0"))
    dep_ref = DependencyReference.parse("dev.azure.com:8443/acmeorg/proj/_git/tools")
    assert dep_ref.port == 8443
    dl = GitHubPackageDownloader(
        auth_resolver=AuthResolver(),
        protocol_pref=ProtocolPreference.SSH,
        allow_fallback=True,
    )
    ssh_url = "git@ssh.dev.azure.com:v3/acmeorg/proj/tools"

    attempts = gdv._build_validation_attempts(dl, dep_ref, lambda _m: None)

    assert [a.url for a in attempts if a.label == "SSH"] == [ssh_url]
    https = [a.url for a in attempts if a.label != "SSH"]
    assert https == ["https://dev.azure.com:8443/acmeorg/proj/_git/tools"]
    assert cache_remote(dep_ref, AuthResolver(), ProtocolPreference.SSH) == ssh_url
    assert dl._build_repo_url(dep_ref.repo_url, use_ssh=True, dep_ref=dep_ref) == ssh_url


_REFUSED = "ssh: connect to host ssh.dev.azure.com port 22: Connection refused"
_TF401019 = "remote: TF401019: The Git repository with name or identifier tools does not exist"


def _ssh_failure(stderr: str, *, strict: bool) -> None:
    from types import SimpleNamespace

    repository_access.raise_if_managed_auth_failure(
        DependencyReference.parse("dev.azure.com/acmeorg/proj/_git/tools"),
        AuthResolver(),
        None,
        SimpleNamespace(scheme="ssh"),
        SimpleNamespace(stderr=stderr, returncode=255),
        None,
        is_ado=True,
        strict=strict,
    )


def test_strict_ssh_failure_names_its_cause_and_no_https() -> None:
    """An SSH-only plan's connection failure names the cause; no HTTPS was made."""
    from apm_cli.install.errors import AuthenticationError

    with pytest.raises(AuthenticationError) as raised:
        _ssh_failure(_REFUSED, strict=True)
    assert str(raised.value) == "SSH connection for dev.azure.com failed: connection refused"
    assert "This SSH probe made no HTTPS request." in raised.value.diagnostic_context


def test_fallback_plan_ssh_failure_keeps_mains_path() -> None:
    """A fallback plan also contacted HTTPS: its SSH failure never claims otherwise."""
    _ssh_failure(_REFUSED, strict=False)


def test_strict_ssh_repository_not_found_keeps_the_not_found_path() -> None:
    """TF401019 over SSH is a missing repository, not an SSH connection failure."""
    _ssh_failure(_TF401019, strict=True)


@pytest.mark.parametrize(
    ("spec", "port"),
    [
        ("dev.azure.com:8443/acmeorg/proj/_git/tools", None),
        ("github.com:8443/acme/tools", None),
        ("gitlab.com/acme/tools", None),
        ("ssh://git@gitlab.com:2222/acme/tools.git", 2222),
        ("ssh://git@bitbucket.example.com:7999/project/repo.git", 7999),
    ],
)
def test_ssh_attempt_port_is_the_port_the_ssh_url_builder_uses(spec: str, port: int | None) -> None:
    """The host-key step scans the port the SSH clone connects to (#7448): Azure DevOps
    Services uses ssh.dev.azure.com's default port and --ssh drops a shorthand's
    HTTPS port (#7304); a declared ssh:// port is kept."""
    from apm_cli.deps.host_backends import ssh_attempt_port
    from apm_cli.models.dependency.reference import DependencyReference

    assert ssh_attempt_port(DependencyReference.parse(spec)) == port


def test_ssh_attempt_port_follows_the_failed_attempt_url_then_the_builder() -> None:
    """The keyscan port is the one the SSH attempt used: a same-host insteadOf rewrite
    to another port wins; an scp-like or port-22 URL is the default; Azure DevOps
    Services never takes a declared port, which its URL builder drops (#7448)."""
    from dataclasses import replace
    from types import SimpleNamespace

    from apm_cli.deps.host_backends import ssh_attempt_port
    from apm_cli.models.dependency.reference import DependencyReference

    gitlab = DependencyReference.parse("gitlab.com/acme/tools")
    rewritten = SimpleNamespace(effective_url="ssh://git@gitlab.com:2222/acme/tools.git")
    assert ssh_attempt_port(gitlab, rewritten) == 2222
    assert ssh_attempt_port(gitlab, SimpleNamespace(effective_url="git@gitlab.com:a/t.git")) is None
    assert ssh_attempt_port(gitlab, SimpleNamespace(requested_url="ssh://git@x:22/a/t")) is None
    services = DependencyReference.parse("dev.azure.com/acmeorg/proj/_git/tools")
    assert ssh_attempt_port(replace(services, host="ssh.dev.azure.com", port=2222)) is None


def test_a_changed_host_key_names_replacing_the_old_entry_after_verifying() -> None:
    """A changed key is verified first, then its old entry replaced; on a nondefault
    port both steps name the [host]:port entry (#7448)."""
    from apm_cli.utils.github_host import ssh_failure_cause

    changed = (
        "@@@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @@@\nHost key verification failed."
    )
    cause = ssh_failure_cause(changed, "gitlab.com", 2222)
    assert cause.startswith("the host key for gitlab.com changed; verify the new key"), cause
    assert "'ssh-keygen -R \"[gitlab.com]:2222\"', then 'ssh-keyscan -p 2222 gitlab.com'" in cause
    assert "not trusted" in ssh_failure_cause("Host key verification failed.", "gitlab.com")


@pytest.mark.parametrize(
    ("host", "host_type", "named"),
    [
        ("github.com", None, True),
        ("gitlab.com", None, True),
        ("dev.azure.com", None, True),
        ("git.corp.example", "gitlab", True),
        ("git.corp.example", None, False),
        ("bitbucket.example.com", None, False),
        ("", None, False),
    ],
)
def test_the_cause_headline_follows_the_provider_registry(
    host: str, host_type: str | None, named: bool
) -> None:
    """A dependency's type: gitlab names the cause on a self-managed host (#7448)."""
    from apm_cli.utils.github_host import ssh_failure_names_cause

    assert ssh_failure_names_cause(host, host_type) is named
