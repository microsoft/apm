"""``targets: []`` x ``apm update``: bots, a CI runner and teammates, each in their own HOME.

The TeamWorld companion of journey J35 (G3, #6996). A journey shares one HOME across its
clones; here every actor is a TeamWorld clone
with its own HOME and APM_HOME: ana (claude at home), bob (cursor at home), a hosted
update bot (CI=true, no harness), a self-hosted runner (CI=true, claude at home) and CI.
The team commits no harness files, so every harness output is personal and never locked
(P-LAW-team.lock_follows_team_intent_only).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I1", "P-INV-I5", "P-INV-I7"),
]

KIT = "team-g3/kit"
NOTES = "team-g3/notes"
EMPTY_KIT = "team-g3/empty-kit"
EMPTY_TEAM_LINE = "Targets: none, the team commits no harness files"
_RULE = ".claude/rules/kit.md"
_SKILL = ".claude/skills/kit/SKILL.md"


def _md(front: str, body: str) -> str:
    return f"---\n{front}---\n{body}\n"


def _publish(world: TeamWorld, slug: str, *, targets: str | None = None) -> None:
    """Serve *slug* on #main: one skill and one always-on instruction named after it."""
    name = slug.split("/")[1]
    tree = world.root / f"src-{name}"
    declared = "" if targets is None else f"targets: {targets}\n"
    files = {
        "apm.yml": f"name: {name}\nversion: 1.0.0\n{declared}",
        f".apm/skills/{name}/SKILL.md": _md(f"name: {name}\ndescription: {name}\n", "v1"),
        f".apm/instructions/{name}.instructions.md": _md("applyTo: '**'\n", f"{name} v1"),
    }
    for relative, text in files.items():
        path = tree / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    world.base.services.publish(slug, tree, tag=None)


def _move(world: TeamWorld, slug: str, text: str) -> None:
    """An upstream commit on #main that changes only the instruction."""
    name = slug.split("/")[1]
    world.base.services.publish_revision(
        slug, {f".apm/instructions/{name}.instructions.md": _md("applyTo: '**'\n", text)}
    )


def _team(world: TeamWorld, deps: tuple[str, ...] = (KIT, NOTES), targets: str = "[]") -> Dev:
    """Ana's team: *targets* and *deps* on #main, installed and pushed."""
    for slug in deps:
        _publish(world, slug, targets="[]" if slug == EMPTY_KIT else None)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    listed = "".join(f"    - {slug}#main\n" for slug in deps)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: {targets}\ndependencies:\n  apm:\n{listed}",
    )
    result = ana.apm("install")
    assert result.returncode == 0, _args(ana, result)
    ana.commit_push("team")
    return ana


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        result.command[-4:],
        result.returncode,
        result.stdout[-2000:],
        result.stderr[-800:],
    )


def _out(result) -> str:
    return f"{result.stdout}\n{result.stderr}"


def _block(output: str, slug: str) -> str:
    """The lines of *slug*'s package block: its ``[+]`` header up to the next one."""
    lines, block = output.splitlines(), []
    for line in lines:
        if "[+]" in line:
            block = [line] if slug in line else ([] if block else block)
            continue
        if block:
            block.append(line)
    return "\n".join(block)


def _lock(dev: Dev) -> str:
    return (dev.project / "apm.lock.yaml").read_text(encoding="utf-8")


