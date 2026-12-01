"""An invalid GITHUB_HOST fails closed before any host contact (#5585)."""

from __future__ import annotations

import os
import shutil
import urllib.parse
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-config.host_env_normalised_once"),
]

_TOKEN = "tok-sentinel-5585"
_SECRET = "pw-sentinel-5585"

# Record every name lookup the CLI attempts; the isolated guard still denies it.
_NETWORK_LOG = """
_guarded_lookup = socket.getaddrinfo

def _logged_lookup(host, *args, **kwargs):
    with open(os.environ["HOST_ENV_NET_LOG"], "a", encoding="utf-8") as log:
        log.write(f"{host}\\n")
    return _guarded_lookup(host, *args, **kwargs)

socket.getaddrinfo = _logged_lookup
"""


def _world(tmp_path: Path, github_host: str) -> tuple[IsolatedApmEnvironment, dict[str, str]]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    guard = isolated.root / "network_guard" / "sitecustomize.py"
    guard.write_text(guard.read_text(encoding="utf-8") + _NETWORK_LOG, encoding="utf-8")
    spy = isolated.root / "spy-bin"
    spy.mkdir()
    real_git = shutil.which("git") or "/usr/bin/git"
    (spy / "git").write_text(
        f'#!/bin/sh\necho "$@" >> "{isolated.root}/git.log"\nexec "{real_git}" "$@"\n',
        encoding="utf-8",
    )
    (spy / "git").chmod(0o755)
    (isolated.work_root / "apm.yml").write_text("name: p\nversion: 0.0.1\n", encoding="utf-8")
    env = isolated.subprocess_env()
    env.update(
        APM_E2E_TESTS="1",
        COLUMNS="240",
        GITHUB_HOST=github_host,
        GITHUB_APM_PAT=_TOKEN,
        HOST_ENV_NET_LOG=str(isolated.root / "net.log"),
        PATH=f"{spy}{os.pathsep}{env.get('PATH', '')}",
    )
    return isolated, env


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def _url_hosts(call: str) -> set[str]:
    """Hostnames of the URL arguments of one recorded git command line."""
    return {
        urllib.parse.urlsplit(arg).hostname or ""
        for arg in call.split()
        if urllib.parse.urlsplit(arg).scheme
    }


def _roots(isolated: IsolatedApmEnvironment) -> dict[str, Path]:
    return {"project": isolated.work_root, "home": isolated.home, "cache": isolated.cache_root}


@pytest.mark.parametrize(
    "github_host",
    [f"https://user:{_SECRET}@ghes.example.com", "ghes.example.com/path", "ftp://ghes.example.com"],
)
def test_install_with_invalid_github_host_contacts_no_host(
    tmp_path: Path, apm_engine_command: tuple[str, ...], github_host: str
) -> None:
    isolated, env = _world(tmp_path, github_host)
    roots = _roots(isolated)
    before = ArtifactSnapshotSet.capture(roots)

    result = ApmLifecycleRunner(apm_engine_command).run(
        ("install", "acme/pkg"),
        scenario_id="install-invalid-github-host",
        cwd=isolated.work_root,
        env=env,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "[x] GITHUB_HOST takes a host name" in output
    assert "Traceback" not in output
    assert _SECRET not in output
    assert _TOKEN not in output
    assert output.isascii()
    assert _read(isolated.root / "net.log") == ""
    git_calls = _read(isolated.root / "git.log").splitlines()
    assert not [
        call for call in git_calls if call.split()[:1] in (["ls-remote"], ["clone"], ["fetch"])
    ]
    assert not [call for call in git_calls if _url_hosts(call) - {""}]
    assert not [call for call in git_calls if _TOKEN in call]
    # Refused before the lifecycle locks: home, project and cache are untouched.
    assert ArtifactSnapshotSet.capture(roots) == before


def test_version_runs_with_invalid_github_host(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    isolated, env = _world(tmp_path, f"https://user:{_SECRET}@ghes.example.com")
    roots = _roots(isolated)
    before = ArtifactSnapshotSet.capture(roots)

    result = ApmLifecycleRunner(apm_engine_command).run(
        ("--version",),
        scenario_id="version-invalid-github-host",
        cwd=isolated.work_root,
        env=env,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "version" in result.stdout
    assert ArtifactSnapshotSet.capture(roots) == before


@pytest.mark.parametrize(
    "github_url",
    [
        "//github.com",
        "///github.com",
        "\\\\github.com",
        "user:secret@ghes.example.com",
        "https://user:secret@ghes.example.com:badport",
        "user:p@ss@ghes.example.com",
    ],
)
def test_self_update_refuses_a_github_url_without_an_http_authority(
    tmp_path: Path, apm_engine_command: tuple[str, ...], github_url: str
) -> None:
    """R119: a GITHUB_URL with no http(s) authority is refused, named, before any request."""
    isolated, env = _world(tmp_path, "github.com")
    env["GITHUB_URL"] = github_url
    roots = _roots(isolated)
    before = ArtifactSnapshotSet.capture(roots)

    result = ApmLifecycleRunner(apm_engine_command).run(
        ("self-update", "--check"),
        scenario_id="self-update-invalid-github-url",
        cwd=isolated.work_root,
        env=env,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "[x] GITHUB_URL takes an http(s) URL such as https://github.example.com" in output
    assert "secret" not in output
    assert "p@ss" not in output
    assert "Traceback" not in output
    assert _read(isolated.root / "net.log") == ""
    assert not [call for call in _read(isolated.root / "git.log").splitlines() if _url_hosts(call)]
    assert ArtifactSnapshotSet.capture(roots) == before
