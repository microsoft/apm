"""Shared fake proxy and environment for the proxy-port cells."""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import pytest

TOKEN = "registry-token"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
URL = "https://art.example.com:8081/artifactory/github"


HOME_VARS = ("HOME", "XDG_CONFIG_HOME", "APM_HOME")


def isolated_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point HOME, XDG_CONFIG_HOME and APM_HOME at a temp dir; refuse the real home."""
    real_home = Path.home().resolve()
    home = tmp_path_factory.mktemp("home")
    for name, path in zip(HOME_VARS, (home, home / ".config", home / ".apm"), strict=True):
        monkeypatch.setenv(name, str(path))
    assert Path.home().resolve() != real_home, "refusing to run under the real home"


def env(url: str = URL) -> dict:
    isolated = {name: os.environ[name] for name in HOME_VARS}
    return {
        **isolated,
        "PROXY_REGISTRY_URL": url,
        "PROXY_REGISTRY_TOKEN": TOKEN,
        "PROXY_REGISTRY_ONLY": "1",
    }


def package_zip(root: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.mkdir(f"{root}/")
        zf.writestr(f"{root}/apm.yml", "name: pkg\nversion: 1.0.0\n")
        zf.writestr(f"{root}/.apm/instructions/style.instructions.md", "Be brief.\n")
    return buf.getvalue()


class FakeProxy:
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
            body = package_zip(f"pkg-{archive.rsplit('/', 1)[-1]}")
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
