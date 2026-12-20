import re
from urllib.parse import urlparse

import pytest

from apm_cli.utils import github_host
from apm_cli.utils.github_host import build_raw_content_url, is_valid_fqdn

pytestmark = pytest.mark.unit


def test_build_raw_content_url():
    """build_raw_content_url returns the correct raw.githubusercontent.com URL."""
    url = build_raw_content_url("microsoft", "apm", "main", "README.md")
    assert url == "https://raw.githubusercontent.com/microsoft/apm/main/README.md"


def test_build_raw_content_url_nested_path():
    """build_raw_content_url handles nested file paths."""
    url = build_raw_content_url("owner", "repo", "v1.0.0", "agents/api-architect.agent.md")
    assert (
        url == "https://raw.githubusercontent.com/owner/repo/v1.0.0/agents/api-architect.agent.md"
    )


def test_build_raw_content_url_slashed_ref():
    """build_raw_content_url encodes slashes in refs (e.g. feature/foo)."""
    url = build_raw_content_url("owner", "repo", "feature/foo", "README.md")
    assert url == "https://raw.githubusercontent.com/owner/repo/feature%2Ffoo/README.md"


def test_valid_fqdns():
    valid_hosts = [
        "github.com",
        "github.com/user/repo",
        "example.com",
        "sub.example.co.uk",
        "a1b2.example",
        "xn--example.com",  # punycode-like label
        "my-service.localdomain.com",
    ]

    for host in valid_hosts:
        assert is_valid_fqdn(host), f"Expected '{host}' to be valid FQDN"


def test_invalid_fqdns():
    invalid_hosts = [
        "",
        None,  # function treats falsy values as invalid
        "localhost",
        "no_dot",
        "-startdash.com",
        "enddash-.com",
        "two..dots.com",
        "a.-b.com",
        "invalid_domain",
    ]

    for host in invalid_hosts:
        # allow passing None without raising (function handles falsy)
        assert not is_valid_fqdn(host), f"Expected '{host}' to be invalid FQDN"


def test_default_host_env_override(monkeypatch):
    monkeypatch.setenv("GITHUB_HOST", "example.ghe.com")
    assert github_host.default_host() == "example.ghe.com"
    monkeypatch.delenv("GITHUB_HOST", raising=False)


def test_is_github_hostname_defaults():
    assert github_host.is_github_hostname(github_host.default_host())
    assert github_host.is_github_hostname("org.ghe.com")
    assert not github_host.is_github_hostname("example.com")


def test_is_gitlab_hostname_saas():
    assert github_host.is_gitlab_hostname("gitlab.com")
    assert github_host.is_gitlab_hostname("GitLab.COM")


def test_is_gitlab_hostname_env_gitlab_host(monkeypatch):
    monkeypatch.setenv("GITLAB_HOST", "git.selfmanaged.example.org")
    assert github_host.is_gitlab_hostname("git.selfmanaged.example.org")
    assert not github_host.is_gitlab_hostname("other.example.org")
    monkeypatch.delenv("GITLAB_HOST", raising=False)


def test_is_gitlab_hostname_env_apm_gitlab_hosts(monkeypatch):
    monkeypatch.setenv("APM_GITLAB_HOSTS", "a.example.com, b.example.com")
    assert github_host.is_gitlab_hostname("a.example.com")
    assert github_host.is_gitlab_hostname("b.example.com")
    monkeypatch.delenv("APM_GITLAB_HOSTS", raising=False)


def test_is_gitlab_hostname_ghes_precedence_over_gitlab_list(monkeypatch):
    """GITHUB_HOST match is GHES, not GitLab, even if also listed for GitLab."""
    monkeypatch.setenv("GITHUB_HOST", "git.company.com")
    monkeypatch.setenv("APM_GITLAB_HOSTS", "git.company.com, other.gitlab.org")
    assert not github_host.is_gitlab_hostname("git.company.com")
    assert github_host.is_gitlab_hostname("other.gitlab.org")
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    monkeypatch.delenv("APM_GITLAB_HOSTS", raising=False)


def test_has_github_gitlab_host_env_conflict_gitlab_host(monkeypatch):
    monkeypatch.setenv("GITHUB_HOST", "git.epam.com")
    monkeypatch.setenv("GITLAB_HOST", "git.epam.com")
    assert github_host.has_github_gitlab_host_env_conflict("git.epam.com")
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    monkeypatch.delenv("GITLAB_HOST", raising=False)


def test_has_github_gitlab_host_env_conflict_apm_gitlab_hosts(monkeypatch):
    monkeypatch.setenv("GITHUB_HOST", "git.company.com")
    monkeypatch.setenv("APM_GITLAB_HOSTS", "git.company.com, other.gitlab.org")
    assert github_host.has_github_gitlab_host_env_conflict("git.company.com")
    assert not github_host.has_github_gitlab_host_env_conflict("other.gitlab.org")
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    monkeypatch.delenv("APM_GITLAB_HOSTS", raising=False)


def test_has_github_gitlab_host_env_conflict_false_gitlab_only(monkeypatch):
    monkeypatch.setenv("GITLAB_HOST", "git.epam.com")
    assert not github_host.has_github_gitlab_host_env_conflict("git.epam.com")
    monkeypatch.delenv("GITLAB_HOST", raising=False)


