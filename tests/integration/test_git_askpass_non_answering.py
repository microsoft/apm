"""A git child APM starts never answers a 401 with prompt text as credentials (R177).

GIT_ASKPASS=echo made git send its own prompt ("Username for ...") as Basic
credentials; an empty value is dropped on Windows, where git falls back to
``core.askPass``. The non-answering askpass sends nothing and never runs the
user's ``core.askPass``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome
from apm_cli.utils import git_env
from apm_cli.utils.git_env import (
    git_subprocess_env,
    non_answering_askpass,
    offline_git_env,
    set_non_answering_prompts,
)

_GIT = shutil.which("git")

pytestmark = [
    pytest.mark.component,
    pytest.mark.windows_compat,
    pytest.mark.promise("P-LAW-auth.credentials_isolated"),
    pytest.mark.skipif(_GIT is None, reason="git is required"),
]


def _challenging_server(seen: list[str | None]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            """Quiet."""

        def do_GET(self) -> None:
            seen.append(self.headers.get("Authorization"))
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="private"')
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_a_401_is_never_answered_and_core_askpass_never_runs(tmp_path: Path) -> None:
    marker = tmp_path / "askpass-ran"
    script = tmp_path / ("askpass.cmd" if sys.platform == "win32" else "askpass.sh")
    if sys.platform == "win32":
        script.write_text(f'@echo off\r\ntype nul > "{marker}"\r\necho secret\r\n')
    else:
        script.write_text(f"#!/bin/sh\ntouch '{marker}'\necho secret\n")
        script.chmod(0o755)
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "core.askPass",
        "GIT_CONFIG_VALUE_0": str(script),
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": "",
    }
    set_non_answering_prompts(env)
    seen: list[str | None] = []
    server = _challenging_server(seen)
    try:
        result = subprocess.run(
            [_GIT, "ls-remote", f"http://127.0.0.1:{server.server_port}/private.git"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode != 0
    assert seen, "the server was asked"
    assert [value for value in seen if value] == []
    assert not marker.exists()
    # P1: git gives up on its own; P3: the classifier owner reads that as a challenge.
    assert "could not read Username" in result.stderr
    assert "terminal prompts disabled" in result.stderr
    outcome = classify_auth_outcome(host_kind="generic", error=result.stderr)
    assert outcome.kind is AuthOutcomeKind.AUTH_REQUIRED


def test_the_askpass_prints_nothing_and_fails() -> None:
    """Asked for a username, the askpass answers nothing and exits non-zero."""
    askpass = non_answering_askpass()
    command = ["cmd", "/c", askpass] if sys.platform == "win32" else [askpass]

    result = subprocess.run(
        [*command, "Username for 'https://github.com': "],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode != 0
    assert result.stdout == ""


def test_the_askpass_lives_in_apm_state_and_is_rewritten_when_tampered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The script sits in APM_HOME/askpass (never the project); a script that stops
    being private, or goes missing, is replaced by a fresh one."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(git_env, "_NO_ANSWER_ASKPASS", None)

    askpass = Path(non_answering_askpass())

    assert askpass.parent == tmp_path / "apm-home" / "askpass"
    if sys.platform != "win32":
        assert askpass.parent.stat().st_mode & 0o777 == 0o700
        assert askpass.stat().st_mode & 0o777 == 0o700
        askpass.write_text("#!/bin/sh\necho secret\n")
        askpass.chmod(0o777)
        assert Path(non_answering_askpass()).read_text() == "#!/bin/sh\nexit 1\n"
        assert askpass.stat().st_mode & 0o777 == 0o700
    askpass.unlink()
    assert Path(non_answering_askpass()).is_file()


@pytest.mark.parametrize("inherited", ["echo", "/usr/local/bin/gui-askpass"])
def test_an_answering_askpass_never_reaches_a_git_child(inherited: str) -> None:
    """An inherited or caller-set askpass is replaced by the non-answering one."""
    env = git_subprocess_env({"GIT_ASKPASS": inherited, "SSH_ASKPASS": inherited})

    assert env["GIT_ASKPASS"] == non_answering_askpass()
    assert env["SSH_ASKPASS"] == non_answering_askpass()


def test_a_local_git_child_never_fetches_from_a_promisor(tmp_path: Path) -> None:
    """R185f(c): a presence check in a partial bare whose promisor answers 401 makes no
    request and sends no credential."""
    seen: list[str | None] = []
    server = _challenging_server(seen)
    bare = tmp_path / "partial.git"
    plain = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    try:
        subprocess.run([_GIT, "init", "-q", "--bare", str(bare)], check=True, env=plain)
        for key, value in (
            ("core.repositoryformatversion", "1"),
            ("remote.origin.url", f"http://127.0.0.1:{server.server_port}/private.git"),
            ("remote.origin.promisor", "true"),
            ("remote.origin.partialclonefilter", "blob:none"),
            ("extensions.partialclone", "origin"),
        ):
            subprocess.run(
                [_GIT, "--git-dir", str(bare), "config", key, value], check=True, env=plain
            )
        result = subprocess.run(
            [_GIT, "--git-dir", str(bare), "cat-file", "-t", "a" * 40],
            env={**offline_git_env(), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode != 0
    assert seen == []


def test_a_caller_and_a_user_askpass_are_both_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller's GIT_ASKPASS=echo and a user's own askpass in the environment are both
    replaced: against a 401, the user's askpass never runs and no Authorization is sent."""
    marker = tmp_path / "user-askpass-ran"
    script = tmp_path / ("user-askpass.cmd" if sys.platform == "win32" else "user-askpass.sh")
    if sys.platform == "win32":
        script.write_text(f'@echo off\r\ntype nul > "{marker}"\r\necho secret\r\n')
    else:
        script.write_text(f"#!/bin/sh\ntouch '{marker}'\necho secret\n")
        script.chmod(0o755)
    monkeypatch.setenv("GIT_ASKPASS", str(script))
    monkeypatch.setenv("SSH_ASKPASS", str(script))

    caller_env = git_subprocess_env({"GIT_ASKPASS": "echo"})
    user_env = git_subprocess_env()
    assert caller_env["GIT_ASKPASS"] == user_env["GIT_ASKPASS"] == non_answering_askpass()

    env = {
        **user_env,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",
    }
    seen: list[str | None] = []
    server = _challenging_server(seen)
    try:
        result = subprocess.run(
            [_GIT, "ls-remote", f"http://127.0.0.1:{server.server_port}/private.git"],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert result.returncode != 0
    assert seen, "the server was asked"
    assert [value for value in seen if value] == []
    assert not marker.exists()
