"""#5575: one owner for the GitHub-family REST base; GHE.com uses ``api.<sub>.ghe.com``.

GitHub documents the GHE.com API at ``https://api.<subdomain>.ghe.com`` (About
GitHub Enterprise Cloud with data residency, API access). GHES keeps
``<host>/api/v3``; github.com keeps ``api.github.com``. A credential resolved
for ``<sub>.ghe.com`` reaches only ``api.<sub>.ghe.com`` and ``<sub>.ghe.com``.
No network calls.
"""

from __future__ import annotations

import ast
import contextlib
import os
import re
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest
import requests

from apm_cli.core import host_providers
from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-OWN-host-credential-resolution",
        "P-LAW-auth.credentials_isolated",
    ),
]

_SHA = "0123456789abcdef0123456789abcdef01234567"
_TOKEN = "ghp_" + "GheApiBase5575Sentinel".ljust(36, "0")
_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"


# -- the owner ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "env", "expected"),
    [
        ("github.com", {}, "https://api.github.com"),
        ("acme.ghe.com", {}, "https://api.acme.ghe.com"),
        ("ACME.ghe.com", {}, "https://api.acme.ghe.com"),
        ("acme.ghe.com.", {}, "https://api.acme.ghe.com"),
        ("https://acme.ghe.com", {}, "https://api.acme.ghe.com"),
        (
            "ghes.example.com",
            {"GITHUB_HOST": "ghes.example.com"},
            "https://ghes.example.com/api/v3",
        ),
        ("ghes.example.com", {}, "https://ghes.example.com/api/v3"),
    ],
)
def test_github_api_base_per_host_kind(host: str, env: dict[str, str], expected: str) -> None:
    with patch.dict(os.environ, env, clear=True):
        assert host_providers.github_api_base(host) == expected


def test_ghes_port_is_kept_and_ghe_cloud_never_gets_one() -> None:
    assert (
        host_providers.github_api_base("ghes.example.com", 8443)
        == "https://ghes.example.com:8443/api/v3"
    )
    assert host_providers.github_api_base("acme.ghe.com", 8443) == "https://api.acme.ghe.com"


@pytest.mark.parametrize(
    "host", ["api.acme.ghe.com", "x.y.ghe.com", "-acme.ghe.com", "acme-.ghe.com", ".ghe.com"]
)
def test_ghe_cloud_base_fails_closed_for_non_tenant_names(host: str) -> None:
    with pytest.raises(ValueError, match=r"GHE\.com host"):
        host_providers.github_api_base(host)
    with pytest.raises(ValueError, match=r"GHE\.com host"):
        AuthResolver.classify_host(host)


def test_classify_host_reports_the_owner_base() -> None:
    with patch.dict(os.environ, {"GITHUB_HOST": "ghes.example.com"}, clear=True):
        assert AuthResolver.classify_host("acme.ghe.com").api_base == "https://api.acme.ghe.com"
        assert (
            AuthResolver.classify_host("ghes.example.com").api_base
            == "https://ghes.example.com/api/v3"
        )
        assert AuthResolver.classify_host("github.com").api_base == "https://api.github.com"


# -- closed-world guard: no inline GitHub-family API base ---------------------

_OWNER = Path("core/host_providers.py")
# Sites allowed to spell an API prefix themselves, with the reason.
_ALLOWED = {
    # Gitea/Gogs generic backend: /api/v1 with a legacy /api/v3 fallback.
    (Path("deps/host_backends.py"), "/api/v3"),
    # GHES release metadata keeps the configured GITHUB_URL (scheme, port, path).
    (Path("utils/version_checker.py"), "/api/v3"),
}
_INLINE = re.compile(r"/api/v3|https://api\.$")


def _inline_api_bases() -> list[tuple[Path, int, str]]:
    found: list[tuple[Path, int, str]] = []
    for path in sorted(_SRC.rglob("*.py")):
        relative = path.relative_to(_SRC)
        if relative == _OWNER:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.JoinedStr):
                continue
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    match = _INLINE.search(part.value)
                    if match and (relative, match.group(0)) not in _ALLOWED:
                        found.append((relative, node.lineno, part.value))
    return found


def test_no_inline_github_family_api_base_outside_the_owner() -> None:
    """Every REST base comes from ``github_api_base`` / the host provider (#5575)."""
    assert _inline_api_bases() == []


