"""Git credentials are presented only to the dependency's own host.

Every git network call that carries an APM-managed credential (listing,
clone, fetch in a worktree, sparse file fetch) talks only to the dependency's
host: a move to another host is never followed and names both hosts; a move
on the same host (a renamed repository) is followed once with the credential.
The protection does not depend on the credential header's URL scope, and the
happy path makes the same requests and git processes as before.

A credential-free git request is fenced the same way (#6024 D1): a listing that
followed a move to another host would vouch for a commit that host serves, so
it ends in the typed refusal naming both hosts and never contacts the target.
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
from apm_cli.utils.git_credential_origin import (
    GitCredentialOriginError,
    moved_on_credential_origin,
    refusal_in,
    run_moved_once,
    run_origin_moved_once,
)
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


def _at_process_boundary(
    monkeypatch: pytest.MonkeyPatch,
    *,
    env: Callable[[dict[str, str]], dict[str, str]] | None = None,
    git: str | None = None,
    spawned: list[str] | None = None,
) -> None:
    """Test seam at the process boundary: every git child APM starts gets *env(child env)*
    and the executable *git*; network commands are recorded in *spawned*."""
    real = subprocess.Popen

    class Popen(real):  # type: ignore[misc, valid-type]
        def __init__(self, args, *rest, **kwargs):
            argv = [str(part) for part in args] if isinstance(args, (list, tuple)) else args
            if isinstance(argv, list) and argv and "http-backend" not in argv:
                if git is not None and Path(argv[0]).stem == "git":
                    argv[0] = git
                if spawned is not None and {"ls-remote", "clone", "fetch"} & set(argv):
                    spawned.append(argv[0])
                if env is not None and kwargs.get("env") is not None:
                    kwargs["env"] = env(dict(kwargs["env"]))
            super().__init__(argv, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Popen)


@pytest.fixture(params=("scoped", "unscoped"))
def header_scope(request, monkeypatch: pytest.MonkeyPatch) -> str:
    """``unscoped`` strips the credential header's URL scope from every git child's env."""
    if request.param == "unscoped":
        _at_process_boundary(monkeypatch, env=_unscoped)
    return request.param


def _network_env(url: str, env: dict[str, str], **kwargs) -> dict[str, str]:
    return git_env_module.git_network_env(url, env, **kwargs)


def _run(operation: str, url: str, env: dict[str, str], tmp_path: Path):
    """Run *operation* against *url* with the managed *env*; the git outcome."""
    if operation == "ls-remote":
        result = git_remote_refs(url, env=env, timeout=60)
        return result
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
        return result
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
        return result
    from apm_cli.deps.git_file_transport import GitFileTransportError, GitSparseFileTransport

    dep_ref = DependencyReference(repo_url="team/rules", host="127.0.0.1")
    transport = GitSparseFileTransport(
        dep_ref, "main", build_repo_url_fn=lambda *_a, **_k: url, git_env=env
    )
    try:
        transport.fetch_file(_FILE)
        return subprocess.CompletedProcess(operation, 0, "", "")
    except GitFileTransportError as exc:
        return subprocess.CompletedProcess(operation, 128, "", str(exc))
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
            result = _run(operation, url, _managed_env(kind), tmp_path)

    assert any(name == "origin" and auth for name, _path, auth in seen), seen
    assert [path for name, path, auth in seen if name == "other" and auth] == []
    assert result.returncode != 0
    assert "[x]" in result.stderr and f"localhost:{other.server_port}" in result.stderr
    assert _TOKEN not in result.stderr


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
        result = _run(operation, url, _managed_env(kind), tmp_path)

    assert result.returncode == 0, result.stderr
    assert any(path.startswith("/renamed.git") and auth for _n, path, auth in seen), seen


def _without_redirect_setting(env: dict[str, str]) -> dict[str, str]:
    """The env as it was before credentialed git stopped following moves."""
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    kept = [
        (env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"])
        for i in range(count)
        if not env[f"GIT_CONFIG_KEY_{i}"].lower().endswith(".followredirects")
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
    for variant in ("before", "after"):
        seen: Seen = []
        spawned: list[str] = []
        with monkeypatch.context() as boundary:
            _at_process_boundary(
                boundary,
                env=_without_redirect_setting if variant == "before" else None,
                spawned=spawned,
            )
            with _serve(_server(tmp_path, seen, "origin", lambda _h: None)) as origin:
                url = f"http://127.0.0.1:{origin.server_port}/rules.git"
                result = _run(operation, url, _managed_env(kind), tmp_path / variant)
        assert result.returncode == 0, result.stderr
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
        _at_process_boundary(monkeypatch, git=str(shim.root / "git"))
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
        _at_process_boundary(monkeypatch, git=str(shim.root / "git"))
        result = git_remote_refs("https://github.com/acme/rules.git", env=_managed_env("github"))

    assert result.returncode == 0, result.stderr
    assert any(p.startswith("/acme/rules-renamed.git") and auth for _n, p, auth in seen), seen


def _follow_redirects_config(source: str, url: str, root: Path, monkeypatch) -> None:
    """The user's own git config turns ``followRedirects`` on for *url* via *source*."""
    section = f'[http "{url}"]\n\tfollowRedirects = true\n'
    if source == "env":
        monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
        monkeypatch.setenv("GIT_CONFIG_KEY_0", f"http.{url}.followRedirects")
        monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
        return
    config = root / "user.gitconfig"
    if source == "include":
        (root / "included.gitconfig").write_text(section, encoding="utf-8")
        section = f"[include]\n\tpath = {(root / 'included.gitconfig').as_posix()}\n"
    config.write_text(section, encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))


