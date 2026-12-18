"""The proxy origin owner: URLs and the token keep the configured scheme, host and port.

Owner-level cells for ``RegistryConfig``'s origin match and the request
builders that take their host from it (marketplace file, single-file fetch),
against a fake transport that records every request.
"""

from __future__ import annotations

import os
import urllib.parse
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.artifactory_orchestrator import ArtifactoryRouter
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.deps.registry_proxy import RegistryConfig
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.utils.http_credentials import origin_key

from ._registry_proxy_fake import BEARER, FakeProxy, env, isolated_home

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-origin-scope")]


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    isolated_home(tmp_path_factory, monkeypatch)


def test_the_proxy_token_goes_only_to_the_configured_port() -> None:
    with patch.dict(os.environ, env(), clear=True):
        cfg = RegistryConfig.from_env()

    assert cfg.headers_for("https", "art.example.com:8081") == BEARER
    assert cfg.headers_for("HTTPS", "Art.Example.com:8081") == BEARER
    for other in ("art.example.com", "art.example.com:443", "art.example.com:9090"):
        assert cfg.headers_for("https", other) == {}, other
    assert cfg.headers_for("http", "art.example.com:8081") == {}


@pytest.mark.parametrize(
    "url",
    [
        "https://art.example.com/artifactory/github",
        "https://art.example.com:443/artifactory/github",
    ],
)
def test_the_default_port_matches_with_or_without_spelling_it(url: str) -> None:
    with patch.dict(os.environ, env(url), clear=True):
        cfg = RegistryConfig.from_env()
        proxy_host = ArtifactoryRouter.parse_proxy_config()[0]

    assert proxy_host == "art.example.com"
    assert cfg.headers_for("https", "art.example.com") == BEARER
    assert cfg.headers_for("https", "art.example.com:443") == BEARER
    assert cfg.headers_for("https", "art.example.com:8081") == {}


def test_a_marketplace_proxy_fetch_keeps_the_port() -> None:
    from apm_cli.marketplace.client import _try_proxy_fetch_raw

    proxy = FakeProxy()
    session = MagicMock()
    session.__enter__.return_value.get.side_effect = proxy.get
    with (
        patch.dict(os.environ, env(), clear=True),
        patch("apm_cli.deps.artifactory_entry._NoNetrcSession", return_value=session),
    ):
        content = _try_proxy_fetch_raw("owner", "pkg", "apm.yml", "1.0.0")

    assert content == b"name: pkg\nversion: 1.0.0\n"
    assert proxy.origins() == {("https", "art.example.com", 8081)}, proxy.origins()


def test_the_lock_keeps_recording_the_proxy_hostname() -> None:
    with patch.dict(os.environ, env(), clear=True):
        cfg = RegistryConfig.from_env()
        dep = DependencyReference(repo_url="owner/pkg", reference="1.0.0")
        locked = LockedDependency.from_dependency_ref(
            dep_ref=dep, resolved_commit="a" * 40, depth=1, resolved_by=None, registry_config=cfg
        )
        routes = ArtifactoryRouter.routes_to_locked_proxy(dep, locked)

    assert (locked.host, locked.registry_prefix) == ("art.example.com", "artifactory/github")
    assert routes


@pytest.mark.parametrize("locked", [False, True], ids=["shorthand", "locked-row"])
def test_a_single_file_fetch_keeps_the_port(locked: bool) -> None:
    from apm_cli.deps.github_downloader import GitHubPackageDownloader

    dep = DependencyReference(repo_url="owner/pkg", reference="1.0.0")
    if locked:
        dep = LockedDependency(
            repo_url="owner/pkg",
            host="art.example.com",
            registry_prefix="artifactory/github",
            resolved_commit="a" * 40,
        ).to_dependency_ref()
    proxy = FakeProxy()
    with patch.dict(os.environ, env(), clear=True):
        downloader = GitHubPackageDownloader()
        with patch.object(downloader, "_resilient_get", side_effect=proxy.get):
            content = ArtifactoryRouter.download_file_via_proxy(downloader, dep, "apm.yml", "1.0.0")

    assert content == b"name: pkg\nversion: 1.0.0\n"
    assert proxy.origins() == {("https", "art.example.com", 8081)}, proxy.origins()
    assert all(headers == BEARER for *_origin, headers in proxy.requests), proxy.requests


