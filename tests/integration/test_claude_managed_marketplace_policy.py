"""A Claude remote-only marketplace policy is reported, never silent (#6411).

PROMISE: P-OWN-claude-native-plugin-registration, P-INV-I7 -- when Claude Code's
managed settings allow only listed plugin marketplaces (``strictKnownMarketplaces``)
and APM's local directory marketplace is not listed, ``apm install`` and
``apm audit`` name the plugins Claude Code will not load. Exit codes are
unchanged, the managed file is only read, and without such a policy the output
is unchanged (source: the #6411 scope record).
CELL: OP=install,reinstall,audit,audit-ci SRC=local PRIM=plugin(skills) TGT=claude
SCOPE=project,user POLICY=absent|no-key|remote-only|allows-absolute

In process: the managed-settings location table the owner imports
(``MANAGED_ROOTS``) points at a fixture directory under tmp_path, so the real system directory is
never read. The installed-CLI proof against root-owned managed files is the
real-harness strict lane (#5750).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from apm_cli.native_plugins import claude_managed_policy

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration", "P-INV-I7", "P-INV-I8"),
]

_REMOTE_ONLY = {"strictKnownMarketplaces": [{"source": "git", "url": "https://git.example/m.git"}]}
_BLOCKED = "Claude Code will not load kit: its managed settings ("


class _World:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path
        self.home = tmp_path / "home"
        self.home.mkdir()
        for name, value in {
            "HOME": self.home,
            "USERPROFILE": self.home,
            "APM_HOME": self.home / ".apm",
            "APM_CACHE_DIR": tmp_path / "cache",
        }.items():
            monkeypatch.setenv(name, str(value))
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        monkeypatch.setenv("NO_COLOR", "1")
        self.monkeypatch = monkeypatch
        self.policies = tmp_path / "policies"
        self.use(None)
        self.project = tmp_path / "project"
        (self.project / ".claude").mkdir(parents=True)
        self.plugin = tmp_path / "packages" / "kit"
        (self.plugin / ".claude-plugin").mkdir(parents=True)
        (self.plugin / ".claude-plugin/plugin.json").write_text(
            json.dumps({"name": "kit", "version": "1.0.0"}), encoding="utf-8"
        )
        (self.plugin / "skills/alpha").mkdir(parents=True)
        (self.plugin / "skills/alpha/SKILL.md").write_text(
            "---\nname: alpha\ndescription: alpha\n---\nalpha body.\n", encoding="utf-8"
        )
        (self.project / "apm.yml").write_text(
            "name: consumer\nversion: 0.0.1\ntargets: [claude]\ndependencies:\n"
            f"  apm:\n    - {self.plugin.as_posix()}\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(self.project)

    def use(self, payload: dict | None) -> Path:
        """Point the owner's resolver at a fresh managed directory holding *payload*."""
        self.policies.mkdir(exist_ok=True)
        directory = self.policies / str(len(list(self.policies.iterdir())))
        directory.mkdir()
        if payload is not None:
            (directory / "managed-settings.json").write_text(json.dumps(payload), "utf-8")
        # The OS table is the location boundary: every OS points at the fixture.
        roots = tuple((os_name, str(directory)) for os_name in ("macos", "linux", "windows"))
        self.monkeypatch.setattr(claude_managed_policy, "MANAGED_ROOTS", roots)
        return directory

    def run(self, *args: str) -> Any:
        from apm_cli.cli import cli

        return CliRunner().invoke(cli, list(args), catch_exceptions=False)


def _scrub(text: str) -> str:
    return re.sub(r"\d+(\.\d+)?s\b", "<T>", text)


def _seen(result: Any) -> tuple[int, str, str]:
    return result.exit_code, _scrub(result.stdout), _scrub(result.stderr)


def _blocked(stdout: str, stderr: str) -> list[str]:
    return [line for line in (stdout + stderr).splitlines() if _BLOCKED in line]


def _without_report(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if _BLOCKED not in line)


def test_install_and_audit_report_the_block_with_exit_codes_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, monkeypatch)
    managed = world.use(_REMOTE_ONLY)
    before = {p.name: p.read_bytes() for p in managed.iterdir()}

    cold = world.run("install", "--no-policy")
    assert cold.exit_code == 0, cold.stdout + cold.stderr
    (line,) = _blocked(cold.stdout, cold.stderr)
    assert "APM suggests no allowlist entry" in line
    assert "pathPattern" not in line
    real = os.path.realpath(world.project / ".agents" / "plugins")
    assert json.dumps({"source": "directory", "path": real}) in line

    for argv in (("install", "--no-policy"), ("audit",), ("audit", "--ci", "--no-policy")):
        world.use(None)
        want = _seen(world.run(*argv))
        world.use(_REMOTE_ONLY)
        result = world.run(*argv)
        got = _seen(result)
        assert result.exit_code == want[0], argv
        assert len(_blocked(got[1], got[2])) == 1, argv
        assert not _blocked(want[1], want[2]), argv
        assert _without_report(got[1]) == _without_report(want[1]), argv
        assert _without_report(got[2]) == _without_report(want[2]), argv
        if argv[0] == "audit":
            assert _blocked("", got[2]), argv  # audit reports on stderr

    assert {p.name: p.read_bytes() for p in managed.iterdir()} == before  # read only


@pytest.mark.parametrize("policy", ["no-key", "allows-absolute"])
def test_without_a_blocking_allowlist_the_output_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str
) -> None:
    world = _World(tmp_path, monkeypatch)
    world.run("install", "--no-policy")
    real = os.path.realpath(world.project / ".agents" / "plugins")
    payload = (
        {"enabledPlugins": {}}
        if policy == "no-key"
        else {"strictKnownMarketplaces": [{"source": "directory", "path": real}]}
    )
    for argv in (("install", "--no-policy"), ("audit",), ("audit", "--ci", "--no-policy")):
        world.use(None)
        want = world.run(*argv)
        world.use(payload)
        got = world.run(*argv)
        assert got.exit_code == want.exit_code, argv
        assert (_scrub(got.stdout), _scrub(got.stderr)) == (
            _scrub(want.stdout),
            _scrub(want.stderr),
        ), argv


def test_user_scope_reports_the_exact_directory_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _World(tmp_path, monkeypatch)
    world.use(_REMOTE_ONLY)
    argv = ("install", "-g", "--no-policy", "--target", "claude", world.plugin.as_posix())
    entry = json.dumps({"source": "directory", "path": str(world.home / ".agents" / "plugins")})

    for label in ("cold", "warm"):
        result = world.run(*argv)
        assert result.exit_code == 0, (label, result.stdout, result.stderr)
        (line,) = _blocked(result.stdout, result.stderr)
        assert f"your organization must add {entry} to strictKnownMarketplaces." in line
