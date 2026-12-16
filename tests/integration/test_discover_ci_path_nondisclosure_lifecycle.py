"""APMLifecycle: global discovery never names HOME or its parents in CI output.

PROMISE: P-LAW-output.ci_local_path_nondisclosure -- under CI, where logs are
shared, `apm init --discover --global` labels every absolute local path through
the one local-path form (core/json_envelope.local_path_field), in text, json and
yaml, so neither the home folder nor any parent of it is printed; outside CI the
report keeps today's raw local paths (source: core/json_envelope.py).
CELL: OP=init --discover SCOPE=user NET=none FMT=text|json|yaml CI=on|off, with an
adopted MCP server (command, args, cwd) and a local git marketplace under HOME.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.lens.ci_scope import CI_ENV_VARS
from apm_cli.utils.yaml_io import load_yaml_str
from tests.integration._install_audit_replay_kit import ReplayWorld, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-output.ci_local_path_nondisclosure"),
]

_SKILL = "---\nname: review\ndescription: Review code.\n---\n\nReview the change.\n"


def _harness_settings(home: Path) -> tuple[str, str]:
    """A Claude MCP server and an enabled plugin whose marketplace is a local git repo,
    each naming paths under HOME (#6787 merge with #6795: the adopted harness fields)."""
    server = (home / "bin" / "fs-server").as_posix()
    market = (home / "markets" / "team.git").as_posix()
    entry = {"command": server, "args": ["--root", (home / "work").as_posix(), "--verbose"]}
    entry["cwd"] = (home / "work").as_posix()
    write(home / ".claude.json", json.dumps({"mcpServers": {"fs": entry}}) + "\n")
    settings = {
        "enabledPlugins": {"tools@team": True},
        "extraKnownMarketplaces": {"team": {"source": {"source": "git", "url": market}}},
    }
    write(home / ".claude" / "settings.json", json.dumps(settings) + "\n")
    return server, market


@pytest.mark.parametrize("fmt", ["text", "json", "yaml"])
@pytest.mark.parametrize("ci", [True, False], ids=["ci", "local-control"])
def test_global_discovery_never_names_home_or_its_parents_in_ci(
    tmp_path: Path, apm_binary_path: Path, fmt: str, ci: bool
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    write(home / ".claude" / "skills" / "review" / "SKILL.md", _SKILL)
    server, market = _harness_settings(home)
    env = {key: value for key, value in world.env.items() if key not in CI_ENV_VARS}
    if ci:
        env["CI"] = "true"

    result = world.runner.run(
        ("init", "--discover", "--global", "--format", fmt), cwd=world.project, env=env
    )

    said = result.stdout + result.stderr
    assert result.returncode == 0, said
    if fmt == "json":
        report = json.loads(result.stdout)
    elif fmt == "yaml":
        report = load_yaml_str(result.stdout)
    else:
        report = None
    skill = (home / ".claude" / "skills" / "review").as_posix()
    if not ci:
        # Outside CI the report shows the paths as written (today's local output).
        assert skill in said and market in said, said
        if report is not None:
            (mcp,) = report["mcp_additions"]
            assert mcp["command"] == server and mcp["cwd"].startswith(str(home)), mcp
            assert report["root"] == str(home)
            assert {"path": skill} in report["additions"], report["additions"]
        return
    for named in (home, *home.parents[:-1]):
        assert str(named) not in said, (named, said)
    assert "[local-path]" in said, said
    if report is not None:
        paths = [entry for entry in report["additions"] if "path" in entry]
        assert len(paths) == 1 and paths[0]["path"].startswith("[local-path]"), report
        assert report["applied"] is False
        (mcp,) = report["mcp_additions"]
        assert mcp["command"].startswith("[local-path]") and "--verbose" in mcp["args"], mcp
        (shown,) = report["marketplace_additions"]
        assert shown["source"].startswith("[local-path]"), shown
        return
    # Labels are output only: --apply still declares the real path in the user manifest.
    applied = world.runner.run(
        ("init", "--discover", "--global", "--apply", "--yes"), cwd=world.project, env=env
    )
    said = applied.stdout + applied.stderr
    assert applied.returncode == 0, said
    assert str(home) not in said, said
    manifest = load_yaml_str((home / ".apm" / "apm.yml").read_text(encoding="utf-8"))
    assert {"path": skill} in manifest["dependencies"]["apm"], manifest
    (recorded,) = manifest["dependencies"]["mcp"]
    assert recorded["command"] == server, recorded
    assert manifest["marketplaces"][0]["source"] == market, manifest
