"""The proxy origin owner: URLs and the token keep the configured scheme, host and port.

Owner-level cells for ``RegistryConfig``'s origin match and the request
builders that take their host from it (marketplace file, single-file fetch),
against a fake transport that records every request.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.artifactory_orchestrator import ArtifactoryRouter
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.deps.registry_proxy import RegistryConfig
from apm_cli.models.dependency.reference import DependencyReference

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