@pytest.mark.parametrize("source", ("none", "global", "env", "user-in-url"))
@pytest.mark.parametrize("status", (301, 302))
@pytest.mark.parametrize("operation", _OPERATIONS)
def test_a_credential_free_git_request_never_follows_a_move_to_another_host(
    tmp_path: Path, operation: str, status: int, source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6024 D1: without any credential, a move to another host is refused by name,
    even when the user's config turns ``followRedirects`` on; the target host is
    never contacted and no clone is written."""
    _publish(tmp_path, "rules.git")
    seen: Seen = []
    with _serve(_server(tmp_path, seen, "other", lambda _h: None)) as other:
        other_base = f"http://localhost:{other.server_port}"
        away = _server(
            tmp_path, seen, "origin", lambda h: (status, {"Location": other_base + h.path})
        )
        with _serve(away) as origin:
            url = f"http://127.0.0.1:{origin.server_port}/rules.git"
            if source == "user-in-url":
                # A user name makes the user's entry more specific than APM's pin
                # (a credential-free scope): only dropping the inherited entry fences it.
                url = f"http://git@127.0.0.1:{origin.server_port}/rules.git"
                monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
                monkeypatch.setenv("GIT_CONFIG_KEY_0", f"http.{url}.followRedirects")
                monkeypatch.setenv("GIT_CONFIG_VALUE_0", "true")
            elif source != "none":
                _follow_redirects_config(source, url, tmp_path, monkeypatch)
            result = _run(operation, url, dict(os.environ), tmp_path)

    assert any(name == "origin" for name, _path, _auth in seen), seen
    assert [path for name, path, _auth in seen if name == "other"] == []
    assert not any(auth for _name, _path, auth in seen), seen
    assert result.returncode != 0
    assert refusal_in(" ".join(result.stderr.split())) == (
        f"[x] 127.0.0.1:{origin.server_port}/rules: 127.0.0.1:{origin.server_port} "
        f"redirected to localhost:{other.server_port}; not following. Pin the final URL."
    ), result.stderr
    assert not (tmp_path / "clone").exists()


def test_a_credential_free_move_to_another_host_raises_the_typed_refusal(tmp_path: Path) -> None:
    """#6024 D1: the owner raises ``GitCredentialOriginError`` for a credential-free move."""
    seen: Seen = []
    with _serve(_server(tmp_path, seen, "other", lambda _h: None)) as other:
        target = f"http://localhost:{other.server_port}"
        away = _server(tmp_path, seen, "origin", lambda h: (301, {"Location": target + h.path}))
        with _serve(away) as origin:
            url = f"http://127.0.0.1:{origin.server_port}/rules.git"
            listed = git_env_module._git_remote_refs_once(url, env=dict(os.environ), timeout=60)
            assert listed.returncode != 0
            with pytest.raises(GitCredentialOriginError) as refused:
                moved_on_credential_origin(
                    url, listed.stderr, lambda moved: _network_env(moved, dict(os.environ))
                )

    assert f"localhost:{other.server_port}; not following. Pin the final URL." in str(refused.value)
    assert [path for name, path, _auth in seen if name == "other"] == []


@pytest.mark.parametrize("operation", _OPERATIONS)
def test_a_credential_free_git_request_follows_a_same_host_move_once(
    tmp_path: Path, operation: str
) -> None:
    """#6024 D1: a renamed repository on the same host still resolves without a
    credential, once, at its new location."""
    _publish(tmp_path, "renamed.git")
    seen: Seen = []

    def moved(handler):
        if handler.path.startswith("/original.git"):
            return 301, {"Location": handler.path.replace("/original.git", "/renamed.git", 1)}
        return None

    with _serve(_server(tmp_path, seen, "origin", moved)) as origin:
        url = f"http://127.0.0.1:{origin.server_port}/original.git"
        result = _run(operation, url, dict(os.environ), tmp_path)

    assert result.returncode == 0, result.stderr
    assert any(path.startswith("/renamed.git") for _name, path, _auth in seen), seen
    assert not any(auth for _name, _path, auth in seen), seen


@pytest.mark.parametrize("source", ("global", "include", "env"))
@pytest.mark.parametrize("operation", ("ls-remote", "clone"))
@pytest.mark.parametrize("kind", ("github", "gitlab"))
def test_user_follow_redirects_config_cannot_carry_the_credential_to_another_host(
    tmp_path: Path, kind: str, operation: str, source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``http.<dependency URL>.followRedirects=true`` in the user's config does not
    re-enable following a move to another host with the credential."""
    _publish(tmp_path, "rules.git")
    seen: Seen = []
    with _serve(_server(tmp_path, seen, "other", lambda _h: None)) as other:
        other_base = f"http://localhost:{other.server_port}"
        away = _server(tmp_path, seen, "origin", lambda h: (302, {"Location": other_base + h.path}))
        with _serve(away) as origin:
            url = f"http://127.0.0.1:{origin.server_port}/rules.git"
            _follow_redirects_config(source, url, tmp_path, monkeypatch)
            result = _run(operation, url, _managed_env(kind), tmp_path)

    assert [path for name, path, auth in seen if name == "other" and auth] == []
    assert result.returncode != 0
    assert f"[x] 127.0.0.1:{origin.server_port}/rules: " in result.stderr
    assert f"localhost:{other.server_port}" in result.stderr


def _advance(root: Path, name: str) -> str:
    """Push one more commit to the published bare *name*; returns its SHA."""
    env = _plain_env()
    work = root / "work"
    more = work / "rules" / "b.instructions.md"
    more.write_text((more.read_text(encoding="ascii") if more.exists() else "") + "more\n")
    ident = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([_GIT, "-C", str(work), "add", "."], check=True, env=env)
    subprocess.run([_GIT, "-C", str(work), *ident, "commit", "-q", "-m", "v2"], check=True, env=env)
    subprocess.run(
        [_GIT, "-C", str(work), "push", "-q", str(root / name), "HEAD:main"], check=True, env=env
    )
    return (
        subprocess.run(
            [_GIT, "-C", str(work), "rev-parse", "HEAD"], check=True, env=env, capture_output=True
        )
        .stdout.decode()
        .strip()
    )


def _renamed_route(kind: str) -> Callable:
    expected = _authorization(kind)

    def moved(handler):
        if handler.headers.get("Authorization") != expected:
            return 401, {"WWW-Authenticate": 'Basic realm="private"'}
        if handler.path.startswith("/original.git"):
            return 301, {"Location": handler.path.replace("/original.git", "/renamed.git", 1)}
        return None

    return moved


def _git_out(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([_GIT, *args], capture_output=True, text=True, env=_plain_env())


def _publish_filterable(root: Path) -> str:
    """``renamed.git`` served with partial-clone filters on (blobs arrive on demand)."""
    sha = _publish(root, "renamed.git")
    allow = ("--git-dir", str(root / "renamed.git"), "config", "uploadpack.allowFilter", "true")
    assert _git_out(*allow).returncode == 0
    return sha


@pytest.mark.parametrize("partial", (False, True), ids=("full", "partial"))
def test_a_moved_cached_clone_stays_trusted_and_later_fetches_use_the_moved_url(
    tmp_path: Path, partial: bool
) -> None:
    """A cached clone of a repository moved on its own host keeps its shard origin (so a
    later run trusts it) and that run fetches a new commit at the moved URL directly."""
    from apm_cli.cache.git_cache import GitCache
    from apm_cli.cache.url_normalize import cache_shard_key

    first_sha = _publish_filterable(tmp_path)
    seen: Seen = []
    with _serve(_server(tmp_path, seen, "origin", _renamed_route("github"))) as origin:
        url = f"http://127.0.0.1:{origin.server_port}/original.git"
        shard, env = cache_shard_key(url), _managed_env("github")
        bare = GitCache(tmp_path / "cache")._ensure_bare_repo(
            url, shard, first_sha, env=env, partial=partial
        )
        second_sha = _advance(tmp_path, "renamed.git")
        seen.clear()
        GitCache(tmp_path / "cache")._ensure_bare_repo(
            url, shard, second_sha, env=env, partial=partial
        )

    assert _git_out("--git-dir", str(bare), "config", "remote.origin.url").stdout.strip() == url
    assert _git_out("--git-dir", str(bare), "cat-file", "-e", second_sha).returncode == 0
    assert seen, "the later run fetched nothing"
    assert [path for _n, path, _a in seen if not path.startswith("/renamed.git")] == []


def test_a_partial_checkout_of_a_moved_repository_fetches_its_files_at_the_moved_url(
    tmp_path: Path,
) -> None:
    """A sparse (promisor) checkout of a moved repository fetches its file contents from
    the moved URL with the credential, and a later run reuses that checkout."""
    from apm_cli.cache.git_cache import GitCache

    _publish_filterable(tmp_path)
    seen: Seen = []
    with _serve(_server(tmp_path, seen, "origin", _renamed_route("github"))) as origin:
        url = f"http://127.0.0.1:{origin.server_port}/original.git"
        env = _managed_env("github")
        checkout = GitCache(tmp_path / "cache", refresh=True).get_checkout(
            url, "main", env=env, sparse_paths=["rules"]
        )
        content = (checkout / _FILE).read_text(encoding="ascii")
        again = GitCache(tmp_path / "cache")._checkout_trusted(checkout)

    assert content == "# rules\n"
    assert any(p.startswith("/renamed.git") and auth for _n, p, auth in seen), seen
    assert again


def test_a_move_found_by_a_later_fetch_is_kept_for_the_next_run(tmp_path: Path) -> None:
    """A repository that moves on its own host after it was cached: the fetch that finds
    the move records it, and the run after that fetches at the moved URL directly."""
    from apm_cli.cache.git_cache import GitCache
    from apm_cli.cache.url_normalize import cache_shard_key

    first_sha = _publish(tmp_path, "original.git")
    seen: Seen = []
    expected, state = _authorization("github"), {"moved": False}

    def route(handler):
        if handler.headers.get("Authorization") != expected:
            return 401, {"WWW-Authenticate": 'Basic realm="private"'}
        if state["moved"] and handler.path.startswith("/original.git"):
            return 301, {"Location": handler.path.replace("/original.git", "/renamed.git", 1)}
        return None

    with _serve(_server(tmp_path, seen, "origin", route)) as origin:
        url = f"http://127.0.0.1:{origin.server_port}/original.git"
        shard, env = cache_shard_key(url), _managed_env("github")
        GitCache(tmp_path / "cache")._ensure_bare_repo(url, shard, first_sha, env=env)
        (tmp_path / "original.git").rename(tmp_path / "renamed.git")
        state["moved"] = True
        moved_sha = _advance(tmp_path, "renamed.git")
        GitCache(tmp_path / "cache")._ensure_bare_repo(url, shard, moved_sha, env=env)
        third_sha = _advance(tmp_path, "renamed.git")
        seen.clear()
        bare = GitCache(tmp_path / "cache")._ensure_bare_repo(url, shard, third_sha, env=env)

    assert _git_out("--git-dir", str(bare), "cat-file", "-e", third_sha).returncode == 0
    assert seen, "the last run fetched nothing"
    assert [path for _n, path, _a in seen if not path.startswith("/renamed.git")] == []


def test_a_same_host_move_under_a_partial_path_rewrite_is_retried_at_its_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git reaches ``https://github.com/acme/alias.git`` at ``<server>/real.git``; the
    server moves ``real.git`` to ``real-new.git``. The one retry goes to ``real-new.git``,
    the move's target, never to ``acme/alias-new``, which reaches another repository."""
    from tests.utils.git_credential_shim import GitCredentialShimFactory

    _publish(tmp_path, "real-new.git")
    seen: Seen = []
    expected = _authorization("github")

    def moved(handler):
        if handler.headers.get("Authorization") != expected:
            return 401, {"WWW-Authenticate": 'Basic realm="private"'}
        if handler.path.startswith("/real.git"):
            return 301, {"Location": handler.path.replace("/real.git", "/real-new.git", 1)}
        return None

    with _serve(_server(tmp_path, seen, "origin", moved)) as origin:
        base = f"http://127.0.0.1:{origin.server_port}"
        shim = GitCredentialShimFactory(tmp_path / "shim").create(
            base_env=dict(os.environ),
            real_git=Path(_GIT),
            remote_map={"acme/alias": f"{base}/real.git", "acme/alias-new": f"{base}/other.git"},
        )
        for name, value in shim.environment.items():
            monkeypatch.setenv(name, value)
        _at_process_boundary(monkeypatch, git=str(shim.root / "git"))
        result = git_remote_refs("https://github.com/acme/alias.git", env=_managed_env("github"))

    assert result.returncode == 0, result.stderr
    assert any(p.startswith("/real-new.git") and auth for _n, p, auth in seen), seen
    assert [path for _n, path, _a in seen if path.startswith("/other.git")] == []


def test_a_move_record_never_writes_through_a_file_shared_by_hard_link(tmp_path: Path) -> None:
    """The cache's move record is written only to a file of its own: a hard link to
    another file at the record's path leaves that file's bytes unchanged."""
    from apm_cli.cache.git_cache import _MOVED_ORIGIN_FILE, GitCache

    cache = GitCache(tmp_path / "cache")
    user_file = tmp_path / "notes.txt"
    user_file.write_bytes(b"user content, not the cache's\n")
    shared, own = tmp_path / "shared.git", tmp_path / "own.git"
    shared.mkdir()
    own.mkdir()
    os.link(user_file, shared / _MOVED_ORIGIN_FILE)
    original, moved = "https://example.test/a.git", "https://example.test/b.git"

    cache._record_move(shared, original, moved)
    cache._record_move(own, original, moved)

    assert user_file.read_bytes() == b"user content, not the cache's\n"
    assert (shared / _MOVED_ORIGIN_FILE).read_bytes() == user_file.read_bytes()
    assert (own / _MOVED_ORIGIN_FILE).read_text(encoding="utf-8") == f"{original}\n{moved}"
