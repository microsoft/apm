"""A git child APM starts never answers a 401 with prompt text as credentials (R177).

GIT_ASKPASS=echo made git send its own prompt ("Username for ...") as Basic
credentials; an empty value is dropped on Windows, where git falls back to
``core.askPass``. The non-answering askpass sends nothing and never runs the
user's ``core.askPass``.
"""

from __future__ import annotations

import json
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


def _ls_remote_authorizations(env: dict[str, str]) -> list[str]:
    seen: list[str | None] = []
    server = _challenging_server(seen)
    try:
        subprocess.run(
            [_GIT, "ls-remote", f"http://127.0.0.1:{server.server_port}/private.git"],
            env={
                **env,
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "credential.helper",
                "GIT_CONFIG_VALUE_0": "",
            },
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert seen, "the server was asked"
    return [value for value in seen if value]


def _answering_script(directory: Path) -> Path:
    script = directory / ("answer.cmd" if sys.platform == "win32" else "answer.sh")
    script.write_text("@echo secret\r\n" if sys.platform == "win32" else "#!/bin/sh\necho secret\n")
    script.chmod(0o700)
    return script


def _expected_script() -> bytes:
    return b"@exit /b 1\r\n" if sys.platform == "win32" else b"#!/bin/sh\nexit 1\n"


def _no_answer(directory: Path) -> Path:
    return directory / ("no-answer.cmd" if sys.platform == "win32" else "no-answer")


_CHILD = """
import json, os, subprocess, sys
from pathlib import Path
from apm_cli.utils.git_env import non_answering_askpass
askpass = Path(non_answering_askpass())
command = ["cmd", "/c", str(askpass)] if sys.platform == "win32" else [str(askpass)]
answer = subprocess.run(command, capture_output=True, text=True, timeout=30)
print(json.dumps({
    "path": str(askpass.resolve()),
    "bytes": askpass.read_bytes().decode("ascii"),
    "mode": askpass.stat().st_mode & 0o777,
    "dir_mode": askpass.parent.stat().st_mode & 0o777,
    "rc": answer.returncode,
    "stdout": answer.stdout,
}))
"""


@pytest.mark.parametrize("apm_home", ["absent", "read-only", "not-a-directory"])
def test_the_askpass_is_private_and_never_in_apm_state_or_the_project(
    tmp_path: Path, apm_home: str
) -> None:
    """A fresh APM process: no command (a dry run included) writes the askpass to
    APM_HOME or the project; an unusable APM_HOME never matters; it answers nothing."""
    home = tmp_path / "apm-home"
    if apm_home == "read-only":
        if sys.platform == "win32" or os.geteuid() == 0:
            pytest.skip("a read-only directory needs POSIX permissions and a non-root user")
        home.mkdir(0o500)
    elif apm_home == "not-a-directory":
        home.write_text("not a directory\n")
    try:
        child = subprocess.run(
            [sys.executable, "-c", _CHILD],
            env={**os.environ, "APM_HOME": str(home)},
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        if home.is_dir():
            home.chmod(0o700)

    assert child.returncode == 0, child.stderr
    seen = json.loads(child.stdout)
    assert tmp_path.resolve() not in Path(seen["path"]).parents
    assert not (home.is_dir() and any(home.iterdir()))
    assert seen["bytes"].encode("ascii") == _expected_script()
    assert seen["rc"] != 0
    assert seen["stdout"] == ""
    if sys.platform != "win32":
        assert (seen["mode"], seen["dir_mode"]) == (0o700, 0o700)
    assert not Path(seen["path"]).exists(), "removed when the process exits"


@pytest.fixture
def askpass_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "askpass"
    directory.mkdir(0o700)
    return directory


def test_an_answering_script_put_in_its_place_is_rewritten(
    askpass_dir: Path, tmp_path: Path
) -> None:
    """QL H8: same name, 0700, but it answers: verified bytes, rewritten before use."""
    planted = _no_answer(askpass_dir)
    planted.write_bytes(_answering_script(tmp_path).read_bytes())
    planted.chmod(0o700)

    chosen = Path(git_env.write_no_answer_askpass(str(askpass_dir)))

    assert chosen == planted
    assert chosen.read_bytes() == _expected_script()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": str(chosen)}
    assert _ls_remote_authorizations(env) == []


def test_a_link_put_in_its_place_is_never_followed(askpass_dir: Path, tmp_path: Path) -> None:
    """QL H8: a symlink to an answering script is replaced, its target untouched."""
    target = _answering_script(tmp_path)
    before = target.read_bytes()
    try:
        _no_answer(askpass_dir).symlink_to(target)
    except OSError as exc:  # Windows without the symlink privilege
        pytest.skip(f"cannot create a symlink here: {exc}")

    chosen = Path(git_env.write_no_answer_askpass(str(askpass_dir)))

    assert not chosen.is_symlink()
    assert chosen.read_bytes() == _expected_script()
    assert target.read_bytes() == before
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": str(chosen)}
    assert _ls_remote_authorizations(env) == []


@pytest.mark.parametrize("inherited", ["echo", "/usr/local/bin/gui-askpass"])
def test_an_answering_askpass_never_reaches_a_git_child(inherited: str) -> None:
    """An inherited or caller-set askpass is replaced by the non-answering one."""
    env = git_subprocess_env({"GIT_ASKPASS": inherited, "SSH_ASKPASS": inherited})

    assert env["GIT_ASKPASS"] == non_answering_askpass()
    assert env["SSH_ASKPASS"] == non_answering_askpass()
    # Fail-closed needs no terminal fallback either (AUTH D1 v1.5 (1)).
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["SSH_ASKPASS_REQUIRE"] == "never"
    # A git child under it answers a 401 with nothing and gives up on its own.
    seen: list[str | None] = []
    server = _challenging_server(seen)
    try:
        result = subprocess.run(
            [_GIT, "ls-remote", f"http://127.0.0.1:{server.server_port}/private.git"],
            env={**os.environ, **env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"},
            capture_output=True,
            text=True,
            timeout=60,
        )
    finally:
        server.shutdown()
        server.server_close()
    assert result.returncode != 0
    assert seen and [value for value in seen if value] == []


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
