"""The personal harness overlay through the real CLI (team adoption S4, Refs #5955).

The team decides WHAT (apm.yml and apm.lock.yaml) and may name its harnesses
in apm.yml ``targets:``. Each developer adds WHERE ELSE: their own harness, as
a personal overlay that never edits a shared file. Personal outputs are
tracked only in local receipts, kept out of git by one APM-managed block in
.git/info/exclude, and cleaned on their own. Every cell fails on main for one
known reason and turns green when the overlay lands.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.lifecycle import driver
from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.team_world import Dev, TeamWorld
from tests.utils.copilot_app_db import seed_copilot_app_db
from tests.utils.lifecycle_evidence import expect_output_violation

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_BLOCK_START = "# >>> APM-managed personal harness files"
_BLOCK_END = "# <<< APM-managed personal harness files"


def _known(reason: str, match: str) -> pytest.MarkDecorator:
    return KnownFailure("#5955", reason, match, kind="deferred-design").mark()


def _team_project(world: TeamWorld, *, declared: tuple[str, ...] = ("claude",)) -> Dev:
    """Ana (Claude Code) sets up the shared project and pushes it with its lockfile.

    *declared* is apm.yml ``targets:``; ``()`` declares the empty team set.
    """
    ana = world.dev("ana", harness="claude")
    targets = f"targets: [{', '.join(declared)}]\n"
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{targets}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        *result.command[-2:],
        result.returncode,
        result.stdout[-4000:],
        result.stderr[-4000:],
    )


def _exclude_block(dev: Dev) -> list[str] | None:
    """The lines inside the APM-managed block of .git/info/exclude, or None."""
    common = dev.git("rev-parse", "--git-common-dir").stdout.strip()
    exclude = (dev.project / common / "info" / "exclude").resolve()
    lines = (
        exclude.read_bytes().decode("utf-8", "surrogateescape").splitlines()
        if exclude.is_file()
        else []
    )
    starts = [i for i, line in enumerate(lines) if line.startswith(_BLOCK_START)]
    if not starts:
        return None
    end = next(i for i in range(starts[0], len(lines)) if lines[i].startswith(_BLOCK_END))
    return [line for line in lines[starts[0] + 1 : end] if line.strip()]


def test_a_personal_harness_gets_the_team_skill_and_names_its_source(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.no_personal_files(bob, ["cursor"], args=args)
    oracles.no_foreign_harness_writes(
        before, bob.snapshot(), own=["cursor"], team=["claude"], args=args
    )
    oracles.selection_names_source(result, ["claude", "cursor"], args=args)
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1 and "cursor yours" in selection[0], (selection, args)


def test_two_personal_harnesses_both_deploy_beside_an_empty_team_set(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world, declared=())
    bob = world.dev("bob", harness=("cursor", "codex"))
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, f"install exited {result.returncode}: {args}"
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    for harness in ("cursor", "codex"):
        oracles.harness_receives(bob, harness, ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor", "codex"], args=args)
    oracles.selection_names_source(result, ["cursor", "codex"], args=args)


@pytest.mark.req("req-tg-019")
def test_a_target_flag_outside_the_team_set_deploys_personally(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, f"install --target cursor exited {result.returncode}: {args}"
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.no_personal_files(bob, ["cursor"], args=args)


def test_the_first_target_run_names_the_personal_deploy_once(tmp_path: Path) -> None:
    # #6608 QL F3 (T6): outside CI, the first `--target team,X` run with X personal
    # names X once as deployed for this developer only, the lock unchanged.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    lock_before = world.lock_bytes(bob)
    manifest_before = (bob.project / "apm.yml").read_bytes()

    result = bob.apm("install", "--target", "claude,cursor")

    args = _args(bob, result)
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, args
    line = (
        "--target cursor is outside this project's team targets: deployed for you only; "
        "--target cursor is not written to apm.yml or apm.lock.yaml."
    )
    assert text.count(line) == 1, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    # F-D (b): with no package argument apm.yml keeps its bytes too.
    assert (bob.project / "apm.yml").read_bytes() == manifest_before, args
    # Negative control: a team-only --target names no personal deploy.
    team = bob.apm("install", "--target", "claude")
    assert team.returncode == 0 and "is outside this project's team" not in team.stdout, _args(
        bob, team
    )


def test_a_package_install_with_a_personal_target_never_claims_the_files_unchanged(
    tmp_path: Path,
) -> None:
    # #6608 QL F-D (Seat J R15): `apm install <pkg> --target <personal>` adds the
    # package to apm.yml and the lock, so the personal-deploy line names only what the
    # FLAG leaves out of them; it never says the two files are unchanged.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    bob.write("pkgs/h/SKILL.md", _SKILL.replace("name: review", "name: h"))
    manifest_before = (bob.project / "apm.yml").read_bytes()
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", "./pkgs/h", "--target", "cursor")

    args = _args(bob, result)
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, args
    assert (bob.project / "apm.yml").read_bytes() != manifest_before, args
    assert world.lock_bytes(bob) != lock_before, args
    assert "are unchanged" not in text, args
    flag = "--target cursor is not written to apm.yml or apm.lock.yaml."
    assert text.count(flag) == 1, args


def _saved_choice(dev: Dev) -> list[str] | None:
    state = dev.project / ".git" / "apm" / "harness-overlay.json"
    return json.loads(state.read_text("utf-8")).get("choice") if state.is_file() else None


def test_an_enabled_experimental_harness_can_be_a_personal_target(tmp_path: Path) -> None:
    # #6607 Copilot thread 4 (red at ebc140b8: exit 2): `targets add --local` checked the
    # stable-only target set, so an experimental harness the user enabled, which
    # `install --target` and the team editor accept, could not be saved for one clone.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    enabled = bob.apm("experimental", "enable", "openclaw")
    assert enabled.returncode == 0, _args(bob, enabled)

    added = bob.apm("targets", "add", "openclaw", "--local")

    assert added.returncode == 0, _args(bob, added)
    assert "openclaw" in (_saved_choice(bob) or []), _args(bob, added)


def test_a_user_scope_only_harness_is_refused_as_a_personal_target(tmp_path: Path) -> None:
    # #6912 Copilot (harness_overlay:463; red at 47ad5a52: exit 0 and copilot-cowork saved):
    # `targets add --local` saved Cowork, which deploys at user scope only, so a project
    # install planned skills under its placeholder folder. Refused with the user-scope
    # remedy; the enabled openclaw cell above is the negative control (project scope).
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    enabled = bob.apm("experimental", "enable", "copilot-cowork")
    assert enabled.returncode == 0, _args(bob, enabled)

    added = bob.apm("targets", "add", "copilot-cowork", "--local")

    text = added.stdout + added.stderr
    assert added.returncode == 2, _args(bob, added)
    assert "requires --global (user scope)" in text, _args(bob, added)
    assert "apm install --target copilot-cowork --global --only=apm" in text, _args(bob, added)
    assert _saved_choice(bob) is None, _args(bob, added)


def test_a_database_backed_harness_is_refused_as_a_personal_target(tmp_path: Path) -> None:
    # #6912 Copilot (target_detection:1257; red at edbaa6a3: exit 0 and copilot-app saved):
    # copilot-app writes workflows as database rows the personal overlay cannot record or
    # remove, so `targets remove --local` would leave them behind. Refused by the profile's
    # external locator; the enabled openclaw cell above is the negative control.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    enabled = bob.apm("experimental", "enable", "copilot-app")
    assert enabled.returncode == 0, _args(bob, enabled)

    added = bob.apm("targets", "add", "copilot-app", "--local")

    text = added.stdout + added.stderr
    assert added.returncode == 2, _args(bob, added)
    assert "deployed outside the project tree" in text, _args(bob, added)
    assert "declare it in apm.yml targets: as a team harness" in text, _args(bob, added)
    assert _saved_choice(bob) is None, _args(bob, added)


def test_a_database_backed_harness_installs_as_a_team_harness(tmp_path: Path) -> None:
    # The refusal above names a team harness as the remedy: it holds. With copilot-app
    # enabled and declared in apm.yml targets:, a project install writes its workflow.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    database = seed_copilot_app_db(ana.home / ".copilot" / "data.db")
    assert ana.apm("experimental", "enable", "copilot-app").returncode == 0
    ana.write("packages/flow/apm.yml", "name: flow\nversion: 1.0.0\n")
    ana.write(
        "packages/flow/.apm/prompts/hello.prompt.md",
        "---\ndescription: Hi\ninterval: manual\n---\nSay hi.\n",
    )
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude, copilot-app]\n"
        "dependencies:\n  apm:\n    - path: ./packages/flow\n",
    )

    installed = ana.apm("install")

    assert installed.returncode == 0, _args(ana, installed)
    prompts = _workflow_prompts(database)
    assert any("Say hi." in prompt for prompt in prompts), (prompts, _args(ana, installed))


def _workflow_prompts(database: Path) -> list[str]:
    with contextlib.closing(sqlite3.connect(str(database))) as connection:
        return [row[0] for row in connection.execute("SELECT prompt FROM workflows")]


def _app_project(world: TeamWorld) -> tuple[Dev, Path]:
    """Ana's team project (claude) with a workflow prompt, copilot-app enabled for her."""
    ana = world.dev("ana", harness="claude")
    database = seed_copilot_app_db(ana.home / ".copilot" / "data.db")
    assert ana.apm("experimental", "enable", "copilot-app").returncode == 0
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/flow/apm.yml", "name: flow\nversion: 1.0.0\n")
    ana.write(
        "packages/flow/.apm/prompts/hello.prompt.md",
        "---\ndescription: Hi\ninterval: manual\n---\nSay hi.\n",
    )
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/flow\n",
    )
    return ana, database


def test_a_database_backed_harness_is_refused_as_a_stated_personal_target(
    tmp_path: Path,
) -> None:
    # #6912 Copilot (target_detection:1282; red at 43c529e8: exit 0, a workflow row the
    # personal receipt cannot track): --target copilot-app outside the team installed it
    # as a personal harness. Refused by the same check as `targets add --local`.
    ana, database = _app_project(TeamWorld(tmp_path))

    installed = ana.apm("install", "--target", "claude,copilot-app")

    text = installed.stdout + installed.stderr
    assert installed.returncode != 0, _args(ana, installed)
    assert "deployed outside the project tree" in text, _args(ana, installed)
    assert _workflow_prompts(database) == [], _args(ana, installed)


def test_a_database_backed_default_is_never_deployed_as_a_personal_harness(
    tmp_path: Path,
) -> None:
    # #6912 Copilot (target_detection:1282; red at 43c529e8: a workflow row written and
    # copilot-app saved for the clone): an enabled copilot-app config default became a
    # personal harness. It is left out, named once, and no row is written; declared as a
    # team harness it installs (test_a_database_backed_harness_installs_as_a_team_harness).
    ana, database = _app_project(TeamWorld(tmp_path))
    assert ana.apm("config", "set", "target", "copilot-app").returncode == 0

    installed = ana.apm("install")

    text = installed.stdout + installed.stderr
    hint = "copilot-app is deployed outside the project tree; not deployed as one of your harnesses"
    assert installed.returncode == 0, _args(ana, installed)
    assert text.count(hint) == 1, _args(ana, installed)
    assert _workflow_prompts(database) == [], _args(ana, installed)
    assert "copilot-app" not in (_saved_choice(ana) or []), _args(ana, installed)


@pytest.mark.parametrize("action", ["add", "remove"])
def test_an_ineligible_default_is_named_and_never_saved_for_the_clone(
    tmp_path: Path, action: str
) -> None:
    # #6912 Copilot (harness_overlay:463; red at edbaa6a3: copilot-cowork saved, no note):
    # with no saved choice, an enabled Cowork inherited from `config set target` was saved
    # by a --local edit of ANOTHER harness, though adding Cowork is refused. It is left out
    # of the saved choice and named once.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    for step in (
        ("experimental", "enable", "copilot-cowork"),
        ("config", "set", "target", "copilot-cowork"),
    ):
        done = bob.apm(*step)
        assert done.returncode == 0, _args(bob, done)

    edited = bob.apm("targets", action, "cursor", "--local")

    text = edited.stdout + edited.stderr
    note = "copilot-cowork from your config's default target is user-scope only; not saved for this clone"
    saved = _saved_choice(bob)
    assert edited.returncode == 0, _args(bob, edited)
    assert text.count(note) == 1, _args(bob, edited)
    assert saved is not None and "copilot-cowork" not in saved, (saved, _args(bob, edited))
    assert ("cursor" in saved) is (action == "add"), (saved, _args(bob, edited))


def test_a_saved_experimental_harness_stays_removable_after_its_flag_is_off(
    tmp_path: Path,
) -> None:
    # #6912 Copilot review (harness_overlay._personal_names): the flag gate also ran for
    # `targets remove --local`, so a harness saved while enabled could not be removed once
    # its flag was off. A saved name is removable; adding still needs the flag.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    for step in (("experimental", "enable", "openclaw"), ("targets", "add", "openclaw", "--local")):
        done = bob.apm(*step)
        assert done.returncode == 0, _args(bob, done)
    saved = _saved_choice(bob)
    assert saved is not None and "openclaw" in saved, _args(bob, done)
    disabled = bob.apm("experimental", "disable", "openclaw")
    assert disabled.returncode == 0, _args(bob, disabled)

    removed = bob.apm("targets", "remove", "openclaw", "--local")

    assert removed.returncode == 0, _args(bob, removed)
    # #6912 Copilot (test :239): the choice stays saved, the explicit reduced set; an
    # absent choice would fall back to config or detection on the next install.
    assert _saved_choice(bob) == [name for name in saved if name != "openclaw"], _args(bob, removed)


def test_a_disabled_experimental_config_default_is_refused_for_a_local_remove(
    tmp_path: Path,
) -> None:
    # #6912 Copilot (harness_overlay:489; red at 3944022e: exit 0 and a saved choice):
    # with no saved choice, a `config set target` default stood in for the saved names, so
    # `remove --local` skipped the flag gate for a disabled experimental harness and wrote
    # a clone override. Only names saved in this clone are exempt.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    assert bob.apm("config", "set", "target", "openclaw").returncode == 0

    removed = bob.apm("targets", "remove", "openclaw", "--local")

    assert removed.returncode == 2, _args(bob, removed)
    assert "Unknown target 'openclaw'" in removed.stdout + removed.stderr, _args(bob, removed)
    assert _saved_choice(bob) is None, _args(bob, removed)


def test_a_disabled_experimental_harness_is_still_refused_as_a_personal_target(
    tmp_path: Path,
) -> None:
    # Negative control for the cell above: with its flag off, openclaw stays an
    # unknown target for --local too, exits 2 and saves nothing.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")

    added = bob.apm("targets", "add", "openclaw", "--local")

    assert added.returncode == 2, _args(bob, added)
    assert _saved_choice(bob) is None, _args(bob, added)  # not even an empty choice


def test_a_ci_install_leaves_a_saved_personal_target_untouched(tmp_path: Path) -> None:
    # #6608 QL R2c/R13 pin: CI=true never writes personal files and never touches a
    # SAVED personal target: its files, receipt and exclude block keep their bytes.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    added = bob.apm("targets", "add", "cursor", "--local")
    assert added.returncode == 0, _args(bob, added)
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    files = _receipted(bob, "cursor")
    assert files and all(p.is_file() for p in files), _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    before = (
        {p: p.read_bytes() for p in files},
        state.read_bytes(),
        _exclude_block(bob),
        world.lock_bytes(bob),
    )
    bob.env["CI"] = "true"

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    after = (
        {p: p.read_bytes() for p in files if p.is_file()},
        state.read_bytes(),
        _exclude_block(bob),
        world.lock_bytes(bob),
    )
    assert after == before, args
    assert "Removed" not in result.stdout + result.stderr, args


def test_personal_writes_are_named_in_the_tree_and_the_summary(tmp_path: Path) -> None:
    # #6608 QL R5 (Seat J): the team (copilot) commits its outputs; Bob's first install
    # writes his personal claude copy beside the adopted team one. The package's tree
    # line says the skill was integrated (never "(files unchanged)"), the summary counts
    # the personal writes, and the converged rerun says "No changes".
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with committed outputs")
    bob = world.dev("bob", harness="claude")

    first = bob.apm("install")
    again = bob.apm("install")

    args = (_args(bob, first), _args(bob, again))
    assert first.returncode == 0 and again.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    lines = first.stdout.splitlines()
    review = lines.index(next(line for line in lines if "[+] ./packages/review" in line))
    assert "(files unchanged)" not in lines[review + 1], args
    assert "personal file -> .claude/skills/review/SKILL.md" in lines[review + 1], args
    assert _summary_personal(first.stdout) == 1, args
    assert "No changes" in again.stdout, args


_CX_SKILL = _SKILL.replace("name: review", "name: cx")


@pytest.mark.req("req-tg-019")
@pytest.mark.parametrize("source", ["local", "git"])
def test_a_personal_only_dependency_on_the_teams_shared_root_is_withheld_and_named(
    tmp_path: Path, lifecycle_world, source: str
) -> None:
    # #6608 C3e, re-ruled by #5955 record 7778116911 (shared roots, #6612 FYmfb): team
    # [copilot] and a dependency whose own apm.yml says targets: [codex]. Bob's codex copy
    # would be a NEW file in .agents/skills, which the team's copilot reads, so it is
    # withheld before any write and named once; apm.yml and the lock stay byte-identical.
    # Control: the team-only package in the same run still prints "(files unchanged)".
    # (The tree naming personal files is pinned by
    # test_the_tree_names_exactly_the_personal_files_the_receipt_records.)
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    cx_manifest = "name: cx\nversion: 1.0.0\ntargets: [codex]\n"
    if source == "local":
        ana.write("packages/cx/apm.yml", cx_manifest)
        ana.write("packages/cx/SKILL.md", _CX_SKILL)
        cx_dep, cx_header = "    - path: ./packages/cx\n", "[+] ./packages/cx"
    else:
        tree = tmp_path / "cx-source"
        tree.mkdir()
        (tree / "apm.yml").write_text(cx_manifest, encoding="utf-8")
        (tree / "SKILL.md").write_text(_CX_SKILL, encoding="utf-8")
        world.base.services.publish("org/cx", tree, tag=None)
        cx_dep, cx_header = "    - org/cx\n", "[+] org/cx"
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n" + cx_dep,
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with a codex-only dependency")
    bob = world.dev("bob", harness=("copilot", "codex"))
    manifest, lock_before = (bob.project / "apm.yml").read_bytes(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    personal = bob.project / ".agents" / "skills" / "cx" / "SKILL.md"
    assert not personal.exists(), args
    withheld = [line for line in _warned(result) if "a team harness reads that folder" in line]
    assert len(withheld) == 1 and "your codex" in withheld[0], (withheld, args)
    assert cx_header.removeprefix("[+] ") in withheld[0], (withheld, args)
    lines = result.stdout.splitlines()
    review = lines.index(next(line for line in lines if "[+] ./packages/review" in line))
    assert lines[review + 1].strip() == "|-- (files unchanged)", args
    assert (bob.project / "apm.yml").read_bytes() == manifest, args
    assert world.lock_bytes(bob) == lock_before, args


def test_a_personal_only_package_without_skills_still_deploys_beside_a_shared_root(
    tmp_path: Path, lifecycle_world
) -> None:
    # #6865 review (overlay_withhold:965, QL FOLD): the shared-root veto judges a
    # package's PLANNED outputs, not every root its harness could use. Team [copilot]
    # and a [cursor]-only dependency that ships one instruction (.cursor/rules only,
    # nothing in .agents): Bob's personal cursor deploys it and nothing is withheld.
    # The vetoed shared-root case is pinned by the cell above.
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/rules/apm.yml", "name: rules\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write(
        "packages/rules/.apm/instructions/style.instructions.md",
        '---\napplyTo: "**/*.py"\ndescription: Style\n---\n\nUse four spaces.\n',
    )
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/rules\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with a cursor-only rules package")
    bob = world.dev("bob", harness=("copilot", "cursor"))
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".cursor" / "rules" / "style.mdc").is_file(), args
    assert not [line for line in _warned(result) if "a team harness reads" in line], args
    assert world.lock_bytes(bob) == lock_before, args


def test_a_native_skill_first_written_by_a_personal_sharer_counts_as_changed(
    tmp_path: Path,
) -> None:
    # #6608 C3f (Copilot FPpLh, QL R5 false credit): team [copilot] and
    # --target agent-skills,copilot. The personal agent-skills target writes the shared
    # .agents/skills root first and was not primary; copilot's later pass was skipped as
    # already deployed, so a newly written skill was reported "(files unchanged)".
    # Primary status comes from every harness sharing the root. Control: the converged
    # rerun says "(files unchanged)".
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n.agents/\n.github/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup without committed outputs")
    bob = world.dev("bob", harness="copilot")

    first = bob.apm("install", "--target", "agent-skills,copilot")
    again = bob.apm("install", "--target", "agent-skills,copilot")

    args = (_args(bob, first), _args(bob, again))
    assert first.returncode == 0 and again.returncode == 0, args
    assert (bob.project / ".agents" / "skills" / "review" / "SKILL.md").is_file(), args
    lines = first.stdout.splitlines()
    review = lines.index(next(line for line in lines if "[+] ./packages/review" in line))
    assert "(files unchanged)" not in lines[review + 1], args
    rerun = again.stdout.splitlines()
    converged = rerun.index(next(line for line in rerun if "[+] ./packages/review" in line))
    assert rerun[converged + 1].strip() == "|-- (files unchanged)", args


def test_a_restored_personal_file_is_named_never_reported_unchanged(tmp_path: Path) -> None:
    # #6608 C3d 2(b) (Seat J, red at 2d478699): a deleted personal skill came back on the
    # next install, yet its receipt bytes matched, so the run said "(files unchanged)"
    # and "No changes". A restore is a personal write: named and counted.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with committed outputs")
    bob = world.dev("bob", harness="claude")
    skill = bob.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert bob.apm("install").returncode == 0 and skill.is_file()
    skill.unlink()

    restored = bob.apm("install")
    again = bob.apm("install")

    args = (_args(bob, restored), _args(bob, again))
    assert restored.returncode == 0 and again.returncode == 0, args
    assert skill.is_file(), args
    assert _tree_personal(restored.stdout) == [".claude/skills/review/SKILL.md"], args
    assert "(files unchanged)" not in restored.stdout, args
    assert "No changes" not in restored.stdout, args
    assert _summary_personal(restored.stdout) == 1, args
    # Control: the converged rerun is still unchanged.
    assert _tree_personal(again.stdout) == [] and "No changes" in again.stdout, args


def _receipt_digests(dev: Dev) -> dict[str, str]:
    state = dev.project / ".git" / "apm" / "harness-overlay.json"
    if not state.is_file():
        return {}
    files = json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
    return {path: entry.get("sha256", "") for path, entry in files.items()}


def _tree_personal(output: str) -> list[str]:
    named: list[str] = []
    for line in output.splitlines():
        if "personal file" in line and "->" in line and line.lstrip().startswith("|--"):
            named.extend(p.strip() for p in line.split("->", 1)[1].split(","))
    return named


def _summary_personal(output: str) -> int:
    import re

    found = re.search(r"[Uu]pdated (\d+) personal files?", output)
    return int(found.group(1)) if found else 0