def test_maybe_raise_bare_fqdn_two_segments_after_host_no_raise(monkeypatch):
    monkeypatch.setenv("GITHUB_HOST", "git.epam.com")
    monkeypatch.setenv("GITLAB_HOST", "git.epam.com")
    github_host.maybe_raise_bare_fqdn_github_gitlab_conflict("git.epam.com/epm-ease/apm-registry")
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    monkeypatch.delenv("GITLAB_HOST", raising=False)


def test_maybe_raise_bare_fqdn_ambiguous_raises(monkeypatch):
    monkeypatch.setenv("GITHUB_HOST", "git.epam.com")
    monkeypatch.setenv("GITLAB_HOST", "git.epam.com")
    with pytest.raises(ValueError, match="both GitHub Enterprise"):
        github_host.maybe_raise_bare_fqdn_github_gitlab_conflict(
            "git.epam.com/epm-ease/apm-registry/agents/ai-run-ba-flow"
        )
    monkeypatch.delenv("GITHUB_HOST", raising=False)
    monkeypatch.delenv("GITLAB_HOST", raising=False)


def test_is_azure_devops_hostname():
    """Test Azure DevOps hostname detection."""
    # Valid Azure DevOps hosts
    assert github_host.is_azure_devops_hostname("dev.azure.com")
    assert github_host.is_azure_devops_hostname("ssh.dev.azure.com")
    assert github_host.is_azure_devops_hostname("mycompany.visualstudio.com")
    assert github_host.is_azure_devops_hostname("contoso.visualstudio.com")

    # Invalid hosts
    assert not github_host.is_azure_devops_hostname("github.com")
    assert not github_host.is_azure_devops_hostname("example.com")
    assert not github_host.is_azure_devops_hostname("azure.com")
    assert not github_host.is_azure_devops_hostname("visualstudio.com")  # Must have org prefix
    assert not github_host.is_azure_devops_hostname(None)
    assert not github_host.is_azure_devops_hostname("")


def test_is_supported_git_host():
    """Test unified Git host detection supporting all platforms."""
    # GitHub hosts
    assert github_host.is_supported_git_host("github.com")
    assert github_host.is_supported_git_host("company.ghe.com")

    # Azure DevOps hosts
    assert github_host.is_supported_git_host("dev.azure.com")
    assert github_host.is_supported_git_host("mycompany.visualstudio.com")

    # Generic git hosts (supported via valid FQDN)
    assert github_host.is_supported_git_host("gitlab.com")
    assert github_host.is_supported_git_host("bitbucket.org")
    assert github_host.is_supported_git_host("gitea.example.com")
    assert github_host.is_supported_git_host("git.company.internal")

    # Invalid hostnames (not valid FQDNs)
    assert not github_host.is_supported_git_host("localhost")
    assert not github_host.is_supported_git_host(None)
    assert not github_host.is_supported_git_host("")


def test_is_supported_git_host_with_custom_host(monkeypatch):
    """Test that GITHUB_HOST env var adds custom host to supported list."""
    # Set a custom Azure DevOps Server host
    monkeypatch.setenv("GITHUB_HOST", "ado.mycompany.internal")

    # Custom host should now be supported
    assert github_host.is_supported_git_host("ado.mycompany.internal")

    # Standard hosts should still work
    assert github_host.is_supported_git_host("github.com")
    assert github_host.is_supported_git_host("dev.azure.com")

    monkeypatch.delenv("GITHUB_HOST", raising=False)


def test_sanitize_token_url_in_message():
    host = github_host.default_host()
    msg = f"fatal: Authentication failed for 'https://ghp_secret@{host}/user/repo.git'"
    sanitized = github_host.sanitize_token_url_in_message(msg, host=host)
    assert f"***@{host}" in sanitized


def test_sanitize_token_url_in_message_masks_a_whole_user_info_part():
    """A user-info part holding '@' or a space is masked whole, on any host."""
    msg = "fetch https://u:Pa0q@Ss0q Tl0q@reg.example/x failed; mirror u:Pb0q@m.example:org/x"
    sanitized = github_host.sanitize_token_url_in_message(msg, host="reg.example")
    assert "reg.example/x" in sanitized and "m.example:org/x" in sanitized
    for part in ("Pa0q", "Ss0q", "Tl0q", "Pb0q"):
        assert part not in sanitized, sanitized


_CREDENTIAL_PARAM_MARKERS = ("token", "credential", "password", "secret")


def _url_builders():
    from apm_cli.deps import host_backends
    from apm_cli.deps.download_strategies import DownloadDelegate
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    builders = {
        "build_https_clone_url": github_host.build_https_clone_url,
        "build_ado_https_clone_url": github_host.build_ado_https_clone_url,
        "build_ssh_url": github_host.build_ssh_url,
        "DownloadDelegate.build_repo_url": DownloadDelegate.build_repo_url,
        "GitHubPackageDownloader._build_repo_url": GitHubPackageDownloader._build_repo_url,
        "HostBackend.build_clone_https_url": host_backends.HostBackend.build_clone_https_url,
    }
    for cls in (
        host_backends.GitHubBackend,
        host_backends.GHECloudBackend,
        host_backends.GHESBackend,
        host_backends.ADOBackend,
        host_backends.GitLabBackend,
        host_backends.GenericGitBackend,
    ):
        builders[f"{cls.__name__}.build_clone_https_url"] = cls.build_clone_https_url
    return builders