def test_a_ci_update_on_a_runner_with_a_home_harness_moves_the_lock(
    tmp_path: Path, lifecycle_world
) -> None:
    """A self-hosted runner (CI=true, claude at home) routes nothing personal, so its
    update locks the graph like any CI run and names the empty team."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    runner = world.ci("runner", harness="claude")
    _move(world, KIT, "kit v2")
    lock_before = _lock(runner)
    before = runner.snapshot()

    result = runner.apm("update", "--yes", KIT)

    args = _args(runner, result)
    assert result.returncode == 0, args
    assert _lock(runner) != lock_before, ("CI runner update did not move the lock", args)
    assert oracles.changed(before, runner.snapshot()) == ["apm.lock.yaml"], args
    assert EMPTY_TEAM_LINE in _out(result), args
    assert "Targets:   (" not in _out(result), args


def test_a_ci_update_on_a_runner_without_a_harness_moves_the_lock(
    tmp_path: Path, lifecycle_world
) -> None:
    """Negative control for #6977: the same runner with no harness at home."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    runner = world.ci("runner")
    _move(world, KIT, "kit v2")
    lock_before = _lock(runner)

    result = runner.apm("update", "--yes", KIT)

    args = _args(runner, result)
    assert result.returncode == 0 and EMPTY_TEAM_LINE in _out(result), args
    assert _lock(runner) != lock_before, ("CI runner update did not move the lock", args)


_TEAMS = pytest.mark.parametrize("targets", ["[]", "[copilot]"], ids=["empty", "declared"])
_HOMES = pytest.mark.parametrize("shared", [False, True], ids=["bot-home", "shared-home"])


def _pull_with_apm_home(tmp_path: Path, lifecycle_world, targets: str, shared: bool, *, wiped):
    """ana pulls a bot's bump and installs. *shared*: the bot ran in ana's own HOME and
    APM_HOME (CI=true, no claude home), as a journey's clones do (#6978, J2's repro)."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = _team(world, deps=(KIT, NOTES), targets=targets)
    bot = world.ci("bot")
    if shared:
        bot.env.update(
            HOME=str(ana.home),
            USERPROFILE=str(ana.home),
            APM_HOME=ana.env["APM_HOME"],
            CLAUDE_CONFIG_DIR="no-harness-home",
        )
    _move(world, KIT, "kit v2")
    assert bot.apm("update", "--yes", KIT).returncode == 0
    bot.commit_push("bot: bump kit")
    if wiped:
        shutil.rmtree(ana.home / ".apm")
        (ana.home / ".apm").mkdir()
    ana.pull()
    return ana, ana.apm("install")


@_TEAMS
@_HOMES
def test_a_pull_with_an_empty_apm_home_keeps_and_refreshes_the_personal_file(
    tmp_path: Path, lifecycle_world, targets: str, shared: bool
) -> None:
    """QL (22:12): the file exists after install, no "(files unchanged)" while a personal
    file changed, and any skip line names its path; a rerun converges and keeps it."""
    ana, result = _pull_with_apm_home(tmp_path, lifecycle_world, targets, shared, wiped=True)

    args = _args(ana, result)
    output = _out(result)
    assert result.returncode == 0, args
    assert (ana.project / _RULE).is_file(), (
        "personal file deleted after a pull with an empty APM_HOME",
        args,
    )
    assert "kit v2" in (ana.project / _RULE).read_text(encoding="utf-8"), args
    assert "(files unchanged)" not in _block(output, KIT), args
    skipped = [line for line in output.splitlines() if "skipped" in line]
    assert all("/" in line for line in skipped), (skipped, args)
    rerun = ana.apm("install")
    assert rerun.returncode == 0, _args(ana, rerun)
    assert "kit v2" in (ana.project / _RULE).read_text(encoding="utf-8"), _args(ana, rerun)
    assert ana.status() == [], (ana.status(), _args(ana, rerun))


@_TEAMS
@_HOMES
def test_a_pull_with_a_kept_apm_home_refreshes_the_personal_file(
    tmp_path: Path, lifecycle_world, targets: str, shared: bool
) -> None:
    """Negative control for #6978: the same pull with APM_HOME kept."""
    ana, result = _pull_with_apm_home(tmp_path, lifecycle_world, targets, shared, wiped=False)

    args = _args(ana, result)
    assert result.returncode == 0, args
    assert "kit v2" in (ana.project / _RULE).read_text(encoding="utf-8"), args
    assert "skipped" not in _out(result), args
