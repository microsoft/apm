"""Git credentials are presented only to the dependency's own host.

A git request that carries an APM-managed credential is never followed to
another host: the command fails naming both hosts. A move on the same host
(a renamed repository) still resolves with the credential.
"""

from __future__ import annotations

import base64
import functools
import os
import shutil
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.utils.git_env import git_network_env, git_remote_refs

pytestmark = [
    pytest.mark.component,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
]

_TOKEN = "fixture-" + "OriginScopedToken".ljust(32, "0")
_HOST_KINDS = ("github", "ghe_cloud", "ghes", "gitlab", "ado")
_GIT = shutil.which("git")


def _published_repository(root: Path, name: str) -> str:
    """A bare repository with one commit, readable over dumb HTTP; returns its SHA."""
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    work = root / f"{name}-work"
    subprocess.run([_GIT, "init", "-q", str(work)], check=True, env=env)
    subprocess.run(
        [
            _GIT,
            "-C",
            str(work),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "v1",
        ],
        check=True,
        env=env,
    )
    bare = root / name
    subprocess.run([_GIT, "clone", "-q", "--bare", str(work), str(bare)], check=True, env=env)
    subprocess.run([_GIT, "-C", str(bare), "update-server-info"], check=True, env=env)
    return (
        subprocess.run(
            [_GIT, "-C", str(bare), "rev-parse", "HEAD"], check=True, env=env, capture_output=True
        )
        .stdout.decode()
        .strip()
    )


def _handler(root: Path, seen: list[tuple[str, str, bool]], name: str, route):
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            """Keep test output quiet."""

        def do_GET(self) -> None:
            seen.append((name, self.path, self.headers.get("Authorization") is not None))
            answer = route(self)
            if answer is None:
                super().do_GET()
                return
            status, headers = answer
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

    return functools.partial(Handler, directory=str(root))


@contextmanager
def _serve(handler) -> Iterator[ThreadingHTTPServer]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def _managed_env(kind: str) -> dict[str, str]:
    return AuthResolver._build_git_env(_TOKEN, host_kind=kind, base_env=dict(os.environ))


def _expected_authorization(kind: str) -> str:
    user = {"gitlab": "oauth2", "ado": ""}.get(kind, "x-access-token")
    return "Basic " + base64.b64encode(f"{user}:{_TOKEN}".encode()).decode()


@pytest.mark.skipif(_GIT is None, reason="git is required")
@pytest.mark.parametrize("operation", ("clone", "ls-remote"))
@pytest.mark.parametrize("kind", _HOST_KINDS)
def test_git_credential_is_presented_only_to_its_configured_host(
    tmp_path: Path, kind: str, operation: str
) -> None:
    _published_repository(tmp_path, "rules.git")
    seen: list[tuple[str, str, bool]] = []
    with _serve(_handler(tmp_path, seen, "other", lambda _h: None)) as other:
        other_base = f"http://localhost:{other.server_port}"

        def away(handler):
            return 302, {"Location": other_base + handler.path}

        with _serve(_handler(tmp_path, seen, "origin", away)) as origin:
            url = f"http://127.0.0.1:{origin.server_port}/rules.git"
            env = _managed_env(kind)
            if operation == "clone":
                result = subprocess.run(
                    [_GIT, "clone", "-q", url, str(tmp_path / "checkout")],
                    env=git_network_env(url, env),
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            else:
                result = git_remote_refs(url, env=env, timeout=60)

    assert any(name == "origin" and auth for name, _path, auth in seen), seen
    assert [path for name, path, auth in seen if name == "other" and auth] == []
    assert result.returncode != 0, result.stdout
    if operation == "ls-remote":
        assert "[x]" in result.stderr and f"localhost:{other.server_port}" in result.stderr
        assert _TOKEN not in result.stderr


@pytest.mark.skipif(_GIT is None, reason="git is required")
@pytest.mark.parametrize("kind", _HOST_KINDS)
def test_git_credential_still_reaches_its_own_host_after_a_same_host_move(
    tmp_path: Path, kind: str
) -> None:
    head = _published_repository(tmp_path, "renamed.git")
    seen: list[tuple[str, str, bool]] = []
    expected = _expected_authorization(kind)

    def moved(handler):
        if handler.headers.get("Authorization") != expected:
            return 401, {"WWW-Authenticate": 'Basic realm="private"'}
        if handler.path.startswith("/original.git"):
            return 301, {"Location": handler.path.replace("/original.git", "/renamed.git", 1)}
        return None

    with _serve(_handler(tmp_path, seen, "origin", moved)) as origin:
        url = f"http://127.0.0.1:{origin.server_port}/original.git"
        result = git_remote_refs(url, env=_managed_env(kind), timeout=60)

    assert result.returncode == 0, result.stderr
    assert head in result.stdout
    assert any(path.startswith("/renamed.git") and auth for _n, path, auth in seen), seen