@pytest.mark.parametrize("name", sorted(_url_builders()))
def test_url_builders_accept_no_credential_parameter(name):
    """Regression (#4088 S10): credentials travel via git env, never in URLs."""
    import inspect

    params = inspect.signature(_url_builders()[name]).parameters
    leaked = [p for p in params if any(m in p.lower() for m in _CREDENTIAL_PARAM_MARKERS)]
    assert leaked == [], f"{name} still accepts credential parameter(s): {leaked}"


def test_gitlab_token_url_builder_is_removed():
    assert not hasattr(github_host, "build_gitlab_https_clone_url")


def test_unsupported_host_error_message():
    """Test that unsupported host error provides actionable guidance."""
    error_msg = github_host.unsupported_host_error("github.company.com")

    # Should mention the hostname
    assert "github.company.com" in error_msg

    # Should list supported hosts
    assert "github.com" in error_msg
    assert "*.ghe.com" in error_msg
    assert "dev.azure.com" in error_msg

    # Should provide fix instructions for all platforms
    assert "export GITHUB_HOST=" in error_msg
    assert "$env:GITHUB_HOST" in error_msg
    assert "set GITHUB_HOST=" in error_msg
    assert "export ADO_HOST=" in error_msg
    assert "$env:ADO_HOST" in error_msg
    assert "set ADO_HOST=" in error_msg


def test_unsupported_host_error_shows_current_host(monkeypatch):
    """Test that error shows current GITHUB_HOST if set."""
    monkeypatch.setenv("GITHUB_HOST", "other.company.com")

    error_msg = github_host.unsupported_host_error("github.company.com")

    # Should show the mismatch
    assert "other.company.com" in error_msg
    assert "github.company.com" in error_msg

    monkeypatch.delenv("GITHUB_HOST", raising=False)


# Azure DevOps URL builder tests


def test_build_ado_https_clone_url():
    """Test Azure DevOps HTTPS URL construction."""
    url = github_host.build_ado_https_clone_url("dmeppiel-org", "market-js-app", "compliance-rules")
    assert url == "https://dev.azure.com/dmeppiel-org/market-js-app/_git/compliance-rules"

    # With custom host (ADO Server)
    url = github_host.build_ado_https_clone_url(
        "myorg", "myproject", "myrepo", host="ado.company.internal"
    )
    assert url == "https://ado.company.internal/myorg/myproject/_git/myrepo"

    # With a custom host and explicit HTTPS port (ADO Server)
    url = github_host.build_ado_https_clone_url(
        "DefaultCollection",
        "myproject",
        "myrepo",
        host="ado.company.internal",
        port=8443,
    )
    assert url == ("https://ado.company.internal:8443/DefaultCollection/myproject/_git/myrepo")

    legacy = github_host.build_ado_https_clone_url(
        "contoso",
        "Platform",
        "standards",
        host="contoso.visualstudio.com",
    )
    assert legacy == "https://contoso.visualstudio.com/Platform/_git/standards"


def test_build_ado_ssh_url():
    """Test Azure DevOps SSH URL construction."""
    url = github_host.build_ado_ssh_url("dmeppiel-org", "market-js-app", "compliance-rules")
    assert url == "git@ssh.dev.azure.com:v3/dmeppiel-org/market-js-app/compliance-rules"


def test_build_ado_ssh_url_server():
    """Test Azure DevOps Server SSH URL construction for on-premises."""
    # Custom host should use server format
    url = github_host.build_ado_ssh_url("myorg", "myproject", "myrepo", host="ado.company.internal")
    assert url == "ssh://git@ado.company.internal/myorg/myproject/_git/myrepo"

    # Cloud host should use cloud format
    url = github_host.build_ado_ssh_url("myorg", "myproject", "myrepo", host="ssh.dev.azure.com")
    assert url == "git@ssh.dev.azure.com:v3/myorg/myproject/myrepo"


def test_build_ado_ssh_url_keeps_a_server_host_and_port():
    """#7288: only Azure DevOps Services maps to ssh.dev.azure.com; a server keeps its
    declared host and port."""
    url = github_host.build_ado_ssh_url("Coll", "Proj", "repo", host="ado.example", port=2222)
    assert url == "ssh://git@ado.example:2222/Coll/Proj/_git/repo"
    for host in ("dev.azure.com", "contoso.visualstudio.com"):
        url = github_host.build_ado_ssh_url("org", "proj", "repo", host=host, port=None)
        assert url == "git@ssh.dev.azure.com:v3/org/proj/repo"


def test_build_ado_api_url_types_a_full_commit_as_a_commit_version():
    """A full commit is requested as a commit, never as a branch of that name (#5583)."""
    from urllib.parse import parse_qs, urlsplit

    sha = "0123456789abcdef0123456789abcdef01234567"
    commit_query = parse_qs(
        urlsplit(github_host.build_ado_api_url("o", "p", "r", "a.md", ref=sha)).query
    )
    assert commit_query["versionDescriptor.version"] == [sha]
    assert commit_query["versionDescriptor.versionType"] == ["commit"]
    branch_query = parse_qs(
        urlsplit(github_host.build_ado_api_url("o", "p", "r", "a.md", ref="main")).query
    )
    assert "versionDescriptor.versionType" not in branch_query