def test_guard_detects_an_inline_ghe_cloud_base(tmp_path: Path) -> None:
    """Negative control: the scanner flags both inline spellings it guards."""
    for source in ('url = f"https://{host}/api/v3/repos"', 'url = f"https://api.{host}/repos"'):
        tree = ast.parse(source)
        parts = [
            part.value
            for node in ast.walk(tree)
            if isinstance(node, ast.JoinedStr)
            for part in node.values
            if isinstance(part, ast.Constant)
        ]
        assert any(_INLINE.search(value) for value in parts), source


# -- request spy: a GHE.com token goes only to api.<sub> and <sub> ------------


def _resolver() -> AuthResolver:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    return AuthResolver(token_manager=manager)


def _response(url: str, status: int, body: bytes, content_type: str) -> requests.Response:
    resp = requests.Response()
    resp.status_code = status
    resp.url = url
    resp._content = body
    resp.headers["Content-Type"] = content_type
    return resp


class _Spy:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, session, method, url, *args, **kwargs):
        headers = {str(k): str(v) for k, v in dict(kwargs.get("headers") or {}).items()}
        headers.update({str(k): str(v) for k, v in dict(session.headers or {}).items()})
        self.requests.append((url, headers))
        path = urlparse(url).path
        if "/commits/" in path:
            return _response(url, 200, _SHA.encode(), "text/plain")
        if "/contents/" in path and "raw" in headers.get("Accept", ""):
            return _response(url, 200, b"# Example\n", "text/plain")
        if "/contents/" in path:
            return _response(url, 200, b"[]", "application/json")
        return _response(url, 404, b"{}", "application/json")

    def authorized_hosts(self) -> set[str]:
        return {
            urlparse(url).hostname or ""
            for url, headers in self.requests
            if any(k.lower() == "authorization" for k in headers)
        }


def _dep(host: str) -> DependencyReference:
    return DependencyReference(
        repo_url="acme/widgets",
        host=host,
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )


def _exercise(host: str) -> tuple[_Spy, list[str]]:
    from apm_cli.deps.github_downloader_validation import _directory_exists_at_ref

    resolver = _resolver()
    spy = _Spy()
    resolved_hosts: list[str] = []
    real_resolve = resolver.resolve

    def resolve(target_host, *args, **kwargs):
        resolved_hosts.append(target_host)
        return real_resolve(target_host, *args, **kwargs)

    with (
        patch.dict(os.environ, {}, clear=True),
        patch("requests.sessions.Session.request", autospec=True, side_effect=spy),
        patch.object(resolver, "resolve", side_effect=resolve),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=AssertionError("no git")),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        dep = _dep(host)
        for step in (
            lambda: downloader._resolve_commit_sha_for_ref(dep, "main"),
            lambda: downloader.download_raw_file(dep, "prompts/example.prompt.md", "main"),
            lambda: _directory_exists_at_ref(downloader, dep, "prompts", "main", lambda _m: None),
        ):
            # The spy, not each step's outcome, is under test.
            with contextlib.suppress(Exception):
                step()
    return spy, resolved_hosts


def test_ghe_cloud_requests_and_token_reach_only_the_tenant_hosts() -> None:
    spy, resolved_hosts = _exercise("acme.ghe.com")

    requested = {urlparse(url).hostname for url, _headers in spy.requests}
    assert {"api.acme.ghe.com"} <= requested, spy.requests
    assert all(not urlparse(url).path.startswith("/api/v3") for url, _h in spy.requests), (
        spy.requests
    )
    assert spy.authorized_hosts() <= {"api.acme.ghe.com", "acme.ghe.com"}
    assert spy.authorized_hosts()
    assert requested.isdisjoint({"github.com", "api.github.com", "api.other.ghe.com"})
    assert resolved_hosts and set(resolved_hosts) == {"acme.ghe.com"}


@pytest.mark.parametrize("host", ["api.acme.ghe.com", "x.y.ghe.com"])
def test_non_tenant_ghe_host_fails_closed_without_sending_a_token(host: str) -> None:
    """C1: the strict derivation is never caught into another base."""
    spy, _resolved = _exercise(host)

    assert spy.authorized_hosts() == set(), spy.requests
    assert all("/api/v3" not in urlparse(url).path for url, _h in spy.requests)


