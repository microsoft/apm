"""J-ONBOARD: a teammate's clone at another path loads the team's plugin on session 1 (Refs #6609).

Claude Code loads a project plugin's skills and hooks in a session only when its
user registry (``$CLAUDE_CONFIG_DIR/plugins/known_marketplaces.json``) lists the
marketplace the committed ``.claude/settings.json`` enables. The marketplace
name hashes the ``origin`` remote, not the checkout path (W-HARNESS, #6623).

- Guard (green today): Ben clones the SAME origin to a different absolute path,
  has trusted the folder, and installs. His registry lists the committed name at
  his own checkout, and the committed files are byte-identical to Alice's with no
  absolute path or path-derived name (``team.committed_files_path_independent``).
- Mutation control: a committed marketplace name derived from Ben's checkout path
  turns that oracle red.
- Fork (strict, #6609): a clone whose origin names another repository refuses the
  committed name, so its first session loads nothing; W-HARNESS's fork fix flips it.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import BRANCH, Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-team.committed_files_path_independent", "P-INV-I5"),
]

# Today a checkout lists only the name derived from its own origin, so a fork
# refuses the name the team committed and its first session loads no plugin.
_FORK = KnownFailure(
    "#6609",
    "a fork clone refuses the committed marketplace name",
    r"ben's Claude Code registry lacks apm-p-[0-9a-f]{8}, which the committed "
    r"\.claude/settings\.json enables: \[\"\[!\] APM did not list marketplace "
    r"'apm-p-[0-9a-f]{8}' for Claude Code: this checkout's own marketplace name is "
    r"'apm-p-[0-9a-f]{8}'",
)
TEAM_ORIGIN = "https://github.com/acme/web.git"
FORK_ORIGIN = "https://github.com/ben/web.git"
PLUGIN = "review"
PTY = os.name != "nt"


def _team_plugin_project(world: TeamWorld) -> Dev:
    """Alice's project ``acme/web``: one Claude plugin, installed and pushed."""
    alice = world.dev("alice", harness="claude")
    # origin names the GitHub repository; pushes go straight to the team remote.
    alice.git("remote", "set-url", "origin", TEAM_ORIGIN)
    alice.write(".gitignore", "apm_modules/\n")
    alice.write(
        f"plugins/{PLUGIN}/.claude-plugin/plugin.json",
        json.dumps({"name": PLUGIN, "version": "1.0.0", "description": "Review"}) + "\n",
    )
    alice.write(f"plugins/{PLUGIN}/commands/{PLUGIN}.md", "---\ndescription: r\n---\n\nReview.\n")
    alice.write(
        "apm.yml",
        "name: web\nversion: 1.0.0\ntargets:\n  - claude\n"
        f"dependencies:\n  apm:\n    - path: ./plugins/{PLUGIN}\n",
    )
    setup = driver.run(alice, ["install"], terminal_stdin=PTY)
    assert setup.returncode == 0, (setup.stdout, setup.stderr)
    alice.git("add", "-A")
    alice.git("commit", "--quiet", "-m", "acme/web: review plugin")
    alice.git("push", "--quiet", str(world.remote), f"HEAD:{BRANCH}")
    return alice


def _trusted_clone(world: TeamWorld, name: str, origin: str) -> tuple[Dev, Path]:
    """*name* clones the team remote, names *origin*, and trusts the folder in Claude Code."""
    dev = world.dev(name, harness="claude")
    dev.git("remote", "set-url", "origin", origin)
    config = Path(dev.env["CLAUDE_CONFIG_DIR"])
    config.mkdir(parents=True, exist_ok=True)
    trust = {"projects": {str(dev.project): {"hasTrustDialogAccepted": True}}}
    (config / ".claude.json").write_text(json.dumps(trust) + "\n", encoding="utf-8")
    return dev, config / "plugins" / "known_marketplaces.json"


def _committed_marketplace(dev: Dev) -> str:
    settings = json.loads((dev.project / ".claude/settings.json").read_text(encoding="utf-8"))
    enabled = [key.partition("@")[2] for key, on in settings["enabledPlugins"].items() if on]
    assert enabled == list(settings["extraKnownMarketplaces"]), settings
    return enabled[0]


def test_j_onboard_same_origin_at_another_path_loads_on_session_one(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    alice = _team_plugin_project(world)
    ben, registry_file = _trusted_clone(world, "ben", TEAM_ORIGIN)
    assert ben.project != alice.project
    team = oracles.committed(ben)

    result = driver.run(ben, ["install"], terminal_stdin=PTY)

    assert result.returncode == 0, (result.stdout, result.stderr)
    name = _committed_marketplace(ben)
    registry = json.loads(registry_file.read_text(encoding="utf-8"))
    assert name in registry, f"ben's registry lacks {name}: {result.stdout}"
    assert Path(registry[name]["source"]["path"]) == ben.project / ".agents" / "plugins"
    assert oracles.committed(ben) == team, "ben's install rewrote a committed file"
    oracles.committed_files_path_independent([alice, ben], args=result.stdout[-1500:])
    assert ben.status() == [], ben.status()

    # Mutation control: a marketplace name derived from Ben's checkout path is caught.
    settings = ben.project / ".claude/settings.json"
    derived = "apm-p-" + hashlib.sha256(str(ben.project).encode("utf-8")).hexdigest()[:8]
    settings.write_text(settings.read_text("utf-8").replace(name, derived), encoding="utf-8")
    ben.git("commit", "--quiet", "-am", "a path-derived marketplace name")
    with pytest.raises(AssertionError, match=r"\.claude/settings\.json holds a hash of ben's"):
        oracles.committed_files_path_independent([alice, ben], args="mutation")


@_FORK.mark()
def test_j_onboard_a_fork_clone_loads_the_team_plugin_on_session_one(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    alice = _team_plugin_project(world)
    ben, registry_file = _trusted_clone(world, "ben", FORK_ORIGIN)
    team = oracles.committed(ben)

    result = driver.run(ben, ["install"], terminal_stdin=PTY)

    assert result.returncode == 0, (result.stdout, result.stderr)
    name = _committed_marketplace(ben)
    registry = json.loads(registry_file.read_text("utf-8")) if registry_file.is_file() else {}
    refused = [line.strip() for line in result.stdout.splitlines() if "did not list" in line]
    assert name in registry, (
        f"ben's Claude Code registry lacks {name}, which the committed "
        f".claude/settings.json enables: {refused}"
    )
    assert Path(registry[name]["source"]["path"]) == ben.project / ".agents" / "plugins"
    assert oracles.committed(ben) == team, "ben's install rewrote a committed file"
    oracles.committed_files_path_independent([alice, ben], args=result.stdout[-1500:])
    assert ben.status() == [], ben.status()
