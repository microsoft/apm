"""Git credentials are presented only to the dependency's own host.

Every git network call that carries an APM-managed credential (listing,
clone, fetch in a worktree, sparse file fetch) talks only to the dependency's
host: a move to another host is never followed and names both hosts; a move
on the same host (a renamed repository) is followed once with the credential.
The protection does not depend on the credential header's URL scope, and the
happy path makes the same requests and git processes as before.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.models.apm_package import DependencyReference
from apm_cli.utils import git_env as git_env_module
from apm_cli.utils.git_credential_origin import run_moved_once, run_origin_moved_once
from apm_cli.utils.git_env import git_remote_refs

_GIT = shutil.which("git")

pytestmark = [
    pytest.mark.component,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
    pytest.mark.skipif(_GIT is None, reason="git is required"),
]

_TOKEN = "fixture-" + "OriginScopedToken".ljust(32, "0")
_HOST_KINDS = ("github", "ghe_cloud", "ghes", "gitlab", "ado")
_OPERATIONS = ("ls-remote", "clone", "worktree-fetch", "sparse-fetch")
_FILE = "rules/a.instructions.md"

Seen = list[tuple[str, str, bool]]


def _plain_env() -> dict[str, str]:
    return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _publish(root: Path, *names: str) -> str:
    """Bare repositories *names* with one commit holding ``_FILE``; returns its SHA."""
    env = _plain_env()
    work = root / "work"
    subprocess.run([_GIT, "init", "-q", "-b", "main", str(work)], check=True, env=env)
    (work / _FILE).parent.mkdir(parents=True)
    (work / _FILE).write_text("# rules\n", encoding="ascii")
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([_GIT, "-C", str(work), "add", "."], check=True, env=env)
    subprocess.run([_GIT, "-C", str(work), *ident, "commit", "-q", "-m", "v1"], check=True, env=env)
    for name in names:
        subprocess.run([_GIT, "clone", "-q", "--bare", str(work), str(root / name)], check=True)
    return (
        subprocess.run(
            [_GIT, "-C", str(work), "rev-parse", "HEAD"], check=True, env=env, capture_output=True
        )
        .stdout.decode()
        .strip()
    )


def _server(root: Path, seen: Seen, name: str, route: Callable) -> type[BaseHTTPRequestHandler]:
    """Smart-HTTP git server over *root* (``git http-backend``); *route* may answer first."""

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            """Keep test output quiet."""

        def _answer(self) -> None:
            seen.append((name, self.path, self.headers.get("Authorization") is not None))
            routed = route(self)
            if routed is not None:
                status, headers = routed
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            path, _sep, query = self.path.partition("?")
            env = {
                **_plain_env(),
                "GIT_PROJECT_ROOT": str(root),
                "GIT_HTTP_EXPORT_ALL": "1",
                "REQUEST_METHOD": self.command,
                "PATH_INFO": path,
                "QUERY_STRING": query,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
                "REMOTE_ADDR": "127.0.0.1",
            }
            out = subprocess.run(
                [_GIT, "http-backend"], input=body, env=env, capture_output=True
            ).stdout
            head, _sep, payload = out.partition(b"\r\n\r\n")
            status = 200
            headers = []
            for line in head.decode("latin-1").split("\r\n"):
                key, _sep, value = line.partition(": ")
                if key.lower() == "status":
                    status = int(value.split()[0])
                elif key:
                    headers.append((key, value))
            self.send_response(status)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = _answer

    return Handler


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


def _authorization(kind: str) -> str:
    user = {"gitlab": "oauth2", "ado": ""}.get(kind, "x-access-token")
    return "Basic " + base64.b64encode(f"{user}:{_TOKEN}".encode()).decode()


def _unscoped(env: dict[str, str]) -> dict[str, str]:
    """Test seam: the same env with every URL-scoped credential header made global."""
    out = dict(env)
    for key in [k for k in out if k.startswith("GIT_CONFIG_KEY_")]:
        value = out[key].lower()
        if value.startswith("http.") and value.endswith(".extraheader"):
            out[key] = "http.extraheader"
    return out


@pytest.fixture(params=("scoped", "unscoped"))
def header_scope(request, monkeypatch: pytest.MonkeyPatch) -> str:
    """``unscoped`` strips the credential header's URL scope from every network env."""
    if request.param == "unscoped":
        real = git_env_module.git_network_env
        monkeypatch.setattr(
            git_env_module, "git_network_env", lambda *a, **k: _unscoped(real(*a, **k))
        )
    return request.param


def _network_env(url: str, env: dict[str, str], **kwargs) -> dict[str, str]:
    return git_env_module.git_network_env(url, env, **kwargs)


