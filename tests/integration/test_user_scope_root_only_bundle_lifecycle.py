"""User-scope loose deployment of a root-only packed bundle (#7152).

A hook-less packed bundle (root ``plugin.json``, no
``.claude-plugin/plugin.json``) declared as a local ``dependencies.apm``
entry in the user manifest must deploy loose under ``apm install -g``:
its skill lands in the user Claude tree and its MCP server is written to
the user MCP config with ``${CLAUDE_PLUGIN_ROOT}`` resolved to the
persistent deployed copy, instead of parking and deploying nothing while
install exits 0. This is the current loose scheme; whether such bundles
should instead get native registration is tracked with #6826.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import MarketplacePackWorld, output, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration"),
]

_SKILL = "---\nname: probe-skill\ndescription: probe\n---\nPROBE SKILL BODY\n"
_PROBE = "import pathlib\nprint('PROBE_OK', pathlib.Path(__file__).resolve())\n"


def test_user_scope_root_only_bundle_deploys_skill_and_resolves_mcp_root(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    # The authored ${CLAUDE_PLUGIN_ROOT} must be resolved by APM, never by
    # a value inherited from the test process environment.
    world.env.pop("CLAUDE_PLUGIN_ROOT", None)

    bundle = world.isolated.package_root / "probe-bundle"
    write(bundle / "plugin.json", json.dumps({"name": "probe-bundle", "version": "1.0.0"}))
    assert not (bundle / ".claude-plugin" / "plugin.json").exists()
    write(bundle / "skills" / "probe-skill" / "SKILL.md", _SKILL)
    write(bundle / "scripts" / "probe.py", _PROBE)
    server = {
        "type": "stdio",
        "command": sys.executable,
        "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/probe.py"],
    }
    write(bundle / ".mcp.json", json.dumps({"mcpServers": {"probe-mcp": server}}))

    home, apm_home = world.isolated.home, world.isolated.config_root
    (home / ".claude").mkdir(exist_ok=True)
    # #7152 path: the user manifest declares the bundle as a local
    # dependency and a plain `apm install -g` deploys it (not the
    # imperative `apm install -g <bundle>` route).
    write(
        apm_home / "apm.yml",
        f"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {bundle}\n",
    )

    result = world.apm(
        world.isolated.work_root, "install", "-g", "--target", "claude", "--no-policy"
    )
    assert result.returncode == 0, output(result)
    assert "Parked" not in output(result), output(result)
    assert (bundle / "plugin.json").is_file()

    deployed_skill = home / ".claude" / "skills" / "probe-skill" / "SKILL.md"
    assert deployed_skill.read_text(encoding="utf-8") == _SKILL

    config = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    entry = config["mcpServers"]["probe-mcp"]
    assert entry["command"] == sys.executable
    (probe_arg,) = entry["args"]
    assert "${CLAUDE_PLUGIN_ROOT}" not in probe_arg
    probe_path = Path(probe_arg)
    assert probe_path.is_absolute() and probe_path.is_file(), entry
    # Resolved to the persistent deployed copy under the user APM home,
    # not an empty string, a staging/temp directory, or the source tree.
    assert probe_path.resolve().is_relative_to((apm_home / "apm_modules").resolve()), entry
    assert not probe_path.resolve().is_relative_to(world.isolated.temp_root.resolve()), entry

    # The configured command runs as-is from an unrelated cwd, with no
    # CLAUDE_PLUGIN_ROOT in the environment to rescue it.
    unrelated = world.isolated.work_root / "unrelated"
    unrelated.mkdir()
    probe_env = {k: v for k, v in world.env.items() if k != "CLAUDE_PLUGIN_ROOT"}
    launched = subprocess.run(
        [entry["command"], *entry["args"]],
        cwd=unrelated,
        env=probe_env,
        capture_output=True,
        text=True,
        shell=False,
        timeout=60,
        check=False,
    )
    assert launched.returncode == 0, launched.stdout + launched.stderr
    assert "PROBE_OK" in launched.stdout
    assert str(probe_path.resolve()) in launched.stdout

    lock = world.lock(apm_home)
    (row,) = [dep for dep in lock["dependencies"] if dep.get("local_path") == str(bundle)]
    assert ".claude/skills/probe-skill/SKILL.md" in row["deployed_files"], row
    # Loose scheme check: no native-plugin registration record is claimed.
    assert not row.get("native_plugin"), row
    assert "probe-mcp" in lock["mcp_target_servers"]["claude"], lock
    assert lock["mcp_config_provenance"]["probe-mcp"] == "probe-bundle", lock
    skill_rows = [
        dep
        for dep in lock.get("deployments", [])
        if dep["value"] == ".claude/skills/probe-skill/SKILL.md"
    ]
    assert skill_rows and all(str(bundle) in dep["owners"] for dep in skill_rows), skill_rows