def test_build_ado_api_url():
    """Test Azure DevOps API URL construction."""
    url = github_host.build_ado_api_url(
        "dmeppiel-org", "market-js-app", "compliance-rules", "apm.yml", "main"
    )
    assert "/_apis/git/repositories/compliance-rules/items" in url
    assert "path=apm.yml" in url
    assert "versionDescriptor.version=main" in url
    assert "api-version=7.0" in url

    encoded_url = github_host.build_ado_api_url("my org", "My Project", "repo/name", "path/file.md")
    assert "my%20org/My%20Project/_apis/git/repositories/repo%2Fname/items" in encoded_url
    encoded_ref_url = github_host.build_ado_api_url(
        "myorg", "project", "repo", "path/file.md", ref="feature/a&b"
    )
    assert "versionDescriptor.version=feature%2Fa%26b" in encoded_ref_url

    legacy_url = github_host.build_ado_api_url(
        "contoso", "_apm", "_apm", "apm-policy.yml", host="contoso.visualstudio.com"
    )
    assert legacy_url.startswith(
        "https://contoso.visualstudio.com/_apm/_apis/git/repositories/_apm/items"
    )

    ssh_url = github_host.build_ado_api_url(
        "contoso", "_apm", "_apm", "apm-policy.yml", host="ssh.dev.azure.com"
    )
    assert ssh_url.startswith("https://dev.azure.com/contoso/_apm/_apis/")

    custom_url = github_host.build_ado_api_url(
        "DefaultCollection",
        "Platform",
        "standards",
        "SKILL.md",
        host="ado.corp.example.com",
        port=8443,
    )
    custom = urlparse(custom_url)
    assert custom.hostname == "ado.corp.example.com"
    assert custom.port == 8443
    assert custom.path == ("/DefaultCollection/Platform/_apis/git/repositories/standards/items")


def test_parse_ado_repo_url_dev_azure():
    """dev.azure.com encodes the org as the first path segment."""
    assert github_host.parse_ado_repo_url("https://dev.azure.com/contoso/platform/_git/tools") == (
        "contoso",
        "platform",
        "tools",
    )


def test_parse_ado_repo_url_visualstudio_legacy():
    """*.visualstudio.com encodes the org in the subdomain."""
    assert github_host.parse_ado_repo_url(
        "https://contoso.visualstudio.com/platform/_git/tools"
    ) == ("contoso", "platform", "tools")


def test_parse_ado_repo_url_strips_git_suffix_and_subpath():
    assert github_host.parse_ado_repo_url(
        "https://dev.azure.com/contoso/platform/_git/tools.git"
    ) == ("contoso", "platform", "tools")
    # Extra (virtual) segments after the repo are ignored.
    assert github_host.parse_ado_repo_url(
        "https://dev.azure.com/contoso/platform/_git/tools/sub/dir"
    ) == ("contoso", "platform", "tools")


def test_parse_ado_repo_url_percent_decodes_segments():
    assert github_host.parse_ado_repo_url(
        "https://dev.azure.com/contoso/my%20project/_git/tools"
    ) == ("contoso", "my project", "tools")


def test_parse_ado_repo_url_round_trips_through_build_ado_api_url():
    org, project, repo = github_host.parse_ado_repo_url(
        "https://dev.azure.com/contoso/platform/_git/tools"
    )
    url = github_host.build_ado_api_url(org, project, repo, "marketplace.json", "main")
    assert urlparse(url).path == "/contoso/platform/_apis/git/repositories/tools/items"


def test_parse_ado_repo_url_round_trips_visualstudio_legacy_api_url():
    org, project, repo = github_host.parse_ado_repo_url(
        "https://contoso.visualstudio.com/platform/_git/tools"
    )
    url = github_host.build_ado_api_url(
        org,
        project,
        repo,
        "marketplace.json",
        "main",
        host="contoso.visualstudio.com",
    )
    parsed = urlparse(url)
    assert parsed.hostname == "contoso.visualstudio.com"
    assert parsed.path == "/platform/_apis/git/repositories/tools/items"


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/owner/repo",  # not an ADO host
        "https://dev.azure.com/contoso/platform/tools",  # missing _git marker
        "https://dev.azure.com/contoso/_git/tools",  # missing project segment
        "https://dev.azure.com/contoso/platform/_git",  # missing repo segment
        "",
        None,
    ],
)
def test_parse_ado_repo_url_returns_none_for_non_ado_or_malformed(url):
    assert github_host.parse_ado_repo_url(url) is None


def test_build_authorization_header_git_env_bearer():
    """Bearer scheme produces correct GIT_CONFIG_* env overlay."""
    env = github_host.build_authorization_header_git_env("Bearer", "eyJabc.def.ghi")
    assert env == {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraheader",
        "GIT_CONFIG_VALUE_0": "Authorization: Bearer eyJabc.def.ghi",
    }