def _probe(
    url: str, ok_repo: str, package: str = "h.corp/artifactory/api/owner/repo/skills/x", only=""
) -> tuple[list[tuple[tuple, dict]], DependencyReference, tuple]:
    """Resolve the boundary of an explicit proxy path; record every HEAD probe."""
    from urllib.parse import urlsplit

    from apm_cli.install.artifactory_resolver import _resolve_artifactory_boundary

    seen: list[tuple[tuple, dict]] = []

    def head(_method, target, headers=None, **_kwargs):
        parts = urlsplit(target)
        seen.append(((parts.scheme, parts.hostname, parts.port), dict(headers or {})))
        resp = MagicMock()
        resp.status_code = 200 if f"/{ok_repo}/" in parts.path else 404
        return resp

    auth = MagicMock()
    auth.resolve_for_dep.return_value = MagicMock(token="own-origin-token")
    with (
        patch.dict(os.environ, {**env(url), "PROXY_REGISTRY_ONLY": only}, clear=True),
        patch("apm_cli.install.artifactory_resolver.unfollowed_redirect_request", side_effect=head),
    ):
        dep = DependencyReference.parse(package)
        resolved = _resolve_artifactory_boundary(package, auth, dep_ref=dep)
        target = ArtifactoryRouter.explicit_target(resolved)
    return seen, resolved, target


@pytest.mark.parametrize(
    ("url", "origin", "sent"),
    [
        ("https://h.corp:8081/artifactory/api", ("https", "h.corp", 8081), BEARER),
        ("http://h.corp/artifactory/api", ("http", "h.corp", None), {}),
    ],
    ids=["other-port", "http"],
)
def test_a_dependency_routed_to_the_proxy_never_carries_its_own_credential(
    url: str, origin: tuple, sent: dict
) -> None:
    """An explicit h.corp path routed to the configured proxy gets only the proxy's token."""
    seen, _resolved, _target = _probe(url, "owner/repo/skills")

    assert seen, "the boundary was probed"
    assert {probed for probed, _headers in seen} == {origin}, seen
    for _probed, headers in seen:
        assert "own-origin-token" not in str(headers), headers
        assert {k: v for k, v in headers.items() if k == "Authorization"} == sent, headers


def test_a_probed_boundary_keeps_the_dependency_host_and_reaches_the_proxy_port() -> None:
    """A changed boundary rebuilds the ref with its own host, so it still routes to :8081."""
    _seen, resolved, target = _probe("https://h.corp:8081/artifactory/api", "owner/repo/skills")

    assert (resolved.host, resolved.port, resolved.repo_url) == (
        "h.corp",
        None,
        "owner/repo/skills",
    ), resolved
    assert target == ("h.corp:8081", "artifactory/api", "https")


@pytest.mark.parametrize(
    ("port", "expected"),
    [
        (None, ("art.example.com:8081", "artifactory/github", "https")),
        (8081, ("art.example.com:8081", "artifactory/github", "https")),
        (9090, ("art.example.com:9090", "artifactory/github", "https")),
    ],
    ids=["locked-row", "same-port", "other-port"],
)
def test_only_a_dependency_naming_the_proxy_port_is_routed_to_the_proxy(
    port: int | None, expected: tuple
) -> None:
    dep = DependencyReference(
        repo_url="owner/pkg",
        host="art.example.com",
        port=port,
        artifactory_prefix="artifactory/github",
        reference="1.0.0",
    )
    with patch.dict(os.environ, env(), clear=True):
        target = ArtifactoryRouter.explicit_target(dep)

    assert target == expected