def _run(operation: str, url: str, env: dict[str, str], tmp_path: Path):
    """Run *operation* against *url* with the managed *env*; ``(ok, stderr)``."""
    if operation == "ls-remote":
        result = git_remote_refs(url, env=env, timeout=60)
        return result.returncode == 0, result.stderr
    if operation == "clone":
        target = tmp_path / "clone"

        def _clone(remote_url: str):
            return subprocess.run(
                [_GIT, "clone", "-q", "--depth=1", remote_url, str(target)],
                env=_network_env(remote_url, env),
                capture_output=True,
                text=True,
                timeout=60,
            )

        result = run_moved_once(_clone, url, lambda moved: _network_env(moved, env))
        return result.returncode == 0, result.stderr
    if operation == "worktree-fetch":
        work = tmp_path / "worktree"
        subprocess.run([_GIT, "init", "-q", str(work)], check=True, env=_plain_env())
        subprocess.run(
            [_GIT, "-C", str(work), "remote", "add", "origin", url], check=True, env=_plain_env()
        )
        result = run_origin_moved_once(
            [_GIT, "fetch", "origin", "main", "--depth=1"],
            remote_url=url,
            env=_network_env(url, env, worktree=work),
            cwd=str(work),
            timeout=60,
        )
        return result.returncode == 0, result.stderr
    from apm_cli.deps.git_file_transport import GitFileTransportError, GitSparseFileTransport

    dep_ref = DependencyReference(repo_url="team/rules", host="127.0.0.1")
    transport = GitSparseFileTransport(
        dep_ref, "main", build_repo_url_fn=lambda *_a, **_k: url, git_env=env
    )
    try:
        transport.fetch_file(_FILE)
        return True, ""
    except GitFileTransportError as exc:
        return False, str(exc)
    finally:
        transport.close()


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("kind", _HOST_KINDS)
def test_git_credential_is_presented_only_to_its_configured_host(
    tmp_path: Path, kind: str, operation: str, header_scope: str
) -> None:
    _publish(tmp_path, "rules.git")
    seen: Seen = []
    with _serve(_server(tmp_path, seen, "other", lambda _h: None)) as other:
        other_base = f"http://localhost:{other.server_port}"
        away = _server(tmp_path, seen, "origin", lambda h: (302, {"Location": other_base + h.path}))
        with _serve(away) as origin:
            url = f"http://127.0.0.1:{origin.server_port}/rules.git"
            ok, stderr = _run(operation, url, _managed_env(kind), tmp_path)

    assert any(name == "origin" and auth for name, _path, auth in seen), seen
    assert [path for name, path, auth in seen if name == "other" and auth] == []
    assert not ok
    assert "[x]" in stderr and f"localhost:{other.server_port}" in stderr
    assert _TOKEN not in stderr


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("kind", _HOST_KINDS)
def test_git_credential_still_reaches_its_own_host_after_a_same_host_move(
    tmp_path: Path, kind: str, operation: str
) -> None:
    _publish(tmp_path, "renamed.git")
    seen: Seen = []
    expected = _authorization(kind)

    def moved(handler):
        if handler.headers.get("Authorization") != expected:
            return 401, {"WWW-Authenticate": 'Basic realm="private"'}
        if handler.path.startswith("/original.git"):
            return 301, {"Location": handler.path.replace("/original.git", "/renamed.git", 1)}
        return None

    with _serve(_server(tmp_path, seen, "origin", moved)) as origin:
        url = f"http://127.0.0.1:{origin.server_port}/original.git"
        ok, stderr = _run(operation, url, _managed_env(kind), tmp_path)

    assert ok, stderr
    assert any(path.startswith("/renamed.git") and auth for _n, path, auth in seen), seen


