"""Proxy requests keep the port of ``PROXY_REGISTRY_URL``.

A proxy configured as ``https://art.example.com:8081/...`` is reached on
port 8081, and the registry token goes only to that exact scheme, host and
port. Drives ``ArtifactoryOrchestrator.download_package`` through the real
``DownloadDelegate`` and ``RegistryConfig`` against a fake proxy that serves
only on its configured port and records every request.
"""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import pytest

from apm_cli.deps.artifactory_orchestrator import ArtifactoryOrchestrator, ArtifactoryRouter
from apm_cli.deps.download_strategies import DownloadDelegate
from apm_cli.deps.lockfile import LockedDependency
from apm_cli.deps.registry_proxy import RegistryConfig
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-credential-origin-scope")]

TOKEN = "registry-token"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
URL = "https://art.example.com:8081/artifactory/github"


_HOME_VARS = ("HOME", "XDG_CONFIG_HOME", "APM_HOME")


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    """Every cell runs with HOME, XDG_CONFIG_HOME and APM_HOME in a temp dir."""
    real_home = Path.home().resolve()
    home = tmp_path_factory.mktemp("home")
    for name, path in zip(_HOME_VARS, (home, home / ".config", home / ".apm"), strict=True):
        monkeypatch.setenv(name, str(path))
    assert Path.home().resolve() != real_home, "refusing to run under the real home"


def _env(url: str = URL) -> dict:
    isolated = {name: os.environ[name] for name in _HOME_VARS}
    return {
        **isolated,
        "PROXY_REGISTRY_URL": url,
        "PROXY_REGISTRY_TOKEN": TOKEN,
        "PROXY_REGISTRY_ONLY": "1",
    }


def _zip(root: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{root}/apm.yml", "name: pkg\nversion: 1.0.0\n")
        zf.writestr(f"{root}/.apm/instructions/style.instructions.md", "Be brief.\n")
    return buf.getvalue()


class _Proxy:
    """Serves ``owner/pkg`` archives on its one origin only; logs every request."""

    def __init__(self, origin: tuple[str, str, int] = ("https", "art.example.com", 8081)) -> None:
        self.origin = origin
        self.requests: list[tuple[str, str | None, int | None, dict]] = []

    def get(self, url: str, *, headers: dict | None = None, **_kwargs) -> MagicMock:
        parts = urlsplit(url)
        self.requests.append((parts.scheme, parts.hostname, parts.port, dict(headers or {})))
        resp = MagicMock()
        resp.status_code = 404
        archive, _, member = parts.path.partition("!/")
        listening = (parts.scheme, parts.hostname, parts.port) == self.origin
        if listening and archive.startswith("/artifactory/github/owner/pkg/"):
            body = _zip(f"pkg-{archive.rsplit('/', 1)[-1]}")
            if member:
                with zipfile.ZipFile(io.BytesIO(body)) as zf:
                    if member in zf.namelist():
                        resp.status_code, resp.content = 200, zf.read(member)
                return resp
            resp.status_code, resp.content = 200, body
            resp.headers = {"Content-Length": str(len(body))}
            resp.iter_content.return_value = iter([body])
        return resp

    def origins(self) -> set[tuple[str, str | None, int | None]]:
        return {(scheme, host, port) for scheme, host, port, _headers in self.requests}


def _download(
    tmp_path: Path, proxy: _Proxy, url: str = URL, dep: DependencyReference | None = None
):
    with patch.dict(os.environ, _env(url), clear=True):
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
    proxy = _Proxy(origin)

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
    proxy = _Proxy()

    target = _download(tmp_path, proxy, dep=locked.to_dependency_ref())

    assert (target / "apm.yml").is_file()
    assert proxy.origins() == {("https", "art.example.com", 8081)}, proxy.origins()
    assert all(headers == BEARER for *_origin, headers in proxy.requests), proxy.requests


def test_the_proxy_token_goes_only_to_the_configured_port() -> None:
    with patch.dict(os.environ, _env(), clear=True):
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
    with patch.dict(os.environ, _env(url), clear=True):
        cfg = RegistryConfig.from_env()
        proxy_host = ArtifactoryRouter.parse_proxy_config()[0]

    assert proxy_host == "art.example.com"
    assert cfg.headers_for("https", "art.example.com") == BEARER
    assert cfg.headers_for("https", "art.example.com:443") == BEARER
    assert cfg.headers_for("https", "art.example.com:8081") == {}


def test_a_marketplace_proxy_fetch_keeps_the_port() -> None:
    from apm_cli.marketplace.client import _try_proxy_fetch_raw

    proxy = _Proxy()
    session = MagicMock()
    session.__enter__.return_value.get.side_effect = proxy.get
    with (
        patch.dict(os.environ, _env(), clear=True),
        patch("apm_cli.deps.artifactory_entry._NoNetrcSession", return_value=session),
    ):
        content = _try_proxy_fetch_raw("owner", "pkg", "apm.yml", "1.0.0")

    assert content == b"name: pkg\nversion: 1.0.0\n"
    assert proxy.origins() == {("https", "art.example.com", 8081)}, proxy.origins()


def test_the_lock_keeps_recording_the_proxy_hostname(tmp_path: Path) -> None:
    with patch.dict(os.environ, _env(), clear=True):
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
    proxy = _Proxy()
    with patch.dict(os.environ, _env(), clear=True):
        downloader = GitHubPackageDownloader()
        with patch.object(downloader, "_resilient_get", side_effect=proxy.get):
            content = ArtifactoryRouter.download_file_via_proxy(downloader, dep, "apm.yml", "1.0.0")

    assert content == b"name: pkg\nversion: 1.0.0\n"
    assert proxy.origins() == {("https", "art.example.com", 8081)}, proxy.origins()
    assert all(headers == BEARER for *_origin, headers in proxy.requests), proxy.requests
