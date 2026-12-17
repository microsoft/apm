"""``targets: []`` x ``apm update``: bots, a CI runner and teammates, each in their own HOME.

The S companion of journey J35 (tests/lifecycle/journeys/consumer/J35-empty-team-update.yaml,
G3). A journey shares one HOME across its clones; here every actor is a TeamWorld clone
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
from tests.lifecycle.known import KnownFailure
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


def test_a_hosted_bot_update_locks_only_the_graph_and_the_team_follows(
    tmp_path: Path, lifecycle_world
) -> None:
    """A hosted bot (CI=true, no harness) moves a branch pin: only apm.lock.yaml changes.
    Ana pulls it: her personal copies follow and the lock stays byte-identical; her own
    update never locks claude; bob drops notes and ana's personal notes outputs retire."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = _team(world)
    bot = world.ci("bot")
    _move(world, KIT, "kit v2")
    before, manifest, lock_before = bot.snapshot(), bot.snapshot()["apm.yml"], _lock(bot)

    bumped = bot.apm("update", "--yes", KIT)

    args = _args(bot, bumped)
    assert bumped.returncode == 0 and EMPTY_TEAM_LINE in _out(bumped), args
    assert oracles.changed(before, bot.snapshot()) == ["apm.lock.yaml"], args
    assert bot.snapshot()["apm.yml"] == manifest and _lock(bot) != lock_before, args
    bot.commit_push("bot: bump kit")

    ana.pull()
    pulled = ana.apm("install")

    args = _args(ana, pulled)
    assert pulled.returncode == 0, args
    assert "kit v2" in (ana.project / _RULE).read_text(encoding="utf-8"), args
    oracles.team_locks_agree([ana, bot], args=args)
    assert ana.status() == [], args

    updated = ana.apm("update", "--yes")

    args = _args(ana, updated)
    assert updated.returncode == 0, args
    assert "claude" not in _lock(ana), ("a personal harness reached the team lock", args)
    oracles.no_personal_files(ana, ["claude"], args=args)

    bob = world.dev("bob", harness="cursor")
    dropped = bob.apm("uninstall", NOTES)
    assert dropped.returncode == 0, _args(bob, dropped)
    bob.commit_push("drop notes")
    ana.pull()
    retired = ana.apm("install")

    args = _args(ana, retired)
    assert retired.returncode == 0, args
    assert not (ana.project / ".claude" / "skills" / "notes").exists(), args
    assert not (ana.project / ".claude" / "rules" / "notes.md").exists(), args
    assert (ana.project / _SKILL).is_file(), args
    oracles.team_locks_agree([ana, bob], args=args)
    assert ana.status() == [], args
    converged = ana.snapshot()
    again = ana.apm("install")
    assert again.returncode == 0 and ana.snapshot() == converged, _args(ana, again)


_CI_RUNNER_HOME_HARNESS = KnownFailure(
    tracking="#6977",
    reason="a CI update under targets: [] on a runner with a harness home never moves the lock",
    match=r"CI runner update did not move the lock",
)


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


_EDITED_WITHHOLDS_HARNESS = KnownFailure(
    tracking="#6972",
    reason="an edited personal skill withholds the whole personal harness on an update",
    match=r"unedited personal copy did not follow the update",
)


def _edited_update(tmp_path: Path, lifecycle_world, targets: str, *, edit: bool):
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = _team(world, deps=(KIT,), targets=targets)
    skill = ana.project / _SKILL
    if edit:
        skill.write_text(skill.read_text(encoding="utf-8") + "mine\n", encoding="utf-8")
    edited = skill.read_bytes()
    _move(world, KIT, "kit v2")
    result = ana.apm("update", "--yes")
    return ana, result, edited


@pytest.mark.parametrize("targets", ["[copilot]", "[]"], ids=["declared", "empty"])
@_EDITED_WITHHOLDS_HARNESS.mark()
def test_an_edited_personal_skill_withholds_only_itself(
    tmp_path: Path, lifecycle_world, targets: str
) -> None:
    """The edited skill is kept and named once; the rest of ana's claude follows the
    update, and no line claims APM did not write the file or changes the team."""
    ana, result, edited = _edited_update(tmp_path, lifecycle_world, targets, edit=True)

    args = _args(ana, result)
    output = _out(result)
    assert result.returncode == 0, args
    rule = (ana.project / _RULE).read_text(encoding="utf-8")
    assert "kit v2" in rule, ("unedited personal copy did not follow the update", args)
    assert (ana.project / _SKILL).read_bytes() == edited, args
    assert "APM did not write it" not in output, args
    assert "apm targets add claude" not in output, args
    assert len([line for line in output.splitlines() if _SKILL in line]) >= 1, args


