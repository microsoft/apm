"""A proxy on a non-default port is reached on that port, with its token there only.

Drives ``ArtifactoryOrchestrator.download_package`` through the real
``DownloadDelegate`` and ``RegistryConfig`` against a fake proxy that serves
only on its configured origin and records every request; the package lands
on disk only when every request went there.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.deps.artifactory_orchestrator import ArtifactoryOrchestrator, ArtifactoryRouter
from apm_cli.deps.download_strategies import DownloadDelegate
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.deps.registry_proxy import RegistryConfig
from apm_cli.models.dependency.reference import DependencyReference

from ._registry_proxy_fake import BEARER, URL, FakeProxy, env, isolated_home

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-credential-origin-scope")]


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    isolated_home(tmp_path_factory, monkeypatch)


def _download(
    tmp_path: Path, proxy: FakeProxy, url: str = URL, dep: DependencyReference | None = None
):
    with patch.dict(os.environ, env(url), clear=True):
        host = MagicMock()
        host._resilient_get.side_effect = proxy.get
        host.registry_config = RegistryConfig.from_env()
        orchestrator = ArtifactoryOrchestrator(DownloadDelegate(host))
        target = tmp_path / "pkg"
        orchestrator.download_package(
            dep or DependencyReference(repo_url="owner/pkg", reference="1.0.0"),
            target,
            proxy_info=None if dep else ArtifactoryRouter.parse_proxy_config(),
        )
    return target


@pytest.mark.parametrize(
    ("url", "origin"),
    [
        (URL, ("https", "art.example.com", 8081)),
        ("https://[::1]:8443/artifactory/github", ("https", "::1", 8443)),
    ],
    ids=["host", "ipv6"],
)
def test_a_proxy_on_a_custom_port_is_reached_on_that_port_with_its_token(
    tmp_path: Path, url: str, origin: tuple[str, str, int]
) -> None:
    proxy = FakeProxy(origin)

    target = _download(tmp_path, proxy, url)

    assert (target / "apm.yml").read_text(encoding="utf-8").startswith("name: pkg")
    assert proxy.origins() == {origin}, proxy.origins()
    assert all(headers == BEARER for *_origin, headers in proxy.requests), proxy.requests


def test_a_locked_proxy_row_replays_through_the_configured_port(tmp_path: Path) -> None:
    """A lock row records the proxy host name only; replay still reaches its port."""
    locked = LockedDependency(
        repo_url="owner/pkg",
        host="art.example.com",
        registry_prefix="artifactory/github",
        resolved_commit="a" * 40,
    )
    proxy = FakeProxy()

    target = _download(tmp_path, proxy, dep=locked.to_dependency_ref())

    assert (target / "apm.yml").read_text(encoding="utf-8").startswith("name: pkg")
    assert proxy.origins() == {("https", "art.example.com", 8081)}, proxy.origins()
    assert all(headers == BEARER for *_origin, headers in proxy.requests), proxy.requests