def _without_redirect_setting(env: dict[str, str]) -> dict[str, str]:
    """The env as it was before credentialed git stopped following moves."""
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    kept = [
        (env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
        for i in range(count)
        if env[f"GIT_CONFIG_KEY_{i}"].lower() != "http.followredirects"
    ]
    out = {
        k: v for k, v in env.items() if not k.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
    }
    out["GIT_CONFIG_COUNT"] = str(len(kept))
    for index, (key, value) in enumerate(kept):
        out[f"GIT_CONFIG_KEY_{index}"] = key
        out[f"GIT_CONFIG_VALUE_{index}"] = value
    return out


@pytest.mark.parametrize("operation", ("ls-remote", "clone"))
@pytest.mark.parametrize("kind", ("github", "gitlab"))
def test_happy_path_git_requests_and_processes_are_unchanged(
    tmp_path: Path, kind: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same requests, same git processes as the pre-change config; no extra probe."""
    _publish(tmp_path, "rules.git")
    counts: dict[str, tuple[int, int]] = {}
    real_network_env = git_env_module.git_network_env
    real_run = subprocess.run
    for variant in ("before", "after"):
        seen: Seen = []
        spawned: list[str] = []
        if variant == "before":
            monkeypatch.setattr(
                git_env_module,
                "git_network_env",
                lambda *a, **k: _without_redirect_setting(real_network_env(*a, **k)),
            )
        else:
            monkeypatch.setattr(git_env_module, "git_network_env", real_network_env)

        def counting_run(cmd, *a, _spawned=spawned, **k):
            if any(str(arg) in ("ls-remote", "clone", "fetch") for arg in cmd):
                _spawned.append(str(cmd[0]))
            return real_run(cmd, *a, **k)

        monkeypatch.setattr(subprocess, "run", counting_run)
        with _serve(_server(tmp_path, seen, "origin", lambda _h: None)) as origin:
            url = f"http://127.0.0.1:{origin.server_port}/rules.git"
            ok, stderr = _run(operation, url, _managed_env(kind), tmp_path / variant)
        monkeypatch.setattr(subprocess, "run", real_run)
        assert ok, stderr
        assert all(auth for _n, _p, auth in seen), seen
        counts[variant] = (len(seen), len(spawned))
    assert counts["after"] == counts["before"], counts


def test_git_credential_follows_a_same_host_move_in_the_dependency_url_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dependency names ``https://github.com/acme/old.git``; git's transport reaches a
    local server for it. A move to ``new.git`` on that server is retried once, as
    ``https://github.com/acme/new.git``, with the credential (fails without the retry)."""
    from tests.utils.git_credential_shim import GitCredentialShimFactory

    _publish(tmp_path, "new.git")
    seen: Seen = []
    expected = _authorization("github")

    def moved(handler):
        if handler.headers.get("Authorization") != expected:
            return 401, {"WWW-Authenticate": 'Basic realm="private"'}
        if handler.path.startswith("/old.git"):
            return 301, {"Location": handler.path.replace("/old.git", "/new.git", 1)}
        return None

    with _serve(_server(tmp_path, seen, "origin", moved)) as origin:
        base = f"http://127.0.0.1:{origin.server_port}"
        shim = GitCredentialShimFactory(tmp_path / "shim").create(
            base_env=dict(os.environ),
            real_git=Path(_GIT),
            remote_map={"acme/old": f"{base}/old.git", "acme/new": f"{base}/new.git"},
        )
        for name, value in shim.environment.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(git_env_module, "_git_executable", str(shim.root / "git"))
        result = git_remote_refs("https://github.com/acme/old.git", env=_managed_env("github"))

    assert result.returncode == 0, result.stderr
    assert any(path.startswith("/new.git") and auth for _n, path, auth in seen), seen
    assert [path for _n, path, auth in seen if path.startswith("/new.git") and not auth] == []


def test_git_credential_follows_a_same_host_move_outside_the_url_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git reaches ``https://github.com/acme/rules.git`` at ``<server>/mirror/rules.git``;
    the server moves it to ``<server>/acme/rules-renamed.git``, outside that prefix. The
    move is retried once at that same-host URL, with the credential."""
    from tests.utils.git_credential_shim import GitCredentialShimFactory

    _publish(tmp_path, "acme/rules-renamed.git")
    seen: Seen = []
    expected = _authorization("github")

    def moved(handler):
        if handler.headers.get("Authorization") != expected:
            return 401, {"WWW-Authenticate": 'Basic realm="private"'}
        if handler.path.startswith("/mirror/rules.git"):
            location = handler.path.replace("/mirror/rules.git", "/acme/rules-renamed.git", 1)
            return 301, {"Location": location}
        return None

    with _serve(_server(tmp_path, seen, "origin", moved)) as origin:
        base = f"http://127.0.0.1:{origin.server_port}"
        shim = GitCredentialShimFactory(tmp_path / "shim").create(
            base_env=dict(os.environ),
            real_git=Path(_GIT),
            remote_map={"acme/rules": f"{base}/mirror/rules.git"},
        )
        for name, value in shim.environment.items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(git_env_module, "_git_executable", str(shim.root / "git"))
        result = git_remote_refs("https://github.com/acme/rules.git", env=_managed_env("github"))

    assert result.returncode == 0, result.stderr
    assert any(p.startswith("/acme/rules-renamed.git") and auth for _n, p, auth in seen), seen