def test_build_authorization_header_git_env_basic():
    """Basic scheme works the same way; helper is scheme-agnostic."""
    env = github_host.build_authorization_header_git_env("Basic", "dXNlcjpwYXNz")
    assert env["GIT_CONFIG_VALUE_0"] == "Authorization: Basic dXNlcjpwYXNz"
    assert env["GIT_CONFIG_KEY_0"] == "http.extraheader"
    assert env["GIT_CONFIG_COUNT"] == "1"


def test_build_ado_bearer_git_env():
    """ADO bearer wrapper delegates to the generic helper with 'Bearer' scheme."""
    token = "eyJ0eXAiOiJKV1QiLCJhbGciOiJSUzI1NiJ9.payload.signature"
    env = github_host.build_ado_bearer_git_env(token)
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Bearer {token}"
    assert env["GIT_CONFIG_KEY_0"] == "http.extraheader"
    assert env["GIT_CONFIG_COUNT"] == "1"


def test_build_ado_bearer_git_env_does_not_url_encode():
    """Tokens are passed through verbatim; git handles header value as-is."""
    token = "abc/def+ghi=jkl"
    env = github_host.build_ado_bearer_git_env(token)
    assert env["GIT_CONFIG_VALUE_0"] == f"Authorization: Bearer {token}"


def test_set_authorization_header_preserves_existing_git_config_entries():
    """#2368: setting the header must not reset GIT_CONFIG_COUNT or clobber index 0."""
    env = {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "safe.bareRepository",
        "GIT_CONFIG_VALUE_0": "explicit",
        "GIT_CONFIG_KEY_1": "credential.interactive",
        "GIT_CONFIG_VALUE_1": "never",
    }
    github_host.set_authorization_header_git_env(env, "Bearer", "tok")
    assert env["GIT_CONFIG_COUNT"] == "4"
    assert env["GIT_CONFIG_KEY_0"] == "safe.bareRepository"
    assert env["GIT_CONFIG_VALUE_0"] == "explicit"
    assert env["GIT_CONFIG_KEY_1"] == "credential.interactive"
    assert env["GIT_CONFIG_VALUE_1"] == "never"
    assert env["GIT_CONFIG_KEY_2"] == "credential.helper"
    assert env["GIT_CONFIG_VALUE_2"] == ""
    assert env["GIT_CONFIG_KEY_3"] == "http.extraheader"
    assert env["GIT_CONFIG_VALUE_3"] == "Authorization: Bearer tok"


def test_set_authorization_header_on_empty_base_adds_helper_fence():
    """Without prior entries, the in-place set installs helper and header fences."""
    env = {"OTHER": "1"}
    github_host.set_authorization_header_git_env(env, "Basic", "dXNlcjpwYXNz")
    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_KEY_0"] == "credential.helper"
    assert env["GIT_CONFIG_VALUE_0"] == ""
    assert env["GIT_CONFIG_KEY_1"] == "http.extraheader"
    assert env["GIT_CONFIG_VALUE_1"] == "Authorization: Basic dXNlcjpwYXNz"
    assert env["OTHER"] == "1"


def test_set_authorization_header_tolerates_blank_or_invalid_count():
    """Empty or non-numeric GIT_CONFIG_COUNT is treated as zero entries."""
    for bad_count in ("", "not-a-number", "-3"):
        env = {"GIT_CONFIG_COUNT": bad_count}
        github_host.set_authorization_header_git_env(env, "Bearer", "tok")
        assert env["GIT_CONFIG_COUNT"] == "2"
        assert env["GIT_CONFIG_KEY_0"] == "credential.helper"
        assert env["GIT_CONFIG_KEY_1"] == "http.extraheader"


def test_set_authorization_header_replaces_inherited_auth_header():
    """An inherited Authorization entry is replaced, never duplicated.

    Sending two Authorization headers (stale + fresh) breaks auth; the
    helper applies the same auth-channel policy as _clear_git_auth_env.
    """
    env = {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Bearer stale",
        "GIT_CONFIG_KEY_1": "http.sslCAInfo",
        "GIT_CONFIG_VALUE_1": "/corporate/ca.pem",
    }
    github_host.set_authorization_header_git_env(env, "Bearer", "fresh")
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_0"] == "http.sslCAInfo"
    assert env["GIT_CONFIG_VALUE_0"] == "/corporate/ca.pem"
    assert env["GIT_CONFIG_KEY_1"] == "credential.helper"
    assert env["GIT_CONFIG_VALUE_1"] == ""
    assert env["GIT_CONFIG_KEY_2"] == "http.extraheader"
    assert env["GIT_CONFIG_VALUE_2"] == "Authorization: Bearer fresh"
    assert not any("stale" in v for v in env.values())


def test_set_authorization_header_is_idempotent_under_layering():
    """Two layered calls (e.g. _build_git_env then a retry wrapper) keep one header."""
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.bareRepository",
        "GIT_CONFIG_VALUE_0": "explicit",
    }
    github_host.set_authorization_header_git_env(env, "Bearer", "jwt")
    github_host.set_authorization_header_git_env(env, "Bearer", "jwt")
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_0"] == "safe.bareRepository"
    assert env["GIT_CONFIG_KEY_1"] == "credential.helper"
    assert env["GIT_CONFIG_KEY_2"] == "http.extraheader"
    assert "GIT_CONFIG_KEY_3" not in env