def test_ghes_requests_keep_api_v3() -> None:
    with patch.dict(os.environ, {"GITHUB_HOST": "ghes.example.com"}):
        resolver = _resolver()
    spy = _Spy()
    with (
        patch.dict(os.environ, {"GITHUB_HOST": "ghes.example.com"}, clear=True),
        patch("requests.sessions.Session.request", autospec=True, side_effect=spy),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(_dep("ghes.example.com"), "main") == _SHA
    assert [urlparse(url)[1:3] for url, _h in spy.requests] == [
        ("ghes.example.com", "/api/v3/repos/acme/widgets/commits/main")
    ]


# -- version checker (C2) -----------------------------------------------------


def test_version_check_on_ghe_cloud_resolves_the_git_host_and_calls_its_api() -> None:
    from apm_cli.utils import version_checker

    resolved_hosts: list[str] = []
    calls: list[tuple[str, dict[str, str]]] = []

    def get(url, **kwargs):
        calls.append((url, dict(kwargs.get("headers") or {})))
        return _response(url, 200, b'{"tag_name": "v9.9.9"}', "application/json")

    env = {
        "GITHUB_URL": "https://acme.ghe.com",
        "APM_REPO": "acme/apm",
        "GITHUB_APM_PAT": _TOKEN,
    }
    with patch.dict(os.environ, env, clear=True):
        version_checker._reset_version_check_auth_resolver_for_tests()
        resolver = version_checker._get_version_check_auth_resolver()
        real_resolve = resolver.resolve

        def resolve(target_host, *args, **kwargs):
            resolved_hosts.append(target_host)
            return real_resolve(target_host, *args, **kwargs)

        with (
            patch.object(resolver, "resolve", side_effect=resolve),
            patch("requests.get", side_effect=get),
        ):
            latest = version_checker.get_latest_version_from_github()
        version_checker._reset_version_check_auth_resolver_for_tests()

    assert latest == "9.9.9"
    assert resolved_hosts == ["acme.ghe.com"]
    assert [url for url, _h in calls] == ["https://api.acme.ghe.com/repos/acme/apm/releases/latest"]
    assert calls[0][1].get("Authorization") == f"token {_TOKEN}"


def test_github_host_with_a_scheme_reaches_the_ghe_cloud_api_host() -> None:
    """GITHUB_HOST may carry a scheme; shorthand deps then call api.<tenant>, never https://https://."""
    resolver = _resolver()
    spy = _Spy()
    dep = DependencyReference(
        repo_url="acme/widgets", virtual_path="prompts/example.prompt.md", is_virtual=True
    )
    with (
        patch.dict(os.environ, {"GITHUB_HOST": "https://acme.ghe.com"}, clear=True),
        patch("requests.sessions.Session.request", autospec=True, side_effect=spy),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        assert downloader._resolve_commit_sha_for_ref(dep, "main") == _SHA

    assert [urlparse(url)[1:3] for url, _h in spy.requests] == [
        ("api.acme.ghe.com", "/repos/acme/widgets/commits/main")
    ]
    assert spy.authorized_hosts() <= {"api.acme.ghe.com"}


@pytest.mark.parametrize("github_url", ["https://[invalid", "https://x.y.ghe.com"])
def test_unusable_github_url_fails_closed_without_a_request(github_url: str) -> None:
    """Startup checks stay quiet (None); explicit lookups raise the sanitized error."""
    from apm_cli.utils import version_checker

    env = {"GITHUB_URL": github_url, "APM_REPO": "acme/apm", "GITHUB_APM_PAT": _TOKEN}
    with (
        patch.dict(os.environ, env, clear=True),
        patch("requests.get", side_effect=AssertionError("no request")) as get,
    ):
        version_checker._reset_version_check_auth_resolver_for_tests()
        assert version_checker.get_latest_version_from_github() is None
        with pytest.raises(version_checker.ReleaseMetadataError) as error:
            version_checker.get_latest_version_from_github(raise_errors=True)
        version_checker._reset_version_check_auth_resolver_for_tests()

    get.assert_not_called()
    assert "GITHUB_URL" in str(error.value)
    assert _TOKEN not in str(error.value)