def test_a_shorthand_probe_sends_the_proxy_token_to_the_proxy_origin_only() -> None:
    from apm_cli.install.artifactory_resolver import _proxy_probe_headers

    dep = DependencyReference(repo_url="owner/pkg", reference="1.0.0")
    auth = MagicMock()
    auth.resolve_for_dep.return_value = MagicMock(token="own-origin-token")
    with patch.dict(os.environ, env(), clear=True):
        proxy = _proxy_probe_headers(dep, auth, False, scheme="https", host="art.example.com:8081")
        other = _proxy_probe_headers(dep, auth, False, scheme="https", host="other.example:8081")

    assert proxy.get("Authorization") == BEARER["Authorization"]
    assert "Authorization" not in other, other


@pytest.mark.parametrize("authority", ["art.example.com:0", "art%2eexample.com"])
def test_the_proxy_origin_follows_the_one_origin_rule(authority: str) -> None:
    """Port 0 is not the default port, and a percent-encoded host never matches."""
    with patch.dict(os.environ, env("https://art.example.com/artifactory/github"), clear=True):
        cfg = RegistryConfig.from_env()

    assert cfg.headers_for("https", authority) == {}


def test_a_shorthand_added_through_the_proxy_is_probed_on_its_port_with_its_token() -> None:
    """apm install group/sub/repo/skills/x under PROXY_REGISTRY_ONLY probes h.corp:8081 only."""
    seen, resolved, _target = _probe(
        "https://h.corp:8081/artifactory/api", "owner/repo", "owner/repo/skills/x", only="1"
    )

    assert {probed for probed, _headers in seen} == {("https", "h.corp", 8081)}, seen
    for _probed, headers in seen:
        assert headers.get("Authorization") == BEARER["Authorization"], headers
    assert (resolved.repo_url, resolved.virtual_path) == ("owner/repo", "skills/x")


def _registry(host: str, port: int | None = None) -> RegistryConfig:
    return RegistryConfig(
        url="http://registry.invalid/artifactory/api/vcs",
        host=host,
        port=port,
        prefix="artifactory/api/vcs",
        scheme="http",
        token="t0ken",
        enforce_only=False,
    )


def test_an_unparsable_request_authority_is_not_the_proxy_origin() -> None:
    registry = _registry("127.0.0.1", 33815)

    assert registry.serves("http", "[127.0.0.1:33815]") is False
    assert registry.headers_for("http", "[127.0.0.1:33815]") == {}


def test_an_unparsable_proxy_origin_matches_no_request() -> None:
    # A host carrying its port is bracketed into "[127.0.0.1:33815]": both
    # origins are unparsable, and two missing origins are not one origin.
    registry = _registry("127.0.0.1:33815")

    assert registry.serves("http", "[127.0.0.1:33815]") is False
    assert registry.headers_for("http", "[127.0.0.1:33815]") == {}


def test_an_unparsable_bracketed_authority_has_no_origin() -> None:
    assert origin_key("https://[127.0.0.1:33815]/x") is None


class _UnreadableHost:
    scheme = "http"

    @property
    def hostname(self) -> str:
        raise ValueError("'127.0.0.1:33815' does not appear to be an IPv4 or IPv6 address")


def test_an_authority_whose_host_cannot_be_read_has_no_origin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # urlsplit may accept the authority and raise only when the host is read;
    # that read must fail closed too.
    registry = _registry("127.0.0.1", 33815)
    monkeypatch.setattr(urllib.parse, "urlsplit", lambda _url: _UnreadableHost())

    assert origin_key("http://[127.0.0.1:33815]/x") is None
    assert registry.serves("http", "[127.0.0.1:33815]") is False
    assert registry.headers_for("http", "[127.0.0.1:33815]") == {}