def test_set_authorization_header_drops_orphaned_indexed_entries():
    """Stale KEY_/VALUE_ orphans beyond the count must not linger in the env."""
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.bareRepository",
        "GIT_CONFIG_VALUE_0": "explicit",
        "GIT_CONFIG_KEY_5": "http.extraheader",
        "GIT_CONFIG_VALUE_5": "Authorization: Bearer orphaned-secret",
    }
    github_host.set_authorization_header_git_env(env, "Bearer", "fresh")
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert "GIT_CONFIG_KEY_5" not in env
    assert "GIT_CONFIG_VALUE_5" not in env
    assert not any("orphaned-secret" in v for v in env.values())


def test_set_ado_bearer_git_env_delegates_with_bearer_scheme():
    """ADO in-place wrapper mirrors build_ado_bearer_git_env semantics."""
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "safe.bareRepository",
        "GIT_CONFIG_VALUE_0": "explicit",
    }
    github_host.set_ado_bearer_git_env(env, "aad-jwt")
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_0"] == "safe.bareRepository"
    assert env["GIT_CONFIG_KEY_1"] == "credential.helper"
    assert env["GIT_CONFIG_VALUE_1"] == ""
    assert env["GIT_CONFIG_KEY_2"] == "http.extraheader"
    assert env["GIT_CONFIG_VALUE_2"] == "Authorization: Bearer aad-jwt"


@pytest.mark.parametrize(
    ("scheme", "credential"),
    [
        ("Bearer", "tok\r\nGIT_CONFIG_KEY_9: injected"),
        ("Bearer\r\nEvil", "tok"),
        ("Bearer", "tok\ninjected"),
    ],
)
def test_set_authorization_header_rejects_crlf_in_scheme_or_credential(scheme, credential):
    """Defense-in-depth: a CR/LF in scheme or credential could smuggle a second
    git-config entry into the appended value; reject it before it is written.
    """
    env = {"GIT_CONFIG_COUNT": "0"}
    with pytest.raises(ValueError, match="CR or LF"):
        github_host.set_authorization_header_git_env(env, scheme, credential)
    # Reject-before-mutate: no partial write on the rejected call.
    assert env == {"GIT_CONFIG_COUNT": "0"}


def test_set_authorization_header_does_not_false_positive_on_substring_authorization():
    """A retained non-auth value that merely CONTAINS 'authorization' as a
    substring (not an actual Authorization: header) must survive the filter.
    """
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.proxy",
        "GIT_CONFIG_VALUE_0": "http://authorization-proxy.corp.example:3128",
    }
    github_host.set_authorization_header_git_env(env, "Bearer", "tok")
    assert env["GIT_CONFIG_COUNT"] == "3"
    assert env["GIT_CONFIG_KEY_0"] == "http.proxy"
    assert env["GIT_CONFIG_VALUE_0"] == "http://authorization-proxy.corp.example:3128"
    assert env["GIT_CONFIG_KEY_1"] == "credential.helper"
    assert env["GIT_CONFIG_VALUE_1"] == ""
    assert env["GIT_CONFIG_KEY_2"] == "http.extraheader"


def test_unsupported_host_error_with_context():
    """Test that context message is included when provided."""
    error_msg = github_host.unsupported_host_error(
        "//evil.com", context="Protocol-relative URLs are not supported"
    )

    # Should include the context
    assert "Protocol-relative URLs are not supported" in error_msg

    # Should still include standard guidance
    assert re.search(r"\bgithub\.com\b", error_msg)
    assert "GITHUB_HOST" in error_msg


# ---------------------------------------------------------------------------
# is_ssh_auth_failure_signal
# ---------------------------------------------------------------------------


