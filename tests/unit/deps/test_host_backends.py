"""Unit tests for ``apm_cli.deps.host_backends``.

Tests anchor the HostBackend Protocol contract for each concrete vendor
(GitHub, GHE Cloud, GHES, ADO, Generic). Each backend is tested in
isolation -- no orchestrator, no HTTP mocks, no AuthResolver token
resolution -- to keep the seam clean.
"""

from __future__ import annotations

import os
import sys
import types
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

# Stub minimal apm_cli package shape so this file runs in the legacy
# top-level test layout (sibling tests like test_github_downloader.py do
# the same trick).
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "src"))

from apm_cli.core.auth import AuthResolver, HostInfo
from apm_cli.deps.host_backends import (
    ADOBackend,
    GenericGitBackend,
    GHECloudBackend,
    GHESBackend,
    GitHubBackend,
    GitLabBackend,
    HostBackend,
    backend_for,
    backend_for_host,
)

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _dep_ref(
    *,
    host: str = "github.com",
    repo_url: str = "owner/repo",
    port: int | None = None,
    is_insecure: bool = False,
    ado_organization: str | None = None,
    ado_project: str | None = None,
    ado_repo: str | None = None,
):
    """Build a minimal DependencyReference-like SimpleNamespace."""
    return types.SimpleNamespace(
        host=host,
        repo_url=repo_url,
        port=port,
        is_insecure=is_insecure,
        ado_organization=ado_organization,
        ado_project=ado_project,
        ado_repo=ado_repo,
        is_azure_devops=lambda: ado_organization is not None,
        is_artifactory=lambda: False,
    )


def _info(host: str, kind: str, port: int | None = None) -> HostInfo:
    """Build a HostInfo directly."""
    if kind == "github":
        api_base = "https://api.github.com"
    elif kind == "ghe_cloud":
        api_base = f"https://api.{host}"
    elif kind == "ghes":
        api_base = f"https://{host}/api/v3"
    elif kind == "ado":
        api_base = "https://dev.azure.com"
    else:
        api_base = f"https://{host}/api/v3"
    return HostInfo(
        host=host,
        kind=kind,
        has_public_repos=True,
        api_base=api_base,
        port=port,
    )


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "backend_cls,host,kind",
    [
        (GitHubBackend, "github.com", "github"),
        (GHECloudBackend, "octo.ghe.com", "ghe_cloud"),
        (GHESBackend, "git.example.com", "ghes"),
        (ADOBackend, "dev.azure.com", "ado"),
        (GenericGitBackend, "gitea.example.com", "generic"),
    ],
)
def test_all_backends_satisfy_host_backend_protocol(backend_cls, host, kind):
    backend = backend_cls(host_info=_info(host, kind))
    assert isinstance(backend, HostBackend)
    assert backend.kind == kind


@pytest.mark.parametrize(
    "backend_cls,host,kind,is_family,is_generic",
    [
        (GitHubBackend, "github.com", "github", True, False),
        (GHECloudBackend, "octo.ghe.com", "ghe_cloud", True, False),
        (GHESBackend, "git.example.com", "ghes", True, False),
        (ADOBackend, "dev.azure.com", "ado", False, False),
        (GenericGitBackend, "gitea.example.com", "generic", False, True),
    ],
)
def test_capability_flags(backend_cls, host, kind, is_family, is_generic):
    backend = backend_cls(host_info=_info(host, kind))
    assert backend.is_github_family is is_family
    assert backend.is_generic is is_generic


# ---------------------------------------------------------------------------
# GitHub family clone URLs
# ---------------------------------------------------------------------------


