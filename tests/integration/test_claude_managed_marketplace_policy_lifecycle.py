"""APMLifecycle: a Claude remote-only marketplace policy is reported, never silent (#6411).

PROMISE: P-OWN-claude-native-plugin-registration, P-INV-I7 -- when Claude Code's
managed settings allow only listed plugin marketplaces (``strictKnownMarketplaces``)
and APM's local directory marketplace is not listed, ``apm install`` and
``apm audit`` name the plugins Claude Code will not load and what an
organization could allowlist. Exit codes are unchanged, the managed file is
only read, and without such a policy the output is unchanged (source: issue
#6411 scope record; Claude Code managed-settings docs).
CELL: OP=install,reinstall,audit,audit-ci SRC=local PRIM=plugin(skills) TGT=claude
SCOPE=project,user POLICY=absent|no-key|remote-only|allows-absolute

The managed settings directory is a fixture under tmp_path, selected through
APM_CLAUDE_MANAGED_SETTINGS_DIR; the real system directory is never touched.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration", "P-INV-I7", "P-INV-I8"),
]

_REMOTE_ONLY = {"strictKnownMarketplaces": [{"source": "git", "url": "https://git.example/m.git"}]}
_BLOCKED = "[!] Claude Code will not load kit: its managed settings ("


class _World:
    def __init__(self, tmp_path: Path, binary: Path, policy: dict | None) -> None:
        base_env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CONFIG_DIR"}
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=base_env)
        self.managed = tmp_path / "managed"
        self.managed.mkdir()
        if policy is not None:
            (self.managed / "managed-settings.json").write_text(json.dumps(policy), "utf-8")
        self.env = self.isolated.subprocess_env(
            overrides={"NO_COLOR": "1", "APM_CLAUDE_MANAGED_SETTINGS_DIR": str(self.managed)}
        )
        self.runner = ApmLifecycleRunner((str(binary),))
        self.project = self.isolated.work_root / "project"
        (self.project / ".claude").mkdir(parents=True)
        self.plugin = self.isolated.work_root / "packages" / "kit"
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

    def run(self, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=self.project, env=self.env, scenario_id=" ".join(args))

    def managed_state(self) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in self.managed.iterdir()}

    def normalized(self, result: CommandResult) -> tuple[int, str, str]:
        root = str(self.isolated.work_root.parent.parent)

        def scrub(text: str) -> str:
            text = re.sub(r"\d+(\.\d+)?s\b", "<T>", text.replace(root, "<W>"))
            return re.sub(r"apm-p-[0-9a-f]{8}", "apm-p-<H>", text)

        return result.returncode, scrub(result.stdout), scrub(result.stderr)


def _lines(result: CommandResult, prefix: str) -> list[str]:
    return [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if line.strip().startswith(prefix)
    ]


def test_remote_only_policy_is_reported_at_install_and_audit_with_exit_codes_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    control = _World(tmp_path / "control", apm_binary_path, None)
    world = _World(tmp_path / "policy", apm_binary_path, _REMOTE_ONLY)
    before = world.managed_state()

    for label in ("cold", "warm"):
        expected = control.run("install", "--no-policy")
        result = world.run("install", "--no-policy")
        assert result.returncode == expected.returncode == 0, (label, result.stdout, result.stderr)
        (line,) = _lines(result, _BLOCKED)
        assert "APM suggests no allowlist entry" in line
        real = os.path.realpath(world.project / ".agents" / "plugins")
        assert json.dumps({"source": "directory", "path": real}) in line
        assert "pathPattern" not in line
        assert not _lines(expected, "[!] Claude Code")

    for argv in (("audit",), ("audit", "--ci", "--no-policy")):
        expected = control.run(*argv)
        result = world.run(*argv)
        assert result.returncode == expected.returncode, (argv, result.stdout, result.stderr)
        assert len([line for line in result.stderr.splitlines() if _BLOCKED in line]) == 1, argv
        assert _BLOCKED not in expected.stderr + expected.stdout

    assert world.managed_state() == before  # the policy file is only read


def test_without_a_marketplace_allowlist_the_output_is_unchanged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    absent = _World(tmp_path / "a", apm_binary_path, None)
    no_key = _World(tmp_path / "b", apm_binary_path, {"enabledPlugins": {}})
    allows = _World(tmp_path / "c", apm_binary_path, None)
    allowed = os.path.realpath(allows.project / ".agents" / "plugins")
    (allows.managed / "managed-settings.json").write_text(
        json.dumps({"strictKnownMarketplaces": [{"source": "directory", "path": allowed}]}),
        "utf-8",
    )
    for argv in (("install", "--no-policy"), ("audit",), ("audit", "--ci", "--no-policy")):
        want = absent.normalized(absent.run(*argv))
        assert no_key.normalized(no_key.run(*argv)) == want, argv
        assert allows.normalized(allows.run(*argv)) == want, argv


def test_user_scope_report_names_the_exact_directory_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _World(tmp_path, apm_binary_path, _REMOTE_ONLY)
    argv = ("install", "-g", "--no-policy", "--target", "claude", world.plugin.as_posix())

    for label in ("cold", "warm"):
        result = world.run(*argv)
        assert result.returncode == 0, (label, result.stdout, result.stderr)
        (line,) = _lines(result, _BLOCKED)
        entry = json.dumps(
            {"source": "directory", "path": str(world.isolated.home / ".agents" / "plugins")}
        )
        assert f"your organization must add {entry} to strictKnownMarketplaces." in line