class TestIsSshAuthFailureSignal:
    """is_ssh_auth_failure_signal classifies OpenSSH stderr correctly."""

    # --- known auth rejection strings -> True ---

    def test_permission_denied(self):
        assert github_host.is_ssh_auth_failure_signal(
            "git@git.corp.internal: Permission denied (publickey)."
        )

    def test_publickey_substring(self):
        assert github_host.is_ssh_auth_failure_signal(
            "debug1: Offering public key: /home/user/.ssh/id_ed25519"
            "\nno more authentication methods to try"
        )

    def test_no_more_authentication_methods(self):
        assert github_host.is_ssh_auth_failure_signal(
            "Permission denied (publickey).\r\nfatal: Could not read from remote repository."
        )

    def test_host_key_verification_failed(self):
        assert github_host.is_ssh_auth_failure_signal(
            "Host key verification failed.\nfatal: Could not read from remote repository."
        )

    def test_no_supported_authentication_methods(self):
        assert github_host.is_ssh_auth_failure_signal(
            "no supported authentication methods available (server sent: publickey)"
        )

    def test_too_many_authentication_failures(self):
        assert github_host.is_ssh_auth_failure_signal(
            "Received disconnect from 10.0.0.1 port 22:2: Too many authentication failures"
        )

    def test_agent_refused_operation(self):
        assert github_host.is_ssh_auth_failure_signal(
            "sign_and_send_pubkey: signing failed: agent refused operation"
        )

    def test_case_insensitive(self):
        assert github_host.is_ssh_auth_failure_signal("PERMISSION DENIED (PUBLICKEY).")

    # --- connectivity errors -> False (must NOT be classified as auth failures) ---

    def test_could_not_resolve_hostname(self):
        """DNS failure is NOT an auth failure -- preflight must defer."""
        assert not github_host.is_ssh_auth_failure_signal(
            "ssh: Could not resolve hostname git.internal.corp: nodename nor servname provided"
        )

    def test_connection_refused(self):
        """Firewall/service-down is NOT an auth failure -- preflight must defer."""
        assert not github_host.is_ssh_auth_failure_signal(
            "ssh: connect to host git.internal.corp port 22: Connection refused"
        )

    def test_network_unreachable(self):
        assert not github_host.is_ssh_auth_failure_signal(
            "connect to host git.internal.corp port 22: Network unreachable"
        )

    # --- edge cases -> False ---

    def test_none_input(self):
        assert not github_host.is_ssh_auth_failure_signal(None)

    def test_empty_string(self):
        assert not github_host.is_ssh_auth_failure_signal("")

    def test_unrelated_stderr(self):
        assert not github_host.is_ssh_auth_failure_signal(
            "warning: remote HEAD refers to nonexistent ref, unable to checkout."
        )


class TestIsGitHubHostnameGHES:
    """is_github_hostname recognises custom GHES hosts via GITHUB_HOST env var."""

    def test_ghes_host_via_env_var(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "ghe.example.com")
        assert github_host.is_github_hostname("ghe.example.com") is True

    def test_ghes_host_case_insensitive(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "GHE.Example.COM")
        assert github_host.is_github_hostname("ghe.example.com") is True

    def test_ghes_host_not_matched_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("GITHUB_HOST", raising=False)
        assert github_host.is_github_hostname("ghe.example.com") is False

    def test_ghes_host_does_not_claim_ado(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "dev.azure.com")
        assert github_host.is_github_hostname("dev.azure.com") is False

    def test_ghes_host_does_not_claim_visualstudio(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "myorg.visualstudio.com")
        assert github_host.is_github_hostname("myorg.visualstudio.com") is False

    def test_ghes_host_does_not_claim_gitlab_com(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "gitlab.com")
        assert github_host.is_github_hostname("gitlab.com") is False

    def test_github_com_still_works_with_ghes_env(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "ghe.example.com")
        assert github_host.is_github_hostname("github.com") is True

    def test_ghe_cloud_still_works_with_ghes_env(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "ghe.example.com")
        assert github_host.is_github_hostname("corp.ghe.com") is True

    def test_ghes_does_not_match_different_host(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "ghe.example.com")
        assert github_host.is_github_hostname("git.other.com") is False

    def test_ghes_rejects_invalid_fqdn(self, monkeypatch):
        monkeypatch.setenv("GITHUB_HOST", "not-a-fqdn")
        assert github_host.is_github_hostname("not-a-fqdn") is False

    def test_ghes_host_does_not_claim_custom_ado_host(self, monkeypatch):
        """GITHUB_HOST set to an on-prem ADO Server host must not be treated as GHES."""
        monkeypatch.setenv("GITHUB_HOST", "ado.corp.example.com")
        monkeypatch.setenv("ADO_HOST", "ado.corp.example.com")
        assert github_host.is_github_hostname("ado.corp.example.com") is False


class TestIsAzureDevOpsHostnameEnvVars:
    """Env-var driven ADO Server host recognition -- regression for #2338."""

    def test_ado_host_single_host(self, monkeypatch):
        monkeypatch.setenv("ADO_HOST", "ado.corp.example.com")
        assert github_host.is_azure_devops_hostname("ado.corp.example.com") is True

    def test_ado_host_case_insensitive(self, monkeypatch):
        monkeypatch.setenv("ADO_HOST", "ADO.corp.Example.COM")
        assert github_host.is_azure_devops_hostname("ado.corp.example.com") is True

    def test_ado_host_does_not_match_other_hosts(self, monkeypatch):
        monkeypatch.setenv("ADO_HOST", "ado.corp.example.com")
        assert github_host.is_azure_devops_hostname("other.corp.example.com") is False

    def test_ado_host_invalid_fqdn_rejected(self, monkeypatch):
        monkeypatch.setenv("ADO_HOST", "localhost")
        assert github_host.is_azure_devops_hostname("localhost") is False

    @pytest.mark.parametrize("hostname", ("127.0.0.1", "10.0.0.1"))
    def test_ado_host_ip_literal_rejected(self, monkeypatch, hostname):
        monkeypatch.setenv("ADO_HOST", hostname)
        assert github_host.is_azure_devops_hostname(hostname) is False

    def test_ado_host_with_port_is_rejected(self, monkeypatch):
        monkeypatch.setenv("ADO_HOST", "ado.corp.example.com:8443")
        assert github_host.is_azure_devops_hostname("ado.corp.example.com") is False

    def test_ado_host_with_collection_path_is_rejected(self, monkeypatch):
        monkeypatch.setenv("ADO_HOST", "ado.corp.example.com/tfs/DefaultCollection")
        assert github_host.is_azure_devops_hostname("ado.corp.example.com") is False

    def test_apm_ado_hosts_comma_separated(self, monkeypatch):
        monkeypatch.setenv("APM_ADO_HOSTS", "ado1.corp.example.com, ado2.corp.example.com")
        assert github_host.is_azure_devops_hostname("ado1.corp.example.com") is True
        assert github_host.is_azure_devops_hostname("ado2.corp.example.com") is True
        assert github_host.is_azure_devops_hostname("ado3.corp.example.com") is False

    def test_apm_ado_hosts_unknown_host_not_matched(self, monkeypatch):
        monkeypatch.setenv("APM_ADO_HOSTS", "ado.corp.example.com")
        assert github_host.is_azure_devops_hostname("evil.corp.example.com") is False

    def test_cloud_ado_hosts_still_work_without_env(self):
        assert github_host.is_azure_devops_hostname("dev.azure.com") is True
        assert github_host.is_azure_devops_hostname("ssh.dev.azure.com") is True
        assert github_host.is_azure_devops_hostname("myorg.visualstudio.com") is True

    def test_parse_ado_repo_url_custom_host(self, monkeypatch):
        """parse_ado_repo_url works for on-prem ADO Server URLs once host is recognised."""
        monkeypatch.setenv("ADO_HOST", "ado.corp.example.com")
        result = github_host.parse_ado_repo_url(
            "https://ado.corp.example.com/myorg/myproject/_git/myrepo"
        )
        assert result == ("myorg", "myproject", "myrepo")