class TestGitHubFamilyCloneUrls:
    def test_https_url(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        url = backend.build_clone_https_url(_dep_ref())
        # The HTTPS URL keeps the ".git" suffix, same as the SSH and
        # plain-HTTP builders (#1995), and never carries credentials.
        assert url == "https://github.com/owner/repo.git"
        parsed = urlparse(url)
        assert parsed.username is None and parsed.password is None

    def test_ssh_url(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        assert backend.build_clone_ssh_url(_dep_ref()) == "git@github.com:owner/repo.git"

    def test_ghes_https(self):
        backend = GHESBackend(host_info=_info("git.acme.com", "ghes"))
        url = backend.build_clone_https_url(_dep_ref(host="git.acme.com"))
        assert url == "https://git.acme.com/owner/repo.git"

    def test_ghe_cloud_https(self):
        backend = GHECloudBackend(host_info=_info("octo.ghe.com", "ghe_cloud"))
        url = backend.build_clone_https_url(_dep_ref(host="octo.ghe.com"))
        assert url == "https://octo.ghe.com/owner/repo.git"

    def test_https_with_custom_port(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        url = backend.build_clone_https_url(_dep_ref(port=8443))
        assert ":8443" in url

    def test_http_insecure(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        url = backend.build_clone_http_url(_dep_ref())
        assert url.startswith("http://")
        assert url.endswith(".git")


# ---------------------------------------------------------------------------
# GitHub family Contents/Commits API
# ---------------------------------------------------------------------------


class TestGitHubFamilyApiUrls:
    def test_commits_api_github(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        url = backend.build_commits_api_url(_dep_ref(), "main")
        assert url == "https://api.github.com/repos/owner/repo/commits/main"

    def test_commits_api_ghe_cloud(self):
        backend = GHECloudBackend(host_info=_info("octo.ghe.com", "ghe_cloud"))
        url = backend.build_commits_api_url(_dep_ref(host="octo.ghe.com"), "main")
        assert url == "https://api.octo.ghe.com/repos/owner/repo/commits/main"

    def test_commits_api_ghes(self):
        backend = GHESBackend(host_info=_info("git.acme.com", "ghes"))
        url = backend.build_commits_api_url(_dep_ref(host="git.acme.com"), "v1.0")
        assert url == "https://git.acme.com/api/v3/repos/owner/repo/commits/v1.0"

    def test_commits_api_returns_none_for_resolved_sha(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        # A 40-char hex SHA needs no resolution.
        sha = "a" * 40
        assert backend.build_commits_api_url(_dep_ref(), sha) is None

    def test_commits_api_returns_none_for_malformed_repo(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        # repo_url without a "/" cannot be split into owner/repo.
        bad = _dep_ref(repo_url="malformed-no-slash")
        assert backend.build_commits_api_url(bad, "main") is None

    def test_contents_api_returns_single_url(self):
        backend = GitHubBackend(host_info=_info("github.com", "github"))
        urls = backend.build_contents_api_urls("owner", "repo", "README.md", "main")
        assert urls == ["https://api.github.com/repos/owner/repo/contents/README.md?ref=main"]


# ---------------------------------------------------------------------------
# ADO backend
# ---------------------------------------------------------------------------


class TestADOBackend:
    def _ado_dep(self, host: str = "dev.azure.com"):
        return _dep_ref(
            host=host,
            repo_url="myorg/myproj/myrepo",
            ado_organization="myorg",
            ado_project="myproj",
            ado_repo="myrepo",
        )

    def test_https_url_is_credential_free(self):
        backend = ADOBackend(host_info=_info("dev.azure.com", "ado"))
        url = backend.build_clone_https_url(self._ado_dep())
        parsed = urlparse(url)
        assert "@" not in url
        assert parsed.username is None
        assert parsed.hostname == "dev.azure.com"
        assert parsed.path == "/myorg/myproj/_git/myrepo"

    def test_ssh_url(self):
        backend = ADOBackend(host_info=_info("dev.azure.com", "ado"))
        url = backend.build_clone_ssh_url(self._ado_dep())
        assert url.startswith("git@ssh.dev.azure.com:")

    def test_https_url_for_a_server_keeps_its_host_port_and_path(self):
        """Control for #7288: an https Azure DevOps Server clone URL is unchanged by the
        SSH host fix: the declared server, port and collection path."""
        backend = ADOBackend(host_info=_info("ado.example", "ado", port=8443))
        dep = self._ado_dep(host="ado.example")
        dep.port = 8443
        parsed = urlparse(backend.build_clone_https_url(dep))
        assert parsed.scheme == "https"
        assert parsed.hostname == "ado.example"
        assert parsed.port == 8443
        assert parsed.path == "/myorg/myproj/_git/myrepo"
        assert parsed.username is None

    def test_ssh_url_for_a_server_keeps_its_host_and_port(self):
        """#7288: an Azure DevOps Server SSH clone URL names the declared server and port,
        never ssh.dev.azure.com."""
        backend = ADOBackend(host_info=_info("ado.example", "ado"))
        dep = self._ado_dep(host="ado.example")
        dep.port = 2222
        parsed = urlparse(backend.build_clone_ssh_url(dep))
        assert parsed.scheme == "ssh"
        assert parsed.hostname == "ado.example"
        assert parsed.port == 2222
        assert parsed.path == "/myorg/myproj/_git/myrepo"

    def test_ssh_url_for_a_visualstudio_com_org_uses_the_services_endpoint(self):
        """A <org>.visualstudio.com dependency over SSH clones from ssh.dev.azure.com, as
        Azure documents for the same organization's dev.azure.com URL (#7288)."""
        backend = ADOBackend(host_info=_info("contoso.visualstudio.com", "ado"))
        url = backend.build_clone_ssh_url(self._ado_dep(host="contoso.visualstudio.com"))
        assert url == "git@ssh.dev.azure.com:v3/myorg/myproj/myrepo"

    def test_http_clone_rejected(self):
        backend = ADOBackend(host_info=_info("dev.azure.com", "ado"))
        with pytest.raises(ValueError, match="Azure DevOps does not support plain HTTP"):
            backend.build_clone_http_url(self._ado_dep())

    def test_https_missing_org_raises_value_error(self):
        backend = ADOBackend(host_info=_info("dev.azure.com", "ado"))
        bad_dep = _dep_ref(
            host="dev.azure.com",
            repo_url="myorg/myproj/myrepo",
            ado_organization=None,
            ado_project="myproj",
            ado_repo="myrepo",
        )
        with pytest.raises(ValueError, match=r"missing ado_organization"):
            backend.build_clone_https_url(bad_dep)

    def test_ssh_missing_org_raises_value_error(self):
        backend = ADOBackend(host_info=_info("dev.azure.com", "ado"))
        bad_dep = _dep_ref(
            host="dev.azure.com",
            repo_url="myorg/myproj/myrepo",
            ado_organization=None,
            ado_project="myproj",
            ado_repo="myrepo",
        )
        with pytest.raises(ValueError, match=r"missing ado_organization"):
            backend.build_clone_ssh_url(bad_dep)

    def test_commits_api_returns_none(self):
        backend = ADOBackend(host_info=_info("dev.azure.com", "ado"))
        assert backend.build_commits_api_url(self._ado_dep(), "main") is None

    def test_contents_api_returns_empty_list(self):
        backend = ADOBackend(host_info=_info("dev.azure.com", "ado"))
        # ADO has no Contents API -- empty list signals "use ADO REST Items API".
        assert backend.build_contents_api_urls("o", "r", "f", "main") == []


# ---------------------------------------------------------------------------
# Generic git backend (GitLab, Gitea, Gogs, Bitbucket)
# ---------------------------------------------------------------------------


class TestGenericGitBackend:
    def test_https_url_is_credential_free(self):
        backend = GenericGitBackend(host_info=_info("gitea.example.com", "generic"))
        # Generic hosts defer to credential helpers / git env.
        url = backend.build_clone_https_url(_dep_ref(host="gitea.example.com"))
        parsed = urlparse(url)
        assert parsed.username is None and parsed.password is None
        assert parsed.hostname == "gitea.example.com"
        assert parsed.path == "/owner/repo.git"

    def test_ssh_url(self):
        backend = GenericGitBackend(host_info=_info("gitea.example.com", "generic"))
        url = backend.build_clone_ssh_url(_dep_ref(host="gitea.example.com"))
        assert url == "git@gitea.example.com:owner/repo.git"

    def test_ssh_url_with_port(self):
        backend = GenericGitBackend(host_info=_info("bitbucket.example.com", "generic", port=7999))
        url = backend.build_clone_ssh_url(_dep_ref(host="bitbucket.example.com", port=7999))
        # Custom SSH port should be threaded through the URL.
        assert "7999" in url

    def test_http_insecure(self):
        backend = GenericGitBackend(host_info=_info("gitea.example.com", "generic"))
        url = backend.build_clone_http_url(_dep_ref(host="gitea.example.com"))
        assert url == "http://gitea.example.com/owner/repo.git"

    def test_http_insecure_with_port(self):
        backend = GenericGitBackend(host_info=_info("gitea.example.com", "generic"))
        url = backend.build_clone_http_url(_dep_ref(host="gitea.example.com", port=8080))
        assert url == "http://gitea.example.com:8080/owner/repo.git"

    def test_commits_api_returns_none(self):
        backend = GenericGitBackend(host_info=_info("gitea.example.com", "generic"))
        assert backend.build_commits_api_url(_dep_ref(), "main") is None

    def test_contents_api_v1_then_v3(self):
        backend = GenericGitBackend(host_info=_info("gitea.example.com", "generic"))
        urls = backend.build_contents_api_urls("o", "r", "f.md", "main")
        assert len(urls) == 2
        # v1 first (Gitea standard), v3 fallback (legacy).
        assert "/api/v1/" in urls[0]
        assert "/api/v3/" in urls[1]
        assert urls[0].endswith("?ref=main")
        assert urls[1].endswith("?ref=main")


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


class TestBackendDispatch:
    def setup_method(self):
        self.resolver = AuthResolver()

    def test_dispatch_github_dot_com(self):
        backend = backend_for(_dep_ref(host="github.com"), self.resolver)
        assert isinstance(backend, GitHubBackend)
        assert backend.host_info.host == "github.com"

    def test_dispatch_ghe_cloud(self):
        backend = backend_for(_dep_ref(host="octo.ghe.com"), self.resolver)
        assert isinstance(backend, GHECloudBackend)

    def test_dispatch_ado(self):
        backend = backend_for(_dep_ref(host="dev.azure.com"), self.resolver)
        assert isinstance(backend, ADOBackend)

    def test_dispatch_generic(self):
        backend = backend_for(_dep_ref(host="gitea.example.com"), self.resolver)
        assert isinstance(backend, GenericGitBackend)

    def test_dispatch_gitlab(self):
        backend = backend_for(_dep_ref(host="gitlab.com"), self.resolver)
        assert isinstance(backend, GitLabBackend)

    def test_dispatch_ghes_via_github_host_env(self):
        with patch.dict(os.environ, {"GITHUB_HOST": "git.acme.com"}):
            backend = backend_for(_dep_ref(host="git.acme.com"), self.resolver)
            assert isinstance(backend, GHESBackend)
            # Regression guard: GHES api_base must be `https://{host}/api/v3`,
            # never `https://api.{host}/...` (the latter was a real bug fixed
            # earlier in the same PR; see fallback path in backend_for).
            assert backend.host_info.api_base == "https://git.acme.com/api/v3"

    def test_dispatch_uses_default_when_no_host(self):
        backend = backend_for(_dep_ref(host=None), self.resolver)
        # Default host is github.com unless overridden.
        assert isinstance(backend, (GitHubBackend, GHESBackend))

    def test_dispatch_with_none_dep_ref(self):
        backend = backend_for(None, self.resolver)
        assert isinstance(backend, (GitHubBackend, GHESBackend))

    def test_dispatch_threads_port_into_host_info(self):
        backend = backend_for(_dep_ref(host="bitbucket.example.com", port=7999), self.resolver)
        assert backend.host_info.port == 7999

    def test_backend_for_host_variant(self):
        backend = backend_for_host("github.com", self.resolver)
        assert isinstance(backend, GitHubBackend)

    def test_backend_for_host_with_port(self):
        backend = backend_for_host("bitbucket.example.com", self.resolver, port=7999)
        assert backend.host_info.port == 7999


_COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.mark.parametrize(
    ("kind", "body", "expected"),
    (
        ("gitlab", '{"id": "' + _COMMIT + '", "short_id": "0123456"}', _COMMIT),
        ("gitlab", '{"id": "' + _COMMIT.upper() + '"}', _COMMIT),
        ("gitlab", '{"id": "0123456"}', None),
        ("gitlab", '{"id": "' + "z" * 40 + '"}', None),
        ("gitlab", '{"short_id": "0123456"}', None),
        ("gitlab", '[{"id": "' + _COMMIT + '"}]', None),
        ("gitlab", "<html>not json</html>", None),
        ("gitlab", _COMMIT, None),
        ("github", _COMMIT, _COMMIT),
        ("github", '{"id": "' + _COMMIT + '"}', None),
    ),
    ids=(
        "gitlab-id",
        "gitlab-upper",
        "gitlab-short",
        "gitlab-non-hex",
        "gitlab-missing",
        "gitlab-list",
        "gitlab-non-json",
        "gitlab-bare",
        "github-bare",
        "github-json",
    ),
)
def test_commits_api_sha_reads_each_backends_answer(kind: str, body: str, expected) -> None:
    """#5552: GitLab names the commit in a JSON ``id``; GitHub answers the bare SHA."""
    from apm_cli.deps.host_backends import commits_api_sha

    backend = types.SimpleNamespace(kind=kind)
    assert commits_api_sha(backend, body) == expected