@pytest.mark.parametrize("world", ["skill-beside-team", "rules-and-sub-skills"])
def test_the_tree_names_exactly_the_personal_files_the_receipt_records(
    tmp_path: Path, world: str
) -> None:
    # #6608 QL R5 oracle (Seat J v2): for skills, rules and sub-skills, the personal
    # files a run writes (its receipt diff) == the paths the tree names under their
    # packages == the summary count; "(files unchanged)" never stands for a package
    # that wrote one, and the converged rerun names none.
    world_ = TeamWorld(tmp_path)
    ana = world_.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    deps = "    - path: ./packages/review\n"
    ana.write("packages/review/SKILL.md", _SKILL)
    if world == "rules-and-sub-skills":
        ana.write("packages/foo/apm.yml", "name: foo\nversion: 1.0.0\n")
        ana.write("packages/foo/.apm/instructions/foo.instructions.md", _RULE)
        ana.write("packages/foo/.apm/skills/foo-skill/SKILL.md", _SUB)
        ana.write("packages/p/apm.yml", "name: p\nversion: 1.0.0\n")
        ana.write("packages/p/.apm/skills/p-skill/SKILL.md", _SUB.replace("foo-skill", "p-skill"))
        deps += "    - path: ./packages/foo\n    - path: ./packages/p\n"
    ana.write(
        "apm.yml", f"name: team\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n  apm:\n{deps}"
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with committed outputs")
    bob = world_.dev("bob", harness="claude")
    before = _receipt_digests(bob)

    first = bob.apm("install")

    after = _receipt_digests(bob)
    written = sorted(p for p, digest in after.items() if before.get(p) != digest)
    args = (_args(bob, first), written)
    assert first.returncode == 0, args
    assert written, args
    named = _tree_personal(first.stdout)
    assert sorted(named) == written and len(named) == len(set(named)), args
    # Each personal path appears once in the tree: only on its package's personal line.
    tree = [ln for ln in first.stdout.splitlines() if ln.lstrip().startswith("|--")]
    for path in written:
        root = path.rsplit("/", 2)[0] + "/"
        assert sum(path in ln for ln in tree) == 1, (path, args)
        assert not [ln for ln in tree if root in ln and "personal file" not in ln], (root, args)
    assert _summary_personal(first.stdout) == len(written), args
    assert "(files unchanged)" not in first.stdout, args
    again = bob.apm("install")
    assert _tree_personal(again.stdout) == [] and "No changes" in again.stdout, _args(bob, again)


def test_a_ci_frozen_install_refuses_and_keeps_a_personal_copy_it_did_not_record(
    tmp_path: Path,
) -> None:
    # #6608 QL R15 (Seat J): Bob installs a package for a personal harness whose folder
    # the team also deploys into; a CI --frozen install then refuses (rc 1), names the
    # unrecorded path, keeps the personal bytes, apm.yml and the lock, and its tip never
    # claims a removal.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("apm.yml", "name: team\nversion: 1.0.0\ntargets: [copilot]\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="copilot")
    bob.write("pkgs/h/SKILL.md", _SKILL.replace("name: review", "name: h"))
    personal = bob.apm("install", "./pkgs/h", "--target", "agent-skills")
    assert personal.returncode == 0, _args(bob, personal)
    copy = bob.project / ".agents" / "skills" / "h" / "SKILL.md"
    assert copy.is_file(), _args(bob, personal)
    kept = (copy.read_bytes(), (bob.project / "apm.yml").read_bytes(), world.lock_bytes(bob))
    bob.env["CI"] = "true"

    frozen = bob.apm("install", "--frozen")

    args = (_args(bob, personal), _args(bob, frozen))
    output = frozen.stdout + frozen.stderr
    assert frozen.returncode == 1, args
    assert ".agents/skills/h is deployed by this install but not recorded" in output, args
    assert (
        copy.read_bytes(),
        (bob.project / "apm.yml").read_bytes(),
        world.lock_bytes(bob),
    ) == kept
    assert "removed again" not in output, args


@pytest.mark.req("req-tg-019")
@pytest.mark.parametrize("state", ["plain-exclude", "gitignore-negation", "force-added"])
def test_audit_suppresses_a_personal_file_only_when_git_ignores_it(
    tmp_path: Path, state: str
) -> None:
    # #6608 QL _heD (privacy): an exclude-block line is not proof; git's effective ignore
    # decides. A .gitignore negation or a force-added (tracked) path keeps the line but
    # git stages the file, so the unmanaged-files check REPORTS it; a plain exclude is
    # still suppressed (the control).
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    rel = next(p for p in _receipt_digests(bob) if p.endswith("SKILL.md"))
    assert f"/{rel}" in (_exclude_block(bob) or []), _args(bob, first)
    if state == "gitignore-negation":
        gitignore = bob.project / ".gitignore"
        gitignore.write_text(gitignore.read_text(encoding="utf-8") + f"!/{rel}\n", "utf-8")
    elif state == "force-added":
        bob.git("add", "-f", rel)
    policy = tmp_path / "unmanaged-policy.yml"
    policy.write_text(
        'name: warn\nversion: "1.0"\nenforcement: warn\nunmanaged_files:\n  action: warn\n'
        "  directories: [.agents]\n",
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    audit = bob.apm("audit", "--ci")

    args = _args(bob, audit)
    assert f"/{rel}" in (_exclude_block(bob) or []), args
    line = next(ln for ln in audit.stdout.splitlines() if "| unmanaged-files" in ln)
    assert ("1 unmanaged file(s) found" in line) is (state != "plain-exclude"), (line, args)


def _failing_check_ignore(dev: Dev, tmp_path: Path) -> None:
    """Put a git on *dev*'s PATH whose ``check-ignore --stdin`` probe fails, as a broken
    or timed-out git would; every other git command runs the real git."""
    _failing_git_subcommand(dev, tmp_path, "check-ignore")


def _failing_git_subcommand(dev: Dev, tmp_path: Path, subcommand: str) -> None:
    """Put a git on *dev*'s PATH whose *subcommand* fails (exit 128); every other git
    command runs the real git."""
    import shutil
    import stat

    real = shutil.which("git")
    shim = tmp_path / f"failing-git-{subcommand}"
    shim.mkdir()
    git = shim / "git"
    git.write_text(
        "#!/bin/sh\n"
        f'for arg in "$@"; do [ "$arg" = {subcommand} ] && exit 128; done\n'
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    git.chmod(git.stat().st_mode | stat.S_IEXEC)
    dev.env["PATH"] = f"{shim}{os.pathsep}{dev.env['PATH']}"


def test_unknown_tracking_never_lets_a_receipted_personal_file_be_overwritten(
    tmp_path: Path,
) -> None:
    # #6608 (#6761 FT9Y9, QL, data): a receipt-proven personal file later force-added to
    # git, then a run where git ls-files cannot answer: "managed" never outranks "cannot
    # prove it is untracked". The changed source is not written over it; one [!] names it.
    if os.name == "nt":
        pytest.skip("the failing git is a POSIX shell script")
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    rel = ".agents/skills/review/SKILL.md"
    personal = bob.project / rel
    assert rel.lstrip("/") in {p.lstrip("/") for p in _receipt_digests(bob)}
    bob.git("add", "-f", rel)
    before = personal.read_bytes()
    bob.write("packages/review/SKILL.md", _SKILL + "A newer line.\n")
    _failing_git_subcommand(bob, tmp_path, "ls-files")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert personal.read_bytes() == before, args
    lines = (result.stdout + result.stderr).splitlines()
    said = [ln for ln in lines if "[!]" in ln and rel in ln]
    assert len(said) == 1 and "could not" in said[0], (said, args)


@pytest.mark.req("req-tg-019")
@pytest.mark.parametrize("tracked", [True, False])
def test_a_force_added_personal_file_is_unmanaged_under_deny(tmp_path: Path, tracked: bool) -> None:
    # #6836 FYuqz (policy): a receipt-proven, unchanged personal file that git now
    # tracks is no longer personal. Under unmanaged_files: deny the install refuses
    # (rc 1) and names it, as the audit does; its bytes and the lock never move.
    # Control: left untracked it stays personal and the install passes.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    # Bob's receipted personal skill under .agents/, which the policy below governs.
    rel = next(
        (
            p.lstrip("/")
            for p in sorted(_receipt_digests(bob))
            if p.lstrip("/").startswith(".agents/")
        ),
        None,
    )
    assert rel is not None, (sorted(_receipt_digests(bob)), _args(bob, first))
    if tracked:
        bob.git("add", "-f", rel)
    source = tmp_path / "deny-policy.yml"
    source.write_text(
        'name: deny\nversion: "1.0"\nenforcement: block\nunmanaged_files:\n  action: deny\n'
        "  directories: [.agents]\n",
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(source)
    before, lock_before = (bob.project / rel).read_bytes(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert (bob.project / rel).read_bytes() == before, args
    assert world.lock_bytes(bob) == lock_before, args
    named = [line for line in (result.stdout + result.stderr).splitlines() if rel in line]
    if not tracked:
        assert result.returncode == 0, args
        assert not [line for line in named if "unmanaged_files.action: deny" in line], args
        return
    assert result.returncode == 1, args
    assert [line for line in named if "unmanaged_files.action: deny" in line], (named, args)


@pytest.mark.parametrize("mode", ["negated", "unknown", "control"])
def test_an_install_never_writes_the_personal_file_a_gitignore_negation_keeps_stageable(
    tmp_path: Path, mode: str
) -> None:
    # #6608 C3d clause (e) (privacy): a team .gitignore negation outranks
    # .git/info/exclude, so a personal copy of that path would stay stageable by
    # `git add -A`. The install never writes it and names the path and the negating
    # rule on one [!] line; the other personal file is written and ignored. C3f
    # (#6613 thread): when git check-ignore cannot answer, the path may be negated, so
    # every personal path is withheld and named, never written. Control: without the
    # negation every personal file is written and ignored.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    negated, other = ".agents/skills/review/SKILL.md", ".agents/skills/review/notes.md"
    ana.write("packages/review/notes.md", "Notes.\n")
    gitignore = f"apm_modules/\n!/{negated}\n" if mode == "negated" else "apm_modules/\n"
    ana.write(".gitignore", gitignore)
    assert ana.apm("install").returncode == 0
    ana.commit_push("team ships skill notes")
    bob = world.dev("bob", harness="cursor")
    if mode == "unknown":
        if os.name == "nt":
            pytest.skip("the failing git is a POSIX shell script")
        _failing_check_ignore(bob, tmp_path)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    lines = (result.stdout + result.stderr).splitlines()
    named = [ln for ln in lines if "[!]" in ln and negated in ln]
    written = [rel for rel in (negated, other) if (bob.project / rel).exists()]
    if mode == "unknown":
        assert written == [], (written, args)
        for rel in (negated, other):
            said = [ln for ln in lines if "[!]" in ln and rel in ln]
            assert len(said) == 1 and "could not" in said[0], (said, args)
        return
    if mode == "negated":
        assert written == [other], (written, args)
        assert len(named) == 1, (named, args)
        assert f".gitignore:2:!/{negated}" in named[0] and "Not writing" in named[0], args
    else:
        assert written == [negated, other] and named == [], (written, named, args)
    assert (bob.project / other).read_text(encoding="utf-8") == "Notes.\n", args
    assert not [ln for ln in lines if "[!]" in ln and other in ln], args
    for rel in written:
        assert bob.git("check-ignore", "-q", rel, check=False).returncode == 0, (rel, args)
    status = bob.git("status", "--porcelain", "--untracked-files=all").stdout
    assert ".agents/" not in status, (status, args)


def test_apms_unchanged_personal_copy_with_a_crlf_member_updates(tmp_path: Path) -> None:
    # #6608 9Zis: a skill member deployed byte-for-byte with CRLF endings must be
    # receipted by the deployment record's own (CRLF-normalized) digest, so the next
    # install reads APM's unchanged personal copy as unchanged and updates it.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/review/notes.md", "line one\r\nline two\r\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("a CRLF skill member")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    skill = next(bob.project / p for p in _receipt_digests(bob) if p.endswith("review/SKILL.md"))
    assert b"\r\n" in (skill.parent / "notes.md").read_bytes(), _args(bob, first)
    ana.write("packages/review/notes.md", "line one\r\nline two\r\nline three\r\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("the CRLF member grows")
    bob.pull()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    notes = (skill.parent / "notes.md").read_bytes()
    assert b"line three" in notes, ("the personal copy did not update", args)


def _bytes_by_path(dev: Dev) -> dict[str, bytes]:
    skip = (".git/", "apm_modules/")
    return {
        p.relative_to(dev.project).as_posix(): p.read_bytes()
        for p in dev.project.rglob("*")
        if p.is_file() and not p.relative_to(dev.project).as_posix().startswith(skip)
    }


@pytest.mark.parametrize("shape", ["native-skill", "apm-skills", "both"])
@pytest.mark.parametrize(
    ("team", "personal"), [("copilot", "kiro"), ("claude", "cursor"), ("copilot", "claude")]
)
def test_every_integrated_line_names_a_root_the_run_wrote(
    tmp_path: Path, team: str, personal: str, shape: str
) -> None:
    # #6608 QL R5 class oracle (Seat J v2, C2a'): with the team's outputs committed, a
    # personal --target run writes only personal files. Every "integrated -> <root>"
    # line names a root under which this run wrote a file (none here), and every
    # personal path is named exactly once, on its package's personal line.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness=team)
    ana.write(".gitignore", "apm_modules/\n")
    deps = "    - path: ./packages/p\n"
    ana.write("packages/p/apm.yml", "name: p\nversion: 1.0.0\n")
    ana.write("packages/p/.apm/instructions/p.instructions.md", _RULE)
    if shape in ("native-skill", "both"):
        ana.write("packages/review/SKILL.md", _SKILL)
        deps += "    - path: ./packages/review\n"
    if shape in ("apm-skills", "both"):
        ana.write("packages/foo/apm.yml", "name: foo\nversion: 1.0.0\n")
        ana.write("packages/foo/.apm/skills/foo-skill/SKILL.md", _SUB)
        deps += "    - path: ./packages/foo\n"
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{team}]\ndependencies:\n  apm:\n{deps}",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with committed outputs")
    bob = world.dev("bob", harness=team)
    before, receipt = _bytes_by_path(bob), _receipt_digests(bob)

    result = bob.apm("install", "--target", personal)

    after = _bytes_by_path(bob)
    changed = {p for p, data in after.items() if before.get(p) != data}
    written = sorted(p for p, d in _receipt_digests(bob).items() if receipt.get(p) != d)
    args = (_args(bob, result), sorted(changed), written)
    assert result.returncode == 0, args
    tree = [ln.strip() for ln in result.stdout.splitlines() if ln.lstrip().startswith("|--")]
    for line in tree:
        if "integrated ->" in line:
            roots = [r.strip() for r in line.split("->", 1)[1].split(",")]
            assert all(any(c.startswith(r) for c in changed) for r in roots), (line, args)
    named = _tree_personal(result.stdout)
    assert written and sorted(named) == written, args
    for path in written:
        assert sum(path in ln for ln in tree) == 1, (path, args)


def test_saved_harnesses_sharing_a_destination_keep_the_fast_replay(tmp_path: Path) -> None:
    # #6608 QL FERkR (perf): saved codex and cursor share .agents/skills, so one receipt
    # row serves both. The fast-replay check counts every consumer, so after a full
    # install neither harness is "unserved" and an unchanged install may replay.
    from apm_cli.install.overlay_withhold import unserved_personal
    from apm_cli.models.apm_package import APMPackage

    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    for harness in ("codex", "cursor"):
        added = bob.apm("targets", "add", harness, "--local")
        assert added.returncode == 0, _args(bob, added)
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    consumers = {
        tuple(sorted({e["harness"], *e.get("shared", [])}))
        for e in state["receipt"]["files"].values()
    }
    assert ("codex", "cursor") in consumers, (consumers, _args(bob, first))

    unserved = unserved_personal(bob.project, APMPackage.from_apm_yml(bob.project / "apm.yml"))

    assert unserved == [], (unserved, _args(bob, first))


def test_a_refused_first_install_never_saves_the_detected_choice(tmp_path: Path) -> None:
    # #6608 QL FDbGS (I7): a claude-only policy refuses the first install that detected
    # cursor (installed in Bob's home); the detected choice is saved only when an
    # install commits, so a refused run leaves no saved choice behind.
    # Rule (e) pending QL (#5955 clause 8): a detected harness the policy refuses is now
    # withheld and the team install commits (rc 0); the withheld choice is still not saved.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    policy = tmp_path / "claude-only.yml"
    policy.write_text(
        'name: claude-only\nversion: "1.0"\nenforcement: block\n'
        "compilation:\n  target:\n    allow:\n      - claude\n",
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    saved = json.loads(state.read_text("utf-8")).get("choice") if state.is_file() else None
    assert not saved, (saved, args)


def test_a_non_utf8_exclude_file_keeps_its_bytes_and_gets_the_block(tmp_path: Path) -> None:
    # #6608 QL FERjR (privacy): a CP1252 comment in .git/info/exclude is kept byte for
    # byte, and APM's block is still written there, so the personal files stay ignored.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    exclude = bob.project / ".git" / "info" / "exclude"
    foreign = b"# caf\xe9 notes (cp1252)\n"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_bytes(foreign)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert exclude.read_bytes().startswith(foreign), args
    personal = [p for p in _receipt_digests(bob) if p.endswith("SKILL.md")]
    assert personal and f"/{personal[0]}" in (_exclude_block(bob) or []), args
    assert not [ln for ln in bob.status() if personal[0] in ln], (bob.status(), args)


def test_a_failed_exclude_write_publishes_no_receipt(tmp_path: Path) -> None:
    # #6608 QL FERjR: the ignore block is written before the receipt. The exclude write
    # fails at the exclude itself (a folder stands at .git/info/exclude): every personal
    # write is withheld with one [!] (QL FPpIu, J's FN7M0), the team install goes on,
    # and no receipt is published. The ordering itself is mutation-proven at the
    # owner (test_harness_overlay_rules.py::test_a_failed_exclude_write_publishes_no_receipt).
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    exclude = bob.project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.unlink(missing_ok=True)
    exclude.mkdir()

    result = bob.apm("install")

    args = _args(bob, result)
    said = [ln for ln in result.stdout.splitlines() if ln.startswith("[!]")]
    assert result.returncode == 0, args
    assert len(said) == 1 and ".git/info/exclude" in said[0], (said, args)
    assert not (bob.project / ".agents" / "skills" / "review" / "SKILL.md").exists(), args
    assert _receipt_digests(bob) == {}, args


def _linked_worktree(bob: Dev, tmp_path: Path) -> Dev:
    """A linked worktree of Bob's clone, run as Bob (same home), on its own branch."""
    import copy

    path = tmp_path / "bob-wt"
    bob.git("worktree", "add", "-q", "-b", "wt", str(path))
    other = copy.copy(bob)
    other.project = path
    return other


@pytest.mark.parametrize("linked", [True, False], ids=["linked-worktree", "single"])
def test_a_personal_exclusion_names_the_worktrees_it_also_hides_from(
    tmp_path: Path, linked: bool
) -> None:
    # #6608 QL FDbE3: linked worktrees share .git/info/exclude, so a newly excluded
    # personal path is ignored in the other worktrees too; that is said once, never
    # silently. A clone with one worktree prints nothing about it.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    if linked:
        _linked_worktree(bob, tmp_path)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    lines = [
        ln
        for ln in result.stdout.splitlines()
        if "also ignored in this repo's other worktrees" in ln
    ]
    assert len(lines) == (1 if linked else 0), (lines, args)
    if linked:
        assert "[!]" in lines[0] and ".agents/skills/review/SKILL.md" in lines[0], args


@_known(
    "FDbE3: linked worktrees share .git/info/exclude, so a personal exclusion in one hides "
    "a team output in another (per-worktree exclusion is a design follow-up)",
    r"team output hidden by the shared exclude",
)
def test_a_team_output_in_another_worktree_stays_stageable(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    other = _linked_worktree(bob, tmp_path)
    assert bob.apm("install").returncode == 0  # cursor is personal in Bob's main worktree
    manifest = other.project / "apm.yml"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text.replace("targets: [claude]", "targets: [claude, cursor]"), "utf-8")

    result = other.apm("install")  # in the linked worktree cursor is a team target

    args = _args(other, result)
    assert result.returncode == 0, args
    status = other.git("status", "--porcelain", "--untracked-files=all").stdout
    assert ".agents/skills/review/SKILL.md" in status, (
        "team output hidden by the shared exclude",
        args,
    )


def test_an_install_that_only_writes_personal_files_says_so(tmp_path: Path) -> None:
    # #6608 QL F2: a run whose only writes are personal files never reports
    # "No changes"; the summary counts them.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    assert bob.apm("install").returncode == 0
    added = bob.apm("targets", "add", "cursor", "--local")
    assert added.returncode == 0, _args(bob, added)

    result = bob.apm("install")

    args = _args(bob, result)
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, args
    assert any(p.is_file() for p in _receipted(bob, "cursor")), args
    assert "No changes -- install state already up to date" not in text, args
    assert "personal file" in text, args
    # Negative control: the converged rerun writes nothing and says so.
    again = bob.apm("install")
    assert "No changes -- install state already up to date" in again.stdout, _args(bob, again)


@pytest.mark.req("req-tg-019")
def test_personal_outputs_are_kept_out_of_git_by_one_managed_block(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    block = _exclude_block(bob)
    assert block is not None, f"no APM-managed personal harness block in .git/info/exclude: {args}"
    for line in block:
        # Exact anchored file paths, never folders or globs.
        assert line.startswith("/") and not line.endswith("/"), (line, args)
        assert not any(char in line for char in "*?["), (line, args)
        assert (bob.project / line[1:]).is_file(), (line, args)
    assert bob.status() == [], args


@pytest.mark.req("req-tg-019")
def test_a_personal_output_never_overwrites_a_tracked_file(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    tracked = ".agents/skills/review/SKILL.md"
    ana.write(tracked, "# The team's own copy\n")
    ana.commit_push("team keeps its own skill copy")
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    output = f"{result.stdout}\n{result.stderr}"
    assert tracked in output and "[!]" in output, f"no skipped-tracked line: {args}"
    assert (bob.project / tracked).read_text(encoding="utf-8") == "# The team's own copy\n"
    assert bob.status() == [], args


@pytest.mark.req("req-tg-019")
def test_removing_a_personal_harness_cleans_only_its_files(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    install = bob.apm("install")
    assert install.returncode == 0, _args(bob, install)
    # Precondition: the overlay deployed, so the removal below has something to retire.
    oracles.harness_receives(bob, "cursor", ["review"], args=_args(bob, install))
    team_before = {
        path: digest
        for path, digest in bob.snapshot().items()
        if not path.startswith((".agents/", ".cursor/"))
    }
    lock_before = world.lock_bytes(bob)

    result = bob.apm("targets", "remove", "cursor", "--local")

    args = _args(bob, result)
    assert result.returncode == 0, f"targets remove cursor --local exited {result.returncode}"
    after = bob.snapshot()
    assert not [path for path in after if path.startswith((".agents/", ".cursor/"))], args
    assert {p: d for p, d in after.items() if p in team_before} == team_before, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert _exclude_block(bob) is None, args
    oracles.no_cross_dev_deletes(bob, args=args)


def test_removing_a_personal_harness_retires_an_untouched_crlf_copy(tmp_path: Path) -> None:
    # #6913 Copilot thread 2 (#5955): a receipt records the canonical digest (CRLF read as
    # LF), so retirement compares through the same owner; an untouched personal copy of a
    # CRLF skill retires instead of reading as a user edit and staying behind.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    crlf = _SKILL.replace("\n", "\r\n").encode("utf-8")
    (ana.project / "packages" / "review" / "SKILL.md").write_bytes(crlf)
    relocked = ana.apm("install")
    assert relocked.returncode == 0, _args(ana, relocked)
    ana.commit_push("the team skill uses CRLF line endings")
    bob = world.dev("bob", harness="cursor")
    install = bob.apm("install")
    assert install.returncode == 0, _args(bob, install)
    personal = [
        path
        for path in bob.snapshot()
        if path.startswith((".agents/", ".cursor/")) and path.endswith("SKILL.md")
    ]
    # Precondition: the personal copy really holds CRLF bytes.
    assert personal and b"\r\n" in (bob.project / personal[0]).read_bytes(), _args(bob, install)

    result = bob.apm("targets", "remove", "cursor", "--local")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not [path for path in bob.snapshot() if path.startswith((".agents/", ".cursor/"))], args
    assert _exclude_block(bob) is None, args


@pytest.mark.req("req-tg-019")
def test_a_tracked_shared_config_withholds_only_that_output(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write(".cursor/mcp.json", '{"mcpServers": {}}\n')
    ana.write(".cursor/hooks.json", '{"version": 1, "hooks": {}}\n')
    ana.commit_push("team shares Cursor config files")
    bob = world.dev("bob", harness="cursor")
    before, lock_before = bob.snapshot(), world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    output = f"{result.stdout}\n{result.stderr}"
    for path in (".cursor/mcp.json", ".cursor/hooks.json"):
        assert f"git tracks {path}" in output, (path, args)
        assert bob.snapshot()[path] == before[path], (path, args)
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.status() == [], args


def test_promoting_a_personal_harness_retires_its_receipt_and_exclude_lines(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    assert _exclude_block(bob), _args(bob, first)

    add = bob.apm("targets", "add", "cursor")
    result = bob.apm("install")

    args = (_args(bob, add), _args(bob, result))
    assert add.returncode == 0 and result.returncode == 0, args
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    saved = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    files = saved.get("receipt", {}).get("files", {})
    assert not [p for p, e in files.items() if e["harness"] == "cursor"], (files, args)
    assert not _exclude_block(bob), args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX symlink stands in for an unwritable exclude")
@pytest.mark.parametrize("exclude", ["refused", "healthy"])
def test_a_promotion_that_fails_midway_leaves_apm_yml_and_the_receipt_as_they_were(
    tmp_path: Path, exclude: str
) -> None:
    # #6608 C3g (Copilot FSN2O, QL data): `apm targets add cursor` replaced apm.yml
    # first, then promoted the personal state, so a .git/apm or exclude failure left
    # apm.yml declaring cursor while cursor's receipt and exclude lines were half gone.
    # Every promotion step that can fail runs first and the manifest is replaced last;
    # on a failure both stay byte-equal. Control: a healthy exclude promotes.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    manifest, saved = (bob.project / "apm.yml").read_bytes(), state.read_bytes()
    if exclude == "refused":
        info = bob.project / ".git" / "info"
        (info / "exclude").rename(info / "exclude.real")
        (info / "exclude").symlink_to(info / "exclude.real")  # a linked exclude is refused

    add = bob.apm("targets", "add", "cursor")

    args = _args(bob, add)
    if exclude == "healthy":
        assert add.returncode == 0, args
        assert b"cursor" in (bob.project / "apm.yml").read_bytes(), args
        return
    assert add.returncode != 0, args
    assert (bob.project / "apm.yml").read_bytes() == manifest, args
    assert state.read_bytes() == saved, args


@pytest.mark.skipif(os.name == "nt", reason="a POSIX symlink stands in for an unwritable exclude")
@pytest.mark.parametrize("frozen", [False, True], ids=["plain", "frozen"])
def test_a_team_only_install_with_a_linked_exclude_keeps_the_one_off_personal_files(
    tmp_path: Path, frozen: bool
) -> None:
    # #6608 FXQej (C3i: personal failures never abort and never half-apply): after a
    # one-off --target cursor, a team-only install retires cursor's files; with a linked
    # .git/info/exclude the receipt cannot be saved, so it deleted the files and then
    # raised. It now fails closed: files, receipt and exclude stay, one [!] names it,
    # and the team install succeeds.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    one_off = bob.apm("install", "--target", "cursor")
    assert one_off.returncode == 0, _args(bob, one_off)
    personal = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    assert personal.is_file(), _args(bob, one_off)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    info = bob.project / ".git" / "info"
    (info / "exclude").rename(info / "exclude.real")
    (info / "exclude").symlink_to(info / "exclude.real")
    saved, exclude = state.read_bytes(), (info / "exclude.real").read_bytes()
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", *(["--frozen"] if frozen else []))

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Traceback" not in result.stdout + result.stderr, args
    assert personal.is_file(), args
    assert state.read_bytes() == saved, args
    assert (info / "exclude.real").read_bytes() == exclude, args
    assert world.lock_bytes(bob) == lock_before, args
    warned = [ln for ln in result.stdout.splitlines() if "[!]" in ln and "exclude" in ln]
    assert len(warned) == 1, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args


def test_a_harness_installed_later_is_named_once_and_never_picked_up(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    quiet = bob.apm("install")
    assert "Found " not in quiet.stdout, _args(bob, quiet)  # control: nothing new
    (bob.home / ".codex").mkdir()

    later = bob.apm("install")
    again = bob.apm("install")

    args = (_args(bob, later), _args(bob, again))
    hints = [line for line in later.stdout.splitlines() if "Found codex" in line]
    assert len(hints) == 1 and "apm targets add codex --local" in hints[0], args
    assert "Found codex" not in again.stdout, args
    assert not (bob.project / ".codex").exists(), args


@pytest.mark.req("req-tg-019")
def test_a_home_codex_with_no_saved_choice_is_a_personal_target(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="codex")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1 and "codex yours, installed in your home folder" in selection[0], (
        selection,
        args,
    )
    oracles.harness_receives(bob, "codex", ["review"], args=args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.status() == [], args


@pytest.mark.req("req-tg-019")
def test_outside_git_a_home_harness_is_no_personal_target_and_apm_home_is_untouched(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="codex")
    shutil.rmtree(bob.project / ".git")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "yours" not in result.stdout, args
    # I5: a project-scope install outside git keeps no per-clone state in APM home.
    assert not (bob.home / ".apm" / "projects").exists(), args


def test_a_dry_run_with_a_home_harness_spawns_and_writes_nothing(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="codex")
    before = bob.snapshot()
    git_before = sorted(
        p.relative_to(bob.project).as_posix() for p in (bob.project / ".git").rglob("*")
    )

    result = bob.apm("install", "--dry-run")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "BUG" not in result.stdout + result.stderr, args
    assert bob.snapshot() == before, args
    git_after = sorted(
        p.relative_to(bob.project).as_posix() for p in (bob.project / ".git").rglob("*")
    )
    assert git_after == git_before, args


@pytest.mark.req("req-tg-019")
def test_a_personal_harness_never_puts_the_projects_own_outputs_in_the_team_lock(
    tmp_path: Path,
) -> None:
    # T1 (#6608 review): local .apm/ outputs follow the same team/personal split.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write(".apm/skills/house-style/SKILL.md", _SKILL.replace("review", "house-style"))
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("local skill")
    bob = world.dev("bob", harness="claude")
    lock_before = world.lock_bytes(bob)
    add = bob.apm("targets", "add", "cursor", "--local")

    result = bob.apm("install")

    args = (_args(bob, add), _args(bob, result))
    assert add.returncode == 0 and result.returncode == 0, args
    oracles.harness_receives(bob, "cursor", ["review", "house-style"], args=args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert bob.status() == [], args
    lock_text = (world.lock_bytes(bob) or b"").decode("utf-8")
    assert ".cursor/" not in lock_text, args


def test_a_personal_target_never_adds_servers_to_a_tracked_mcp_file(tmp_path: Path) -> None:
    # #6608 review: a withheld tracked .cursor/mcp.json keeps its bytes.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(".cursor/mcp.json", '{\n  "mcpServers": {}\n}\n')
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with a shared cursor mcp file")
    bob = world.dev("bob", harness="claude")
    shared = (bob.project / ".cursor" / "mcp.json").read_bytes()

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".cursor" / "mcp.json").read_bytes() == shared, args
    assert " .cursor/mcp.json" not in "\n".join(bob.status()), (bob.status(), args)


@pytest.mark.parametrize("harness", ["kiro", "cursor"])
def test_a_personal_target_names_the_mcp_servers_it_does_not_get(
    tmp_path: Path, harness: str
) -> None:
    # #6608 QL R9 (Seat J): MCP config is written for the team's targets only, so a
    # personal --target with an MCP dependency names that once, never silently, and
    # writes no personal MCP config.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with an mcp server")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install", "--target", harness)

    args = _args(bob, result)
    assert result.returncode == 0, args
    text = " ".join((result.stdout + result.stderr).split())
    line = f"MCP servers are not configured for {harness}:"
    assert text.count(line) == 1, args
    receipt = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert not [p for p in receipt["receipt"]["files"] if "mcp" in p.lower()], args


@pytest.mark.parametrize("dry_run", [False, True], ids=["install", "dry-run"])
@pytest.mark.parametrize("harness", ["kiro", "cursor"])
def test_a_detected_personal_harness_names_the_mcp_servers_it_does_not_get(
    tmp_path: Path, harness: str, dry_run: bool
) -> None:
    # #6608 R9 on the implicit path: Bob names no --target; his detected harness is
    # personal and gets the package's files but no MCP config, which the run names
    # once, as it does for a personal --target.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with an mcp server")
    bob = world.dev("bob", harness=harness)

    result = bob.apm("install", *(["--dry-run"] if dry_run else []))

    args = _args(bob, result)
    assert result.returncode == 0, args
    if not dry_run:
        oracles.harness_receives(bob, harness, ["review"], args=args)
    text = " ".join((result.stdout + result.stderr).split())
    assert text.count(f"MCP servers are not configured for {harness}:") == 1, args


@pytest.mark.parametrize("dry_run", [False, True], ids=["install", "dry-run"])
def test_a_personal_harness_without_mcp_to_withhold_gets_no_mcp_hint(
    tmp_path: Path, dry_run: bool
) -> None:
    # Control for #6608 R9: with no MCP dependency nothing is withheld from the
    # personal harness, so neither the install nor its preview names MCP.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install", *(["--dry-run"] if dry_run else []))

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "MCP servers are not configured" not in result.stdout + result.stderr, args


def _repo_state(dev: Dev) -> dict[str, str]:
    """The checkout plus the overlay state git keeps: .git/info/exclude and .git/apm."""
    state = dict(dev.snapshot())
    git = dev.project / ".git"
    for path in sorted([git / "info" / "exclude", *(git / "apm").rglob("*")]):
        if path.is_file():
            state[path.relative_to(dev.project).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    return state


@pytest.mark.parametrize("first_run", [True, False], ids=["first-run", "after-install"])
def test_a_dry_run_naming_withheld_mcp_writes_nothing(tmp_path: Path, first_run: bool) -> None:
    # #6926 (QL): the dry run makes the personal selection only to name withheld MCP;
    # the checkout, .git/info/exclude and every .git/apm record stay byte-identical.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with an mcp server")
    bob = world.dev("bob", harness="cursor")
    if not first_run:
        assert bob.apm("install").returncode == 0
    before = _repo_state(bob)

    result = bob.apm("install", "--dry-run")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "MCP servers are not configured for cursor:" in result.stdout + result.stderr, args
    assert _repo_state(bob) == before, args


@pytest.mark.req("req-tg-019")
def test_a_personal_mcp_only_target_never_enters_the_team_lock(tmp_path: Path) -> None:
    # #6608 QL 8eVL (I1): --target intellij maps to the personal copilot profile; the
    # MCP decision compares it through that profile, so no JetBrains service record
    # enters the team lock (the team is claude) and the lock keeps its bytes.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with an mcp server")
    bob = world.dev("bob", harness="claude")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", "--target", "intellij")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert world.lock_bytes(bob) == lock_before, args
    assert "intellij" not in (world.lock_bytes(bob) or b"").decode("utf-8"), args


_SESSION_HOOK = (
    '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo t"}]}]}}\n'
)


@pytest.mark.parametrize("hooks", [True, False], ids=["package-hooks", "no-hooks"])
def test_a_withheld_imported_hook_is_named_once_only_when_hooks_exist(
    tmp_path: Path, hooks: bool
) -> None:
    # #6608 review: personal cursor hooks would double-run with the team's claude ones.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    if hooks:
        ana.write("packages/review/.apm/hooks/session.json", _SESSION_HOOK)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    named = [line for line in result.stdout.splitlines() if "your cursor hooks" in line]
    assert len(named) == (1 if hooks else 0), (named, args)
    assert not (bob.project / ".cursor" / "hooks.json").exists(), args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)


def test_a_converged_install_writes_no_overlay_state(tmp_path: Path) -> None:
    # I2 (#6608 R3): per-clone state is written only when it changes, never for nothing.
    world = TeamWorld(tmp_path)
    _team_project(world)
    carol = world.dev("carol", harness="claude")
    bob = world.dev("bob", harness="cursor")
    first = (carol.apm("install"), bob.apm("install"))
    assert all(r.returncode == 0 for r in first), [
        _args(d, r) for d, r in zip((carol, bob), first, strict=True)
    ]
    assert not (carol.project / ".git" / "apm").exists(), _args(carol, first[0])
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    exclude = bob.project / ".git" / "info" / "exclude"
    stamps = [(p, p.stat().st_mtime_ns) for p in (state, exclude)]

    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0, args
    assert [(p, p.stat().st_mtime_ns) for p, _ in stamps] == stamps, args


@pytest.mark.parametrize("op", ["apply", "retire"])
@pytest.mark.parametrize("personal", ["codex", "cursor", "opencode", "gemini"])
def test_a_personal_harness_on_the_shared_skills_root_never_takes_the_teams_files(
    tmp_path: Path, personal: str, op: str
) -> None:
    # #6608 (B)/P3: .agents/skills is copilot's (team) root; a personal harness that
    # also reads it never records, retires or unlocks the team's skill there.
    world = TeamWorld(tmp_path)
    _team_project(world, declared=("copilot",))
    bob = world.dev("bob", harness=personal)
    team_skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    lock_before = world.lock_bytes(bob)
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    skill_before = team_skill.read_bytes()

    result = (
        bob.apm("install") if op == "apply" else bob.apm("targets", "remove", personal, "--local")
    )

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert team_skill.read_bytes() == skill_before, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    files = (
        json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
        if state.is_file()
        else {}
    )
    assert not [p for p in files if p.startswith(".agents/skills/")], (files, args)


def test_a_personal_only_skill_never_lands_on_the_teams_shared_root(
    tmp_path: Path,
) -> None:
    # #5955 record 7778116911 (shared roots), #6612 FYmfb: team [copilot]; a dependency
    # restricted to [codex] would put a NEW skill into .agents/skills, the folder the
    # team's copilot reads, only for Bob's personal codex. The personal output is
    # withheld before any write and named once; the team lock and receipt stay clean.
    # Control: once no team harness reads that folder (copilot leaves the team), the
    # same personal skill deploys as Bob's codex copy.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/solo/SKILL.md", _SKILL.replace("review", "solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n"
        "  apm:\n    - path: ./packages/solo\n      targets: [codex]\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with a codex-only dependency")
    bob = world.dev("bob", harness="codex")
    lock_before = world.lock_bytes(bob)
    rel = ".agents/skills/solo/SKILL.md"

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / rel).exists(), args
    named = [line for line in _warned(result) if "a team harness reads that folder" in line]
    assert len(named) == 1 and "your codex" in named[0], (named, args)
    assert ".agents" in named[0] and "solo" in named[0], (named, args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert rel not in _receipt_digests(bob), args
    widen = bob.apm("targets", "add", "claude")
    retire = (bob.apm("targets", "remove", "copilot"), bob.apm("install"))
    after = (args, _args(bob, widen), *(_args(bob, r) for r in retire))
    assert widen.returncode == 0 and all(r.returncode == 0 for r in retire), after
    assert (bob.project / rel).is_file(), after
    assert rel not in (world.lock_bytes(bob) or b"").decode("utf-8"), after


def test_a_personal_only_skill_is_never_recorded_as_team_output(tmp_path: Path) -> None:
    # #6608 C3d (#6613 review, harness_overlay:882): team [copilot]; the package's
    # own apm.yml restricts it to [codex], so the team lock records no copilot output
    # for it. Its skill would be a NEW personal output in .agents/skills, which the
    # team's copilot reads, so it is withheld too (#5955 record 7778116911, FYmfb).
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(".github/copilot-instructions.md", "# Team\n")
    ana.write("packages/codexonly/apm.yml", "name: codexonly\nversion: 1.0.0\ntargets: [codex]\n")
    ana.write("packages/codexonly/.apm/skills/solo/SKILL.md", _SKILL.replace("review", "solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/codexonly\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with a codex-only package")
    bob = world.dev("bob", harness="codex")
    lock_before = world.lock_bytes(bob)
    rel = ".agents/skills/solo/SKILL.md"

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / rel).exists(), args
    lock_after = world.lock_bytes(bob)
    assert ".agents/skills/solo" not in (lock_after or b"").decode("utf-8"), args
    assert lock_after == lock_before, (lock_before, lock_after, args)


@pytest.mark.req("req-tg-019")
def test_a_personal_output_equal_to_the_teams_file_stays_the_teams(tmp_path: Path) -> None:
    # #6608 R11 (#5955 (c) as reachable): a personal agent-skills deploy under
    # copilot's team root renders the team's own path and bytes, so the file is the
    # team's: locked, never receipted, never excluded, and audit --ci agrees. A
    # distinct personal path there is withheld (WITHHELD_SHARED_ROOT) instead.
    world = TeamWorld(tmp_path)
    _team_project(world, declared=("copilot",))
    bob = world.dev("bob", harness="copilot")
    team_skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    skill_before = team_skill.read_bytes()
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", "--target", "agent-skills,copilot")
    audit = bob.apm("audit", "--ci")

    args = (_args(bob, result), _args(bob, audit))
    assert result.returncode == 0, args
    assert team_skill.read_bytes() == skill_before, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert ".agents/skills/review/SKILL.md" in world.lock_bytes(bob).decode("utf-8"), args
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    files = (
        json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
        if state.is_file()
        else {}
    )
    assert not [p for p in files if p.startswith(".agents/")], (files, args)
    assert not [line for line in _exclude_block(bob) or [] if ".agents/" in line], args
    assert audit.returncode == 0, args

    def review(view) -> tuple[dict, dict]:
        assert view.returncode == 0, (view.stdout[-2000:], view.stderr[-2000:])
        data = json.loads(view.stdout)
        item = next(i for i in data["items"] if i["kind"] == "skill" and i["name"] == "review")
        return item, data["summary"]["copies"]

    item, copies = review(bob.apm("list", "-f", "json"))
    assert (item["source"]["owner"], item["state"], item.get("personal")) == ("team", "ok", None)
    assert (copies["locked"], copies["personal"]) == (1, 0), copies

    team_skill.write_bytes(skill_before + b"\nmy own edit\n")
    item, copies = review(bob.apm("list", "-f", "json"))
    assert (item["source"]["owner"], item["state"], item.get("personal")) == (
        "team",
        "modified",
        None,
    )
    assert (copies["modified"], copies["personal"]) == (1, 0), copies

    drift = bob.apm("audit", "--ci", "-f", "json")
    assert drift.returncode == 1, (drift.stdout[-2000:], drift.stderr[-2000:])
    integrity = next(
        c for c in json.loads(drift.stdout)["checks"] if c["name"] == "content-integrity"
    )
    rel = ".agents/skills/review/SKILL.md"
    assert not integrity["passed"], integrity
    assert [d.split(" (dep=")[1].split(",")[0] for d in integrity["details"] if rel in d] == [
        "./packages/review"
    ], integrity
    assert {c["target"] for c in integrity["primitive_coverage"] if c["file"] == rel} == {
        "copilot"
    }, integrity


@pytest.mark.req("req-tg-019")
@pytest.mark.parametrize("policy", ["none", "warn", "deny"])
def test_a_personal_skill_colliding_with_the_teams_file_is_refused_and_named(
    tmp_path: Path, policy: str
) -> None:
    # #5955 INT (c) / #6608 (iv): copilot (team) owns .agents/skills/review from one
    # package; another team package scoped to codex ships a different "review" skill
    # that only Bob's personal codex would write to the same path. It is withheld with
    # one [!] naming the path and the remedy (rc 0, also under unmanaged_files: warn;
    # QL), or refused (rc 1) under unmanaged_files: deny. The team's bytes and lock never move either way.
    world = TeamWorld(tmp_path)
    ana = _team_project(world, declared=("copilot",))
    ana.write("packages/mine/apm.yml", "name: mine\nversion: 1.0.0\ntargets: [codex]\n")
    ana.write("packages/mine/.apm/skills/review/SKILL.md", _SKILL + "Codex only.\n")
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/mine\n")
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("a codex-only package")
    bob = world.dev("bob", harness="codex")
    team_skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    team_bytes, lock_before = team_skill.read_bytes(), world.lock_bytes(bob)
    if policy != "none":
        source = tmp_path / f"{policy}-policy.yml"
        source.write_text(
            f'name: {policy}\nversion: "1.0"\nenforcement: block\n'
            f"unmanaged_files:\n  action: {policy}\n",
            encoding="utf-8",
        )
        bob.env["APM_POLICY_SOURCE"] = str(source)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == (1 if policy == "deny" else 0), args
    assert team_skill.read_bytes() == team_bytes, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    output = f"{result.stdout}\n{result.stderr}"
    named = [line for line in output.splitlines() if ".agents/skills/review" in line]
    collision = [line for line in named if "Not deploying your codex" in line]
    if policy != "deny":
        assert len(collision) == 1 and collision[0].lstrip().startswith("[!]"), (named, args)
        assert "apm targets add codex" in collision[0] and "[x]" not in output, (named, args)
    if policy == "none":
        assert named == collision, (named, args)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    files = (
        json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
        if state.is_file()
        else {}
    )
    assert not [p for p in files if p.startswith(".agents/skills/review/")], (files, args)
    assert (ana.project / "packages/mine/.apm/skills/review/SKILL.md").is_file(), args


@pytest.mark.req("req-tg-019")
def test_uninstall_retires_the_packages_personal_files_and_keeps_an_edited_one(
    tmp_path: Path,
) -> None:
    # #6608 (C): uninstall removes what install deployed, personal outputs included.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/notes/SKILL.md", _SKILL.replace("review", "notes"))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/notes\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("second package")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    mine = sorted(state["receipt"]["files"])
    review = bob.project / next(p for p in mine if "/review/" in p)
    notes_rel = next(p for p in mine if "/notes/" in p)
    notes = bob.project / notes_rel
    assert review.is_file() and notes.is_file(), (mine, _args(bob, first))
    notes.write_text(notes.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")

    result = bob.apm("uninstall", "./packages/review", "./packages/notes")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert not review.exists(), args
    assert notes.is_file() and "my edit" in notes.read_text(encoding="utf-8"), args
    kept = [line for line in result.stdout.splitlines() if "Kept your edited personal file" in line]
    assert len(kept) == 1 and notes_rel in kept[0], (kept, args)


_RULE = '---\napplyTo: "**"\ndescription: p\n---\n\nUse p.\n'


def _rule_team(world: TeamWorld, *, tracked_rule: str | None) -> Dev:
    """Ana's team [claude] with an instruction package; *tracked_rule* commits a hand-written
    team file at that .cursor/rules path, so git tracks it."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.agents/\n.claude/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/p/.apm/instructions/p.instructions.md", _RULE)
    ana.write("packages/p/apm.yml", "name: p\nversion: 1.0.0\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/p\n",
    )
    assert ana.apm("install").returncode == 0
    if tracked_rule is not None:
        ana.write(tracked_rule, "# The team's own Cursor rule.\n")
    ana.commit_push("team setup")
    return ana


def _personal_rule_path(tmp_path: Path) -> str:
    """Where a personal Cursor deploy writes package p's rule (probed, never hardcoded)."""
    world = TeamWorld(tmp_path / "probe")
    _rule_team(world, tracked_rule=None)
    probe = world.dev("probe", harness="cursor")
    assert probe.apm("install").returncode == 0
    state = probe.project / ".git" / "apm" / "harness-overlay.json"
    files = json.loads(state.read_text("utf-8"))["receipt"]["files"]
    return next(p for p in files if p.startswith(".cursor/rules/"))


@pytest.mark.parametrize("force", [True, False], ids=["force", "plain"])
def test_a_personal_target_never_overwrites_a_tracked_team_rule(
    tmp_path: Path, force: bool
) -> None:
    # #6608 QL F-E (Copilot on #6761): a personal Cursor deploy of a rule whose path
    # git tracks (the team's own file) keeps the tracked bytes, with or without
    # --force: --force overrides only APM-owned or untracked paths, never a tracked
    # file through a personal target. One [!] names it; the lock keeps its bytes.
    rule_rel = _personal_rule_path(tmp_path)
    world = TeamWorld(tmp_path / "team")
    _rule_team(world, tracked_rule=rule_rel)
    bob = world.dev("bob", harness="cursor")
    rule = bob.project / rule_rel
    team_bytes = rule.read_bytes()
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", *(["--force"] if force else []), "--target", "cursor")

    args = _args(bob, result)
    assert rule.read_bytes() == team_bytes, args
    assert world.lock_bytes(bob) == lock_before, args
    named = [line for line in (result.stdout + result.stderr).splitlines() if rule_rel in line]
    assert len(named) == 1 and "[!]" in named[0], (named, args)
    assert rule_rel not in bob.git("status", "--porcelain").stdout, args


@pytest.mark.parametrize("kind", ["rule", "skill"])
def test_a_personal_target_never_recreates_a_tracked_file_deleted_from_the_tree(
    tmp_path: Path, kind: str
) -> None:
    # #6608 C3d (Copilot on base_integrator.py:403): a tracked team file removed from the
    # working tree (a pending deletion, still in the index) is still git's: a personal
    # Cursor deploy never recreates it, a rule or a whole skill folder. One [!] names it.
    if kind == "rule":
        rel = _personal_rule_path(tmp_path)
        world = TeamWorld(tmp_path / "team")
        _rule_team(world, tracked_rule=rel)
    else:
        rel = ".agents/skills/review/SKILL.md"
        world = TeamWorld(tmp_path / "team")
        _shared_skill_team(world, "claude")
    bob = world.dev("bob", harness="cursor")
    deleted = bob.project / rel
    if kind == "rule":
        deleted.unlink()
    else:
        shutil.rmtree(deleted.parent)
    named_path = rel if kind == "rule" else ".agents/skills/review"

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert not deleted.exists(), args
    named = [line for line in (result.stdout + result.stderr).splitlines() if named_path in line]
    assert len(named) == 1 and "[!]" in named[0], (named, args)
    assert f" D {rel}" in bob.git("status", "--porcelain").stdout, args


def _shared_skill_team(world: TeamWorld, team: str) -> Dev:
    """Ana's team *team* declares ./packages/review but never installs it, and commits a
    hand-written .agents/skills/review/SKILL.md: tracked, unmanaged, on the shared root."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.claude/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{team}]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.write(".agents/skills/review/SKILL.md", "# The team's own review notes.\n")
    ana.commit_push("team setup")
    return ana


def test_a_team_force_install_still_overwrites_a_tracked_file_on_a_shared_root(
    tmp_path: Path,
) -> None:
    # #6608 QL F-E ruling (L1's question): the keep is the WRITER's. A team target
    # (copilot) writing .agents/skills under --force overwrites a tracked unmanaged file
    # as on main, even while a personal harness (cursor) shares that root.
    world = TeamWorld(tmp_path)
    _shared_skill_team(world, "copilot")
    bob = world.dev("bob", harness="cursor")
    skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"

    result = bob.apm("install", "--force", "--target", "copilot,cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert skill.read_text(encoding="utf-8") == _SKILL, args
    assert "Not writing" not in result.stdout + result.stderr, args


def test_a_personal_force_install_keeps_a_tracked_file_on_a_shared_root(tmp_path: Path) -> None:
    # #6608 QL F-E ruling: a personal harness's write (cursor, team claude) to the shared
    # .agents/skills root keeps a tracked file there under --force and names it once.
    world = TeamWorld(tmp_path)
    _shared_skill_team(world, "claude")
    bob = world.dev("bob", harness="cursor")
    skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    team_bytes = skill.read_bytes()

    result = bob.apm("install", "--force", "--target", "cursor")

    args = _args(bob, result)
    assert skill.read_bytes() == team_bytes, args
    named = [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if ".agents/skills/review" in line and "[!]" in line
    ]
    assert len(named) == 1, (named, args)
    assert ".agents/skills/review" not in bob.git("status", "--porcelain").stdout, args


def _apm_without_git_answers(dev: Dev, failure: str, tmp_path: Path, *args: str):
    """Run ``apm *args`` while git cannot report what it tracks: git absent from PATH,
    or this clone's index corrupt."""
    if failure == "corrupt-index":
        (dev.project / ".git" / "index").write_bytes(b"not an index\n")
        return dev.apm(*args)
    empty = tmp_path / "no-git-bin"
    empty.mkdir(exist_ok=True)
    if failure == "check-ignore":  # git works; only `git check-ignore` cannot answer
        import shutil

        real = shutil.which("git", path=dev.env.get("PATH"))
        wrapper = empty / "git"
        wrapper.write_text(
            f'#!/bin/sh\nfor a in "$@"; do [ "$a" = check-ignore ] && exit 128; done\n'
            f'exec "{real}" "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        saved = dev.env.get("PATH")
        dev.env["PATH"] = f"{empty}{os.pathsep}{saved or ''}"
        try:
            return dev.apm(*args)
        finally:
            dev.env["PATH"] = saved or ""
    saved = dev.env.get("PATH")
    dev.env["PATH"] = str(empty)
    try:
        return dev.apm(*args)
    finally:
        if saved is None:
            dev.env.pop("PATH", None)
        else:
            dev.env["PATH"] = saved


@pytest.mark.skipif(os.name == "nt", reason="a POSIX git wrapper stands in for check-ignore")
def test_a_personal_write_git_check_ignore_cannot_vouch_for_is_withheld_and_named(
    tmp_path: Path,
) -> None:
    # #6608 C3f, negative control for (C) #1-#2 (QL): git itself works and only
    # `git check-ignore` cannot answer, so the check-ignore reason names the withheld
    # personal file (not the tracking reason), and the file is never written.
    rel = _personal_rule_path(tmp_path)
    world = TeamWorld(tmp_path / "team")
    _rule_team(world, tracked_rule=None)
    bob = world.dev("bob", harness="cursor")

    result = _apm_without_git_answers(
        bob, "check-ignore", tmp_path, "install", "--target", "cursor"
    )

    args = _args(bob, result)
    assert not (bob.project / rel).exists(), args
    named = [line for line in (result.stdout + result.stderr).splitlines() if rel in line]
    assert len(named) == 1 and "git check-ignore works" in named[0], (named, args)
    assert "git could not report" not in result.stdout + result.stderr, args


@pytest.mark.parametrize("failure", ["no-git", "corrupt-index"])
def test_a_personal_force_install_keeps_existing_files_when_git_cannot_say(
    tmp_path: Path, failure: str
) -> None:
    # #6608 QL F-E fail closed (Seat J v2): when git cannot report tracking, "unknown"
    # never reads as "nothing tracked": a personal --force keeps the existing tracked
    # file and names it once with the reason.
    world = TeamWorld(tmp_path)
    _shared_skill_team(world, "claude")
    bob = world.dev("bob", harness="cursor")
    skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    team_bytes = skill.read_bytes()

    result = _apm_without_git_answers(
        bob, failure, tmp_path, "install", "--force", "--target", "cursor"
    )

    args = _args(bob, result)
    assert skill.read_bytes() == team_bytes, args
    named = [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if ".agents/skills/review" in line and "git could not report" in line
    ]
    assert len(named) == 1 and "[!]" in named[0], (named, args)


@pytest.mark.parametrize("case", ["deleted-tracked", "new-path", "healthy-control"])
def test_a_personal_install_never_writes_a_path_git_cannot_prove_untracked(
    tmp_path: Path, case: str
) -> None:
    # #6608 QL FN7Lz (data/security): when git cannot read its index, an absent
    # destination may still be tracked (a pending deletion) or need an exclude git
    # cannot vouch for: a personal deploy withholds it and names it once.
    rel = _personal_rule_path(tmp_path)
    world = TeamWorld(tmp_path / "team")
    _rule_team(world, tracked_rule=rel if case == "deleted-tracked" else None)
    bob = world.dev("bob", harness="cursor")
    target = bob.project / rel
    if case == "deleted-tracked":
        target.unlink()
    argv = ("install", "--target", "cursor")

    if case == "healthy-control":
        result = bob.apm(*argv)
    else:
        result = _apm_without_git_answers(bob, "corrupt-index", tmp_path, *argv)

    args = _args(bob, result)
    text = (result.stdout + result.stderr).splitlines()
    named = [line for line in text if rel in line and "[!]" in line and "git could not" in line]
    if case == "healthy-control":
        assert result.returncode == 0 and target.is_file(), args
        assert named == [], args
    else:
        assert not target.exists(), args
        assert len(named) == 1, (named, args)


@pytest.mark.parametrize("info", ["linked", "real", "linked-team-only"])
def test_a_linked_git_info_never_redirects_the_personal_exclude(tmp_path: Path, info: str) -> None:
    # #6608 QL FN7M0 (security): a .git/info linked outside the common git dir would
    # make the exclude read and its atomic replace edit a foreign file. The install
    # refuses the link with one [!], writes no personal file and leaves it untouched.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="claude" if info == "linked-team-only" else "cursor")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "exclude").write_text("# a foreign exclude file\n", encoding="utf-8")
    before = (foreign / "exclude").read_bytes()
    common = bob.project / bob.git("rev-parse", "--git-common-dir").stdout.strip()
    if info != "real":
        shutil.rmtree(common / "info", ignore_errors=True)
        try:
            (common / "info").symlink_to(foreign, target_is_directory=True)
        except OSError:
            pytest.skip("this host cannot create a directory symlink")

    result = bob.apm("install")

    args = _args(bob, result)
    assert (foreign / "exclude").read_bytes() == before, args
    refused = [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if "[!]" in line and ".git/info" in line and "link" in line
    ]
    if info == "linked":
        assert len(refused) == 1, (refused, args)
        assert _receipt_digests(bob) == {}, args
    elif info == "linked-team-only":  # nothing personal: the team install is unaffected
        assert result.returncode == 0 and refused == [], args
    else:
        assert result.returncode == 0 and refused == [], args
        assert _receipt_digests(bob), args


@pytest.mark.parametrize("exclude", ["linked-file", "linked-folder", "unwritable", "healthy"])
def test_an_exclude_block_apm_cannot_establish_withholds_every_personal_file(
    tmp_path: Path, exclude: str
) -> None:
    # #6608 QL FN7M0 + FPpIu (data): the exclude block is established before any
    # personal write. When it cannot be (a linked exclude file or folder, or a write
    # that fails), every personal destination is withheld under ONE [!] line, the
    # receipt stays empty, and the team's claude install runs as it would anyway
    # (a --target cursor run is an exact override: claude is not in it, healthy or not).
    if exclude == "unwritable" and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("a read-only folder does not stop this user from writing")
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "exclude").write_text("# a foreign exclude file\n", encoding="utf-8")
    before = (foreign / "exclude").read_bytes()
    info = bob.project / bob.git("rev-parse", "--git-common-dir").stdout.strip() / "info"
    try:
        if exclude == "linked-file":
            info.mkdir(exist_ok=True)
            (info / "exclude").unlink(missing_ok=True)
            (info / "exclude").symlink_to(foreign / "exclude")
        elif exclude == "linked-folder":
            shutil.rmtree(info, ignore_errors=True)
            info.symlink_to(foreign, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a symlink")
    if exclude == "unwritable":
        info.mkdir(exist_ok=True)
        (info / "exclude").touch()
        (info / "exclude").chmod(0o444)
        info.chmod(0o555)
    try:
        result = bob.apm("install")  # cursor is detected as yours
    finally:
        if exclude == "unwritable":
            info.chmod(0o755)
            (info / "exclude").chmod(0o644)

    args = _args(bob, result)
    lines = (result.stdout + result.stderr).splitlines()
    status = bob.git("status", "--porcelain", "--untracked-files=all").stdout.splitlines()
    exposed = [
        line
        for line in status
        if line.startswith("??") and (".cursor/" in line or ".agents/" in line)
    ]
    selection = [line for line in lines if "Targets:" in line]
    warned = [line for line in lines if "[!]" in line]
    assert (foreign / "exclude").read_bytes() == before, args
    assert result.returncode == 0 and exposed == [], (exposed, args)
    assert len(selection) == 1 and "claude" in selection[0], (selection, args)
    assert "cursor yours" in selection[0], (selection, args)
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    personal = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    if exclude == "healthy":
        assert warned == [] and personal.is_file(), (warned, args)
        assert _receipt_digests(bob), args
    else:
        assert len(warned) == 1 and ".git/info" in warned[0], (warned, args)
        assert "Not writing your personal files" in warned[0], (warned, args)
        assert not personal.exists(), args
        assert _receipt_digests(bob) == {}, args


_UNREACHABLE_STATE = {
    "linked-apm-folder": ".git/apm",
    "fifo-exclude": "not a regular file",
    "unsearchable-info": ".git/info/exclude",
}


@pytest.mark.parametrize("broken", sorted(_UNREACHABLE_STATE))
def test_a_personal_state_path_apm_cannot_reach_disables_only_the_personal_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    # #6608 C3i (#5955 promise): a personal-layer failure while reaching its state (a
    # linked .git/apm, a FIFO at .git/info/exclude, an unsearchable .git/info) disables
    # only the personal layer under ONE [!]; the team's claude install continues.
    # The FIFO run is bounded by the driver timeout, so a blocking read fails, never hangs.
    if broken == "unsearchable-info" and (os.name == "nt" or os.geteuid() == 0):
        pytest.skip("an unsearchable folder does not stop this user from reading")
    if broken == "fifo-exclude" and not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs are POSIX")
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    git_dir = bob.project / bob.git("rev-parse", "--git-common-dir").stdout.strip()
    info, state_dir = git_dir / "info", git_dir / "apm"
    foreign = tmp_path / "foreign-apm"
    if broken == "linked-apm-folder":
        if state_dir.is_dir():
            shutil.copytree(state_dir, foreign)
            shutil.rmtree(state_dir)
        else:
            foreign.mkdir()
        try:
            state_dir.symlink_to(foreign, target_is_directory=True)
        except OSError:
            pytest.skip("this host cannot create a directory symlink")
    elif broken == "fifo-exclude":
        info.mkdir(exist_ok=True)
        (info / "exclude").unlink(missing_ok=True)
        os.mkfifo(info / "exclude")
        monkeypatch.setattr(driver, "TIMEOUT_SECONDS", 60.0)
    else:
        info.mkdir(exist_ok=True)
        info.chmod(0o000)
    try:
        result = bob.apm("install")  # cursor is detected as yours
    finally:
        if broken == "unsearchable-info":
            info.chmod(0o755)

    args = _args(bob, result)
    warned = _warned(result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert len(warned) == 1 and _UNREACHABLE_STATE[broken] in warned[0], (warned, args)
    assert not (bob.project / ".agents" / "skills" / "review" / "SKILL.md").exists(), args
    assert _receipt_digests(bob) == {}, args
    assert not (foreign / "harness-overlay.json").exists(), args


_COMPILE_MOVED = KnownFailure(
    "#7749",
    "apm compile aborts on the personal-layer read in a worktree moved without git",
    # anchored on the compile assertion and its error: install's [!] line carries the
    # same phrase, so no other failure may read as this known failure
    r"^compile-7749: .*Error during compilation: .*this worktree was moved without git",
)
_WORKTREES = ["moved-without-git", "repaired", "submodule", "healthy"]


def _worktree_install(tmp_path: Path, worktree: str):
    """Bob's linked worktree in the *worktree* state after ``apm install --target
    cursor``: ``(bob, linked, result, lock, attributes before, repaired warning)``.
    It asserts nothing, so the compile cell's known failure never spans this step."""
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    linked = tmp_path / "linked"
    bob.git("worktree", "add", "--quiet", str(linked))
    if worktree in ("moved-without-git", "repaired"):
        os.rename(linked, tmp_path / "moved")
        linked = tmp_path / "moved"
    elif worktree == "submodule":
        parent = tmp_path / "parent"
        bob.git_in(tmp_path, "init", "--quiet", str(parent))
        source = str(bob.project)
        bob.git_in(parent, "-c", "protocol.file.allow=always", "submodule", "add", source, "sub")
        linked = parent / "sub"
    bob.project = linked
    lock = (linked / "apm.lock.yaml").read_bytes()
    attributes = linked / ".gitattributes"
    before = attributes.read_bytes() if attributes.exists() else None
    if worktree in ("repaired", "submodule"):
        _policy(world, bob, "claude-cursor", ("claude", "cursor"))
    warned = None
    if worktree == "repaired":
        warned = bob.apm("install", "--target", "cursor")
        bob.git("worktree", "repair")
    result = bob.apm("install", "--target", "cursor")
    return bob, linked, result, lock, before, warned


@pytest.mark.parametrize("worktree", _WORKTREES)
def test_a_worktree_moved_without_git_keeps_the_team_lock_and_withholds_personal_targets(
    tmp_path: Path, worktree: str
) -> None:
    # #6608 C3i S2 (QL, J's real-binary finding): a plain `mv` of a linked worktree is
    # still a git checkout whose tracking is unknown, never "no git": the team split
    # applies, --target cursor stays personal and is withheld under ONE [!] naming
    # `git worktree repair`; the lock and .gitattributes keep their bytes. Control: a
    # healthy linked worktree deploys cursor as personal, lock unchanged.
    bob, linked, result, lock, before, warned = _worktree_install(tmp_path, worktree)
    if warned is not None:
        assert "git worktree repair" in warned.stdout + warned.stderr, _args(bob, warned)

    args = _args(bob, result)
    lines = (result.stdout + result.stderr).splitlines()
    repair = [ln for ln in lines if "git worktree repair" in ln]
    attributes = linked / ".gitattributes"
    assert result.returncode == 0, args
    assert (linked / "apm.lock.yaml").read_bytes() == lock, args
    assert (attributes.read_bytes() if attributes.exists() else None) == before, args
    assert (linked / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    if worktree in ("repaired", "submodule"):
        assert all(text.isascii() for text in (result.stdout, result.stderr)), args
    personal = linked / ".agents" / "skills" / "review" / "SKILL.md"
    if worktree != "moved-without-git":
        assert repair == [] and personal.is_file(), (repair, args)
        return
    assert len(repair) == 1 and "[!]" in repair[0], (repair, args)
    noted = [ln for ln in lines if "[!]" in ln or ("[i]" in ln and "worktree" in ln)]
    assert noted == repair, (noted, args)
    cursor_files = [p for p in (linked / ".cursor").rglob("*") if p.is_file()]
    assert not personal.exists() and cursor_files == [], (cursor_files, args)


@pytest.mark.parametrize(
    "worktree",
    [
        pytest.param(w, marks=_COMPILE_MOVED.mark()) if w == "moved-without-git" else w
        for w in _WORKTREES
    ],
)
def test_apm_compile_in_a_worktree_moved_without_git_compiles_the_team_files(
    tmp_path: Path, worktree: str
) -> None:
    # #7581: a worktree moved without git turns off only the personal layer, so
    # `apm compile` still succeeds and names `git worktree repair` once; the other
    # worktree states compile without it. The install step's own checks live in the
    # cell above, outside this cell's known failure.
    bob, _linked, _result, _lock, _before, _warned = _worktree_install(tmp_path, worktree)

    compiled = bob.apm("compile")
    compile_said = compiled.stdout + compiled.stderr
    assert compiled.returncode == 0, f"compile-7749: {_args(bob, compiled)}"
    moved = worktree == "moved-without-git"
    assert ("git worktree repair" in compile_said) == moved, _args(bob, compiled)
    if worktree in ("repaired", "submodule"):
        assert all(text.isascii() for text in (compiled.stdout, compiled.stderr)), compile_said


@pytest.mark.parametrize("made_by", ["init", "clone"])
def test_a_separate_git_dir_checkout_deploys_personal_targets_as_any_checkout(
    tmp_path: Path, made_by: str
) -> None:
    # #7581: `git init --separate-git-dir` (run in Bob's clone) and `git clone
    # --separate-git-dir` leave a .git file naming a Git directory with no commondir,
    # core.worktree or gitdir back-file. As on main, --target cursor is written as
    # personal, its exclude block lands in that Git directory's info/exclude, git status
    # stays clean and a repeat run writes nothing.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    git_dir = tmp_path / "bob-git"
    if made_by == "init":
        bob.git("init", "--quiet", f"--separate-git-dir={git_dir}")
    else:
        bob.project = tmp_path / "checkout"
        remote, separate = str(world.remote), f"--separate-git-dir={git_dir}"
        bob.git_in(tmp_path, "clone", "--quiet", "--template=", separate, remote, str(bob.project))
    assert (bob.project / ".git").is_file() and not (git_dir / "commondir").exists()
    _policy(world, bob, "claude-cursor", ("claude", "cursor"))
    lock = (bob.project / "apm.lock.yaml").read_bytes()

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    said = result.stdout + result.stderr
    assert result.returncode == 0 and said.isascii() and ".git file" not in said, args
    assert (bob.project / "apm.lock.yaml").read_bytes() == lock, args
    assert (bob.project / ".agents" / "skills" / "review" / "SKILL.md").is_file(), args
    assert _BLOCK_START in (git_dir / "info" / "exclude").read_text(encoding="utf-8"), args
    assert "/.agents/skills/review/SKILL.md" in (_exclude_block(bob) or []), args
    assert bob.status() == [], args
    files = (_tree_bytes(bob.project), _tree_bytes(git_dir))

    again = bob.apm("install", "--target", "cursor")

    assert again.returncode == 0, _args(bob, again)
    assert (_tree_bytes(bob.project), _tree_bytes(git_dir)) == files, _args(bob, again)


_PERSONAL_OFF_LINE = (
    r"\[!\] Ignoring this clone's personal harness record \S+ \(the Git config (.+?) {cause}, "
    r"so APM cannot tell whether its Git directory is this checkout's; only personal "
    r"settings are off for this checkout; the team install is complete\): APM writes no "
    r"personal file until it can read it; to use personal settings here, {step}, then rerun\."
)
_INCLUDED_STEP = re.compile(
    _PERSONAL_OFF_LINE.format(
        cause=r"includes other files \((\[include[^\n]*?\])\)",
        step=r"remove every \[include\] and \[includeIf\] section from (.+?) \(copy the "
        r"settings the included files set into that file first\)",
    )
)
_UNREAD_STEP = re.compile(
    _PERSONAL_OFF_LINE.format(
        cause=r"is over 64 KiB or has a line APM cannot read",
        step=r"keep (.+?) under 64 KiB with no line `(git config --file .+? --list)` rejects",
    )
)
_DENIED_STEP = re.compile(
    _PERSONAL_OFF_LINE.format(cause=r"cannot be read \([^)]*\)", step=r"run `(chmod u\+r .+?)`")
)
_INCLUDED = "[user]\n\tname = included\n"
# Each unread config shape: what is appended to the Git directory's config
# ("permission" then takes away read access to it).
_UNREAD_SHAPES = {
    "include": "[include]\n\tpath = extra.inc\n",
    "includeIf": '[includeIf "onbranch:main"]\n\tpath = extra.inc\n',
    "over-limit": "".join(f"# {n:05d} {'x' * 90}\n" for n in range(720)),
    "malformed-header": "[core ]\n\tbare = false\n",
    "permission": "",
}
_CANNOT_DENY_READ = os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0)


def _apply_printed_step(bob, said: str, config: Path, shape: str) -> None:
    """Run the one step the [!] line printed for *shape*, exactly as printed."""
    if shape == "permission":
        (found,) = _DENIED_STEP.findall(said)
        named, command = found
        assert Path(named).resolve() == config.resolve(), said
        done = subprocess.run(command, shell=True, cwd=config.parent, env=bob.env, check=False)
        assert done.returncode == 0 and os.access(config, os.R_OK), command
        return
    if shape in ("include", "includeIf"):
        (found,) = _INCLUDED_STEP.findall(said)
        named, header, step_config = found
        assert named == step_config and Path(step_config).resolve() == config.resolve()
        # Copy the settings the included files set into that file, then remove the section.
        text = config.read_text("utf-8") + _INCLUDED
        config.write_text(text, encoding="utf-8")
        name = header[1:-1].replace(' "', ".").removesuffix('"')
        bob.git_in(config.parent, "config", "--file", step_config, "--remove-section", name)
        return
    (found,) = _UNREAD_STEP.findall(said)
    named, step_config, command = found
    assert named == step_config and Path(named).resolve() == config.resolve()
    assert shlex.split(command)[3] == named, command

    def run_as_printed() -> subprocess.CompletedProcess:
        return subprocess.run(
            command, shell=True, cwd=config.parent, env=bob.env, capture_output=True, text=True
        )

    listed = run_as_printed()
    lines = config.read_text("utf-8").splitlines(keepends=True)
    if listed.returncode != 0:
        # "fatal: bad config line N in file <config>": remove that line.
        bad = int(re.search(r"bad config line (\d+) in file", listed.stderr).group(1))
        del lines[bad - 1]
    else:
        assert config.stat().st_size > 64 * 1024, listed.stderr
        lines = [line for line in lines if not line.startswith("# ")]
    config.write_text("".join(lines), encoding="utf-8")
    assert config.stat().st_size <= 64 * 1024
    assert run_as_printed().returncode == 0


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(
            shape,
            marks=pytest.mark.skipif(
                shape == "permission" and _CANNOT_DENY_READ,
                reason="file modes do not deny this user read access",
            ),
        )
        for shape in sorted(_UNREAD_SHAPES)
    ],
)
@pytest.mark.parametrize(
    "layout",
    ["separate-git-dir", "spaced-separate-git-dir", "back-pointer-separate-git-dir", "submodule"],
)
def test_an_unread_git_config_turns_off_only_personal_settings_until_the_printed_step(
    tmp_path: Path, layout: str, shape: str
) -> None:
    # #7581 follow-up: a Git directory whose config APM cannot read in full (it includes
    # other files, is over the size limit or has a line Git rejects) turns off only the
    # personal layer, with one safe step. Run as printed, that step turns personal
    # settings back on and leaves the team files, the lock, the settings the included
    # file set and (for a submodule) the parent's index as they were. A Git directory
    # path with a space proves the printed command runs as printed in a shell. A
    # hand-made gitdir back-pointer to this checkout in a Git directory that is not
    # linked (Git writes one only beside commondir) does not bypass the refusal (#7798).
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    parent = tmp_path / "parent"
    if layout.endswith("separate-git-dir"):
        git_dir = tmp_path / ("bob git" if layout.startswith("spaced") else "bob-git")
        bob.git("init", "--quiet", f"--separate-git-dir={git_dir}")
        if layout.startswith("back-pointer"):
            (git_dir / "gitdir").write_text(f"{bob.project / '.git'}\n", encoding="utf-8")
    else:
        bob.git_in(tmp_path, "init", "--quiet", str(parent))
        add = ("-c", "protocol.file.allow=always", "submodule", "add", str(bob.project), "sub")
        bob.git_in(parent, *add)
        bob.project, git_dir = parent / "sub", parent / ".git" / "modules" / "sub"
    _policy(world, bob, "claude-cursor", ("claude", "cursor"))
    config = git_dir / "config"
    (git_dir / "extra.inc").write_text(_INCLUDED, encoding="utf-8")
    config.write_text(config.read_text("utf-8") + _UNREAD_SHAPES[shape], encoding="utf-8")
    if shape == "permission":
        config.chmod(0)
    lock = (bob.project / "apm.lock.yaml").read_bytes()
    team = _tree_bytes(bob.project / ".claude")
    personal = bob.project / ".agents" / "skills" / "review" / "SKILL.md"

    def index() -> list[str]:
        return (
            bob.git_in(parent, "ls-files", "--stage").stdout.splitlines()
            if (parent / ".git").is_dir()
            else []
        )

    def user_name() -> str:
        return bob.git_in(bob.project, "config", "--get", "user.name", check=False).stdout

    staged, name = index(), user_name()
    assert shape.startswith("include") is (name == "included\n"), name

    result = bob.apm("install", "--target", "cursor")

    args, said = _args(bob, result), result.stdout + result.stderr
    steps = (
        _INCLUDED_STEP
        if shape.startswith("include")
        else _DENIED_STEP
        if shape == "permission"
        else _UNREAD_STEP
    )
    assert result.returncode == 0 and said.isascii() and len(steps.findall(said)) == 1, args
    assert ".git file" not in said and "git worktree repair" not in said, args
    assert not personal.exists(), args
    assert (bob.project / "apm.lock.yaml").read_bytes() == lock, args
    assert _tree_bytes(bob.project / ".claude") == team, args

    _apply_printed_step(bob, said, config, shape)
    again = bob.apm("install", "--target", "cursor")

    args, said = _args(bob, again), again.stdout + again.stderr
    assert again.returncode == 0 and "Ignoring this clone" not in said, args
    assert personal.is_file(), args
    assert (bob.project / "apm.lock.yaml").read_bytes() == lock, args
    assert _tree_bytes(bob.project / ".claude") == team, args
    assert index() == staged, args
    if shape.startswith("include"):
        assert user_name() == name, args
    compiled = bob.apm("compile")
    assert compiled.returncode == 0, _args(bob, compiled)


# Kills the install at its first post-commit state write (the saved choice), after
# the personal files are written and before the publish settles the exclude block.
_CRASH_BEFORE_SETTLE = """
import os
_replace = os.replace
def _crashing_replace(src, dst, *args, **kwargs):
    if os.path.basename(os.fspath(dst)) == "harness-overlay.json":
        with open(src, encoding="utf-8") as staged:
            if '"choice"' in staged.read():
                os._exit(3)
    return _replace(src, dst, *args, **kwargs)
os.replace = _crashing_replace
"""
# Loads the next sitecustomize (the isolated environment's own guard).
_CHAIN = """
def _chain():
    import importlib.machinery, importlib.util, os, sys
    here = os.path.dirname(os.path.realpath(__file__))
    rest = [p for p in sys.path if os.path.realpath(p or os.curdir) != here]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is not None and spec.loader is not None:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
_chain()
"""


@pytest.mark.parametrize("crash", [True, False])
def test_a_crash_before_the_publish_leaves_every_personal_file_excluded(
    tmp_path: Path, crash: bool
) -> None:
    # #6608 QL FPpIu (data): the exclude block covers every personal file before its
    # bytes are written, so an install killed after the writes and before the
    # post-commit publish leaves only over-exclusion, never a file git could stage;
    # a plain re-run settles the block to exactly the receipted lines.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    personal = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    plain = dict(bob.env)
    if crash:
        hook = tmp_path / "hook"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(_CRASH_BEFORE_SETTLE + _CHAIN, encoding="utf-8")
        bob.env["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(hook), plain.get("PYTHONPATH", "")) if p
        )
        # The preload injects a fault (os._exit(3)): it declares itself, so Law C leaves
        # the crash to I7 and the crash oracles (law_c.FAULT_SWITCHES).
        bob.env["APM_TEST_PRELOAD_FAULT"] = "1"
    # The injected os._exit(3) after the writes is the crash itself, so that one run
    # bypasses the global output hook, as _kit._drive does for a known output cell.
    hooks = list(driver.OUTPUT_HOOKS)
    if crash:
        driver.OUTPUT_HOOKS.clear()
    why = "an injected os._exit(3) after the writes, before the post-commit publish"
    try:
        with expect_output_violation("I8", reason=why) if crash else contextlib.nullcontext():
            first = bob.apm("install")
    finally:
        driver.OUTPUT_HOOKS[:] = hooks

    args = _args(bob, first)
    exposed = [line for line in bob.status() if line.startswith("??")]
    assert personal.is_file(), args
    assert first.returncode == (3 if crash else 0), args
    assert exposed == [], (exposed, args)
    bob.env = plain

    settled = bob.apm("install")

    args = _args(bob, settled)
    receipted = sorted(f"/{path}" for path in _receipt_digests(bob))
    assert settled.returncode == 0 and receipted, args
    assert _exclude_block(bob) == receipted, (_exclude_block(bob), receipted, args)
    assert [line for line in bob.status() if line.startswith("??")] == [], args


# Refuses every replace of git's exclude file that would change its bytes: an
# in-place rewrite of the same bytes still succeeds.
_EXCLUDE_CHANGE_FAILS = """
import os
_replace = os.replace
def _refusing_replace(src, dst, *args, **kwargs):
    if os.path.basename(os.fspath(dst)) == "exclude":
        with open(src, "rb") as staged:
            new = staged.read()
        try:
            with open(dst, "rb") as current:
                old = current.read()
        except FileNotFoundError:
            old = None
        if new != old:
            raise PermissionError(13, "Permission denied", os.fspath(dst))
    return _replace(src, dst, *args, **kwargs)
os.replace = _refusing_replace
"""


def test_a_changed_team_lock_never_defers_the_personal_exclude_past_the_writes(
    tmp_path: Path,
) -> None:
    # #6608 QL FPpIu (data, thread harness_overlay:938): a run that stages a changed
    # team lock still covers each personal file in the exclude block before writing
    # it. When that cover fails, no personal file is left where git add -A stages it.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    bob.write("packages/lint/SKILL.md", _SKILL.replace("review", "lint"))
    bob.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        "    - path: ./packages/review\n    - path: ./packages/lint\n",
    )
    hook = tmp_path / "hook"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(_EXCLUDE_CHANGE_FAILS + _CHAIN, encoding="utf-8")
    bob.env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(hook), bob.env.get("PYTHONPATH", "")) if p
    )

    result = bob.apm("install")

    args = _args(bob, result)
    status = bob.status()
    exposed = [
        line
        for line in status
        if line.startswith("??") and (".agents/" in line or ".cursor/" in line)
    ]
    assert " M apm.lock.yaml" in status, (status, args)  # the run staged a changed team lock
    assert (bob.project / ".claude" / "skills" / "lint" / "SKILL.md").is_file(), args
    assert exposed == [], (exposed, args)


def test_an_inherited_git_index_never_hides_a_tracked_file(tmp_path: Path) -> None:
    # #6608 QL 9ZhD (security): the tracked-file probe runs with git's scrubbed env, so
    # an inherited GIT_INDEX_FILE naming a foreign index cannot make the team's tracked
    # file look untracked; a personal --force keeps it with the tracked wording.
    world = TeamWorld(tmp_path)
    _shared_skill_team(world, "claude")
    bob = world.dev("bob", harness="cursor")
    skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    team_bytes = skill.read_bytes()
    bob.env["GIT_INDEX_FILE"] = str(tmp_path / "foreign.index")

    result = bob.apm("install", "--force", "--target", "cursor")

    args = _args(bob, result)
    assert skill.read_bytes() == team_bytes, args
    named = [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if ".agents/skills/review" in line and "git tracks it" in line
    ]
    assert len(named) == 1, (named, args)


@pytest.mark.parametrize("command", ["targets-remove", "uninstall"])
@pytest.mark.parametrize("failure", ["no-git", "corrupt-index"])
def test_retiring_a_personal_target_deletes_nothing_when_git_cannot_say(
    tmp_path: Path, failure: str, command: str
) -> None:
    # #6608 QL 8eWO/E_n8W (data loss): a personal file later force-added to git is the
    # team's; when git cannot report tracking, retirement must not read that as
    # "untracked" and delete it. Nothing is deleted and the receipt keeps its rows.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    assert bob.apm("targets", "add", "cursor", "--local").returncode == 0
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    receipt = _receipt_digests(bob)
    staged = next(p for p in receipt if p.endswith("SKILL.md"))
    bob.git("add", "-f", staged)
    files = {p: (bob.project / p).read_bytes() for p in receipt}

    argv = (
        ("targets", "remove", "cursor", "--local")
        if command == "targets-remove"
        else ("uninstall", "./packages/review")
    )
    result = _apm_without_git_answers(bob, failure, tmp_path, *argv)

    args = (_args(bob, first), _args(bob, result))
    assert {
        p: (bob.project / p).read_bytes() for p in receipt if (bob.project / p).is_file()
    } == files, args
    # Never silent (Seat J v2 nit (c)): each kept file is named with the reason.
    output = result.stdout + result.stderr
    named = [ln for ln in output.splitlines() if "git could not say whether it is tracked" in ln]
    assert any(staged in ln for ln in named), (named, args)


@pytest.mark.parametrize("force", [True, False], ids=["force", "plain"])
def test_a_personal_output_force_added_to_git_is_never_overwritten(
    tmp_path: Path, force: bool
) -> None:
    # #6608 QL 8eXZ (data loss): Bob force-adds his personal copy to git, so it is the
    # team's now. Its receipt still makes it "managed", yet a package update (with or
    # without --force) keeps the tracked bytes and names the file once.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    staged = next(p for p in _receipt_digests(bob) if p.endswith("SKILL.md"))
    bob.git("add", "-f", staged)
    tracked = (bob.project / staged).read_bytes()
    ana.write("packages/review/SKILL.md", _SKILL + "Also check the tests.\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("the skill grows")
    bob.pull()

    result = bob.apm("install", *(["--force"] if force else []))

    args = (_args(bob, first), _args(bob, result))
    assert (bob.project / staged).read_bytes() == tracked, args
    folder = staged.rsplit("/", 1)[0]
    named = [ln for ln in (result.stdout + result.stderr).splitlines() if "git tracks it" in ln]
    assert len(named) == 1 and folder in named[0], (named, args)
    # The team's file now: the tree never names it as a personal write (Seat J v2 (a)).
    assert staged not in " ".join(_tree_personal(result.stdout)), args


def _committed_leftover(world: TeamWorld, edit: str = ""):
    """The team drops review but commits its skill file (plus *edit*); bob pulls."""
    ana = _team_project(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    skill = ".claude/skills/review/SKILL.md"
    committed = (bob.project / skill).read_text(encoding="utf-8") + edit
    ana.write("apm.yml", "name: team\nversion: 1.0.0\ntargets: [claude]\n")
    assert ana.apm("install").returncode == 0
    ana.write(skill, committed)
    ana.commit_push("the team keeps the review skill as its own file")
    bob.pull()
    return bob, skill, committed


def test_an_unedited_tracked_leftover_is_retired_and_neither_gate_names_it_after(
    tmp_path: Path,
) -> None:
    # J29 (#6886, QL rule e; was #6608 FSN1l): the team drops the package but commits
    # its unedited skill file. Teams commit deployed outputs, so tracked is no proof of
    # adoption: install retires the file APM deployed (I1), and after it neither
    # audit --ci nor install --frozen names it (I3, one veto).
    bob, skill, _committed = _committed_leftover(TeamWorld(tmp_path))

    installed = bob.apm("install")
    audited = bob.apm("audit", "--ci")
    frozen = bob.apm("install", "--frozen")

    args = tuple(_args(bob, result) for result in (installed, audited, frozen))
    assert installed.returncode == 0, args
    assert not (bob.project / skill).exists(), args
    assert audited.returncode == 0 and skill not in audited.stdout, args
    assert frozen.returncode == 0 and skill not in frozen.stdout + frozen.stderr, args


@pytest.mark.lifecycle_smoke  # the PR lane runs it (Copilot on #6923)
def test_an_edited_tracked_leftover_is_kept_and_named_once_per_install(
    tmp_path: Path,
) -> None:
    # J29 negative control, named (req-lk-024): a committed leftover the team EDITED
    # is no longer the bytes APM wrote (the receipt hash guards it). With no dependency
    # left, install still runs cleanup: it keeps the file and names it once, with its
    # receipt, exactly as when a dependency survives; the next install names it again.
    bob, skill, committed = _committed_leftover(TeamWorld(tmp_path), "\nTeam note.\n")
    assert skill in _materialized(bob)

    audited = bob.apm("audit", "--ci")
    installed = bob.apm("install")
    again = bob.apm("install")

    args = (_args(bob, audited), _args(bob, installed), _args(bob, again))
    # An edited file is never a gate failure.
    assert audited.returncode == 0, args  # req-lk-024: audit may name it; it never fails
    assert installed.returncode == 0 and again.returncode == 0, args
    assert (bob.project / skill).read_text(encoding="utf-8") == committed, args
    for result in (installed, again):
        named = [ln for ln in (result.stdout + result.stderr).splitlines() if skill in ln]
        assert len(named) == 1 and "Move it aside or restore it" in named[0], args
        # The summary owns up to the kept file, never "No changes" beside it.
        assert "1 edited file left in place" in result.stdout, args
        assert "No changes" not in result.stdout, args
    assert skill in _materialized(bob), args


def _materialized(dev) -> set[str]:
    """The project-relative files *dev*'s materialization receipts still claim."""
    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    with patch.dict(os.environ, {"APM_HOME": dev.env["APM_HOME"]}):
        state, _identity = materialization_evidence_paths(dev.project, InstallScope.PROJECT)
    root = dev.project.resolve()
    data = json.loads(state.read_text(encoding="utf-8"))
    return {Path(value).relative_to(root).as_posix() for value in data["destinations"].values()}


@pytest.mark.lifecycle_smoke  # keep-or-delete negative control (#7904)
@pytest.mark.parametrize("tracking", ["known", "unknown"])
def test_an_unedited_tracked_leftover_is_retired_with_its_receipt_whatever_git_says(
    tmp_path: Path, tracking: str
) -> None:
    # J29 (#6886, QL rule e; was #6858 FX8GS): an unedited team leftover no lock records
    # is retired, file and receipt, whether git tracks it or cannot say: git's answer
    # only guards a path a personal receipt claims (8eXZ force-added outputs).
    bob, skill, _committed = _committed_leftover(TeamWorld(tmp_path))
    assert skill in _materialized(bob)

    if tracking == "known":
        installed = bob.apm("install")
    else:
        installed = _apm_without_git_answers(bob, "corrupt-index", tmp_path, "install")

    args = _args(bob, installed)
    assert installed.returncode == 0, args
    assert not (bob.project / skill).exists(), args
    assert skill not in _materialized(bob), args
    assert "Move it aside or restore it" not in installed.stdout + installed.stderr, args


def test_a_team_force_install_overwrites_when_git_cannot_say(tmp_path: Path) -> None:
    # QL ruling: team writes never consulted git tracking, so in the unknown state a
    # team --force (copilot on the shared root) still overwrites, as on main.
    world = TeamWorld(tmp_path)
    _shared_skill_team(world, "copilot")
    bob = world.dev("bob", harness="cursor")
    skill = bob.project / ".agents" / "skills" / "review" / "SKILL.md"

    result = _apm_without_git_answers(
        bob, "corrupt-index", tmp_path, "install", "--force", "--target", "copilot,cursor"
    )

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert skill.read_text(encoding="utf-8") == _SKILL, args
    assert "Not writing" not in result.stdout + result.stderr, args


def test_a_recorded_personal_rule_is_kept_and_named_when_git_cannot_say(tmp_path: Path) -> None:
    # Rule (e), QL (#6608 FT9Y9): APM's own recorded personal rule may have been force-added
    # to git since, so in the unknown state it is kept and named once, never refreshed,
    # even under --force ("managed" never outranks "cannot prove it is untracked").
    world = TeamWorld(tmp_path)
    ana = _rule_team(world, tracked_rule=None)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    rule_rel = next(
        p
        for p in json.loads(state.read_text("utf-8"))["receipt"]["files"]
        if p.startswith(".cursor/rules/")
    )
    ana.write("packages/p/.apm/instructions/p.instructions.md", _RULE + "Also q.\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("rule grows")
    bob.pull()

    result = _apm_without_git_answers(
        bob, "corrupt-index", tmp_path, "install", "--force", "--target", "cursor"
    )

    args = (_args(bob, first), _args(bob, result))
    assert b"Also q." not in (bob.project / rule_rel).read_bytes(), args
    lines = (result.stdout + result.stderr).splitlines()
    said = [ln for ln in lines if "[!]" in ln and rule_rel in ln]
    # Every line naming it is a refusal; git's tracking (and, on a git whose check-ignore
    # also reads the broken index, its ignore probe) each name it once.
    assert said and any("could not" in ln for ln in said), (said, args)
    assert all(("Kept" in ln or "Not writing" in ln) for ln in said), (said, args)


_SUB = "---\nname: foo-skill\ndescription: Foo\n---\nDo foo.\n"


def _sub_skill_team(world: TeamWorld, team: str, route: str) -> Dev:
    """Ana's team *team* declares ./packages/foo, which ships .apm/skills/foo-skill under a
    parent skill (*route* "parent") or a plain package ("standalone"), and commits a
    hand-written .agents/skills/foo-skill/SKILL.md: tracked and unmanaged."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.claude/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/foo/apm.yml", "name: foo\nversion: 1.0.0\n")
    if route == "parent":
        ana.write("packages/foo/SKILL.md", _SKILL.replace("name: review", "name: foo"))
    ana.write("packages/foo/.apm/skills/foo-skill/SKILL.md", _SUB)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{team}]\n"
        "dependencies:\n  apm:\n    - path: ./packages/foo\n",
    )
    ana.write(".agents/skills/foo-skill/SKILL.md", "# The team's own foo notes.\n")
    ana.commit_push("team setup")
    return ana


@pytest.mark.parametrize("git_state", ["healthy", "no-git", "corrupt-index"])
@pytest.mark.parametrize("route", ["parent", "standalone"])
def test_a_personal_force_install_keeps_a_tracked_sub_skill(
    tmp_path: Path, route: str, git_state: str
) -> None:
    # #6608 QL F-E (Seat J v2): a package's .apm/skills sub-skill promoted by a personal
    # harness never overwrites a tracked file under --force, by either route and with
    # git healthy or unable to answer; one [!] names it.
    world = TeamWorld(tmp_path)
    _sub_skill_team(world, "claude", route)
    bob = world.dev("bob", harness="cursor")
    skill = bob.project / ".agents" / "skills" / "foo-skill" / "SKILL.md"
    team_bytes = skill.read_bytes()
    argv = ("install", "--force", "--target", "cursor")

    if git_state == "healthy":
        result = bob.apm(*argv)
    else:
        result = _apm_without_git_answers(bob, git_state, tmp_path, *argv)

    args = _args(bob, result)
    assert skill.read_bytes() == team_bytes, args
    lines = (result.stdout + result.stderr).splitlines()
    if git_state == "no-git":
        # #6608 security (QL): with no git the exclude block cannot be located, so every
        # personal write is withheld up front, named once; nothing claims a write.
        named = [ln for ln in lines if "[!]" in ln and "Not writing your personal files" in ln]
        assert len(named) == 1 and "could not locate" in named[0], (named, args)
        assert "personal file -> .agents/skills/foo-skill" not in result.stdout, args
        assert _summary_personal(result.stdout) == 0, args
        return
    if route == "parent" and git_state != "healthy":
        # Rule (e), QL: with tracking unknown the package's own skill folder is withheld
        # first, so the sub-skill is never reached; nothing claims it was written.
        named = [
            line
            for line in lines
            if "[!]" in line and ".agents/skills/foo:" in line and "git could not report" in line
        ]
        assert len(named) == 1, (named, args)
        assert "personal file -> .agents/skills/foo-skill" not in result.stdout, args
        assert _summary_personal(result.stdout) == 0, args
        return
    named = [line for line in lines if ".agents/skills/foo-skill" in line and "[!]" in line]
    assert len(named) == 1, (named, args)


def test_a_team_force_install_still_overwrites_a_tracked_sub_skill(tmp_path: Path) -> None:
    # The control: a team target (copilot) promoting the same sub-skill under --force
    # overwrites the tracked unmanaged file, as on main.
    world = TeamWorld(tmp_path)
    _sub_skill_team(world, "copilot", "standalone")
    bob = world.dev("bob", harness="cursor")
    skill = bob.project / ".agents" / "skills" / "foo-skill" / "SKILL.md"

    result = bob.apm("install", "--force", "--target", "copilot,cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert skill.read_text(encoding="utf-8") == _SUB, args
    assert "Not writing" not in result.stdout + result.stderr, args


@pytest.mark.parametrize("force", [True, False], ids=["force", "plain"])
def test_a_personal_force_names_the_untracked_file_it_replaces(tmp_path: Path, force: bool) -> None:
    # #6608 QL (Seat J v2 note 1): --force may replace an untracked file the developer
    # wrote where a personal harness deploys, but it says so on one [!] line; without
    # --force the file is kept, as before.
    rule_rel = _personal_rule_path(tmp_path)
    world = TeamWorld(tmp_path / "team")
    _rule_team(world, tracked_rule=None)
    bob = world.dev("bob", harness="claude")
    rule = bob.project / rule_rel
    rule.parent.mkdir(parents=True, exist_ok=True)
    rule.write_text("# my own cursor rule\n", encoding="utf-8")

    result = bob.apm("install", *(["--force"] if force else []), "--target", "cursor")

    args = _args(bob, result)
    output = result.stdout + result.stderr
    named = [ln for ln in output.splitlines() if f"Replaced your {rule_rel} (--force)." in ln]
    if force:
        assert rule.read_text(encoding="utf-8") != "# my own cursor rule\n", args
        assert len(named) == 1 and "[!]" in named[0], (named, args)
    else:
        assert rule.read_text(encoding="utf-8") == "# my own cursor rule\n", args
        assert named == [], args


def test_a_personal_force_names_a_replaced_skill_file_once(tmp_path: Path) -> None:
    # #6608 QL (Seat J v2): replacing an untracked hand-written personal skill under
    # --force names that ONE file once, never also its folder.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    mine = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("# my own review skill\n", encoding="utf-8")

    result = bob.apm("install", "--force", "--target", "cursor")

    args = _args(bob, result)
    named = [ln for ln in (result.stdout + result.stderr).splitlines() if "Replaced your" in ln]
    assert len(named) == 1 and ".agents/skills/review/SKILL.md (--force)." in named[0], (
        named,
        args,
    )


def test_force_still_refreshes_an_untracked_personal_rule_apm_wrote(tmp_path: Path) -> None:
    # #6608 QL F-E (c), negative control: --force still rewrites a personal rule APM
    # deployed (receipt-proven, untracked) when the package's rule changes.
    world = TeamWorld(tmp_path)
    ana = _rule_team(world, tracked_rule=None)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    rule_rel = next(
        p
        for p in json.loads(state.read_text("utf-8"))["receipt"]["files"]
        if p.startswith(".cursor/rules/")
    )
    rule = bob.project / rule_rel
    old = rule.read_bytes()
    ana.write("packages/p/.apm/instructions/p.instructions.md", _RULE + "Also q.\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("rule grows")
    bob.pull()

    result = bob.apm("install", "--force", "--target", "cursor")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert rule.read_bytes() != old and b"Also q." in rule.read_bytes(), args


@pytest.mark.lifecycle_smoke  # pinned after the t4b #6840 regression (bisect 06d56868)
@pytest.mark.parametrize("enforcement", ["block", "warn", "off"])
def test_deny_on_pull_names_the_policy_for_an_edited_personal_rule(
    tmp_path: Path, enforcement: str
) -> None:
    # #6608 R17c (J, QL F-B): a personal Cursor rule (an instruction, not a skill) the
    # developer edited before a teammate's pull adds Cursor to the team. Under
    # unmanaged_files: deny the install refuses (rc 1) and the refusal line itself
    # names the file and the policy, not only the "[!] Policy:" header; the edit and
    # the team lock keep their bytes.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.agents/\n.cursor/\n.claude/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write(
        "packages/p/.apm/instructions/p.instructions.md",
        '---\napplyTo: "**"\ndescription: p\n---\n\nUse p.\n',
    )
    ana.write("packages/p/apm.yml", "name: p\nversion: 1.0.0\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/p\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    rules = [
        p
        for p in json.loads(state.read_text("utf-8"))["receipt"]["files"]
        if p.startswith(".cursor/rules/")
    ]
    assert rules, _args(bob, first)
    rule = bob.project / rules[0]
    rule.write_text(rule.read_text(encoding="utf-8") + "bob edit\n", encoding="utf-8")
    mine = rule.read_bytes()
    widen = ana.apm("targets", "add", "cursor")
    assert widen.returncode == 0 and ana.apm("install").returncode == 0, _args(ana, widen)
    ana.commit_push("team adopts cursor")
    bob.pull()
    source = tmp_path / "deny-policy.yml"
    source.write_text(
        f'name: deny\nversion: "1.0"\nenforcement: {enforcement}\n'
        "unmanaged_files:\n  action: deny\n",
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(source)
    lock_before = world.lock_bytes(bob)
    exclude = bob.project / ".git" / "info" / "exclude"
    state_before, exclude_before = state.read_bytes(), exclude.read_bytes()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    if enforcement == "warn":
        # #6836 FWc8a: enforcement: warn warns and continues; the edit is kept, named once.
        output = result.stdout + result.stderr
        named = [ln for ln in output.splitlines() if rules[0] in ln and "[!]" in ln]
        assert result.returncode == 0, args
        assert rule.read_bytes() == mine, args
        assert len(named) == 1, (named, args)
        return
    if enforcement == "off":
        # #6858 FX8Ig: only active block enforcement refuses; off keeps the edit.
        assert result.returncode == 0, args
        assert rule.read_bytes() == mine, args
        return
    assert result.returncode == 1, args
    assert rule.read_bytes() == mine, args
    assert world.lock_bytes(bob) == lock_before, args
    # QL F-A: a refused install consumes nothing - the receipt and exclude block stay.
    assert state.read_bytes() == state_before, args
    assert exclude.read_bytes() == exclude_before, args
    output = result.stdout + result.stderr
    named = [line for line in output.splitlines() if rules[0] in line]
    assert len(named) == 1 and "unmanaged_files: deny" in named[0], (named, args)


@pytest.mark.lifecycle_smoke  # pinned after the t4b #6840 regression (bisect 06d56868)
@pytest.mark.parametrize("policy", ["none", "deny"])
@pytest.mark.parametrize("copy", ["identical", "edited"])
def test_widening_the_team_adopts_a_personal_harness_files_into_the_lock(
    tmp_path: Path, copy: str, policy: str
) -> None:
    # P3 (#6608, QL): a teammate adds Bob's personal harness to the team and Bob pulls.
    # A personal copy byte-identical to the team's locked output becomes the team's
    # (R11): adopted silently, receipt and exclude entries gone. An edited copy is kept
    # and named once, rc 0; under unmanaged_files: deny it refuses (rc 1), as on every
    # other route (QL). (A team that commits the outputs would have git replace an
    # excluded edit at pull, so the edited world keeps .agents/ out of git.)
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    if copy == "edited":
        ana.write(".gitignore", "apm_modules/\n.agents/\n")
        ana.commit_push("harness outputs stay out of git")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    personal = sorted(json.loads(state.read_text("utf-8"))["receipt"]["files"])
    assert personal, _args(bob, first)
    edited_rel = next(p for p in personal if p.endswith("SKILL.md"))
    if copy == "edited":
        path = bob.project / edited_rel
        path.write_text(path.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    before = {p: (bob.project / p).read_bytes() for p in personal}
    widen = ana.apm("targets", "add", "cursor")
    assert widen.returncode == 0 and ana.apm("install").returncode == 0, _args(ana, widen)
    ana.commit_push("team adopts cursor")
    bob.pull()
    if policy == "deny":
        source = tmp_path / "deny-policy.yml"
        source.write_text(
            'name: deny\nversion: "1.0"\nenforcement: block\nunmanaged_files:\n  action: deny\n'
            "  directories: [.agents]\n",
            encoding="utf-8",
        )
        bob.env["APM_POLICY_SOURCE"] = str(source)
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert {p: (bob.project / p).read_bytes() for p in personal} == before, args
    output = result.stdout + result.stderr
    if policy == "deny" and copy == "edited":
        assert result.returncode == 1, args
        assert world.lock_bytes(bob) == lock_before, args
        named = [line for line in output.splitlines() if edited_rel in line]
        assert len(named) == 1 and "unmanaged_files: deny" in named[0], (named, args)
        assert "[x] 1 package failed" in output, args
        return
    assert result.returncode == 0, args
    lock = (world.lock_bytes(bob) or b"").decode("utf-8")
    assert all(p in lock for p in personal), (personal, args)
    files = json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
    assert not files, (files, args)
    assert not [line for line in (_exclude_block(bob) or []) if line[1:] in personal], args
    named = [line for line in output.splitlines() if edited_rel in line]
    assert "skipped -- local files exist" not in output and "[x]" not in output, args
    if copy == "identical":
        assert named == [], (named, args)
    else:
        assert len(named) == 1 and named[0].lstrip().startswith("[!]"), (named, args)
        assert "No changes" not in output, args


def test_a_pulled_promotion_lists_the_skill_once_as_the_teams_before_install(
    tmp_path: Path,
) -> None:
    # #6608 FK1wk (#5955 (4), lock wins): after Bob pulls a teammate's promotion of
    # his personal harness and before he installs, the team lock and his stale
    # receipt both claim the skill. apm list shows it once, as the team's, never
    # also as a personal copy; apm list writes nothing.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write(".gitignore", "apm_modules/\n.agents/\n.cursor/\n")
    ana.commit_push("harness outputs stay out of git")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)

    def review(view) -> tuple[list, dict]:
        assert view.returncode == 0, (view.stdout[-2000:], view.stderr[-2000:])
        data = json.loads(view.stdout)
        items = [i for i in data["items"] if i["kind"] == "skill" and i["name"] == "review"]
        return items, data["summary"]["copies"]

    items, copies = review(bob.apm("list", "-f", "json"))
    assert copies["personal"] >= 1 and any(i.get("personal") for i in items), (items, copies)
    widen = ana.apm("targets", "add", "cursor")
    assert widen.returncode == 0 and ana.apm("install").returncode == 0, _args(ana, widen)
    ana.commit_push("team adopts cursor")
    bob.pull()
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    assert json.loads(state.read_text("utf-8"))["receipt"]["files"], "stale receipt kept"
    state_before = state.read_bytes()

    items, copies = review(bob.apm("list", "-f", "json"))

    assert copies["personal"] == 0, (items, copies)
    assert not [i for i in items if i.get("personal")], items
    assert state.read_bytes() == state_before


@pytest.mark.parametrize(
    "claim",
    [
        "other-bytes",
        "other-owner",
        "edited-other-bytes",
        "edited-other-owner",
        "edited-tracked-other-bytes",
    ],
)
def test_a_pulled_lock_claim_for_other_bytes_or_another_owner_wins(
    tmp_path: Path, claim: str
) -> None:
    # #5955 (4) "a lock claim for another owner or other bytes wins": Bob's
    # receipt-proven personal copy meets a pulled lock that claims its path with the
    # package's newer render (other bytes) or from another package (another owner).
    # The team's claim wins: Bob gets the team's bytes, rc 0, and the path leaves his
    # receipt and exclude block. Unedited, nothing of his is lost, so no [!]. Edited
    # (QL): the team commits the outputs, the pull replaces his excluded edit, and the
    # install names that loss exactly once (#6840's clause) when the team's bytes differ;
    # another owner's equal bytes leave no trace, a documented limit (rule (e)). Negative
    # control: an edit the pull leaves in place proves no baseline, so today's refusal
    # or warning stands and the edit keeps its bytes.
    edited = claim.startswith("edited-")
    tracked = claim in ("edited-other-owner", "edited-tracked-other-bytes")
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    if not tracked:
        ana.write(".gitignore", "apm_modules/\n.agents/\n.cursor/\n")
        ana.commit_push("harness outputs stay out of git")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    receipt = json.loads(state.read_text("utf-8"))["receipt"]["files"]
    rel = next(p for p in receipt if p.endswith("SKILL.md"))
    if edited:
        (bob.project / rel).write_bytes((bob.project / rel).read_bytes() + b"my edit\n")
    mine = (bob.project / rel).read_bytes()
    if claim.endswith("other-bytes"):
        ana.write("packages/review/SKILL.md", _SKILL + "Also check the tests.\n")
    else:
        ana.write("packages/team/review/SKILL.md", _SKILL)  # same skill, another package
        manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
        ana.write("apm.yml", manifest.replace("./packages/review", "./packages/team/review"))
    widen = ana.apm("targets", "add", "cursor")
    assert widen.returncode == 0 and ana.apm("install").returncode == 0, _args(ana, widen)
    team = (ana.project / rel).read_bytes()
    ana.commit_push("team adopts cursor")
    bob.pull()
    assert rel.encode() in (world.lock_bytes(bob) or b""), "the pulled lock claims the path"

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    output = result.stdout + result.stderr
    if edited and not tracked:
        assert (bob.project / rel).read_bytes() == mine, args
        assert [ln for ln in output.splitlines() if rel in ln], args
        assert result.returncode == 1 and "[x]" in output, args
        return
    assert result.returncode == 0, args
    assert (bob.project / rel).read_bytes() == team, args
    files = json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
    assert rel not in files, (files, args)
    assert not [line for line in (_exclude_block(bob) or []) if line[1:] == rel], args
    assert "[x]" not in output, args
    warned = [ln for ln in output.splitlines() if rel in ln and "[!]" in ln]
    if not edited or claim == "edited-other-owner":
        # Rule (e), #6840 t4 (QL): another owner's tracked bytes equal APM's own render, so
        # after the pull the file proves the receipt. Documented limit: git leaves no trace
        # when no apm run sits between the edit and the pull, so nothing can name it;
        # test_an_edited_personal_copy_warned_before_a_pull_is_named_once_after_it names it
        # once when a run warned before the pull.
        assert warned == [], (warned, args)
        return
    replaced = [ln for ln in warned if "was replaced by a file git now tracks" in ln]
    assert len(warned) == len(replaced) == 1, (
        "replaced personal copy not named once",
        warned,
        args,
    )


def _ledger_owners(dev: Dev, prefix: str) -> set[str]:
    """Active owners *dev*'s deployment receipts record for paths under *prefix*."""
    owners: set[str] = set()
    for path in (dev.project.parent).rglob("*.json"):
        if dev.project in path.parents:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows = data.get("records") if isinstance(data, dict) else None
        for row in rows if isinstance(rows, list) else ():
            if isinstance(row, dict) and str(row.get("value", "")).startswith(prefix):
                owners.add(str(row.get("active_owner")))
    return owners


@pytest.mark.parametrize("skill", ["unchanged", "edited"])
def test_a_package_move_rebinds_the_teams_unchanged_skill_to_the_new_owner(
    tmp_path: Path, skill: str
) -> None:
    # #5955 / #6846 (QL): a teammate moves the package to another path; the lock now
    # claims the team's skill for the new owner with the same recorded hash. Bob's
    # receipt still names the old owner. While his file holds exactly those bytes
    # (receipt == lock == disk) the receipt follows the new owner: rc 0, and the next
    # install's receipt names it. An edited skill keeps the refusal (rc 1, bytes kept).
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    rel = ".claude/skills/review/SKILL.md"
    assert (bob.project / rel).is_file(), _args(bob, first)
    assert _ledger_owners(bob, ".claude/skills/review") == {"./packages/review"}
    ana.write("packages/team/review/SKILL.md", _SKILL)
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("./packages/review", "./packages/team/review"))
    (ana.project / "packages" / "review" / "SKILL.md").unlink()
    moved = ana.apm("install")
    assert moved.returncode == 0, _args(ana, moved)
    ana.commit_push("move the review package")
    if skill == "edited":
        (bob.project / rel).write_bytes((bob.project / rel).read_bytes() + b"my edit\n")
    bob.pull()
    before = (bob.project / rel).read_bytes()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    if skill == "edited":
        assert result.returncode == 1 and "[x]" in result.stdout + result.stderr, args
        assert (bob.project / rel).read_bytes() == before, args
        return
    assert result.returncode == 0, args
    assert (bob.project / rel).read_bytes() == before, args
    assert _ledger_owners(bob, ".claude/skills/review") == {"./packages/team/review"}, args
    again = bob.apm("install")
    assert again.returncode == 0, (args, _args(bob, again))


@pytest.mark.lifecycle_smoke  # pinned after the t4b #6840 regression (bisect 06d56868)
@pytest.mark.parametrize("promote", ["targets-add", "manifest-edit"])
def test_widening_the_team_skips_an_edited_personal_file_and_names_it_once(
    tmp_path: Path, promote: str
) -> None:
    # #6608 F4 (QL): the developer promotes a harness whose personal copy they edited
    # (apm targets add). The install keeps the edit, skips that file, names it once
    # and exits 0. (A teammate's committed outputs would replace an excluded file at
    # git pull, before APM runs, so the edit must be on disk at promotion.)
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    personal = sorted(json.loads(state.read_text("utf-8"))["receipt"]["files"])
    edited_rel = next(p for p in personal if p.endswith("SKILL.md"))
    edited = bob.project / edited_rel
    edited.write_text(edited.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    mine = edited.read_bytes()
    if promote == "targets-add":
        widen = bob.apm("targets", "add", "cursor")
    else:
        manifest = bob.project / "apm.yml"
        text = manifest.read_text(encoding="utf-8")
        manifest.write_text(text.replace("targets: [claude]", "targets: [claude, cursor]"), "utf-8")
        widen = bob.apm("targets")
    assert widen.returncode == 0, _args(bob, widen)

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, widen), _args(bob, result))
    assert result.returncode == 0, args
    assert edited.read_bytes() == mine, args
    output = result.stdout + result.stderr
    named = [line for line in output.splitlines() if edited_rel in line]
    assert len(named) == 1 and "[!]" in named[0], (named, args)
    # R8b (QL, INT): the kept file is not counted again by the generic skipped-files
    # line, the run never reports "No changes", and the promoted path is team output
    # now: it leaves APM's exclude block, so git and audit both see the local edit.
    assert "skipped -- local files exist" not in output, args
    assert "No changes" not in output, args
    assert f"/{edited_rel}" not in (_exclude_block(bob) or []), args
    assert any(edited_rel in line for line in bob.status()), (bob.status(), args)
    audit = bob.apm("audit")
    drift = audit.stdout.split("Drift detected", 1)
    assert len(drift) == 2 and edited_rel in drift[1], _args(bob, audit)
    assert all(ord(c) < 128 for c in output), args


def test_a_promotion_with_a_kept_edit_still_locks_the_teams_render(tmp_path: Path) -> None:
    # #6608 QL F-C (Seat J R8b-iA, I3): Bob promotes cursor while his personal copy
    # is edited and kept. The team lock still records what the TEAM's install deploys
    # for cursor, so a teammate's fresh clone replays it under CI/--frozen (rc 0, the
    # render on disk) and `audit --ci` agrees (rc 0) on the same committed state.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    personal = sorted(json.loads(state.read_text("utf-8"))["receipt"]["files"])
    edited_rel = next(p for p in personal if p.endswith("SKILL.md"))
    render = (bob.project / edited_rel).read_bytes()
    mine = render + b"my edit\n"
    (bob.project / edited_rel).write_bytes(mine)
    assert bob.apm("targets", "add", "cursor").returncode == 0
    promoted = bob.apm("install")
    assert promoted.returncode == 0, _args(bob, promoted)
    lock = (bob.project / "apm.lock.yaml").read_bytes()
    again = bob.apm("install")
    # I2: the converged install keeps the lock's bytes, the render row included.
    assert again.returncode == 0, _args(bob, again)
    assert (bob.project / "apm.lock.yaml").read_bytes() == lock, _args(bob, again)
    assert edited_rel.encode() in lock, _args(bob, promoted)
    bob.git("add", "apm.yml", "apm.lock.yaml")
    bob.git("commit", "--quiet", "-m", "team adopts cursor")
    bob.git("push", "--quiet", "origin", "HEAD:main")
    carol = world.dev("carol", harness="claude")
    carol.env["CI"] = "true"

    frozen = carol.apm("install", "--frozen")
    audit = carol.apm("audit", "--ci")

    args = (_args(bob, promoted), _args(carol, frozen), _args(carol, audit))
    assert frozen.returncode == 0, args
    assert (carol.project / edited_rel).read_bytes() == render, args
    assert audit.returncode == 0, args
    # Bob's kept edit is his own drift, never the team's render.
    assert (bob.project / edited_rel).read_bytes() == mine, args


def test_a_kept_promoted_edit_never_locks_a_stale_render_after_the_package_moves(
    tmp_path: Path,
) -> None:
    # #6608 Copilot 8eW4 (I3) pin: Bob promotes cursor with an edited kept copy and
    # commits; then the package moves on. His next install refuses (rc 1, the kept-edit
    # gate) and commits nothing, so the lock never pairs the new package with the old
    # render; the committed promotion still replays for a teammate (frozen rc 0).
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    edited_rel = next(p for p in _receipt_digests(bob) if p.endswith("SKILL.md"))
    render = (bob.project / edited_rel).read_bytes()
    mine = render + b"my edit\n"
    (bob.project / edited_rel).write_bytes(mine)
    assert bob.apm("targets", "add", "cursor").returncode == 0
    promoted = bob.apm("install")
    assert promoted.returncode == 0, _args(bob, promoted)
    bob.git("add", "apm.yml", "apm.lock.yaml")
    bob.git("commit", "--quiet", "-m", "team adopts cursor")
    bob.git("push", "--quiet", "origin", "HEAD:main")
    lock = (bob.project / "apm.lock.yaml").read_bytes()
    (bob.project / "packages" / "review" / "SKILL.md").write_text(
        _SKILL + "Also check the tests.\n", encoding="utf-8"
    )

    again = bob.apm("install")

    args = (_args(bob, promoted), _args(bob, again))
    assert again.returncode == 1, args
    assert (bob.project / "apm.lock.yaml").read_bytes() == lock, args
    assert (bob.project / edited_rel).read_bytes() == mine, args
    carol = world.dev("carol", harness="claude")
    carol.env["CI"] = "true"
    frozen = carol.apm("install", "--frozen")
    assert frozen.returncode == 0, (args, _args(carol, frozen))
    assert (carol.project / edited_rel).read_bytes() == render, _args(carol, frozen)


def test_widening_the_team_under_unmanaged_deny_refuses_an_edited_personal_file(
    tmp_path: Path,
) -> None:
    # #6608 F4 (QL): with unmanaged_files: deny the kept edit is a file APM did not
    # write, so the install refuses (rc 1) and still never writes over the edit.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    policy = tmp_path / "deny-policy.yml"
    policy.write_text(
        'name: deny\nversion: "1.0"\nenforcement: block\nunmanaged_files:\n  action: deny\n'
        "  directories: [.agents]\n",
        encoding="utf-8",
    )
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    personal = sorted(json.loads(state.read_text("utf-8"))["receipt"]["files"])
    edited = bob.project / next(p for p in personal if p.endswith("SKILL.md"))
    edited.write_text(edited.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    mine = edited.read_bytes()
    widen = bob.apm("targets", "add", "cursor")
    assert widen.returncode == 0, _args(bob, widen)
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install")

    args = (_args(bob, widen), _args(bob, result))
    assert result.returncode == 1, args
    assert edited.read_bytes() == mine, args


@pytest.mark.parametrize("drop", ["codex", "cursor"])
def test_removing_one_personal_harness_keeps_a_file_another_still_uses(
    tmp_path: Path, drop: str
) -> None:
    # #6608 review :509: codex and cursor both read .agents/skills (personal, team claude).
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness=("codex", "cursor"))
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    shared = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    assert shared.is_file(), _args(bob, first)

    second = "cursor" if drop == "codex" else "codex"
    removed = bob.apm("targets", "remove", drop, "--local")

    args = (_args(bob, first), _args(bob, removed))
    assert removed.returncode == 0, args
    assert shared.is_file(), args
    # Negative control: once no personal harness uses it, the file goes.
    gone = bob.apm("targets", "remove", second, "--local")
    assert gone.returncode == 0 and not shared.exists(), (args, _args(bob, gone))


def test_a_named_install_never_retires_another_packages_personal_files(tmp_path: Path) -> None:
    # #6608 review :764: only the packages a run reconciles can have stale outputs.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/notes/SKILL.md", _SKILL.replace("review", "notes"))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/notes\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("second package")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    review = [bob.project / p for p in state["receipt"]["files"] if "/review/" in p]
    assert review and all(p.is_file() for p in review), _args(bob, first)

    named = bob.apm("install", "./packages/notes")

    args = (_args(bob, first), _args(bob, named))
    assert named.returncode == 0, args
    assert all(p.is_file() for p in review), args


@pytest.mark.parametrize("mode", ["frozen", "ci"])
def test_ci_and_frozen_replay_only_the_team_even_with_a_saved_personal_choice(
    tmp_path: Path, mode: str
) -> None:
    # #6608 review :603: the #5955 record's team-only replay contract.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    assert bob.apm("targets", "add", "cursor", "--local").returncode == 0
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    state_before = state.read_bytes()
    lock_before = world.lock_bytes(bob)
    if mode == "ci":
        bob.env["CI"] = "true"

    result = bob.apm("install", "--frozen") if mode == "frozen" else bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "yours" not in result.stdout, args
    assert not (bob.project / ".cursor").exists(), args
    assert state.read_bytes() == state_before, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    # Negative control: the same clone outside CI and --frozen deploys the saved harness.
    bob.env.pop("CI", None)
    plain = bob.apm("install")
    assert plain.returncode == 0 and "cursor yours" in plain.stdout, _args(bob, plain)


def _mcp_team(world: TeamWorld, *, cursor_file: bool) -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    if cursor_file:
        ana.write(".cursor/mcp.json", '{\n  "mcpServers": {}\n}\n')
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with an MCP server")
    return ana


def _lsp_team(world: TeamWorld, team: str) -> Dev:
    """Ana's team *team* declares one root LSP server beside a skill package."""
    from tests.lifecycle.world.packages import INERT_COMMAND

    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{team}]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        f"  lsp:\n    - name: root-lsp\n      command: {INERT_COMMAND}\n"
        "      args: [--stdio]\n      extensionToLanguage:\n        .fixture: fixture\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with an LSP server")
    return ana


def test_a_personal_target_without_lsp_support_never_fails_the_team_lsp_write(
    tmp_path: Path,
) -> None:
    # #6608 QL FPpKp (false red): the LSP capability preflight judged --target cursor,
    # which the LSP write leaves out; the team's claude serves the server.
    world = TeamWorld(tmp_path)
    _lsp_team(world, "claude")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "no effective target supports LSP" not in result.stdout + result.stderr, args
    assert (bob.project / ".claude" / "skills" / "apm-lsp").is_dir(), args


_PERSONAL_RUNTIME = "--runtime claude is your personal harness; team services follow"


@pytest.mark.parametrize(
    ("flags", "written"),
    [
        pytest.param(("--target", "claude"), True, id="target"),
        pytest.param(("--target", "claude", "--runtime", "claude"), True, id="target-and-runtime"),
        pytest.param(("--runtime", "copilot"), True, id="team-runtime"),
        pytest.param(("--target", "claude", "--runtime", "cursor"), False, id="other-runtime"),
    ],
)
def test_a_personal_target_and_runtime_install_the_team_lsp_like_the_target_alone(
    tmp_path: Path, flags: tuple[str, ...], written: bool
) -> None:
    # #6865 review (commands/install.py:1200, QL legit): with team copilot and a root
    # LSP server, `--target claude --runtime claude` resolves like `--target claude`
    # alone: the team's LSP write lands on copilot (.github/lsp.json) and one [i] line
    # names why the personal runtime filter is set aside, never a false "no effective
    # target supports LSP" refusal. Controls, unchanged: --runtime copilot (a team
    # harness) filters as before; a --runtime that is neither the team's nor this run's
    # personal harness (cursor beside --target claude) still refuses.
    world = TeamWorld(tmp_path)
    _lsp_team(world, "copilot")
    bob = world.dev("bob", harness="claude")
    lsp = bob.project / ".github" / "lsp.json"
    lsp.unlink(missing_ok=True)  # the service write must create it for this run

    result = bob.apm("install", *flags)

    args = _args(bob, result)
    output = result.stdout + result.stderr
    refused = "no effective target supports LSP" in output
    assert (result.returncode, refused) == ((0, False) if written else (1, True)), args
    if written:
        assert "root-lsp" in json.loads(lsp.read_text("utf-8")).get("lspServers", {}), args
    else:
        assert not lsp.exists(), args
    named = [line for line in output.splitlines() if _PERSONAL_RUNTIME in line]
    assert len(named) == (1 if "--runtime" in flags and flags[-1] == "claude" else 0), args


@pytest.mark.parametrize("harness", ["claude", "cursor"])
def test_a_lone_personal_runtime_installs_the_team_lsp_like_the_target(
    tmp_path: Path, harness: str
) -> None:
    # #6607 Copilot thread 5 (FdAex, QL ruling a): with team claude and a root LSP server,
    # a lone `--runtime cursor` resolves exactly as `--target cursor`: the team's claude
    # serves the server, never a false "no effective target supports LSP" refusal.
    world = TeamWorld(tmp_path)
    _lsp_team(world, "claude")
    bob = world.dev("bob", harness=harness)

    result = bob.apm("install", "--runtime", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "no effective target supports LSP" not in result.stdout + result.stderr, args
    assert (bob.project / ".claude" / "skills" / "apm-lsp").is_dir(), args


@pytest.mark.parametrize("harness", ["claude", "cursor"])
@pytest.mark.parametrize("cursor_file", [False, True], ids=["no-cursor-file", "cursor-file"])
def test_a_lone_personal_runtime_writes_no_mcp_into_the_team_lock(
    tmp_path: Path, harness: str, cursor_file: bool
) -> None:
    # #6910 Copilot FeBXi (QL): in a git checkout declaring targets [claude], a lone
    # `--runtime cursor` with an MCP dependency resolves like `--target cursor`: no
    # Cursor MCP file is written and the team lock records no Cursor MCP deployment.
    world = TeamWorld(tmp_path)
    _mcp_team(world, cursor_file=cursor_file)
    bob = world.dev("bob", harness=harness)
    cursor_mcp = bob.project / ".cursor" / "mcp.json"
    before = cursor_mcp.read_bytes() if cursor_mcp.exists() else None

    result = bob.apm("install", "--runtime", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (cursor_mcp.read_bytes() if cursor_mcp.exists() else None) == before, args
    lock = (bob.project / "apm.lock.yaml").read_text("utf-8")
    assert ".cursor/mcp.json" not in lock and "target: cursor" not in lock, args


@pytest.mark.parametrize(
    "flags",
    [("--target", "claude"), ("--target", "claude", "--runtime", "claude")],
    ids=["target", "target-and-runtime"],
)
def test_a_services_only_personal_runtime_meets_the_unmanaged_files_policy(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    # #6907 Copilot service_integration:104 (QL FOLD): team kiro, only a root MCP server
    # (a services-only install), and a hand-written file in the MCP write's governed
    # directory. #7278: an explicit list is exact for MCP, so `--target claude` (with or
    # without `--runtime claude`) writes no MCP config: nothing lands on kiro, the deny
    # has nothing to refuse, and one [i] line names claude. Team control: a plain install
    # lands the MCP write on kiro, so `unmanaged_files: deny` refuses it as before.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [kiro]\ndependencies:\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    assert ana.apm("install").returncode == 0, _args(ana, ana.apm("install"))
    ana.commit_push("team setup with only an MCP server")
    bob = world.dev("bob", harness="claude")
    stray = bob.project / ".kiro" / "settings" / "notes.md"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("mine\n", encoding="utf-8")
    mcp = bob.project / ".kiro" / "settings" / "mcp.json"
    before = mcp.read_bytes() if mcp.exists() else None
    policy = tmp_path / "deny.yml"
    policy.write_text(
        'name: deny\nversion: "1.0"\nenforcement: block\nunmanaged_files:\n  action: deny\n'
        "  directories: [.kiro]\n",
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install", *flags)

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "unmanaged_files" not in result.stdout + result.stderr, args
    assert "run 'apm targets add claude'" in result.stdout, args
    assert (mcp.read_bytes() if mcp.exists() else None) == before, args
    team = bob.apm("install")
    args = _args(bob, team)
    assert team.returncode == 1, args
    assert "unmanaged_files" in team.stdout + team.stderr, args
    assert (mcp.read_bytes() if mcp.exists() else None) == before, args


@pytest.mark.parametrize(
    "flags",
    [("--target", "claude"), ("--target", "claude", "--runtime", "claude")],
    ids=["target", "target-and-runtime"],
)
def test_a_pipeline_personal_runtime_meets_the_unmanaged_files_policy(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    # #6907 Copilot config_writes:224 and service_integration:104 (QL standing rule,
    # FOLD): with package work present the pipeline judges the MCP write, not the
    # services-only check. Team kiro, a local package and a root MCP server, and a
    # hand-written file in kiro's MCP directory: `--target claude --runtime claude` lands
    # the MCP write on kiro like `--target claude`, so `unmanaged_files: deny` judges it
    # the same way: the install refuses and no kiro MCP config is created.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [kiro]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with a package and an MCP server")
    bob = world.dev("bob", harness="claude")
    mcp = bob.project / ".kiro" / "settings" / "mcp.json"
    mcp.unlink(missing_ok=True)  # absent: the MCP write would create it
    stray = mcp.parent / "notes.md"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("mine\n", encoding="utf-8")
    policy = tmp_path / "deny.yml"
    policy.write_text(
        'name: deny\nversion: "1.0"\nenforcement: block\nunmanaged_files:\n  action: deny\n'
        "  directories: [.kiro]\n",
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install", *flags)

    args = _args(bob, result)
    assert result.returncode == 1, args
    assert "unmanaged_files" in result.stdout + result.stderr, args
    assert not mcp.exists(), args


@pytest.mark.parametrize(
    "flags",
    [("--target", "intellij"), ("--target", "intellij", "--runtime", "intellij")],
    ids=["target", "target-and-runtime"],
)
def test_a_personal_service_only_runtime_installs_the_team_lsp_like_the_target(
    tmp_path: Path, flags: tuple[str, ...]
) -> None:
    # #6907 Copilot overlay_services:185 (QL FOLD): intellij is a service-only target
    # deploying through the copilot profile. With team claude and a root LSP server,
    # `--target intellij --runtime intellij` sets the runtime filter aside like
    # `--target intellij` alone (the removed profile is copilot, not intellij): the
    # team's claude serves the server, never a false capability refusal.
    world = TeamWorld(tmp_path)
    _lsp_team(world, "claude")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install", *flags)

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "no effective target supports LSP" not in result.stdout + result.stderr, args
    assert (bob.project / ".claude" / "skills" / "apm-lsp").is_dir(), args


def test_a_target_policy_judges_where_the_team_lsp_write_lands(tmp_path: Path) -> None:
    # #6608 QL FPpH4 (security): with team copilot, --target claude is personal and the
    # LSP write falls back to copilot (.github/lsp.json); a claude-only policy judges
    # that write too, so the install refuses and the disallowed file is never written.
    world = TeamWorld(tmp_path)
    _lsp_team(world, "copilot")
    bob = world.dev("bob", harness="claude")
    lsp = bob.project / ".github" / "lsp.json"
    lsp.unlink(missing_ok=True)  # the service write must create it for this run
    policy = tmp_path / "claude-only.yml"
    policy.write_text(
        'name: claude-only\nversion: "1.0"\nenforcement: block\n'
        "compilation:\n  target:\n    allow:\n      - claude\n",
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode != 0, args
    assert not lsp.exists(), args
    assert "copilot" in result.stdout + result.stderr, args


def test_a_target_policy_judges_a_services_only_lsp_write(tmp_path: Path) -> None:
    # #6865 review (service_integration:100, SECURITY): the team declares only a root
    # LSP server (no package work, so no pipeline and no target check ran). With team
    # copilot, `--target claude` lands the LSP write on copilot (.github/lsp.json); a
    # claude-only block policy judges that landing, so the install refuses and the
    # disallowed file is never written.
    from tests.lifecycle.world.packages import INERT_COMMAND

    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n"
        f"  lsp:\n    - name: root-lsp\n      command: {INERT_COMMAND}\n"
        "      args: [--stdio]\n      extensionToLanguage:\n        .fixture: fixture\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with only an LSP server")
    bob = world.dev("bob", harness="claude")
    lsp = bob.project / ".github" / "lsp.json"
    lsp.unlink(missing_ok=True)  # the service write must create it for this run
    policy = tmp_path / "claude-only.yml"
    policy.write_text(_ORG_TARGET_POLICIES["block"], encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode != 0, args
    assert not lsp.exists(), args
    assert "copilot" in result.stdout + result.stderr, args


_ORG_TARGET_POLICIES = {
    "block": 'name: claude-only\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n",
    "warn": 'name: copilot-only\nversion: "1.0"\nenforcement: warn\n'
    "compilation:\n  target:\n    allow:\n      - copilot\n",
    "unrestricted": 'name: open\nversion: "1.0"\nenforcement: block\n'
    "dependencies:\n  deny:\n    - evil/*\n",
    "allow-all": 'name: any-target\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - all\n",
}


@pytest.mark.parametrize(
    "policy_kind",
    ["block", None, "warn", "unrestricted", "allow-all"],
    ids=["policy", "no-policy", "warn-only", "unrestricted", "allow-all"],
)
def test_a_target_policy_never_lets_an_unjudged_dependency_lsp_server_land(
    tmp_path: Path, policy_kind: str | None
) -> None:
    # #6608 QL FPpH4 (fail closed): a server only a dependency's manifest declares is
    # unknown to the policy check on a first install, so the service stage writes it
    # to no target policy did not judge: one [!] names it, the rest of the run proceeds.
    # Control (QL): with no org target policy the server is written as before.
    # QL (#6608 :121): only a blocking target rule withholds it; a warn-only policy
    # (still printing its warning) or one without a target rule writes it as before.
    # `allow: [all]` is unrestricted (the policy target owner reads it as no limit).
    from tests.lifecycle.world.packages import INERT_COMMAND

    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "packages/lspdep/apm.yml",
        "name: lspdep\nversion: 1.0.0\ndependencies:\n"
        f"  lsp:\n    - name: dep-lsp\n      command: {INERT_COMMAND}\n"
        "      args: [--stdio]\n      extensionToLanguage:\n        .fixture: fixture\n",
    )
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n    - path: ./packages/lspdep\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with a dependency LSP server")
    bob = world.dev("bob", harness="claude")
    lsp = bob.project / ".github" / "lsp.json"
    lsp.unlink(missing_ok=True)  # the service write would create it for this run
    (bob.project / "apm.lock.yaml").unlink(missing_ok=True)  # a first install
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_ORG_TARGET_POLICIES[policy_kind or "block"], encoding="utf-8")
    if policy_kind:
        bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode == 0, args
    warned = [line for line in result.stdout.splitlines() if "[!]" in line and "dep-lsp" in line]
    assert (bob.project / ".claude" / "skills" / "review").is_dir(), args
    if policy_kind == "block":
        assert not lsp.exists(), args
        assert len(warned) == 1, args
    else:
        assert lsp.is_file() and "dep-lsp" in lsp.read_text(encoding="utf-8"), args
        assert warned == [], args
    if policy_kind == "warn":
        assert "[compilation-target]" in result.stdout, args


def _clause8_team(world: TeamWorld, case: str) -> None:
    """The clause 8 team: claude, plus (shared-root case) copilot on .agents/skills and a
    cursor-only package whose "solo" skill only a personal cursor writes there."""
    if case == "tracked-mcp":
        ana = _team_project(world)
        ana.write(".cursor/mcp.json", '{"mcpServers": {}}\n')
        ana.commit_push("the team's cursor MCP file")
        return
    if not case.startswith("receipted-shared-root"):
        _team_project(world)
        return
    # The team adds copilot (a .agents/skills reader) only after bob's personal cursor
    # wrote "solo" there (_team_reads_the_shared_root): a planned personal output never
    # lands in a root a team harness already reads (#6612 FYmfb).
    ana = _team_project(world)
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _SKILL.replace("review", "solo"))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/solo\n")
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("a cursor-only package")


def _review_refusal(result) -> list[str]:
    """The install's refusal lines for the team's .agents/skills/review copy."""
    text = result.stdout + result.stderr
    return [
        " ".join(ln.split()) for ln in text.splitlines() if "Skipped .agents/skills/review/" in ln
    ]


def _team_reads_the_shared_root(world: TeamWorld, bob: Dev) -> None:
    """Ana adds copilot, which reads .agents/skills, and bob pulls it: bob's receipted
    personal "solo" copy now sits under a root a team harness reads."""
    ana = world.devs["ana"]
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: [claude, copilot]", 1))
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("the team adds copilot")
    bob.pull()
    # Precondition, asserted before clause 8 so the cell never passes vacuously: the
    # receipted personal copy exists AND a team harness now reads its root.
    from apm_cli.integration.targets import KNOWN_TARGETS

    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    assert solo in _receipted(bob, "cursor"), _receipted(bob, "cursor")
    team = re.search(r"^targets: \[(.*)\]$", (bob.project / "apm.yml").read_text("utf-8"), re.M)
    declared = [name.strip() for name in team.group(1).split(",")] if team else []
    readers = [n for n in declared if KNOWN_TARGETS[n].skills_rel_root == ".agents/skills"]
    assert readers, declared


_PERSONAL_TARGET_POLICIES = {
    "warn-control": 'name: claude-only\nversion: "1.0"\nenforcement: warn\n'
    "compilation:\n  target:\n    allow:\n      - claude\n",
    "allowed-control": 'name: claude-cursor\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n      - cursor\n",
    "receipted-shared-root": 'name: claude-copilot\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - claude\n      - copilot\n",
    "receipted-by-flag-with-allowed-other": 'name: claude-opencode\nversion: "1.0"\n'
    "enforcement: block\ncompilation:\n  target:\n    allow:\n      - claude\n      - opencode\n",
}


@pytest.mark.parametrize(
    "case",
    [
        "detected",
        "stated",
        "runtime",
        "warn-control",
        "allowed-control",
        "receipted",
        "receipted-by-flag",
        "receipted-by-flag-with-allowed-other",
        "receipted-shared-root",
        "receipted-shared-root-corrupt",
        "tracked-mcp",
        "cursor-file",
        "cursor-link",
    ],
)
def test_an_org_policy_withholds_a_disallowed_personal_harness_and_the_team_installs(
    tmp_path: Path, case: str
) -> None:
    # #5955 SAFETY clause 8 (QL binding ruling): org policy judges PERSONAL output before
    # any write. A DETECTED (or saved) personal harness a blocking target rule refuses is
    # withheld with one [!] naming it and the rule, and the team install proceeds; no
    # partial state is left (no personal files, receipt and exclude block untouched). A
    # STATED (--target) or --runtime harness the org blocks still refuses the run as
    # today: an explicit request never becomes a quiet withheld success. A previously
    # receipted harness that is now withheld keeps its files and receipt byte for byte.
    # Controls: a warn-only rule warns and deploys; a rule admitting cursor deploys it.
    # Copilot review (overlay_policy.py:40): a receipt an earlier --target cursor made,
    # with no saved choice, is withheld too, never retired, even while another personal
    # harness the policy allows deploys. Copilot review (policy_target_check.py:61): a
    # project .cursor file or outside link must not fail the withheld harness's root.
    # Copilot review (receipt_orphans.py:411): a receipted cursor-only skill under the
    # shared .agents/skills root is never team-orphan-cleaned through copilot. Copilot
    # review (targets.py:527): a refused harness is named once and never recommended.
    # Copilot review (receipt_orphans.py:448): a record already named unreadable still
    # protects the shared-root personal copy from team orphan cleanup.
    other = case == "receipted-by-flag-with-allowed-other"
    world = TeamWorld(tmp_path)
    _clause8_team(world, case)
    bob = world.dev("bob", harness=("cursor", "opencode") if other else "cursor")
    if case.startswith("receipted"):
        flag = ("--target", "cursor") if case.startswith("receipted-by-flag") else ()
        first = bob.apm("install", *flag)
        assert first.returncode == 0, _args(bob, first)
        assert _receipted(bob, "cursor"), _args(bob, first)
        if case.startswith("receipted-shared-root"):
            _team_reads_the_shared_root(world, bob)
    receipted = case.startswith("receipted")
    collision = bob.project / ".cursor"
    outside = tmp_path / "outside-cursor"
    if case == "cursor-file":
        collision.write_bytes(b"not a folder\n")
    elif case == "cursor-link":
        outside.mkdir()
        (outside / "keep.txt").write_bytes(b"outside\n")
        collision.symlink_to(outside, target_is_directory=True)
    kept = {p: p.read_bytes() for p in _receipted(bob, "cursor")} if receipted else {}
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    assert not case.startswith("receipted-shared-root") or solo in kept, kept
    receipt_before, exclude_before = _receipt_digests(bob), _exclude_block(bob)
    corrupt = case.endswith("-corrupt")
    record = _corrupt_record(bob, _CORRUPT["invalid-json"]) if corrupt else None
    policy = tmp_path / "org-policy.yml"
    policy.write_text(
        _PERSONAL_TARGET_POLICIES.get(case.removesuffix("-corrupt"), _ORG_TARGET_POLICIES["block"]),
        encoding="utf-8",
    )
    bob.env["APM_POLICY_SOURCE"] = str(policy)
    selection = {"stated": ("--target", "cursor"), "runtime": ("--runtime", "cursor")}
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install", *selection.get(case, ()))

    args = _args(bob, result)
    output = result.stdout + result.stderr
    named = [ln for ln in result.stdout.splitlines() if "[!]" in ln and "cursor" in ln]
    if case == "receipted-shared-root":  # QL: solo's package skip is a separate, accurate [!]
        skip = [ln for ln in named if "[./packages/solo] Package targets [cursor]" in ln]
        assert len(skip) == 1, args
        named = [ln for ln in named if ln not in skip]
    if record is not None:  # the unreadable-record contract, and solo survives cleanup
        # QL ruling: the team's copilot now writes .agents/skills/review over bob's copy,
        # which an unreadable record cannot prove is APM's own, so the install fails
        # closed on that collision; the record adds no failure of its own (#6946 E2).
        unreadable = [ln for ln in _warned(result) if "harness-overlay.json" in ln]
        assert result.returncode == 1 and len(unreadable) == 1, (unreadable, args)
        assert record.read_bytes() == _CORRUPT["invalid-json"], args
        assert solo.is_file() and solo.read_bytes() == kept[solo], args
        refusal = _review_refusal(result)
        assert len(refusal) == 1 and "Move the conflicting file aside" in refusal[0], args
        assert "No install transaction changes were committed" in output, args
        assert world.lock_bytes(bob) == lock_before, args
        # Parity: the same world with NO overlay record fails the same way.
        record.unlink()
        bare = bob.apm("install")
        bare_args = _args(bob, bare)
        assert bare.returncode == result.returncode, bare_args
        assert _review_refusal(bare) == refusal, bare_args
        assert "No install transaction changes were committed" in bare.stdout + bare.stderr
        assert world.lock_bytes(bob) == lock_before, bare_args
        return
    if case == "tracked-mcp":
        assert result.returncode == 0, args
        assert len(named) == 1 and "compilation.target" in named[0], args
        assert "apm targets add cursor" not in output, args
        assert (bob.project / ".cursor" / "mcp.json").read_bytes() == b'{"mcpServers": {}}\n'
        return
    if case in ("cursor-file", "cursor-link"):
        assert result.returncode == 0, args
        assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
        assert len(named) == 1 and "compilation.target" in named[0], args
        if case == "cursor-file":
            assert collision.read_bytes() == b"not a folder\n", args
        else:
            assert collision.is_symlink() and collision.readlink() == outside, args
            assert sorted(p.name for p in outside.iterdir()) == ["keep.txt"], args
            assert (outside / "keep.txt").read_bytes() == b"outside\n", args
        return
    cursor_files = [p for p in (bob.project / ".cursor").rglob("*") if p.is_file()]
    agents_copy = bob.project / ".agents" / "skills" / "review"
    if case in ("stated", "runtime"):
        assert result.returncode != 0, args
        assert "blocked by org policy" in output, args
        assert cursor_files == [] and not agents_copy.exists(), args
        assert _receipt_digests(bob) == receipt_before, args
        assert _exclude_block(bob) == exclude_before, args
        return
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    if case in ("warn-control", "allowed-control"):
        assert (agents_copy / "SKILL.md").is_file(), args
        assert _receipted(bob, "cursor"), args
        assert ("[compilation-target]" in result.stdout) is (case == "warn-control"), args
        assert case == "warn-control" or named == [], args
        return
    assert len(named) == 1 and "compilation.target" in named[0], args
    assert "[compilation-target]" not in result.stdout, args
    if case == "detected":
        # QL: the withhold runs before the Targets line (before any root is checked),
        # so that line never names cursor; the [!] names it, and no root is left behind.
        lines = result.stdout.splitlines()
        picked = [i for i, ln in enumerate(lines) if "Targets:" in ln]
        assert picked and all("cursor" not in lines[i] for i in picked), args
        assert not (bob.project / ".cursor").exists(), args
        assert cursor_files == [] and not agents_copy.exists(), args
        assert _receipt_digests(bob) == receipt_before == {}, args
        assert _exclude_block(bob) == exclude_before, args
    elif other:
        assert kept and {p: p.read_bytes() for p in kept if p.is_file()} == kept, args
        assert _receipted(bob, "opencode"), args
        after = _receipt_digests(bob)
        assert {k: after.get(k) for k in receipt_before} == receipt_before, args
        assert set(exclude_before or ()) <= set(_exclude_block(bob) or ()), args
    else:
        assert kept and {p: p.read_bytes() for p in kept if p.is_file()} == kept, args
        if case.startswith("receipted-shared-root"):  # t5a step B: a tracked claim drops
            tracked = set(bob.git("ls-files", "--", *receipt_before).stdout.split())
            assert tracked and "solo" not in str(tracked), tracked
            # QL: a dropped claim never means a deleted file; the tracked bytes stay.
            assert all((bob.project / t).read_bytes() == kept[bob.project / t] for t in tracked)
            receipt_before = {k: v for k, v in receipt_before.items() if k not in tracked}
            exclude_before = [ln for ln in exclude_before if ln.lstrip("/") not in tracked]
            assert ".agents/skills/solo/SKILL.md" in receipt_before, receipt_before
        assert _receipt_digests(bob) == receipt_before, args
        assert _exclude_block(bob) == exclude_before, args


def _ledger_rows(dev: Dev, prefix: str) -> list[str]:
    """The paths under *prefix* this OS user's deployment ledger (receipts) holds a row for."""
    folder = dev.home / ".apm" / "deployment-receipts"
    return sorted(
        row["value"]
        for path in (sorted(folder.glob("*.json")) if folder.is_dir() else ())
        for row in json.loads(path.read_text("utf-8")).get("records", [])
        if str(row.get("value", "")).startswith(prefix)
    )


def test_a_withheld_harness_keeps_its_unedited_file_and_ledger_row(tmp_path: Path) -> None:
    # #5955 clause 8 (QL, CI shard 3): team cleanup protects only a policy-withheld
    # harness's personal files; its unedited shared-root copy and the ledger row stay.
    world = TeamWorld(tmp_path)
    _clause8_team(world, "receipted-shared-root")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    assert first.returncode == 0 and solo in _receipted(bob, "cursor"), _args(bob, first)
    before = solo.read_bytes()
    assert _ledger_rows(bob, ".agents/skills/solo"), _args(bob, first)
    _team_reads_the_shared_root(world, bob)
    policy = tmp_path / "org-policy.yml"
    policy.write_text(_PERSONAL_TARGET_POLICIES["receipted-shared-root"], encoding="utf-8")
    bob.env["APM_POLICY_SOURCE"] = str(policy)

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert solo.read_bytes() == before, args
    assert _ledger_rows(bob, ".agents/skills/solo"), args


def test_a_personal_file_the_overlay_retires_leaves_no_team_ledger_row(tmp_path: Path) -> None:
    # #5955 clause 8 (QL, CI shard 3 file-delete): with no policy, a personal-only skill
    # the package drops is deleted and leaves no team-ledger row after ONE install, as a
    # fresh install would. A guard: the red-first case is CI shard 3's
    # test_incremental_deploy_differential[file-delete|file-rename] (red at 81618f9d).
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    for name in ("solo", "keep"):
        ana.write(f"packages/solo/.apm/skills/{name}/SKILL.md", _SKILL.replace("review", name))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/solo\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("a cursor-only package")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    assert first.returncode == 0 and solo in _receipted(bob, "cursor"), _args(bob, first)
    (ana.project / "packages/solo/.apm/skills/solo/SKILL.md").unlink()
    assert ana.apm("install").returncode == 0
    ana.commit_push("drop the solo skill")
    bob.pull()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert not solo.exists(), args
    assert _ledger_rows(bob, ".agents/skills/solo") == [], args
    assert solo not in _receipted(bob, "cursor"), args


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="a read-only folder stands in for a refused exclude (root ignores the mode)",
)
def test_a_late_exclude_refusal_keeps_a_shared_root_personal_orphan(tmp_path: Path) -> None:
    # #5955 clause 8 (Copilot on #6862, overlay_policy:79): when a later personal write
    # cannot update the exclude block, the overlay retires nothing this run, so team
    # cleanup keeps a dropped shared-root personal skill too (one predicate for both).
    # A guard: it passes before that fold too, as the refusal here is taken up front.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    for name in ("solo", "keep"):
        ana.write(f"packages/solo/.apm/skills/{name}/SKILL.md", _SKILL.replace("review", name))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/solo\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("a cursor-only package")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    assert first.returncode == 0 and solo in _receipted(bob, "cursor"), _args(bob, first)
    kept = solo.read_bytes()
    (ana.project / "packages/solo/.apm/skills/solo/SKILL.md").unlink()
    ana.write("packages/solo/.apm/skills/extra/SKILL.md", _SKILL.replace("review", "extra"))
    assert ana.apm("install").returncode == 0
    ana.commit_push("drop solo, add extra")
    bob.pull()
    info = bob.project / ".git" / "info"
    (info / "exclude").chmod(0o444)
    info.chmod(0o555)
    try:
        result = bob.apm("install")  # the new personal skill cannot be excluded
    finally:
        info.chmod(0o755)
        (info / "exclude").chmod(0o644)

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert solo.read_bytes() == kept, args
    assert solo in _receipted(bob, "cursor"), args


def test_outside_git_an_undeclared_target_gets_its_mcp_servers_as_before(tmp_path: Path) -> None:
    # #6608 review :857: no overlay outside git, so MCP/LSP keep legacy semantics.
    world = TeamWorld(tmp_path)
    _mcp_team(world, cursor_file=False)
    bob = world.dev("bob", harness="claude")
    shutil.rmtree(bob.project / ".git")

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    cursor_mcp = bob.project / ".cursor" / "mcp.json"
    assert cursor_mcp.is_file() and "lit" in cursor_mcp.read_text(encoding="utf-8"), args


def test_target_all_never_writes_a_personal_mcp_file(tmp_path: Path) -> None:
    # #6608 review :871: --target all is compared on expanded harness names.
    world = TeamWorld(tmp_path)
    _mcp_team(world, cursor_file=True)
    bob = world.dev("bob", harness="claude")
    shared = (bob.project / ".cursor" / "mcp.json").read_bytes()

    result = bob.apm("install", "--target", "all")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".cursor" / "mcp.json").read_bytes() == shared, args
    # Negative control: the team's own MCP file still gets the server.
    assert "lit" in (bob.project / ".mcp.json").read_text(encoding="utf-8"), args


def test_a_home_harness_stays_team_when_target_narrows_a_singular_target_all(
    tmp_path: Path,
) -> None:
    # #6608 C3d (red at 941cc3d0): `target: all` kept the sentinel in the split, so a
    # --target run turned a home Claude personal (and team roots could not resolve 'all').
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="cursor")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntarget: all\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Traceback" not in result.stdout + result.stderr, args
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert selection and all("yours" not in line for line in selection), (selection, args)
    assert "personal file" not in result.stdout, args
    assert not (bob.project / ".claude" / "skills" / "review").exists(), args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)


def test_a_home_claude_stays_team_on_a_plain_install_under_a_singular_target_all(
    tmp_path: Path,
) -> None:
    # #6608 (#6761 T2, QL): `target: all` expands through the target owner before the
    # personal subtraction, so a home Claude is team, never personal, and no team-root
    # lookup sees the 'all' sentinel (KeyError) on a plain install with a skill.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="cursor")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntarget: all\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Traceback" not in result.stdout + result.stderr, args
    assert "KeyError" not in result.stdout + result.stderr, args
    selection = [line for line in result.stdout.splitlines() if "Targets:" in line]
    assert selection and all("yours" not in line for line in selection), (selection, args)
    assert "personal file" not in result.stdout, args
    assert _receipt_digests(bob) == {}, args
    oracles.harness_receives(bob, "claude", ["review"], args=args)


def test_a_personal_harness_mcp_entry_never_refuses_a_team_only_mcp_write(
    tmp_path: Path,
) -> None:
    # #6608 C3d (red at 941cc3d0): the MCP collision preflight judged the personal
    # cursor harness the service write leaves out, so a conflicting cursor entry
    # refused an install that never writes it.
    world = TeamWorld(tmp_path)
    _mcp_team(world, cursor_file=False)
    bob = world.dev("bob", harness="claude")
    cursor_mcp = bob.project / ".cursor" / "mcp.json"
    bob.write(
        ".cursor/mcp.json",
        '{\n  "mcpServers": {\n    "lit": {\n      "command": "/bin/false"\n    }\n  }\n}\n',
    )
    mine = cursor_mcp.read_bytes()

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert cursor_mcp.read_bytes() == mine, args
    # Negative control: the team's own MCP file still gets the server.
    assert "lit" in (bob.project / ".mcp.json").read_text(encoding="utf-8"), args


def test_an_install_that_retires_an_edited_personal_file_names_it_once(tmp_path: Path) -> None:
    # #6608 item 8 (red at 782054ff: install kept the edited file without a word).
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/notes/SKILL.md", _SKILL.replace("review", "notes"))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/notes\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("second package")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    notes_rel = next(p for p in sorted(state["receipt"]["files"]) if "/notes/" in p)
    notes = bob.project / notes_rel
    notes.write_text(notes.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    ana.write("apm.yml", manifest)
    assert ana.apm("install").returncode == 0
    ana.commit_push("drop notes")
    bob.pull()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert notes.is_file() and "my edit" in notes.read_text(encoding="utf-8"), args
    output = result.stdout + result.stderr
    kept = [line for line in output.splitlines() if "Kept your edited personal file" in line]
    assert len(kept) == 1 and notes_rel in kept[0], (kept, args)


def _local_skill_team(world: TeamWorld) -> Dev:
    ana = _team_project(world)
    ana.write(".apm/skills/house-style/SKILL.md", _SKILL.replace("review", "house-style"))
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("local skill")
    return ana


@pytest.mark.parametrize("drop", ["codex", "cursor"])
def test_a_shared_local_output_stays_while_another_personal_harness_uses_it(
    tmp_path: Path, drop: str
) -> None:
    # #6608 review :879: the project's own .apm/ skill on the shared .agents/skills root.
    world = TeamWorld(tmp_path)
    _local_skill_team(world)
    bob = world.dev("bob", harness=("codex", "cursor"))
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    shared = bob.project / ".agents" / "skills" / "house-style" / "SKILL.md"
    assert shared.is_file(), _args(bob, first)
    other = "cursor" if drop == "codex" else "codex"

    removed = bob.apm("targets", "remove", drop, "--local")

    args = (_args(bob, first), _args(bob, removed))
    assert removed.returncode == 0 and shared.is_file(), args
    # Negative control: with its last personal user gone, the file is retired.
    gone = bob.apm("targets", "remove", other, "--local")
    assert gone.returncode == 0 and not shared.exists(), (args, _args(bob, gone))


def test_a_removed_local_source_retires_its_personal_copy(tmp_path: Path) -> None:
    # #6608 review :886: the project's own .apm/ outputs are reconciled every run.
    world = TeamWorld(tmp_path)
    ana = _local_skill_team(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    copies = [bob.project / p for p in state["receipt"]["files"] if "/house-style/" in p]
    review = [bob.project / p for p in state["receipt"]["files"] if "/review/" in p]
    assert copies and review, (sorted(state["receipt"]["files"]), _args(bob, first))
    shutil.rmtree(ana.project / ".apm" / "skills" / "house-style")
    assert ana.apm("install").returncode == 0
    ana.commit_push("drop the local skill")
    bob.pull()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert not any(p.exists() for p in copies), args
    # Negative control: the dependency's personal copy is still there.
    assert all(p.is_file() for p in review), args


@pytest.mark.parametrize("mode", ["frozen", "ci"])
def test_ci_and_frozen_honour_a_stated_out_of_team_target(tmp_path: Path, mode: str) -> None:
    # #6608 review :634 (INT/QL ruling): CI and --frozen detect nothing (T7) but honour
    # a stated --target: deployed for this developer and receipted, apm.yml and the
    # lock stay the team's (T1), named once (T6); a later run without it retires it.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness=("claude", "codex"))
    if mode == "ci":
        bob.env["CI"] = "true"
    frozen = ("--frozen",) if mode == "frozen" else ()
    first = bob.apm("install", *frozen)
    assert first.returncode == 0, _args(bob, first)
    # No detection: codex in Bob's home is not deployed in this mode.
    assert not (bob.project / ".agents").exists(), _args(bob, first)
    assert not (bob.project / ".codex").exists(), _args(bob, first)
    lock_before = world.lock_bytes(bob)
    manifest_before = (bob.project / "apm.yml").read_bytes()

    result = bob.apm("install", "--target", "cursor", *frozen)

    args = (_args(bob, first), _args(bob, result))
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, args
    assert text.count("is outside this project's team targets") == 1, args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    assert (bob.project / "apm.yml").read_bytes() == manifest_before, args
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    receipt = state["receipt"]["files"]
    cursor = [bob.project / p for p, e in receipt.items() if e["harness"] == "cursor"]
    assert cursor and all(p.is_file() for p in cursor), (receipt, args)
    # Retirement finds them: the next run without --target removes them, no orphan.
    plain = bob.apm("install", *frozen)
    assert plain.returncode == 0, _args(bob, plain)
    assert not any(p.exists() for p in cursor), _args(bob, plain)


def _receipted(dev: Dev, harness: str) -> list[Path]:
    state = json.loads((dev.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    files = state["receipt"]["files"]
    # A receipt row names its writer (harness) and any other readers (shared).
    return [
        dev.project / p
        for p, e in files.items()
        if harness == e.get("harness") or harness in e.get("shared", ())
    ]


def test_a_dangling_home_harness_link_resolved_later_deploys_the_personal_harness(
    tmp_path: Path, lifecycle_world
) -> None:
    # #6608 (Copilot on verdict_record.py:451, QL ruling): Bob's ~/.cursor is a dangling
    # link, so cursor is not detected and his installs replay the team-only record. Once
    # the link's target exists detection finds cursor; the record keyed only "a link"
    # and the replay skipped the new personal harness. The key follows the link.
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    source = tmp_path / "review-source"
    source.mkdir()
    (source / "apm.yml").write_text("name: review\nversion: 1.0.0\n", encoding="utf-8")
    (source / "SKILL.md").write_text(_SKILL, encoding="utf-8")
    world.base.services.publish("org/review", source, tag=None)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - org/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team setup with a git package")
    bob = world.dev("bob", harness="claude")
    bob.env.pop("SSL_CERT_DIR", None)  # a CA directory turns the record off
    bob.env["APM_INSTALL_FAST_PATH"] = "verdict"
    app = bob.home / "cursor-app"
    try:
        (bob.home / ".cursor").symlink_to(app, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this host cannot create a directory symlink")
    for _ in range(2):  # deploy the team, then record the converged run
        team = bob.apm("install")
        assert team.returncode == 0 and "yours" not in team.stdout, _args(bob, team)
    noop = bob.apm("install")
    assert "[i] verdict record: hit" in noop.stderr, _args(bob, noop)  # control
    app.mkdir()

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "[i] verdict record: hit" not in result.stderr, args
    assert "cursor yours" in result.stdout, args
    files = _receipted(bob, "cursor")
    assert files and all(p.is_file() for p in files), args


def test_a_detected_harness_named_by_target_is_kept_by_a_plain_install(tmp_path: Path) -> None:
    # #6608 :634 (QL ruling): a harness also detected at home is this run's personal
    # target, so a plain install after `--target` keeps its files: no retire, no rewrite.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness=("claude", "cursor"))
    first = bob.apm("install", "--target", "cursor")
    assert first.returncode == 0, _args(bob, first)
    files = _receipted(bob, "cursor")
    assert files and all(p.is_file() for p in files), _args(bob, first)
    stamps = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files}

    plain = bob.apm("install")

    args = (_args(bob, first), _args(bob, plain))
    assert plain.returncode == 0, args
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in files} == stamps, args
    assert "personal file(s) of" not in plain.stdout + plain.stderr, args


def test_an_undetected_target_override_is_retired_once_then_replays_fast(tmp_path: Path) -> None:
    # #6608 :634 (QL ruling): a harness only --target named, not detected or saved, is
    # retired by the next plain install with one notice; the replay declines only then.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    bob.env["APM_INSTALL_FAST_PATH"] = "trace"
    assert bob.apm("install").returncode == 0
    first = bob.apm("install", "--target", "cursor")
    assert first.returncode == 0, _args(bob, first)
    files = _receipted(bob, "cursor")
    assert files and all(p.is_file() for p in files), _args(bob, first)

    plain = bob.apm("install")

    args = (_args(bob, first), _args(bob, plain))
    text = " ".join((plain.stdout + plain.stderr).split())
    assert plain.returncode == 0, args
    assert not any(p.exists() for p in files), args
    assert text.count("personal file(s) of cursor") == 1, args
    assert "full run (personal harness set changed)" in plain.stderr, args
    again = bob.apm("install")
    assert again.returncode == 0, _args(bob, again)
    assert "full run (personal harness set changed)" not in again.stderr, _args(bob, again)


def test_narrowing_the_team_keeps_the_former_team_harness_local_lock_records(
    tmp_path: Path,
) -> None:
    # #6608 (#6613 review, post_deps_local:160): Bob narrows targets: by hand while
    # claude, a former team harness, is still detected; the lock keeps the local
    # .apm/ records it already held for claude instead of stripping them as personal.
    world = TeamWorld(tmp_path)
    ana = _team_project(world, declared=("claude", "cursor"))
    ana.write(".apm/skills/house-style/SKILL.md", _SKILL.replace("review", "house-style"))
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("local skill")
    bob = world.dev("bob", harness="claude")
    before = bob.apm("install")
    assert before.returncode == 0, _args(bob, before)
    prior = json.loads(json.dumps(_local_files(world, bob)))
    claude_prior = [p for p in prior if p.startswith(".claude/")]
    assert claude_prior, (prior, _args(bob, before))
    manifest = (bob.project / "apm.yml").read_text(encoding="utf-8")
    bob.write("apm.yml", manifest.replace("targets: [claude, cursor]", "targets: [cursor]"))

    result = bob.apm("install")

    args = (_args(bob, before), _args(bob, result))
    assert result.returncode == 0, args
    after = _local_files(world, bob)
    assert set(claude_prior) <= set(after), (claude_prior, after, args)


def _local_files(world: TeamWorld, dev: Dev) -> list[str]:
    import yaml

    lock = yaml.safe_load((world.lock_bytes(dev) or b"").decode("utf-8")) or {}
    return list(lock.get("local_deployed_files") or [])


def test_an_update_that_removes_a_packages_last_skill_retires_its_personal_copy(
    tmp_path: Path,
) -> None:
    # #6608 Copilot FGRFb: a package the run reconciles to ZERO records (its last skill
    # removed, its manifest kept) is still reconciled, so its personal copy is retired.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/notes/apm.yml", "name: notes\nversion: 1.0.0\n")
    ana.write("packages/notes/.apm/skills/notes/SKILL.md", _SKILL.replace("review", "notes"))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/notes\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("notes package")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    notes = [bob.project / p for p in state["receipt"]["files"] if "/notes/" in p]
    review = [bob.project / p for p in state["receipt"]["files"] if "/review/" in p]
    assert notes and review and all(p.is_file() for p in notes + review), _args(bob, first)
    shutil.rmtree(ana.project / "packages" / "notes" / ".apm" / "skills")
    ana.write("packages/notes/apm.yml", "name: notes\nversion: 1.0.1\n")
    dropped = ana.apm("install")
    assert dropped.returncode == 0, _args(ana, dropped)
    ana.commit_push("notes drops its last skill")
    bob.pull()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert not any(p.exists() for p in notes), args
    receipt = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert not [p for p in receipt["receipt"]["files"] if "/notes/" in p], args
    # Negative control: the package that still ships its skill keeps its personal copy.
    assert all(p.is_file() for p in review), args


def test_a_kept_promoted_edit_locks_this_runs_render_when_the_package_moved(
    tmp_path: Path,
) -> None:
    # #6608 Copilot 8eW4 (I3): Bob edits his personal cursor copy, the package moves, and
    # he promotes cursor in the same install. His edit is kept, and the lock records the
    # NEW render (the deployment plan's bytes), not the receipt's older one, so a fresh
    # teammate's --frozen replays it (rc 0, the new render on disk).
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    edited_rel = next(p for p in _receipt_digests(bob) if p.endswith("SKILL.md"))
    mine = (bob.project / edited_rel).read_bytes() + b"my edit\n"
    (bob.project / edited_rel).write_bytes(mine)
    source = bob.project / "packages" / "review" / "SKILL.md"
    source.write_text(_SKILL + "Also check the tests.\n", encoding="utf-8")
    assert bob.apm("targets", "add", "cursor").returncode == 0

    promoted = bob.apm("install")

    assert promoted.returncode == 0, _args(bob, promoted)
    assert (bob.project / edited_rel).read_bytes() == mine, _args(bob, promoted)
    bob.git("add", "apm.yml", "apm.lock.yaml", "packages", ".claude")
    bob.git("commit", "--quiet", "-m", "team adopts cursor")
    bob.git("push", "--quiet", "origin", "HEAD:main")
    carol = world.dev("carol", harness="claude")
    carol.env["CI"] = "true"
    frozen = carol.apm("install", "--frozen")
    assert frozen.returncode == 0, (_args(bob, promoted), _args(carol, frozen))
    assert (carol.project / edited_rel).read_bytes() == source.read_bytes(), _args(carol, frozen)


@pytest.mark.skipif(os.name == "nt", reason="a POSIX file name can hold a newline")
def test_a_personal_file_name_with_a_newline_is_withheld_never_split_into_exclude_lines(
    tmp_path: Path,
) -> None:
    # #6608 QL FK1qS (security): a package-controlled name holding CR/LF cannot be one
    # exact exclude line; split, its middle line would be an unanchored pattern that
    # hides an unrelated file while the personal copy stays committable. The personal
    # deploy withholds it with one [!] line; the exclude never gains a secrets.txt line.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.agents/\n.claude/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/p/.apm/instructions/a\nsecrets.txt\nb.instructions.md", _RULE)
    ana.write("packages/p/apm.yml", "name: p\nversion: 1.0.0\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/p\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    bob.write("secrets.txt", "local only\n")

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    common = bob.git("rev-parse", "--git-common-dir").stdout.strip()
    exclude = bob.project / common / "info" / "exclude"
    text = exclude.read_text("utf-8") if exclude.is_file() else ""
    assert not [line for line in text.splitlines() if "secrets.txt" in line], text
    status = bob.git("status", "--porcelain", "--untracked-files=all").stdout
    assert "secrets.txt" in status, status
    rules = bob.project / ".cursor" / "rules"
    written = [p.name for p in rules.iterdir()] if rules.is_dir() else []
    assert not [name for name in written if "\n" in name or "\r" in name], written
    said = (result.stdout + result.stderr).splitlines()
    assert [line for line in said if "[!]" in line and "line break" in line], args


def test_a_personal_skill_asset_with_a_newline_is_withheld_never_written(tmp_path: Path) -> None:
    # #6608 C3d :1384: the skill bundle copy ran outside the personal-writer context,
    # so a standalone skill's asset named with a line break was copied for a personal
    # harness. It is withheld with the same [!] line; the rest of the skill deploys.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n.agents/\n.claude/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write("packages/review/a\nb.md", "asset\n")
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install", "--target", "cursor")

    args = _args(bob, result)
    assert result.returncode == 0, args
    outside = ("packages", "apm_modules", ".git")
    broken = [
        path.relative_to(bob.project).as_posix()
        for path in bob.project.rglob("*")
        if ("\n" in path.name or "\r" in path.name)
        and path.relative_to(bob.project).parts[0] not in outside
    ]
    assert broken == [], (broken, args)
    skills = [p for p in bob.project.rglob("SKILL.md") if "review" in p.parent.name]
    assert [p for p in skills if p.relative_to(bob.project).parts[0] not in outside], args
    said = (result.stdout + result.stderr).splitlines()
    assert [line for line in said if "[!]" in line and "line break" in line], args


@pytest.mark.parametrize("source", ["config-default", "untracked-folder"])
def test_a_personal_selection_a_full_run_would_make_is_never_replayed_past(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    # #6608 C3d :425: with no saved choice, the full run also selects the `apm config`
    # default and an untracked harness folder; the replay owner reads the same sources.
    # A home harness outranks a project folder, so that cell's developer has none.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude" if source == "config-default" else ())
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(bob.home))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    assert _replay_refusal(bob, policy_constrains=False) is None
    if source == "config-default":
        (tmp_path / "apm-home").mkdir()
        (tmp_path / "apm-home" / "config.json").write_text(
            '{"install_target": "cursor"}', encoding="utf-8"
        )
    else:
        (bob.project / ".cursor" / "rules").mkdir(parents=True)

    assert _replay_refusal(bob, policy_constrains=False) == "personal harness detected"


@pytest.mark.parametrize("linked", ["receipt-file", "apm-folder"])
def test_a_linked_overlay_receipt_never_aborts_apm_list(tmp_path: Path, linked: str) -> None:
    # #6608 QL FSN3C: a symlinked .git/apm or receipt is never followed. apm list names
    # the unreadable personal layer once and still lists the team's files.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    state_dir = bob.project / ".git" / "apm"
    foreign = tmp_path / "foreign"
    shutil.copytree(state_dir, foreign)
    try:
        if linked == "receipt-file":
            (state_dir / "harness-overlay.json").unlink()
            (state_dir / "harness-overlay.json").symlink_to(foreign / "harness-overlay.json")
        else:
            shutil.rmtree(state_dir)
            state_dir.symlink_to(foreign, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a symlink")

    result = bob.apm("list")

    args = _args(bob, result)
    assert result.returncode == 0, args
    said = [ln for ln in (result.stdout + result.stderr).splitlines() if "[!]" in ln]
    assert [ln for ln in said if "personal overlay receipt" in ln], (said, args)
    team = result.stdout.split("./.claude/skills (1 copy)", 1)
    assert len(team) == 2, args
    assert "review skill project locked" in " ".join(team[1].split("\n\n", 1)[0].split()), args


_CORRUPT = {
    "invalid-json": b"{not json",
    "json-list": b"[1]\n",
    "undecodable": b"\xff\xfe",
    # Copilot on #6616 (overlay_revisions:105): a section of the wrong shape.
    "rendered-not-a-list": b'{"rendered": 1}\n',
}


def _corrupt_record(dev: Dev, data: bytes) -> Path:
    state = dev.project / ".git" / "apm" / "harness-overlay.json"
    state.parent.mkdir(exist_ok=True)
    state.write_bytes(data)
    return state


def _warned(*results) -> list[str]:
    return [ln for r in results for ln in (r.stdout + r.stderr).splitlines() if "[!]" in ln]


@pytest.mark.parametrize("kind", sorted(_CORRUPT))
def test_an_unreadable_overlay_record_withholds_every_personal_file_under_one_line(
    tmp_path: Path, kind: str
) -> None:
    # #6608 QL (data): only an absent record reads as "nothing saved". One that cannot
    # be parsed is never taken for no choice (no silent detection) and never written
    # over: ONE [!] names it and the fix, every personal write is withheld as FN7M0's,
    # and the team's claude install runs as usual.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    state = _corrupt_record(bob, _CORRUPT[kind])

    result = bob.apm("install")  # cursor would be detected as yours

    args = _args(bob, result)
    warned = _warned(result)
    assert result.returncode == 0, args
    assert len(warned) == 1 and "harness-overlay.json" in warned[0], (warned, args)
    assert "`mv " in warned[0] and re.search(r"\.bak(-\d+)?`", warned[0]), (warned, args)
    assert state.read_bytes() == _CORRUPT[kind], args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert not (bob.project / ".agents").exists(), args
    assert not (bob.project / ".cursor").exists(), args
    assert _exclude_block(bob) is None, args


def test_targets_and_list_name_an_unreadable_overlay_record_and_keep_its_bytes(
    tmp_path: Path,
) -> None:
    # #6608 QL: apm targets lists as usual, `targets add --local` refuses to save over
    # a record it cannot read (naming it and the fix), and apm list names the personal
    # layer once and still lists the team's files. No command changes the record.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    state = _corrupt_record(bob, _CORRUPT["invalid-json"])

    listing = bob.apm("targets")
    added = bob.apm("targets", "add", "codex", "--local")
    listed = bob.apm("list")

    args = (_args(bob, listing), _args(bob, added), _args(bob, listed))
    outputs = "".join(r.stdout + r.stderr for r in (listing, added, listed))
    named = [ln for ln in (added.stdout + added.stderr).splitlines() if "harness-overlay" in ln]
    assert "Traceback" not in outputs, args
    assert listing.returncode == 0, args
    assert added.returncode == 2 and len(named) == 1 and "`mv " in named[0], (named, args)
    team = [ln.split() for ln in listed.stdout.splitlines() if ln.strip().startswith("review ")]
    assert listed.returncode == 0 and ".claude/skills" in listed.stdout, args
    assert team and team[0][:2] == ["review", "skill"], (team, args)
    said = _warned(listed)  # the listing wraps its own lines: the path is read unwrapped
    assert len(said) == 1 and "personal overlay receipt" in said[0], (said, args)
    assert re.search(r"harness-overlay\.json\.bak(-\d+)?`", "".join(listed.stdout.split())), args
    assert state.read_bytes() == _CORRUPT["invalid-json"], args


@pytest.mark.parametrize(
    "command", [("install",), ("targets", "add", "codex")], ids=["install-hint", "team-promote"]
)
def test_a_section_write_never_replaces_an_unreadable_overlay_record(
    tmp_path: Path, command: tuple[str, ...]
) -> None:
    # #6608 QL (data): a hint, promotion or receipt write starts from the record's own
    # bytes; a record cut short (here mid-write) is never replaced by one holding only
    # the new section, and the personal files it proved stay where they are.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    personal = bob.project / ".agents" / "skills" / "review" / "SKILL.md"
    assert personal.is_file()
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    cut = state.read_bytes()[:-7]
    _corrupt_record(bob, cut)
    (bob.home / ".codex").mkdir()  # a later harness: a full run would record its hint

    result = bob.apm(*command)

    args = _args(bob, result)
    warned = _warned(result)
    assert result.returncode == 0, args
    assert len(warned) == 1 and "harness-overlay.json" in warned[0], (warned, args)
    assert state.read_bytes() == cut, args
    assert personal.is_file(), args


def test_the_printed_fix_for_an_unreadable_overlay_record_restores_the_personal_install(
    tmp_path: Path,
) -> None:
    # #6608 QL: the [!] line's own command is the fix. Run as printed, the next install
    # detects and saves cursor as yours, deploys it, and names nothing. The move goes to
    # the first free aside, never a clock-made name (#6628): <record>.bak is taken by an
    # earlier copy, so it is <record>.bak-2 and the earlier copy keeps its bytes.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    state = _corrupt_record(bob, _CORRUPT["invalid-json"])
    earlier = state.with_name(state.name + ".bak")
    earlier.write_bytes(b"an earlier copy\n")
    first = bob.apm("install")
    warned = _warned(first)
    assert first.returncode == 0 and len(warned) == 1, _args(bob, first)
    command = shlex.split(warned[0].split("`")[1])
    assert command[0] == "mv" and Path(command[1]).name == state.name, command
    assert command[2] == command[1] + ".bak-2", command

    if shutil.which("mv"):
        subprocess.run(command, check=True)
    else:  # no mv on this host: the same move
        os.replace(command[1], command[2])
    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0 and _warned(again) == [], args
    assert (bob.project / ".agents" / "skills" / "review" / "SKILL.md").is_file(), args
    assert _receipt_digests(bob), args
    assert Path(command[2]).read_bytes() == _CORRUPT["invalid-json"], args
    assert earlier.read_bytes() == b"an earlier copy\n", args


def _replay_refusal(dev: Dev, *, policy_constrains: bool) -> str | None:
    from apm_cli.install.overlay_withhold import personal_replay_refusal
    from apm_cli.models.apm_package import APMPackage

    manifest = APMPackage.from_apm_yml(dev.project / "apm.yml")
    return personal_replay_refusal(dev.project, manifest, policy_constrains=policy_constrains)


def test_a_target_policy_never_replays_past_a_saved_personal_harness(tmp_path: Path) -> None:
    # #6608 QL FK1rW (policy bypass): after a full install with personal cursor saved,
    # a replay would skip the policy's judgement of cursor; a policy that constrains
    # targets declines the replay so the full run judges the personal harness.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    assert bob.apm("targets", "add", "cursor", "--local").returncode == 0
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    assert (bob.project / ".git" / "apm" / "harness-overlay.json").is_file()

    assert _replay_refusal(bob, policy_constrains=True) == "policy judges a personal harness"
    assert _replay_refusal(bob, policy_constrains=False) is None


def test_a_deleted_personal_output_is_never_replayed_as_converged(tmp_path: Path) -> None:
    # #6608 QL FK1tR (false credit): the receipt alone is no proof; a personal skill
    # deleted after its deploy declines the replay, so the full run restores it.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    assert bob.apm("targets", "add", "cursor", "--local").returncode == 0
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    personal = sorted(state["receipt"]["files"])
    assert personal, state
    (bob.project / personal[0]).unlink()

    assert _replay_refusal(bob, policy_constrains=False) == "personal output missing"
    again = bob.apm("install")
    assert again.returncode == 0 and (bob.project / personal[0]).exists(), _args(bob, again)


def test_a_removed_exclude_block_is_never_replayed_as_converged(tmp_path: Path) -> None:
    # #6836 review FWc55 (privacy): a replay hit needs the exclude block present, not
    # only the personal files; with the block removed the personal files are stageable,
    # so the replay declines and the full run re-establishes the block.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    assert bob.apm("targets", "add", "cursor", "--local").returncode == 0
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    exclude = bob.project / ".git" / "info" / "exclude"
    blocked = exclude.read_bytes()
    exclude.write_bytes(b"")

    assert _replay_refusal(bob, policy_constrains=False) == "personal exclude block missing"
    again = bob.apm("install")
    status = bob.git("status", "--porcelain", "--untracked-files=all").stdout.splitlines()
    exposed = [line for line in status if line.startswith("??") and ".agents/" in line]
    assert again.returncode == 0 and exposed == [], (exposed, _args(bob, again))
    assert exclude.read_bytes() == blocked, _args(bob, again)


@pytest.mark.parametrize("spelling", ["flag", "config-default"])
def test_a_disabled_experimental_harness_is_never_deployed_personally(
    tmp_path: Path, spelling: str
) -> None:
    # #6612 review (targets.py:455), #6608 security (QL): grok-cloud is experimental and
    # off. Asked for personally (a --target outside the team, or a saved config default)
    # it passes the same enabled gate as a team target: nothing is written to .grok/,
    # and the run prints the existing enable hint.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    if spelling == "flag":
        result = bob.apm("install", "--target", "claude,grok-cloud")
    else:
        assert bob.apm("config", "set", "target", "grok-cloud").returncode == 0
        result = bob.apm("install")

    args = _args(bob, result)
    text = result.stdout + result.stderr
    grok = bob.project / ".grok"
    written = sorted(p for p in grok.rglob("*") if p.is_file()) if grok.exists() else []
    assert result.returncode == 0, args
    assert written == [], (written, args)
    assert text.count("apm experimental enable grok-cloud") == 1, args
    # #6912 review (harness_overlay:323/638, red at 0cd6acea): the run is not refused, the
    # flag gate's hint is the one line about grok-cloud, and the clone never saves it.
    assert "not an enabled target" not in text and "Unknown target" not in text, args
    if spelling == "flag":
        assert "grok-cloud" not in (_saved_choice(bob) or []), args
        return
    # #6912 review (harness_overlay:647, red at f3028bf8: `choice: []` saved): no choice is
    # saved, so once the flag is on the configured default deploys on the next install.
    assert _saved_choice(bob) is None, args
    assert bob.apm("experimental", "enable", "grok-cloud").returncode == 0
    retried = bob.apm("install")
    deployed = sorted(p for p in grok.rglob("*") if p.is_file()) if grok.exists() else []
    assert retried.returncode == 0, _args(bob, retried)
    assert deployed, _args(bob, retried)


def test_a_home_harness_installed_after_a_team_only_install_is_never_replayed_past(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #6608 QL FK1tR: a team-only install saves no choice; a harness installed in the
    # home folder later is what a full run detects, so the replay declines for it.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(bob.home))
    assert _replay_refusal(bob, policy_constrains=False) is None
    (bob.home / ".cursor").mkdir()

    assert _replay_refusal(bob, policy_constrains=False) == "personal harness detected"


def test_a_personal_harness_never_writes_into_a_team_harness_deploy_root(
    tmp_path: Path,
) -> None:
    # #6608 thread 9 (#6705): a personal harness never writes into a team harness's
    # own deploy root. The oracle is the targets owner, read here (not through the
    # overlay's helper): team cursor's root folder and every primitive deploy root.
    # Cross-harness reads (a team cursor also reads .claude/skills) are a separate,
    # pinned known cell in tests/unit/install/test_harness_overlay_rules.py.
    from apm_cli.integration.targets import KNOWN_TARGETS

    cursor = KNOWN_TARGETS["cursor"]
    roots = {cursor.root_dir.rstrip("/")} | {
        p.deploy_root.rstrip("/")
        for p in cursor.primitives.values()
        if getattr(p, "deploy_root", None)
    }
    world = TeamWorld(tmp_path)
    _team_project(world, declared=("cursor",))
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    personal = sorted(json.loads(state.read_text("utf-8"))["receipt"]["files"])
    assert personal, args
    assert {".cursor", ".agents"} <= roots, roots
    inside = [p for p in personal if any(p == r or p.startswith(r + "/") for r in roots)]
    assert inside == [], (inside, args)


def test_a_package_update_refreshes_an_unedited_personal_copy(tmp_path: Path) -> None:
    # #6608 thread 11 (follow-up): an update reaches the personal harness's unedited copy.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    mine = bob.project / next(p for p in state["receipt"]["files"] if "/review/" in p)
    ana.write("packages/review/SKILL.md", _SKILL.replace("Review the change.", "Review it twice."))
    assert ana.apm("install").returncode == 0
    ana.commit_push("update the skill")
    bob.pull()

    result = bob.apm("install")

    args = (_args(bob, first), _args(bob, result))
    assert result.returncode == 0, args
    assert "Review it twice." in mine.read_text(encoding="utf-8"), args


_OVERWRITE_RISK = "a teammate commit at that path would overwrite it on pull"
_REPLACED = "was replaced by a file git now tracks"


def _bob_with_a_personal_skill(world: TeamWorld) -> tuple[Dev, Dev, str]:
    """Ana's claude team; Bob's personal cursor holds review/SKILL.md under the exclude block."""
    ana = _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    rel = next(p for p in sorted(state["receipt"]["files"]) if p.endswith("review/SKILL.md"))
    assert rel in (_exclude_block(bob) or []) or f"/{rel}" in (_exclude_block(bob) or []), rel
    return ana, bob, rel


def _said(result, needle: str) -> list[str]:
    return [line for line in (result.stdout + result.stderr).splitlines() if needle in line]


def _trap_git(dev: Dev, tmp_path: Path) -> Path | None:
    """Put a logging ``git`` first on *dev*'s PATH; the log path, or None on Windows."""
    if os.name == "nt":
        return None
    real = shutil.which("git", path=dev.env.get("PATH"))
    assert real, "git is required"
    trap, log = tmp_path / "git-trap", tmp_path / "git-calls.log"
    trap.mkdir()
    (trap / "git").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\nexec "{real}" "$@"\n')
    (trap / "git").chmod(0o755)
    dev.env = {**dev.env, "PATH": f"{trap}{os.pathsep}{dev.env.get('PATH', '')}"}
    return log


_REMOTE_VERBS = frozenset({"fetch", "ls-remote", "pull", "clone"})


@pytest.mark.parametrize("edited", [True, False], ids=["edited", "unedited-control"])
def test_an_edited_personal_file_is_warned_before_a_teammate_commit_can_overwrite_it(
    tmp_path: Path, edited: bool
) -> None:
    """#5955 (INT 06:22): git treats an excluded file as expendable, so a teammate commit at
    that path overwrites it on pull before APM runs. The run BEFORE the pull says so once,
    naming the path and the source package to edit instead, and leaves the bytes intact."""
    world = TeamWorld(tmp_path)
    ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    if edited:
        personal.write_text(personal.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    before = personal.read_bytes()
    ana.write(rel, "---\nname: review\ndescription: Team\n---\nThe team's copy.\n")
    ana.commit_push("team commits the same path")
    log = _trap_git(bob, tmp_path)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert personal.read_bytes() == before, args
    if log is not None:  # #5757: a personal install never contacts the remote
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        assert calls, "the git trap saw no call: it is not on the install's PATH"
        assert [c for c in calls if _REMOTE_VERBS & set(c.split())] == [], calls
    warned = _said(result, _OVERWRITE_RISK)
    if not edited:
        assert warned == [], args
        return
    assert len(warned) == 1 and rel in warned[0] and "[!]" in warned[0], (warned, args)
    assert "review" in warned[0] and "source package" in warned[0], (warned, args)


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="a read-only folder needs POSIX modes and a non-root user",
)
def test_a_pull_risk_record_that_cannot_be_saved_never_fails_the_team_install(
    tmp_path: Path,
) -> None:
    """#6913 Copilot (overlay_pull_risk.py:149, QL): an edited, excluded personal file and
    a .git/apm APM cannot write: the warned-edit record cannot be saved, yet the team
    install succeeds, names .git/apm once with the repair, and keeps the edit. The
    writable control is the edited case of the cell above."""
    world = TeamWorld(tmp_path)
    ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    personal.write_text(personal.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    before = personal.read_bytes()
    ana.write(rel, "---\nname: review\ndescription: Team\n---\nThe team's copy.\n")
    ana.commit_push("team commits the same path")
    state_dir = bob.project / ".git" / "apm"
    state_dir.chmod(0o500)
    try:
        result = bob.apm("install")
    finally:
        state_dir.chmod(0o700)

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert personal.read_bytes() == before, args
    assert len(_said(result, _OVERWRITE_RISK)) == 1, args
    named = [line for line in (result.stdout + result.stderr).splitlines() if ".git/apm" in line]
    assert len(named) == 1 and "[!]" in named[0], (named, args)


def test_a_dry_run_with_an_edited_personal_file_previews_without_git(tmp_path: Path) -> None:
    """#6840 :938: a preview never writes and never fails: an edited personal file makes
    `install --dry-run` name the risk without running the replaced check."""
    world = TeamWorld(tmp_path)
    _ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    personal.write_text(personal.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    before = bob.snapshot()

    result = bob.apm("install", "--dry-run")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Traceback" not in result.stdout + result.stderr, args
    assert bob.snapshot() == before, args


def test_a_deleted_personal_file_is_not_warned_as_edited(tmp_path: Path) -> None:
    """#6840 :943: a personal file the developer deleted is missing, not edited: no
    overwrite-risk warning names it (the install restores it)."""
    world = TeamWorld(tmp_path)
    _ana, bob, rel = _bob_with_a_personal_skill(world)
    (bob.project / rel).unlink()

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert _said(result, _OVERWRITE_RISK) == [], args


def test_an_edited_file_kept_by_a_local_remove_is_still_warned(tmp_path: Path) -> None:
    """#6840 targets.py:526: `targets remove --local` keeps an edited personal file (its
    receipt row and exclude line stay); every later install still names the risk."""
    world = TeamWorld(tmp_path)
    _ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    personal.write_text(personal.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    removed = bob.apm("targets", "remove", "cursor", "--local")
    assert removed.returncode == 0, _args(bob, removed)
    assert personal.exists(), _args(bob, removed)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    warned = _said(result, _OVERWRITE_RISK)
    assert len(warned) == 1 and rel in warned[0], (warned, args)


# A fault at the I/O boundary: the OS refuses the pinned unlink of the named file (EACCES),
# so the denied path runs as root and on every OS, not only where POSIX modes bind.
_DENY_UNLINK = """
import errno, os
_NAME = {name!r}
_real = os.unlink

def _denied(path, *args, **kwargs):
    if kwargs.get("dir_fd") is not None and os.fspath(path) == _NAME:
        raise PermissionError(errno.EACCES, "Permission denied", os.fspath(path))
    return _real(path, *args, **kwargs)

os.unlink = _denied
"""

_NOT_ROOT = os.name != "nt" and os.geteuid() != 0


@pytest.mark.parametrize(
    "how",
    [
        pytest.param(
            "read-only-folder",
            marks=pytest.mark.skipif(not _NOT_ROOT, reason="needs POSIX modes, not root"),
        ),
        "refused-unlink",
        "writable",
    ],
)
def test_a_personal_file_apm_may_not_delete_is_kept_and_named_by_a_local_remove(
    tmp_path: Path, how: str
) -> None:
    """FU-6865a (#6902, #6976): when the OS refuses to delete a personal file (its folder
    not writable, or an EACCES injected at the unlink), `targets remove --local` keeps
    that file and only its receipt row, names it once with a manual next step (a
    warning, exit 0), and the next install retires it once it can. The writable run is
    the negative control: the file and its receipt row go."""
    world = TeamWorld(tmp_path)
    _ana, bob, rel = _bob_with_a_personal_skill(world)
    state_path = bob.project / ".git" / "apm" / "harness-overlay.json"
    personal = bob.project / rel
    command = ("targets", "remove", "cursor", "--local")
    if how == "refused-unlink":
        removed = driver.run(bob, command, preload=_DENY_UNLINK.format(name=personal.name))
    elif how == "read-only-folder":
        personal.parent.chmod(0o500)
        try:
            removed = bob.apm(*command)
        finally:
            personal.parent.chmod(0o755)
    else:
        removed = bob.apm(*command)

    args = _args(bob, removed)
    text = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, args
    receipt = json.loads(state_path.read_text("utf-8"))["receipt"]["files"]
    if how == "writable":
        assert not personal.exists(), args
        assert receipt == {}, f"a retired file kept its receipt row: {args}"
        assert "Kept " not in text, args
        return
    assert personal.is_file(), args
    assert text.count(f"Kept {rel}: the OS refused to delete it.") == 1, args
    assert "[!]" in removed.stdout + removed.stderr, f"the kept file is not a warning: {args}"
    assert "Close any program that holds it open" in text, args
    assert sorted(receipt) == [rel], f"receipt rows beyond the kept file: {args}"

    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0, args
    assert not personal.exists(), f"the next install never retired the kept file: {args}"
    assert json.loads(state_path.read_text("utf-8"))["receipt"]["files"] == {}, args


def test_a_personal_copy_a_teammate_commit_replaced_on_pull_is_named_once(tmp_path: Path) -> None:
    """#5955 (INT 06:22): after the pull overwrote the receipted personal copy with a tracked
    file of other bytes, the next install says the personal copy was replaced, once, and
    leaves the team's file as git checked it out."""
    world = TeamWorld(tmp_path)
    ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    personal.write_text(personal.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    team = "---\nname: review\ndescription: Team\n---\nThe team's copy.\n"
    ana.write(rel, team)
    ana.commit_push("team commits the same path")
    bob.pull()
    assert personal.read_text(encoding="utf-8") == team  # git overwrote the excluded copy

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert personal.read_text(encoding="utf-8") == team, args
    replaced = _said(result, _REPLACED)
    assert len(replaced) == 1 and rel in replaced[0] and "[!]" in replaced[0], (replaced, args)
    assert _said(result, _OVERWRITE_RISK) == [], args
    again = bob.apm("install")
    assert again.returncode == 0 and _said(again, _REPLACED) == [], _args(bob, again)


@pytest.mark.parametrize("case", ["edited-same-bytes", "unedited-control"])
def test_an_edited_personal_copy_warned_before_a_pull_is_named_once_after_it(
    tmp_path: Path, case: str
) -> None:
    """#5955 [edited-other-owner] (QL 04:47): the team's tracked file can hold APM's own
    render of the skill (a package moved to another owner renders the same bytes), so
    after the pull nothing on disk proves Bob's edit; the edit the run before the pull
    warned about does. That run warns once; the run after names the replaced copy once,
    and the next run names nothing. Control: unedited, no [!] before or after."""
    world = TeamWorld(tmp_path)
    ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    render = personal.read_text(encoding="utf-8")
    edited = case.startswith("edited-")
    if edited:
        personal.write_text(render + "my edit\n", encoding="utf-8")
    team = render  # other bytes: test_a_personal_copy_a_teammate_commit_replaced_on_pull_...
    before_pull = bob.apm("install")
    args = _args(bob, before_pull)
    assert before_pull.returncode == 0, args
    assert len(_said(before_pull, _OVERWRITE_RISK)) == int(edited), args
    ana.write(rel, team)
    ana.commit_push("team commits the same path")
    bob.pull()
    assert personal.read_text(encoding="utf-8") == team  # git overwrote the excluded copy

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert personal.read_text(encoding="utf-8") == team, args
    output = (result.stdout + result.stderr).splitlines()
    named = [line for line in output if "[!]" in line and rel in line]
    replaced = _said(result, _REPLACED)
    assert named == replaced and len(replaced) == int(edited), (named, args)
    # The team's tracked file is never cleaned as APM's (t5a, data loss): not deleted,
    # and no cleanup line names it.
    assert bob.git("status", "--porcelain", "--", rel).stdout.strip() == "", args
    cleaned = [line for line in output if "Cleaned" in line or line.strip() == f"- {rel}"]
    assert not any(rel in line for line in cleaned), args
    again = bob.apm("install")
    output = (again.stdout + again.stderr).splitlines()
    assert again.returncode == 0, _args(bob, again)
    assert [line for line in output if "[!]" in line and rel in line] == [], _args(bob, again)
    assert personal.read_text(encoding="utf-8") == team, _args(bob, again)


@pytest.mark.parametrize("record", [[], {"files": "junk"}, {"files": {"x": 1}}])
def test_a_malformed_warned_edit_record_reads_as_none(tmp_path: Path, record) -> None:
    """#5955 (QL 04:47): an overlay state whose warned-edit record is missing a field or
    malformed reads as no warned set: the install succeeds and names nothing."""
    world = TeamWorld(tmp_path)
    _ana, bob, _rel = _bob_with_a_personal_skill(world)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text("utf-8"))
    state.write_text(json.dumps({**data, "at_risk": record}), encoding="utf-8")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert [ln for ln in (result.stdout + result.stderr).splitlines() if "[!]" in ln] == [], args


@pytest.mark.parametrize("command", ["list", "audit"])
def test_a_fifo_commondir_never_hangs_the_personal_receipt_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    # #6628 FTFQi (#6608 follow-up): a linked worktree's <git-dir>/commondir replaced by a
    # FIFO. The receipt read (overlay_state._git_identity) opens it non-blocking and
    # regular-only, so the command finishes instead of hanging; the driver timeout bounds
    # the red run.
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs are POSIX")
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    wt = _linked_worktree(bob, tmp_path)
    assert wt.apm("install").returncode == 0
    own = wt.project / wt.git("rev-parse", "--git-dir").stdout.strip()
    (own / "commondir").unlink()
    os.mkfifo(own / "commondir")
    monkeypatch.setattr(driver, "TIMEOUT_SECONDS", 60.0)

    result = wt.apm(command)

    args = _args(wt, result)
    assert result.returncode == 0, args
    assert "Traceback" not in result.stdout + result.stderr, args


def test_a_promoted_harness_never_lists_a_pulled_team_copy_as_personal(tmp_path: Path) -> None:
    # #6628 FTFRc (#6608 follow-up, false credit): Bob's personal cursor copy is
    # receipted; Ana promotes cursor to the team and pushes. After Bob pulls (no
    # install yet) the stale receipt still lists the now-locked copy, so apm list showed
    # one physical copy as both locked and personal. Team claims win: it lists once,
    # locked, and nothing counts as personal.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    receipted = sorted(_receipt_digests(bob))
    assert [p for p in receipted if p.startswith(".agents/skills/")], receipted
    ana.home.joinpath(".cursor").mkdir(exist_ok=True)
    assert ana.apm("targets", "add", "cursor").returncode == 0
    promoted = ana.apm("install")
    assert promoted.returncode == 0, _args(ana, promoted)
    ana.commit_push("team adopts cursor")
    bob.pull()

    view = bob.apm("list", "-f", "json")

    args = _args(bob, view)
    assert view.returncode == 0, args
    data = json.loads(view.stdout)
    personal = [i for i in data["items"] if i.get("personal")]
    assert personal == [], (personal, args)
    assert data["summary"]["copies"]["personal"] == 0, (data["summary"], args)
    cursor = [
        i
        for i in data["items"]
        if i["kind"] == "skill" and i["name"] == "review" and ".agents/skills" in json.dumps(i)
    ]
    assert len(cursor) == 1, (cursor, args)


def test_a_moved_monorepo_clone_still_retires_the_sibling_projects_personal_files(
    tmp_path: Path,
) -> None:
    # #6683 FWN0- (data): Bob's clone holds two projects, each with personal cursor
    # files. He moves the whole clone, installs only in "web", and then removes cursor
    # in "api". Saving web's receipt keeps api's root identity, so api's
    # `targets remove --local` still retires api's own personal files.
    import copy

    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    for name in ("web", "api"):
        ana.write(f"{name}/packages/{name}-kit/SKILL.md", _SKILL.replace("review", name))
        ana.write(
            f"{name}/apm.yml",
            f"name: {name}\nversion: 1.0.0\ntargets: [claude]\n"
            f"dependencies:\n  apm:\n    - path: ./packages/{name}-kit\n",
        )
        project = copy.copy(ana)
        project.project = ana.project / name
        assert project.apm("install").returncode == 0
    ana.commit_push("two projects")
    bob = world.dev("bob", harness="cursor")
    projects = {}
    for name in ("web", "api"):
        projects[name] = copy.copy(bob)
        projects[name].project = bob.project / name
        assert projects[name].apm("install").returncode == 0, name
    api_files = sorted(p for p in _receipt_digests(bob) if p.startswith("api/"))
    assert api_files, _receipt_digests(bob)
    moved = bob.project.with_name("moved")
    bob.project.rename(moved)
    for name, dev in projects.items():
        dev.project = moved / name
    assert projects["web"].apm("install").returncode == 0

    removed = projects["api"].apm("targets", "remove", "cursor", "--local")

    args = _args(projects["api"], removed)
    assert removed.returncode == 0, args
    left = [p for p in api_files if (moved / p).exists()]
    assert left == [], (left, args)


def test_a_regular_file_at_the_state_folder_never_hangs_the_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # #6836 FWc72 (#6628 item 5): with .git/apm a regular file, no aside name beside the
    # record can be examined, so the search is bounded and never hangs; the install
    # continues with the personal layer disabled under one [!], and nothing is moved.
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    state_dir = bob.project / ".git" / "apm"
    if state_dir.exists():
        shutil.rmtree(state_dir)
    state_dir.write_bytes(b"not a folder\n")
    monkeypatch.setattr(driver, "TIMEOUT_SECONDS", 60.0)

    result = bob.apm("install")

    args = _args(bob, result)
    warned = _warned(result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert len(warned) == 1, (warned, args)
    assert state_dir.read_bytes() == b"not a folder\n", args
    # #6853 :59: the remedy names the obstructing .git/apm file, not its unreachable child.
    command = shlex.split(warned[0].split("`")[1])
    assert command[:2] == ["mv", str(state_dir)], (command, warned)
    assert command[2] == f"{state_dir}.bak", (command, warned)
    assert not (bob.project / ".agents" / "skills" / "review" / "SKILL.md").exists(), args


def _block_state_folder(state_dir: Path, kind: str, elsewhere: Path) -> None:
    if kind == "unsearchable":
        if os.name == "nt" or os.geteuid() == 0:
            pytest.skip("needs POSIX modes, not root")
        state_dir.mkdir(exist_ok=True)
        state_dir.chmod(0)
        return
    elsewhere.mkdir(parents=True)
    if state_dir.exists():
        shutil.rmtree(state_dir)
    try:
        state_dir.symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a symlink")


@pytest.mark.parametrize(
    "kind",
    # The PR lane runs the permission case (#6946): it is the one a raw errno broke.
    [pytest.param("unsearchable", marks=pytest.mark.lifecycle_smoke), "linked"],
)
def test_a_state_folder_apm_cannot_use_disables_only_the_personal_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    # #6859 review (overlay_state_file.py:59), QL: .git/apm unsearchable (EACCES) is a
    # permission problem, not a link. It disables only the personal layer under ONE [!]
    # naming the folder and the access repair, and the team install runs; it never
    # fails the install with a raw errno. A real link there still says "a link".
    world = TeamWorld(tmp_path / "team")
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    state_dir = bob.project / ".git" / "apm"
    _block_state_folder(state_dir, kind, tmp_path / "elsewhere")
    monkeypatch.setattr(driver, "TIMEOUT_SECONDS", 60.0)
    try:
        result = bob.apm("install")
    finally:
        if kind == "unsearchable":
            state_dir.chmod(0o755)

    args = _args(bob, result)
    warned = _warned(result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert len(warned) == 1, (warned, args)
    if kind == "unsearchable":
        assert "APM cannot examine" in warned[0] and "chmod u+rwx" in warned[0], (warned, args)
        assert "link" not in warned[0], (warned, args)
    else:
        assert "a link" in warned[0] and "chmod" not in warned[0], (warned, args)
    assert [p.name for p in state_dir.parent.iterdir() if p.name.startswith("apm")] == ["apm"]
    assert not (bob.project / ".agents" / "skills" / "review" / "SKILL.md").exists(), args


def test_a_personal_harness_added_back_after_a_team_only_run_is_deployed_again(
    tmp_path: Path,
) -> None:
    # #6616 (Copilot overlay_withhold:621, QL T1): remove Cursor, converge a team-only
    # install, add Cursor back. The last committed run served no personal harness, so
    # nothing may stand in for the run that deploys Cursor again (I1, I7).
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    oracles.harness_receives(bob, "cursor", ["review"], args=_args(bob, first))
    removed = bob.apm("targets", "remove", "cursor", "--local")
    assert removed.returncode == 0, _args(bob, removed)
    team_only = bob.apm("install")
    assert team_only.returncode == 0, _args(bob, team_only)
    assert not [p for p in bob.snapshot() if p.startswith(".cursor/")], _args(bob, team_only)
    added = bob.apm("targets", "add", "cursor", "--local")
    assert added.returncode == 0, _args(bob, added)

    again = bob.apm("install")

    args = _args(bob, again)
    assert again.returncode == 0, args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    assert _exclude_block(bob), args


def test_a_project_without_personal_state_never_gets_a_served_note(tmp_path: Path) -> None:
    # #6616 QL T1 negative control: recording "no personal harness served" writes
    # nothing where no personal state exists, so a team-only clone gains no state file.
    world = TeamWorld(tmp_path)
    ana = _team_project(world)

    again = ana.apm("install")

    args = _args(ana, again)
    assert again.returncode == 0, args
    state = ana.project / ".git" / "apm" / "harness-overlay.json"
    assert not state.exists() or "served" not in json.loads(state.read_text("utf-8")), args


def _receipt_harnesses(dev: Dev) -> dict[str, set[str]]:
    state = dev.project / ".git" / "apm" / "harness-overlay.json"
    files = json.loads(state.read_text("utf-8")).get("receipt", {}).get("files", {})
    return {p: {e.get("harness"), *(e.get("shared") or ())} for p, e in files.items()}


def test_an_apm_config_target_switch_retargets_the_next_install(tmp_path: Path) -> None:
    # #6616 (QL, (a)): a choice sourced from `apm config` is never saved for the clone,
    # so `apm config set target X` re-targets the next install as on main: the old
    # personal files are retired and X deploys. Red at f340e0c2: the first install
    # saved cursor for the clone, and the saved choice outranked the config switch.
    # Cursor and opencode share the skills root, so a shared file stays and changes
    # owner, while a Cursor-only file (the rule) is retired (J, QL on #6616).
    world = TeamWorld(tmp_path)
    ana = _team_project(world)
    ana.write("packages/p/apm.yml", "name: p\nversion: 1.0.0\n")
    ana.write("packages/p/.apm/instructions/p.instructions.md", _RULE)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        "    - path: ./packages/review\n    - path: ./packages/p\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team adds a rule package")
    bob = world.dev("bob", harness=())
    assert bob.apm("config", "set", "target", "cursor").returncode == 0

    first = bob.apm("install")

    args = _args(bob, first)
    assert first.returncode == 0, args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    selection = [line for line in first.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1 and "your APM config default" in selection[0], (selection, args)
    assert _saved_choice(bob) is None, args
    cursor_files = [p for p, used in _receipt_harnesses(bob).items() if used == {"cursor"}]
    assert cursor_files, args

    assert bob.apm("config", "set", "target", "opencode").returncode == 0
    second = bob.apm("install")

    args = _args(bob, second)
    assert second.returncode == 0, args
    oracles.harness_receives(bob, "opencode", ["review"], args=args)
    after = _receipt_harnesses(bob)
    assert not [p for p, used in after.items() if "cursor" in used], args
    shared = [p for p in cursor_files if p in after]
    cursor_only = [p for p in cursor_files if p.startswith(".cursor/")]
    assert shared and cursor_only and sorted(shared + cursor_only) == sorted(cursor_files), (
        cursor_files,
        after,
        args,
    )
    # (i) a path opencode shares stays, and its receipt owner is now opencode alone.
    assert all(after[p] == {"opencode"} and (bob.project / p).is_file() for p in shared), args
    # (ii) a path only Cursor reads is retired from disk and receipt.
    assert not [p for p in cursor_only if (bob.project / p).exists() or p in after], args
    selection = [line for line in second.stdout.splitlines() if "Targets:" in line]
    assert len(selection) == 1 and "opencode yours" in selection[0], (selection, args)
    assert "your APM config default" in selection[0], (selection, args)


def test_an_explicitly_saved_choice_still_outranks_a_later_config_switch(tmp_path: Path) -> None:
    # #6616 (QL negative control): `apm targets add --local` saves the clone's choice,
    # and that explicit choice keeps outranking a later `apm config set target`.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness=())
    assert bob.apm("targets", "add", "cursor", "--local").returncode == 0
    assert bob.apm("config", "set", "target", "opencode").returncode == 0

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert _saved_choice(bob) == ["cursor"], args
    oracles.harness_receives(bob, "cursor", ["review"], args=args)
    assert not [p for p, used in _receipt_harnesses(bob).items() if "opencode" in used], args


def test_a_detected_choice_is_still_saved_for_the_clone(tmp_path: Path) -> None:
    # #6616 (QL negative control): only a config-sourced choice stays unsaved; a
    # choice detected from the developer's home folder is saved by the committing run.
    world = TeamWorld(tmp_path)
    _team_project(world)
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert _saved_choice(bob) == ["cursor"], args


def _deployment_records_name(dev, rel: str) -> bool:
    """Whether APM's deployment records for this clone (under its APM_HOME) hold a
    record keyed *rel*."""
    from apm_cli.core.deployment_ledger import DeploymentLedgerCodec

    receipts = Path(dev.env["APM_HOME"]) / "deployment-receipts"
    for path in receipts.glob("*.json"):
        rows = json.loads(path.read_text(encoding="utf-8"))["records"]
        ledger = DeploymentLedgerCodec.from_rows(rows)
        if rel in {record.locator.value for record in ledger.records.values()}:
            return True
    return False


@pytest.mark.lifecycle_smoke  # keep-or-delete negative control (#7904)
def test_a_replaced_personal_copy_never_erases_the_team_record_j29_retires_later(
    tmp_path: Path,
) -> None:
    """t5a (QL condition 1, end to end): Bob's personal copy differs (his edit) when the
    team adopts a harness rendering the same path and commits it with the lock. Bob's
    install names the replaced copy and drops his claim, but never the TEAM deployment
    record (the lock wins). When the team then drops the package, audit names the
    leftover and Bob's install retires it (J29): no record was lost on the way."""
    world = TeamWorld(tmp_path)
    ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    personal.write_text(personal.read_text(encoding="utf-8") + "my edit\n", encoding="utf-8")
    assert bob.apm("install").returncode == 0  # warns about the edited personal copy
    team = "name: team\nversion: 1.0.0\ntargets: [claude, copilot]\n"
    ana.write("apm.yml", team + "dependencies:\n  apm:\n    - path: ./packages/review\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("the team adds copilot, rendering the same path")
    bob.pull()

    adopted = bob.apm("install")

    args = _args(bob, adopted)
    assert adopted.returncode == 0, args
    assert rel in (bob.project / "apm.lock.yaml").read_text(encoding="utf-8"), args
    assert _deployment_records_name(bob, rel), ("the team record was erased", args)
    committed = (ana.project / rel).read_text(encoding="utf-8")
    ana.write("apm.yml", team)
    assert ana.apm("install").returncode == 0
    ana.write(rel, committed)  # the team drops the package but commits its file (J29)
    ana.commit_push("the team drops the package and keeps the file")
    bob.pull()

    retired = bob.apm("install")

    args = _args(bob, retired)
    assert retired.returncode == 0, args
    assert not (bob.project / rel).exists(), args
    assert not _deployment_records_name(bob, rel), ("the retired file kept its record", args)
    assert f" D {rel}" in bob.git("status", "--porcelain").stdout.splitlines(), args
    folder = rel.rsplit("/", 1)[0]
    named = [line for line in (retired.stdout + retired.stderr).splitlines() if folder in line]
    assert len(named) == 1, args


_MCP_DEP = (
    "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
    "      command: /bin/true\n"
)


def _team_with_mcp(world: TeamWorld, *, package: bool) -> None:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    apm = ""
    if package:
        ana.write("packages/review/SKILL.md", _SKILL)
        apm = "  apm:\n    - path: ./packages/review\n"
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n{apm}{_MCP_DEP}",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with an mcp server")


def test_an_unreadable_record_never_aborts_the_dry_run(tmp_path: Path) -> None:
    # #6926 review (dry_run.py:332): an MCP-only team has no package preview, so the
    # dry run's personal selection was the first reader of a malformed record and
    # aborted the command. The record is checked through its owner: named once, the
    # personal selection skipped, and the team plan still renders.
    world = TeamWorld(tmp_path)
    _team_with_mcp(world, package=False)
    bob = world.dev("bob", harness="cursor")
    state = _corrupt_record(bob, _CORRUPT["invalid-json"])

    result = bob.apm("install", "--dry-run")

    args = _args(bob, result)
    warned = _warned(result)
    assert result.returncode == 0, args
    assert len(warned) == 1 and "harness-overlay.json" in warned[0], (warned, args)
    assert "lit" in result.stdout, args
    assert "MCP servers are not configured" not in result.stdout + result.stderr, args
    assert state.read_bytes() == _CORRUPT["invalid-json"], args


@pytest.mark.parametrize("frozen", [True, False], ids=["frozen", "unfrozen"])
def test_a_frozen_dry_run_promises_no_withholding_the_frozen_run_skips(
    tmp_path: Path, frozen: bool
) -> None:
    # #6926 review (dry_run.py:337): --frozen detects no personal harness (T7), so its
    # preview must not name MCP withheld from one; the unfrozen preview still does.
    world = TeamWorld(tmp_path)
    _team_with_mcp(world, package=True)
    bob = world.dev("bob", harness="cursor")

    result = bob.apm("install", "--dry-run", *(["--frozen"] if frozen else []))

    args = _args(bob, result)
    assert result.returncode == 0, args
    text = " ".join((result.stdout + result.stderr).split())
    assert text.count("MCP servers are not configured for cursor:") == (0 if frozen else 1), args


def test_an_unreadable_record_is_named_once_when_a_quiet_preview_read_it_first(
    tmp_path: Path,
) -> None:
    # #6926 review (dry_run.py:339): with a package, the hook-retirement preview reads
    # the record first under a silent logger. It must not use up the "named once"
    # latch: the dry run still names the unreadable record, exactly once.
    world = TeamWorld(tmp_path)
    _team_with_mcp(world, package=True)
    bob = world.dev("bob", harness="cursor")
    _corrupt_record(bob, _CORRUPT["invalid-json"])

    result = bob.apm("install", "--dry-run")

    args = _args(bob, result)
    unreadable = [ln for ln in _warned(result) if "harness-overlay.json" in ln]
    assert result.returncode == 0, args
    assert len(unreadable) == 1, (unreadable, args)
    assert "MCP servers are not configured" not in result.stdout + result.stderr, args


def _solo_world(world: TeamWorld) -> tuple[Dev, Dev]:
    """Bob's personal codex holds a skill from a dependency restricted to codex, in
    .agents/skills; then the team adds copilot, which reads that folder (#6607 FdAbT)."""
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [codex]\n")
    ana.write(
        "packages/solo/.apm/skills/solo/SKILL.md",
        "---\nname: solo\ndescription: Solo\n---\nSolo.\n",
    )
    manifest = "name: team\nversion: 1.0.0\ntargets: [{}]\ndependencies:\n  apm:\n    - path: ./packages/solo\n"
    ana.write("apm.yml", manifest.format("claude"))
    setup = ana.apm("install")
    assert setup.returncode == 0, _args(ana, setup)
    ana.commit_push("team claude with a codex-only dependency")
    bob = world.dev("bob", harness="codex")
    first = bob.apm("install")
    assert first.returncode == 0, _args(bob, first)
    ana.write("apm.yml", manifest.format("claude, copilot"))
    added = ana.apm("install")
    assert added.returncode == 0, _args(ana, added)
    ana.commit_push("team adds copilot")
    bob.pull()
    return ana, bob


def test_prune_keeps_a_live_personal_file_in_a_shared_folder(tmp_path: Path) -> None:
    # #6607 Copilot FdAbT (data loss): a personal file the overlay receipt proves
    # (receipted, kept out of git by the managed exclude, its bytes held) is this
    # clone's own, even in a folder a team harness reads. apm prune must keep it,
    # as audit --ci and install --frozen already do (held_orphan_paths).
    _, bob = _solo_world(TeamWorld(tmp_path))
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    assert solo.is_file(), "precondition: the personal codex copy exists"
    before = solo.read_bytes()

    preview = bob.apm("prune", "--dry-run")
    assert ".agents/skills/solo" not in preview.stdout, _args(bob, preview)
    pruned = bob.apm("prune")

    args = _args(bob, pruned)
    assert pruned.returncode == 0, args
    assert solo.is_file() and solo.read_bytes() == before, args


def test_prune_still_removes_a_personal_output_no_longer_proven(tmp_path: Path) -> None:
    # Negative control: only a proven personal file is kept. Once its managed exclude
    # line is gone, git would stage it, so it is no longer this clone's own and prune
    # cleans it as an unclaimed receipted file (preview and removal agree).
    _, bob = _solo_world(TeamWorld(tmp_path))
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    exclude = bob.project / ".git" / "info" / "exclude"
    lines = exclude.read_text(encoding="utf-8").splitlines(keepends=True)
    exclude.write_text(
        "".join(line for line in lines if line.strip() != "/.agents/skills/solo/SKILL.md"),
        encoding="utf-8",
    )
    assert "?? .agents/skills/solo/SKILL.md" in bob.status(), "precondition: committable"

    preview = bob.apm("prune", "--dry-run")
    assert "remove .agents/skills/solo/SKILL.md" in preview.stdout, _args(bob, preview)
    pruned = bob.apm("prune")

    args = _args(bob, pruned)
    assert pruned.returncode == 0, args
    assert not solo.exists(), args


def test_the_next_install_retires_a_withheld_unedited_personal_render(tmp_path: Path) -> None:
    # #6916 negative control (QL): prune keeps Bob's proven personal file, and the next
    # install, which withholds codex from the team-read folder and names why, retires
    # APM's unedited render (only a deploying command retires personal outputs).
    _, bob = _solo_world(TeamWorld(tmp_path))
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    pruned = bob.apm("prune")
    assert pruned.returncode == 0 and solo.is_file(), _args(bob, pruned)

    installed = bob.apm("install")

    args = _args(bob, installed)
    assert installed.returncode == 0, args
    assert "Not deploying ./packages/solo to your codex" in installed.stdout, args
    assert ".agents/skills/solo/SKILL.md" in installed.stdout, args
    assert not solo.exists(), args


def test_the_next_install_keeps_and_names_an_edited_withheld_personal_file(
    tmp_path: Path,
) -> None:
    # #6916 (QL): an EDITED personal file in a team-read folder is never retired: the
    # install keeps its bytes and names it; only APM's unedited render may go.
    _, bob = _solo_world(TeamWorld(tmp_path))
    solo = bob.project / ".agents" / "skills" / "solo" / "SKILL.md"
    edited = solo.read_text(encoding="utf-8") + "Bob's own note.\n"
    solo.write_text(edited, encoding="utf-8")

    installed = bob.apm("install")

    args = _args(bob, installed)
    assert installed.returncode == 0, args
    assert solo.read_text(encoding="utf-8") == edited, args
    assert ".agents/skills/solo/SKILL.md" in installed.stdout + installed.stderr, args


# -- t5a ownership class oracle (QL): WHOSE deployment record claims a path decides ---------
# what a deleter may do with it, never git tracking alone. A personal record (an overlay
# receipt) whose path git now tracks is never retired, edited or not: the record is dropped
# and the team's file stays. A team record whose package is gone retires an unedited
# tracked leftover (J29 rule e) and keeps an edited one. A personal record on an untracked
# path retires. Every deleter applies the same rule.

_CLEANED = "Cleaned"
_DELETERS = ("install", "prune", "uninstall")


def _personal_record_now_tracked(world: TeamWorld, edited: bool):
    """Bob's personal cursor copy of review/SKILL.md; the team then commits APM's own
    render at that path (same bytes) and Bob pulls. Returns bob, the path and its bytes."""
    ana, bob, rel = _bob_with_a_personal_skill(world)
    personal = bob.project / rel
    render = personal.read_text(encoding="utf-8")
    if edited:
        personal.write_text(render + "my edit\n", encoding="utf-8")
        assert bob.apm("install").returncode == 0  # the run that warns before the pull
    ana.write(rel, render)
    ana.commit_push("team commits the same path")
    bob.pull()
    return bob, rel, render


def _delete_with(dev, deleter: str):
    if deleter == "uninstall":
        return dev.apm("uninstall", "./packages/review")
    return dev.apm(deleter)


def _tracked(dev, rel: str) -> bool:
    return dev.git("ls-files", "--error-unmatch", rel, check=False).returncode == 0


@pytest.mark.lifecycle_smoke  # keep-or-delete negative control (#7904)
@pytest.mark.parametrize("deleter", _DELETERS)
@pytest.mark.parametrize("edited", [True, False], ids=["edited-same-bytes", "unedited-same-bytes"])
def test_a_deleter_never_retires_a_tracked_file_a_personal_record_claims(
    tmp_path: Path, deleter: str, edited: bool
) -> None:
    """t5a (data loss): only Bob's personal receipt claims the path the team now tracks
    with the same bytes. Every deleter keeps the team's file byte for byte and leaves
    git's view clean; the personal record is dropped (ownership passes to git) and no
    "Cleaned" line names the path."""
    bob, rel, render = _personal_record_now_tracked(TeamWorld(tmp_path), edited)

    result = _delete_with(bob, deleter)

    args = _args(bob, result)
    assert (bob.project / rel).is_file(), args
    assert (bob.project / rel).read_text(encoding="utf-8") == render, args
    assert _tracked(bob, rel), args
    assert rel not in bob.git("status", "--porcelain").stdout, args
    assert [ln for ln in _said(result, _CLEANED) if rel in ln] == [], args
    assert rel not in _receipt_digests(bob), args


# Position 6 (T2 carry, #6970 x #6985): a lock save that fails retires nothing personal.
_LOCK_SAVE_FAULTS = {
    # ENOSPC at the lockfile write itself, before anything is staged for the commit.
    "stage": (
        "import errno\n"
        "import apm_cli.deps.lockfile as lockfile_module\n"
        "def failing_write(self, path, *args, **kwargs):\n"
        "    raise OSError(errno.ENOSPC, 'No space left on device', str(path))\n"
        "lockfile_module.LockFile.write = failing_write\n"
    ),
    # The staged lockfile cannot replace apm.lock.yaml (the src fault seam, atomic_io).
    "replace": "import os\nos.environ['APM_TEST_FAIL_LOCK_REPLACE'] = '1'\n",
}


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _personal_state(dev, rel: str) -> tuple:
    git = dev.project / ".git"
    return (
        _tree_bytes(git / "apm"),
        _tree_bytes(git / "info"),
        (dev.project / rel).read_bytes(),
        (dev.project / "apm.lock.yaml").read_bytes(),
    )


@pytest.mark.parametrize("fault", sorted(_LOCK_SAVE_FAULTS))
def test_an_uninstall_whose_lock_save_fails_retires_no_personal_file(
    tmp_path: Path, fault: str
) -> None:
    """Personal copies retire only once the survivor lock is committed (#6985, I7): when
    the save fails, uninstall exits 1 and Bob's personal record, its exclude block and
    his personal copy stay byte for byte; no line claims a removal or completion."""
    world = TeamWorld(tmp_path)
    _ana, bob, rel = _bob_with_a_personal_skill(world)
    assert rel in _receipt_digests(bob), rel
    before = _personal_state(bob, rel)

    result = driver.run(
        bob, ("uninstall", "./packages/review"), preload=_LOCK_SAVE_FAULTS[fault], fault=True
    )

    args = _args(bob, result)
    assert result.returncode == 1, args
    assert not _said(result, "Uninstall complete"), args
    assert not _said(result, "personal file"), args
    assert _personal_state(bob, rel) == before, args


def test_an_unwritable_personal_record_never_blocks_the_team_uninstall(tmp_path: Path) -> None:
    """C3i: personal failures never abort. Bob's personal claim on a path the team now
    tracks is released on uninstall; when his personal record cannot be written (its
    exclude block read-only), the team's cleanup still completes and the
    tracked file stays.
    A developer only: a CI runner holds no personal record."""
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("a read-only folder does not stop this user from writing")
    bob, rel, render = _personal_record_now_tracked(TeamWorld(tmp_path), edited=False)
    team_copy = bob.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert team_copy.is_file()
    # The receipt publishes its exclude block first (FERjR); APM remakes its own state
    # folder 0700, so the exclude file is the personal write a read-only mode stops.
    info = bob.project / ".git" / "info"
    assert rel in _receipt_digests(bob), rel
    (info / "exclude").chmod(0o444)
    info.chmod(0o555)
    try:
        result = bob.apm("uninstall", "./packages/review")
    finally:
        info.chmod(0o755)
        (info / "exclude").chmod(0o644)

    args = _args(bob, result)
    # The personal failure is named once ([!]); it never aborts the team's cleanup.
    assert not _said(result, "cleanup did not finish"), _said(result, "[!]")
    warned = _said(result, "[!]")
    named = [line for line in warned if "personal file records" in line]
    kept = [line for line in warned if line.startswith("[!] Kept ") and "exclude" in line]
    kept_files = [line.split(":", 1)[0].removeprefix("[!] Kept ") for line in kept]
    assert len(named) == 1, warned  # the record-save failure, reported once
    assert sorted(named + kept) == sorted(warned), warned  # else only FXQej kept-file notes
    assert len(kept_files) == len(set(kept_files)), warned  # no file named twice
    assert result.returncode == 0, args
    assert _said(result, "Uninstall complete"), args
    assert not team_copy.exists(), args
    assert (bob.project / rel).read_text(encoding="utf-8") == render, args
    assert _tracked(bob, rel), args


@pytest.mark.lifecycle_smoke  # keep-or-delete negative control (#7904)
@pytest.mark.parametrize("deleter", _DELETERS)
def test_a_deleter_keeps_an_edited_team_leftover(tmp_path: Path, deleter: str) -> None:
    """J29 negative control per deleter: a team record's committed leftover the team
    EDITED is no longer APM's bytes; no deleter removes it."""
    bob, skill, committed = _committed_leftover(TeamWorld(tmp_path), "\nTeam note.\n")

    result = _delete_with(bob, deleter)

    args = _args(bob, result)
    assert (bob.project / skill).read_text(encoding="utf-8") == committed, args
    assert _tracked(bob, skill), args


@pytest.mark.lifecycle_smoke  # keep-or-delete negative control (#7904)
def test_install_retires_an_unedited_team_leftover_and_an_untracked_personal_copy(
    tmp_path: Path,
) -> None:
    """Negative controls on the retire side: the team-orphan rule (J29 rule e) still
    retires an unedited team leftover, and a personal record on an untracked path whose
    package is gone still retires: the fix never turns the rule into "keep everything"."""
    bob, skill, _committed = _committed_leftover(TeamWorld(tmp_path / "team-orphan"))
    installed = bob.apm("install")
    assert installed.returncode == 0, _args(bob, installed)
    assert not (bob.project / skill).exists(), _args(bob, installed)

    world = TeamWorld(tmp_path / "personal")
    ana, carol, rel = _bob_with_a_personal_skill(world)
    ana.write("apm.yml", "name: team\nversion: 1.0.0\ntargets: [claude]\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("the team drops review")
    carol.pull()
    assert not _tracked(carol, rel)
    retired = carol.apm("install")
    args = _args(carol, retired)
    assert retired.returncode == 0, args
    assert not (carol.project / rel).exists(), args


def _dual_claimed_render(world: TeamWorld):
    """Bob's personal cursor copy of review/SKILL.md; the team then adds copilot, whose
    render lands on that same shared-root path, and commits it with the lock. Bob pulls:
    the team lock AND his personal receipt both claim the tracked, unedited path."""
    ana, bob, rel = _bob_with_a_personal_skill(world)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("the team adds copilot")
    bob.pull()
    assert _tracked(bob, rel), rel
    assert rel in _receipt_digests(bob), rel
    assert rel in (bob.project / "apm.lock.yaml").read_text(encoding="utf-8"), rel
    return bob, rel


_TEAM_RETIREMENTS = {
    # empty_team.retire_team_outputs: the empty team's migration retires every lock row.
    "empty-team": ((("targets", "remove", "claude", "copilot"),), "Removed"),
    # manifest_reconcile.reconcile_deployed_block: a narrowed team set prunes its rows.
    "target-contraction": ((("targets", "remove", "copilot"), ("install",)), "Cleaned"),
}


@pytest.mark.lifecycle_smoke  # keep-or-delete negative control (#7904)
@pytest.mark.parametrize("retirement", sorted(_TEAM_RETIREMENTS))
def test_the_lock_wins_a_dual_claimed_tracked_render_a_team_retirement_drops(
    tmp_path: Path, retirement: str
) -> None:
    """t5a negative control (QL: the lock wins). A path the team lock AND Bob's personal
    receipt both claim is a TEAM record, so the team rule (J29 e) decides it: retiring the
    team's unedited render deletes it, and Bob's personal record of it is dropped. A
    personal-record keep that ignores the lock claim would keep it."""
    bob, rel = _dual_claimed_render(TeamWorld(tmp_path))
    steps, verb = _TEAM_RETIREMENTS[retirement]

    results = [bob.apm(*argv) for argv in steps]

    args = tuple(_args(bob, result) for result in results)
    assert [result.returncode for result in results] == [0] * len(steps), args
    assert not (bob.project / rel).exists(), args
    assert f" D {rel}" in bob.git("status", "--porcelain").stdout.splitlines(), args
    assert any(_said(result, verb) for result in results), args
    assert sum(len(_said(result, rel.rsplit("/", 1)[0] + "/")) for result in results) == 1, args
    assert rel not in _receipt_digests(bob), args


def test_a_refused_frozen_run_keeps_a_tracked_file_only_a_personal_record_claims(
    tmp_path: Path,
) -> None:
    """t5a frozen_withdrawal row: the team widens apm.yml to copilot without relocking and
    commits its own notes (OTHER bytes) at Bob's personal path. Bob's refused
    ``install --frozen --force`` writes there, then withdraws what the lock does not
    record; only his personal record claims the path and git tracks it, so the team's
    file is kept byte for byte and git's view stays clean."""
    world = TeamWorld(tmp_path)
    ana, bob, rel = _bob_with_a_personal_skill(world)
    notes = "# The team's own review notes.\n"
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.write(rel, notes)
    ana.commit_push("the team widens apm.yml and commits its own notes")
    bob.pull()

    refused = bob.apm("install", "--frozen", "--force")

    args = _args(bob, refused)
    assert refused.returncode == 1, args
    assert _said(refused, "does not record everything this install deploys"), args
    assert (bob.project / rel).read_text(encoding="utf-8") == notes, args
    assert _tracked(bob, rel), args
    assert bob.git("status", "--porcelain").stdout == "", args
    assert [ln for ln in _said(refused, _CLEANED) if rel in ln] == [], args


def _policy(world: TeamWorld, dev: Dev, name: str, allow: tuple[str, ...]) -> None:
    """A real org policy file (block enforcement) naming the admitted targets."""
    source = world.root / f"{name}-policy.yml"
    source.write_text(
        f'name: {name}\nversion: "1.0"\nenforcement: block\n'
        f"compilation:\n  target:\n    allow: [{', '.join(allow)}]\n",
        encoding="utf-8",
    )
    dev.env["APM_POLICY_SOURCE"] = str(source)


@pytest.mark.promise("P-LAW-ownership.guarded_cross_read")
def test_a_personal_skill_the_teams_copilot_also_reads_is_written_and_named(
    tmp_path: Path,
) -> None:
    """#5955 D1 (record 7800080604, guarded sharing): the team is copilot, which also reads
    .claude/skills (reader catalog); Bob's personal claude writes the review skill there.
    With org policy admitting it (block enforcement), it is written, git-excluded and
    never in the lock, with exactly one [i] naming the skill and copilot. The team's own
    output and lock never move."""
    world = TeamWorld(tmp_path)
    _team_project(world, declared=("copilot",))
    bob = world.dev("bob", harness="claude")
    _policy(world, bob, "d1", ("copilot", "claude"))
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, args
    oracles.guarded_cross_read(bob, [".claude/skills/review/SKILL.md"], args=args)
    assert (bob.project / ".agents" / "skills" / "review" / "SKILL.md").is_file(), args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)
    told = [line for line in output.splitlines() if "copilot" in line and "'review'" in line]
    assert len(told) == 1 and told[0].lstrip().startswith("[i]"), (told, args)


def test_a_policy_not_admitting_the_personal_harness_writes_nothing_personal(
    tmp_path: Path,
) -> None:
    """D1 regression trap (not red-first): org policy admitting only the team's copilot
    withholds Bob's personal claude before the shared-root veto (a detected personal
    harness the blocking compilation.target rule refuses is not deployed, and the team
    install proceeds), so nothing personal lands in .claude/skills and the lock does not
    move. The veto's own per-crossing deny cannot trigger with today's policy schema; it
    is pinned at unit level."""
    world = TeamWorld(tmp_path)
    _team_project(world, declared=("copilot",))
    bob = world.dev("bob", harness="claude")
    _policy(world, bob, "d1", ("copilot",))
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / ".claude" / "skills").exists(), args
    assert world.lock_bytes(bob) == lock_before, args


def test_a_teammate_clone_gets_nothing_a_personal_skill_crossed(tmp_path: Path) -> None:
    """D1: Bob's crossed personal skill stays in his clone. After Bob pushes and Cara pulls
    and installs (team copilot, no personal harness), Cara has no .claude/skills and no
    lock row for it."""
    world = TeamWorld(tmp_path)
    _team_project(world, declared=("copilot",))
    bob = world.dev("bob", harness="claude")
    _policy(world, bob, "d1", ("copilot", "claude"))
    assert bob.apm("install").returncode == 0
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file()
    assert bob.status() == [], "a personal install leaves nothing to commit"
    cara = world.dev("cara", harness=None)

    result = cara.apm("install")

    args = _args(cara, result)
    assert result.returncode == 0, args
    assert not (cara.project / ".claude" / "skills").exists(), args
    assert ".claude/skills" not in (world.lock_bytes(cara) or b"").decode(), args


_AGENT = "---\nname: helper\ndescription: Helper\n---\nHelp.\n"


_PROMPT = "---\ndescription: Run it\n---\nRun.\n"


_HOOKS_JSON = (
    '{"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": '
    '[{"type": "command", "command": "echo personal-hook"}]}]}}\n'
)


def _team_with_extra(world: TeamWorld, team: str, files: dict[str, str]) -> Dev:
    """Ana's project for a *team* harness, whose package ships *files* besides a skill."""
    ana = world.dev("ana", harness=team)
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/SKILL.md", _SKILL.replace("name: review", "name: kit"))
    for rel, text in files.items():
        ana.write(f"packages/kit/{rel}", text)
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{team}]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


@pytest.mark.parametrize(
    ("team", "files", "withheld", "said"),
    [
        (
            "cursor",
            {".apm/agents/helper.agent.md": _AGENT},
            ".claude/agents/helper.md",
            ("Not deploying", "cursor reads .claude/agents"),
        ),
        # Regression trap (green before D1): claude hooks merge into the shared
        # .claude/settings.json, which APM never edits for one developer.
        (
            "copilot",
            {".apm/hooks/hooks.json": _HOOKS_JSON},
            ".claude/settings.json",
            ("Not writing your claude hooks", ".claude/settings.json"),
        ),
    ],
    ids=["agents-read-by-cursor", "hooks-read-by-copilot"],
)
def test_other_personal_content_a_team_harness_cross_reads_is_withheld(
    tmp_path: Path, team: str, files: dict[str, str], withheld: str, said: tuple[str, str]
) -> None:
    """#5955 D1 (QL option 2): only personal SKILLS are guarded-shared; other personal
    content whose folder a team harness reads through the reader catalog (claude agents
    in .claude/agents for cursor, claude hooks merged into .claude/settings.json for
    copilot) keeps the withhold rule: that personal claude is not deployed, one [!]
    names the reading harness, and nothing lands there."""
    world = TeamWorld(tmp_path)
    _team_with_extra(world, team, files)
    bob = world.dev("bob", harness="claude")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, args
    target = bob.project / withheld
    assert not target.exists() or "personal-hook" not in target.read_text("utf-8"), args
    named = [line for line in output.splitlines() if all(part in line for part in said)]
    assert len(named) == 1 and named[0].lstrip().startswith("[!]"), (named, args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)


def test_personal_commands_in_a_folder_no_team_harness_reads_are_written(tmp_path: Path) -> None:
    """D1 option 2 negative control: claude commands land in .claude/commands, which the
    team's cursor does not read, so the personal claude still deploys them."""
    world = TeamWorld(tmp_path)
    _team_with_extra(world, "cursor", {".apm/prompts/run.prompt.md": _PROMPT})
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "commands" / "run.md").is_file(), args
    assert "Not deploying" not in f"{result.stdout}\n{result.stderr}", args


def test_a_package_with_cross_read_agents_and_unread_commands_is_withheld_whole(
    tmp_path: Path,
) -> None:
    """D1 option 2, per package (QL precision check, rule b): a package's source plan is
    one for every harness, team and personal (DeployableSourcePlan), and the veto can
    only drop a harness from that package's target selection. A package shipping agents
    (in .claude/agents, read by the team's cursor) AND commands (read by no one) is
    therefore withheld whole for the personal claude: neither lands, and one [!] names
    the package, the reader and the folder."""
    world = TeamWorld(tmp_path)
    _team_with_extra(
        world,
        "cursor",
        {".apm/agents/helper.agent.md": _AGENT, ".apm/prompts/run.prompt.md": _PROMPT},
    )
    bob = world.dev("bob", harness="claude")

    result = bob.apm("install")

    args = _args(bob, result)
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, args
    assert not (bob.project / ".claude" / "agents" / "helper.md").exists(), args
    assert not (bob.project / ".claude" / "commands" / "run.md").exists(), args
    named = [
        line
        for line in output.splitlines()
        if "Not deploying" in line and "kit" in line and "cursor reads .claude/agents" in line
    ]
    assert len(named) == 1 and named[0].lstrip().startswith("[!]"), (named, args)


def test_a_personal_mcp_server_is_never_cross_read_even_when_policy_allows(
    tmp_path: Path,
) -> None:
    """D1 regression trap (QL (2), green at base): MCP is never guarded-shared. The team is
    copilot, which also reads claude's .mcp.json (reader catalog); org policy admits
    Bob's personal claude (block enforcement). The package's MCP server is still not
    configured for claude: .mcp.json keeps its bytes, the overlay records no MCP file,
    and the lock does not move."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\ndependencies:\n"
        "  apm:\n    - path: ./packages/review\n"
        "  mcp:\n    - name: lit\n      registry: false\n      transport: stdio\n"
        "      command: /bin/true\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup with an mcp server")
    bob = world.dev("bob", harness="claude")
    _policy(world, bob, "d1", ("copilot", "claude"))
    mcp_file = bob.project / ".mcp.json"
    mcp_before = mcp_file.read_bytes() if mcp_file.exists() else None
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert (mcp_file.read_bytes() if mcp_file.exists() else None) == mcp_before, args
    receipt = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    assert not [p for p in receipt["receipt"]["files"] if "mcp" in p.lower()], args
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)


def test_a_nested_personal_agent_a_team_harness_cross_reads_is_withheld(tmp_path: Path) -> None:
    """#6909 Copilot deployable_source_plan:399: an agent nested below .apm/agents
    (.apm/agents/nested/helper.agent.md) is still an agent. The team's cursor reads
    .claude/agents, so Bob's personal claude is withheld for that package, named once,
    and nothing lands in .claude/agents."""
    world = TeamWorld(tmp_path)
    _team_with_extra(world, "cursor", {".apm/agents/nested/helper.agent.md": _AGENT})
    bob = world.dev("bob", harness="claude")
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _args(bob, result)
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, args
    agents = bob.project / ".claude" / "agents"
    assert not agents.exists() or not any(agents.rglob("*.md")), args
    named = [
        line
        for line in output.splitlines()
        if "Not deploying" in line and "cursor reads .claude/agents" in line
    ]
    assert len(named) == 1 and named[0].lstrip().startswith("[!]"), (named, args)
    oracles.team_lock_stable(lock_before, world.lock_bytes(bob), who="bob", args=args)


def test_a_nested_skill_folder_is_still_guarded_shared(tmp_path: Path) -> None:
    """Negative control for the nested-primitive rule: a skill below .apm/skills is a
    skill, judged by guarded sharing, not withheld as other content. With policy
    allowing it, Bob's personal claude writes it where the team's copilot reads it."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    ana.write("packages/kit/.apm/skills/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")
    _policy(world, bob, "d1", ("copilot", "claude"))

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert "Not deploying" not in f"{result.stdout}\n{result.stderr}", args


def test_only_the_selected_skills_of_a_package_are_named_as_cross_read(tmp_path: Path) -> None:
    """#6909 Copilot overlay_shared_root:150: a package ships review and build and the
    team selects only review (skills: [review]). The [i] names only review: build is
    never deployed, so announcing it would be false."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    ana.write("packages/kit/skills/review/SKILL.md", _SKILL)
    ana.write("packages/kit/skills/build/SKILL.md", _SKILL.replace("review", "build"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/kit\n      skills: [review]\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="claude")
    _policy(world, bob, "d1", ("copilot", "claude"))

    result = bob.apm("install")

    args = _args(bob, result)
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, args
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
    assert not (bob.project / ".claude" / "skills" / "build").exists(), args
    told = [line for line in output.splitlines() if "is also read by your team's" in line]
    assert len(told) == 1 and "'review'" in told[0], (told, args)


def test_a_personal_write_leaves_a_render_the_team_still_claims_byte_for_byte(
    tmp_path: Path,
) -> None:
    """Control for the lock-wins fold: the team lock AND Bob's personal receipt claim the
    tracked render, and the team keeps claiming it. Bob's install, with a note of his
    own in the folder, neither rewrites nor drops it: bytes unchanged, git clean but for
    his note, the lock still claims it."""
    bob, rel = _dual_claimed_render(TeamWorld(tmp_path))
    before = (bob.project / rel).read_bytes()
    note = bob.project / rel.rsplit("/", 1)[0] / "my-notes.md"
    note.write_text("my own notes\n", encoding="utf-8")

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / rel).read_bytes() == before, args
    assert _tracked(bob, rel), args
    changed = bob.git("status", "--porcelain", "--untracked-files=all").stdout.splitlines()
    assert [line for line in changed if not line.endswith("my-notes.md")] == [], args
    assert rel in (bob.project / "apm.lock.yaml").read_text(encoding="utf-8"), args


def _personal_review_with_a_guide(world: TeamWorld, *extra: str) -> tuple[Dev, Dev, str]:
    """The team's review skill ships SKILL.md, guide.md and *extra*; Bob's personal cursor
    copy holds them all. Returns Ana, Bob and the personal SKILL.md path."""
    ana = _team_project(world)
    for name in ("guide.md", *extra):
        ana.write(f"packages/review/{name}", f"# Review {name}\n")
    assert ana.apm("install").returncode == 0
    ana.commit_push("the review skill ships more files")
    bob = world.dev("bob", harness="cursor")
    installed = bob.apm("install")
    assert installed.returncode == 0, _args(bob, installed)
    rel = next(p for p in sorted(_receipt_digests(bob)) if p.endswith("review/SKILL.md"))
    return ana, bob, rel


def test_a_personal_skill_folder_kept_for_an_edit_keeps_its_unedited_shipped_file(
    tmp_path: Path,
) -> None:
    """#7911: Bob edits guide.md of his personal review skill, so his next installs keep
    the folder as his. SKILL.md, which the package still ships and he never edited,
    stays byte for byte and his record, nothing is reported removed, and his edit stays,
    through two installs. Red on v1.0.1 9e2e36cb and main e843f17f."""
    _ana, bob, rel = _personal_review_with_a_guide(TeamWorld(tmp_path))
    shipped = (bob.project / rel).read_bytes()
    guide = bob.project / rel.replace("SKILL.md", "guide.md")
    guide.write_text("# Review guide.md\nmy edit\n", encoding="utf-8")

    results = [bob.apm("install") for _ in range(2)]

    args = tuple(_args(bob, result) for result in results)
    assert [result.returncode for result in results] == [0, 0], args
    assert (bob.project / rel).is_file(), ("an unedited shipped personal file was removed", args)
    assert (bob.project / rel).read_bytes() == shipped, args
    assert not any(_said(result, "Removed") for result in results), args
    assert guide.read_text(encoding="utf-8") == "# Review guide.md\nmy edit\n", args
    assert rel in _receipt_digests(bob), args


def test_a_file_the_package_stopped_shipping_still_leaves_a_personal_skill_kept_for_an_edit(
    tmp_path: Path,
) -> None:
    """#7911 control: the package drops old.md while Bob's personal copy of the folder is
    kept for his guide.md edit. old.md, unedited, is removed from his personal path and
    named; his edit stays."""
    ana, bob, rel = _personal_review_with_a_guide(TeamWorld(tmp_path), "old.md")
    folder = bob.project / rel.rsplit("/", 1)[0]
    (folder / "guide.md").write_text("# Review guide.md\nmy edit\n", encoding="utf-8")
    assert (folder / "old.md").is_file()
    (ana.project / "packages" / "review" / "old.md").unlink()
    assert ana.apm("install").returncode == 0
    ana.commit_push("the review skill stops shipping old.md")
    bob.pull()

    result = bob.apm("install")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (folder / "old.md").exists(), args
    assert _said(result, "old.md"), args
    assert (folder / "guide.md").read_text(encoding="utf-8") == "# Review guide.md\nmy edit\n", args