@pytest.mark.parametrize(
    ("built", "expected"),
    [
        (
            lambda: github_host.build_https_clone_url("::1", "acme/kit", 8443),
            "https://[::1]:8443/acme/kit.git",
        ),
        (
            lambda: github_host.build_ssh_url("::1", "acme/kit", 2222),
            "ssh://git@[::1]:2222/acme/kit.git",
        ),
        (
            lambda: github_host.build_ado_https_clone_url("org", "proj", "repo", "::1", 8443),
            "https://[::1]:8443/org/proj/_git/repo",
        ),
        (
            lambda: github_host.build_ado_api_url(
                "org", "proj", "repo", "a.md", "main", "::1", 8443
            ),
            "https://[::1]:8443/org/proj/_apis/git/repositories/repo/items",
        ),
        (
            lambda: github_host.build_ado_ssh_url("org", "proj", "repo", "::1", 2222),
            "ssh://git@[::1]:2222/org/proj/_git/repo",
        ),
    ],
    ids=["https-clone", "ssh-clone", "ado-clone", "ado-api", "ado-ssh-clone"],
)
def test_an_ipv6_host_with_a_port_builds_a_bracketed_url(built, expected: str) -> None:
    """Every outbound URL builder keeps an IPv6 host's brackets and its port (#7236)."""
    url = built()
    assert url.split("?", 1)[0] == expected
    parsed = urlparse(url)
    assert (parsed.hostname, parsed.port) == ("::1", 8443 if "ssh" not in url else 2222)


@pytest.mark.parametrize(
    ("built", "expected"),
    [
        (
            lambda: github_host.build_https_clone_url("GHES.Example.COM", "Owner/Repo"),
            "https://GHES.Example.COM/Owner/Repo.git",
        ),
        (
            lambda: github_host.build_https_clone_url("GHES.Example.COM", "Owner/Repo", 8443),
            "https://GHES.Example.COM:8443/Owner/Repo.git",
        ),
        (
            lambda: github_host.build_ssh_url("GHES.Example.COM", "Owner/Repo"),
            "git@GHES.Example.COM:Owner/Repo.git",
        ),
        (
            lambda: github_host.build_ssh_url("GHES.Example.COM", "Owner/Repo", 2222),
            "ssh://git@GHES.Example.COM:2222/Owner/Repo.git",
        ),
        (
            lambda: github_host.build_ado_https_clone_url(
                "org", "proj", "repo", "ADO.Example.COM", 8443
            ),
            "https://ADO.Example.COM:8443/org/proj/_git/repo",
        ),
    ],
    ids=["https-clone", "https-clone-port", "scp-clone", "ssh-clone-port", "ado-clone"],
)
def test_a_host_written_in_capitals_keeps_its_case_in_clone_urls(built, expected: str) -> None:
    """The authority owner keeps the host as written: clone URLs feed lock rows, cache
    keys and git credential-helper matching (bytes pinned to main e029bc00)."""
    assert built() == expected


def test_a_host_written_in_capitals_writes_the_same_lock_row_as_before() -> None:
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.models.dependency.reference import DependencyReference

    dep = DependencyReference.parse("https://GHES.Example.COM:8443/Owner/Repo.git")
    row = LockedDependency.from_dependency_ref(
        dep, resolved_commit="a" * 40, depth=1, resolved_by=None
    ).to_dict()

    assert dep.to_github_url() == "https://ghes.example.com:8443/Owner/Repo"
    assert row == {
        "repo_url": "Owner/Repo",
        "host": "ghes.example.com",
        "port": 8443,
        "resolved_commit": "a" * 40,
    }
