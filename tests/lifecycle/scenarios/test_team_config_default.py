"""`apm config set target` under the team model (amendment 2 of #5955).

The command keeps working but is deprecated. In a team project its value is a
personal default: the harness gets the team's files as a personal overlay,
ranked right after the choice saved for this clone, and the shared lockfile
never changes. Without a team (outside git, no ``targets:``) it selects the
install target exactly as before.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_DEPRECATION = (
    "[!] 'apm config set target' is deprecated; use 'apm targets add <harness> --local' "
    "(just you) or 'apm targets add <harness>' (the team)."
)


def _flat(result) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _args(dev: Dev, result) -> tuple:
    return (dev.name, *result.command[-3:], result.returncode, _flat(result)[-4000:])


def _project(dev: Dev, *, targets: str) -> None:
    dev.write(".gitignore", "apm_modules/\n")
    dev.write("packages/review/SKILL.md", _SKILL)
    dev.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{targets}dependencies:\n  apm:\n"
        "    - path: ./packages/review\n",
    )


def test_a_config_default_outside_the_team_set_deploys_personally(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    _project(ana, targets="targets: [claude]\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob")
    lock_before = world.lock_bytes(bob)

    configured = bob.apm("config", "set", "target", "cursor")
    result = bob.apm("install")

    args = _args(bob, result)
    assert configured.returncode == 0, _args(bob, configured)
    assert _flat(configured).count(_DEPRECATION) == 1, _flat(configured)
    assert result.returncode == 0, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], args=args)
    assert "your APM config default" in result.stdout, args


def _no_git_dev(world: TeamWorld, name: str) -> Dev:
    dev = world.dev(name)
    shutil.rmtree(dev.project / ".git")
    _project(dev, targets="")
    return dev


def _deployed(dev: Dev) -> dict[str, str]:
    """The checkout's files but the lockfile and the per-clone installation identity."""
    return {
        path: digest
        for path, digest in dev.snapshot().items()
        if path != "apm.lock.yaml" and not path.startswith(".apm-local/")
    }


def _lock(dev: Dev) -> dict:
    data = yaml.safe_load((dev.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    data.pop("generated_at", None)
    return data


def test_outside_git_a_config_default_selects_the_target_as_before(tmp_path: Path) -> None:
    """Negative control: with no team, the config default is the install target, as an
    explicit --target is; nothing is personal and no exclude block is written."""
    world = TeamWorld(tmp_path)
    bob, eve = _no_git_dev(world, "bob"), _no_git_dev(world, "eve")

    assert bob.apm("config", "set", "target", "cursor").returncode == 0
    configured = bob.apm("install")
    flagged = eve.apm("install", "--target", "cursor")

    args = (_args(bob, configured), _args(eve, flagged))
    assert configured.returncode == 0 and flagged.returncode == 0, args
    assert _lock(bob) == _lock(eve), args
    assert _deployed(bob) == _deployed(eve), args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    assert "your APM config default" not in configured.stdout, args