@pytest.mark.parametrize("targets", ["[copilot]", "[]"], ids=["declared", "empty"])
def test_an_unedited_personal_copy_follows_an_update(
    tmp_path: Path, lifecycle_world, targets: str
) -> None:
    """Negative control for #6972: with no edit every personal copy follows the update."""
    ana, result, _ = _edited_update(tmp_path, lifecycle_world, targets, edit=False)

    args = _args(ana, result)
    assert result.returncode == 0, args
    assert "kit v2" in (ana.project / _RULE).read_text(encoding="utf-8"), args
    assert "Not deploying your claude" not in _out(result), args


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


def test_a_dependency_declaring_an_empty_team_updates_like_an_undeclared_one(
    tmp_path: Path, lifecycle_world
) -> None:
    """A dependency's own ``targets: []`` never narrows the consumer's run: a hosted bot's
    update locks it like any dependency and ana's personal copies follow."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = _team(world, deps=(KIT, EMPTY_KIT))
    personal = ana.project / ".claude" / "rules" / "empty-kit.md"
    assert personal.is_file(), sorted(ana.snapshot())
    bot = world.ci("bot")
    _move(world, EMPTY_KIT, "empty-kit v2")
    lock_before = _lock(bot)

    bumped = bot.apm("update", "--yes", EMPTY_KIT)

    args = _args(bot, bumped)
    assert bumped.returncode == 0 and _lock(bot) != lock_before, args
    bot.commit_push("bot: bump empty-kit")
    ana.pull()
    pulled = ana.apm("install")
    args = _args(ana, pulled)
    assert pulled.returncode == 0, args
    assert "empty-kit v2" in personal.read_text(encoding="utf-8"), args
    oracles.team_locks_agree([ana, bot], args=args)


_LAST_DEP_PROVENANCE = KnownFailure(
    tracking="#6968",
    reason="with targets: [] and no dependency left, install names auto-detection as the source",
    match=r"empty team read as undeclared",
)


@_LAST_DEP_PROVENANCE.mark()
def test_dropping_the_last_dependency_keeps_the_empty_team_source(
    tmp_path: Path, lifecycle_world
) -> None:
    """Bob drops the team's only dependency; apm.yml still declares ``targets: []``, so
    ana's next install names that declaration, never auto-detection from her folders."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = _team(world, deps=(KIT,))
    bob = world.dev("bob", harness="cursor")
    dropped = bob.apm("uninstall", KIT)
    assert dropped.returncode == 0, _args(bob, dropped)
    assert "targets: []" in (bob.project / "apm.yml").read_text(encoding="utf-8")
    bob.commit_push("drop the last dependency")
    ana.pull()

    result = ana.apm("install")

    args = _args(ana, result)
    output = _out(result)
    assert result.returncode == 0, args
    assert "auto-detect" not in output and "targets: []" in output, (
        "empty team read as undeclared",
        args,
    )


class _Outside:
    """*dev* run from a folder with no apm.yml (a bot that has not changed directory)."""

    def __init__(self, dev: Dev) -> None:
        self.__dict__.update(dev.__dict__)
        self.project = dev.user_cwd


def test_a_bot_json_update_outside_the_project_previews_only_its_selection(
    tmp_path: Path, lifecycle_world
) -> None:
    """Seed 08 (bugs/6727.json): a bot runs ``apm update <selection> --format json``
    outside the checkout with a selection no shell prints as typed (an absolute path).
    The refusal's preview keeps a selection (a ``<packages>`` slot), never the bare form
    whose 'add --yes to apply' step updates every dependency; run in the project with
    the slot filled, it previews that one dependency."""
    import json
    import re
    import shlex

    from tests.lifecycle import driver

    world = TeamWorld(tmp_path, base=lifecycle_world)
    _team(world)
    bot = world.ci("bot")
    _move(world, KIT, "kit v2")
    _move(world, NOTES, "notes v2")
    selection = (bot.project / "packages" / "kit").as_posix()

    refused = driver.run(_Outside(bot), ("update", selection, "--format", "json"))

    args = _args(bot, refused)
    assert refused.returncode == 1, args
    message = json.loads(refused.stdout)["errors"][0]["message"]
    printed = re.search(r"run '(apm update[^']*)' to preview", message)
    assert printed is not None, (message, args)
    words = shlex.split(printed.group(1))[2:]
    operands = (
        words[words.index("--") + 1 :] if "--" in words else words[: words.index("--dry-run")]
    )
    assert operands, (
        "preview widened to every dependency",
        printed.group(1),
        args,
    )
    filled = [KIT if word == "<packages>" else word for word in words]
    before = bot.snapshot()

    preview = bot.apm("update", *filled)

    args = _args(bot, preview)
    assert preview.returncode == 0, args
    data = json.loads(preview.stdout)["data"]
    assert data["selected"] == [KIT] and data["outcome"] == "preview", (data, args)
    assert [c["package"] for c in data["plan"]["changes"]] == [KIT], (data, args)
    assert bot.snapshot() == before, args
