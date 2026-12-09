"""#5828 B-1/B-2: git-lfs may ask the user's helper for the origin host only, and
never when APM policy fenced the attempt. Real git, a host-logging helper."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.deps.lfs_hydration import _lfs_endpoint, _lfs_fetch_argv
from apm_cli.utils.git_env import (
    get_git_executable,
    git_network_env,
    git_subprocess_env,
    set_git_authorization_header,
)
from apm_cli.utils.git_env_support import fence_git_credential_helpers, origin_credential_helpers

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-auth.credentials_isolated")]

_ORIGIN = "https://git.example.test:8443/acme/resources.git"


@pytest.fixture
def helper_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "hosts.log"
    helper = tmp_path / "helper.py"
    helper.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if sys.argv[-1] == 'get':\n"
        "    host = next((l[5:].strip() for l in sys.stdin if l.startswith('host=')), '')\n"
        f"    open({str(log)!r}, 'a').write(host + '\\n')\n"
        "    print('username=u')\n"
        "    print('password=sentinel')\n",
        encoding="ascii",
    )
    helper.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(
        f"[credential]\n\thelper =\n\thelper = !{helper.as_posix()}\n", encoding="ascii"
    )
    for name in tuple(os.environ):
        if name.startswith("GIT_") and name != "GIT_EXEC_PATH":
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    return log


def _ask(prepared: dict[str, str], host: str, tmp_path: Path) -> subprocess.CompletedProcess:
    """git credential fill for *host* under exactly the LFS fetch's -c pins."""
    helpers = origin_credential_helpers(prepared, _ORIGIN)
    argv = _lfs_fetch_argv(tmp_path, _ORIGIN, tmp_path / "store", "a.bin", helpers)
    pins = argv[argv.index("-C") + 2 : argv.index("lfs")]
    return subprocess.run(
        [get_git_executable(), *pins, "credential", "fill"],
        input=f"protocol=https\nhost={host}\n\n",
        env=prepared,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _prepared(env: dict[str, str]) -> dict[str, str]:
    return git_network_env(_lfs_endpoint(_ORIGIN), env)


def test_user_helper_answers_the_origin_only(helper_log: Path, tmp_path: Path) -> None:
    prepared = _prepared(git_subprocess_env())

    origin = _ask(prepared, "git.example.test:8443", tmp_path)
    other = _ask(prepared, "localhost:9443", tmp_path)

    assert "password=sentinel" in origin.stdout
    assert "password=sentinel" not in other.stdout
    assert helper_log.read_text().split() == ["git.example.test:8443"]


def _anonymous() -> dict[str, str]:
    return AuthResolver.build_public_github_anonymous_git_env(base_env=dict(os.environ))


def _managed() -> dict[str, str]:
    env = git_subprocess_env()
    set_git_authorization_header(env, "Basic", "bWFuYWdlZDpzZWNyZXQ=")
    return env


def _marker_after_user_helpers() -> dict[str, str]:
    env = git_subprocess_env()
    fence_git_credential_helpers(env)
    index = int(env["GIT_CONFIG_COUNT"])
    env.update(
        {
            "GIT_CONFIG_COUNT": str(index + 1),
            f"GIT_CONFIG_KEY_{index}": "credential.helper",
            f"GIT_CONFIG_VALUE_{index}": "!late-helper",
        }
    )
    return env


def _ado_without_token() -> dict[str, str]:
    return AuthResolver._build_git_env(None, host_kind="ado", base_env=dict(os.environ))


@pytest.mark.parametrize(
    "build",
    (_anonymous, _managed, _marker_after_user_helpers, _ado_without_token),
    ids=("anonymous-throttle", "managed-header", "fence-marker", "ado-no-token"),
)
def test_bc4_policy_fenced_attempt_readmits_no_helper(
    helper_log: Path, tmp_path: Path, build
) -> None:
    raw = build()
    prepared = _prepared(raw)

    # Refused by policy at the owner, before and after git_network_env flattens it.
    assert origin_credential_helpers(raw, _ORIGIN) == []
    assert origin_credential_helpers(prepared, _ORIGIN) == []
    filled = _ask(prepared, "git.example.test:8443", tmp_path)
    assert "password=" not in filled.stdout
    assert not helper_log.exists(), helper_log.read_text()
