"""The personal harness overlay owner: source order, per-clone choice, joint plan (#5955)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from apm_cli.core.target_detection import TargetSplit
from apm_cli.install import harness_overlay as overlay
from apm_cli.install.harness_overlay import PersonalChoice, PlannedOutput

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    return root


def _commit(root: Path, relative: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", relative], check=True)


@pytest.fixture(autouse=True)
def _host_safe_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No cell may resolve the git dir of the clone it runs from (QL host safety).

    The host clone's .git/info is shared by many worktrees: git discovery stops
    at tmp_path, inherited GIT_* routing is dropped, and every git dir the owner
    resolves must lie under tmp_path or the cell fails.
    """
    import os

    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))
    root = tmp_path.resolve()
    real_target, real_git_dir = overlay.exclude_target, overlay.git_dir

    def exclude_target(project_root: Path):
        located = real_target(project_root)
        assert located is None or root in located[0].resolve().parents, located
        return located

    def git_dir(project_root: Path):
        found = real_git_dir(project_root)
        assert found is None or root in found.resolve().parents, found
        return found

    monkeypatch.setattr(overlay, "exclude_target", exclude_target)
    monkeypatch.setattr(overlay, "git_dir", git_dir)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    return home


def test_a_tracked_project_folder_is_the_teams_signal_never_a_personal_one(
    tmp_path: Path, home: Path
) -> None:
    project = _repo(tmp_path / "p")
    _commit(project, ".claude/settings.json")
    (project / ".cursor").mkdir()

    choice = overlay.personal_choice(project, env={}, home=home)

    assert choice == PersonalChoice(("cursor",), overlay.SOURCE_UNTRACKED)


@pytest.mark.parametrize(
    ("saved", "session", "in_home", "expected"),
    [
        pytest.param(
            ("opencode",), True, True, PersonalChoice(("opencode",), overlay.SOURCE_SAVED)
        ),
        pytest.param(None, True, True, PersonalChoice(("cursor",), overlay.SOURCE_SESSION)),
        pytest.param(None, False, True, PersonalChoice(("claude",), overlay.SOURCE_HOME)),
        pytest.param(None, False, False, PersonalChoice(("codex",), overlay.SOURCE_UNTRACKED)),
    ],
    ids=["saved-wins", "session-next", "home-next", "untracked-last"],
)
def test_the_first_source_that_names_a_harness_wins(
    tmp_path: Path, home: Path, saved, session, in_home, expected
) -> None:
    project = _repo(tmp_path / "p")
    (project / ".codex").mkdir()
    if in_home:
        (home / ".claude").mkdir()
    if session:
        (home / ".cursor").mkdir()
    if saved is not None:
        overlay.save_choice(project, saved)
    env = {"CURSOR_TRACE_ID": "1"} if session else {}

    assert overlay.personal_choice(project, env=env, home=home) == expected


def test_the_saved_choice_lives_in_this_worktrees_git_dir(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")

    path = overlay.save_choice(project, ["cursor", "cursor"])

    assert path == (project / ".git" / "apm" / "personal-harness.json")
    assert overlay.read_saved_choice(project) == ("cursor",)
    assert (
        subprocess.run(
            ["git", "-C", str(project), "status", "--porcelain"], capture_output=True, text=True
        ).stdout
        == ""
    )


def test_outside_git_the_choice_lives_under_apm_home(tmp_path: Path, home: Path) -> None:
    project = tmp_path / "plain"
    project.mkdir()

    path = overlay.save_choice(project, [])

    assert home / ".apm" / "projects" in path.parents
    assert overlay.read_saved_choice(project) == ()


def _split(declared, team, outside=(), mode=None) -> TargetSplit:
    mode = mode or ("legacy" if declared is None else "declared")
    return TargetSplit(
        declared=declared, team=tuple(team), outside=tuple(outside), source="x", mode=mode
    )


def test_a_target_flag_beyond_the_team_set_is_the_personal_choice() -> None:
    saved = PersonalChoice(("codex",), overlay.SOURCE_SAVED)

    assert overlay.personal_targets(
        _split(("claude",), ["claude"], ["cursor"]), saved
    ) == PersonalChoice(("cursor",), overlay.SOURCE_FLAG)
    assert overlay.personal_targets(
        _split(("claude", "codex"), ["claude", "codex"]), saved
    ) == PersonalChoice((), overlay.SOURCE_SAVED)


def test_only_legacy_mode_has_no_overlay() -> None:
    saved = PersonalChoice(("codex",), overlay.SOURCE_SAVED)

    assert overlay.personal_targets(_split(None, ["claude"]), saved).harnesses == ()
    inferred = _split(None, ["claude"], mode="inferred")
    assert overlay.personal_targets(inferred, saved).harnesses == ("codex",)
    assert overlay.personal_targets(_split((), []), saved).harnesses == ("codex",)


def test_a_stray_session_marker_without_the_harness_installed_adds_nothing(
    tmp_path: Path, home: Path
) -> None:
    project = _repo(tmp_path / "p")
    (home / ".claude").mkdir()

    choice = overlay.personal_choice(project, env={"CURSOR_TRACE_ID": "1"}, home=home)

    assert choice == PersonalChoice(("claude",), overlay.SOURCE_HOME)


def _out(destination: str, digest: str = "a", **kw) -> PlannedOutput:
    return PlannedOutput(
        harness=kw.pop("harness", "cursor"), destination=destination, digest=digest, **kw
    )


def test_a_personal_output_with_no_claim_on_it_is_written() -> None:
    plan = overlay.plan_personal([], [_out(".cursor/rules/r.mdc")], team_harnesses=["claude"])

    assert [o.destination for o in plan.write] == [".cursor/rules/r.mdc"]
    assert plan.withheld == () and plan.reuse == ()


@pytest.mark.parametrize(
    ("team", "personal", "tracked", "reason"),
    [
        pytest.param(
            [],
            _out(".cursor/mcp.json", entry_key="srv"),
            [".cursor/mcp.json"],
            overlay.WITHHELD_TRACKED,
            id="tracked-merged-file",
        ),
        pytest.param(
            [_out(".cursor/rules/r.mdc", "team", harness="claude")],
            _out(".cursor/rules/r.mdc", "mine"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-destination-different-bytes",
        ),
        pytest.param(
            [_out(".cursor/mcp.json", "team", entry_key="srv", harness="claude")],
            _out(".cursor/mcp.json", "mine", entry_key="srv"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-native-entry",
        ),
        pytest.param(
            [_out(".agents/skills/review/SKILL.md", "team", skill="review", harness="copilot")],
            _out(".cursor/skills/review/SKILL.md", "mine", skill="review"),
            [],
            overlay.WITHHELD_TEAM,
            id="same-visible-skill-name",
        ),
        pytest.param(
            [],
            _out(".agents/skills/mine/SKILL.md", skill="mine"),
            [],
            overlay.WITHHELD_SHARED_ROOT,
            id="adds-to-a-team-read-root",
        ),
    ],
)
def test_the_team_wins_every_collision(team, personal, tracked, reason) -> None:
    plan = overlay.plan_personal(team, [personal], team_harnesses=["copilot"], tracked=tracked)

    assert plan.write == ()
    assert [(w.output, w.reason) for w in plan.withheld] == [(personal, reason)]


def test_an_identical_team_output_is_reused_not_written_twice() -> None:
    team = [_out(".agents/skills/review/SKILL.md", "same", skill="review", harness="copilot")]
    mine = _out(".agents/skills/review/SKILL.md", "same", skill="review")

    plan = overlay.plan_personal(team, [mine], team_harnesses=["copilot"])

    assert plan.reuse == (mine,) and plan.write == () and plan.withheld == ()


def test_a_harness_that_ignores_git_ignored_files_is_withheld_not_silently_broken() -> None:
    mine = _out(".cursor/rules/r.mdc")

    plan = overlay.plan_personal(
        [], [mine], team_harnesses=["claude"], loads_ignored={"cursor": False}
    )

    assert [(w.output, w.reason) for w in plan.withheld] == [(mine, overlay.WITHHELD_IGNORED)]


def _exclude(root: Path) -> Path:
    return root / ".git" / "info" / "exclude"


def test_personal_files_get_one_block_of_exact_anchored_paths(tmp_path: Path) -> None:
    project = _repo(tmp_path / "p")
    foreign = "# the user's own line\n*.log\n"
    _exclude(project).write_text(foreign, encoding="utf-8")
    (project / ".cursor" / "rules").mkdir(parents=True)
    (project / ".cursor" / "rules" / "r.mdc").write_text("x\n", encoding="utf-8")

    overlay.sync_exclude(project, [".cursor/rules/r.mdc"])

    text = _exclude(project).read_text(encoding="utf-8")
    key = project.resolve().as_posix()
    assert text == (
        f"{foreign}{overlay.BLOCK_START}{key}\n/.cursor/rules/r.mdc\n{overlay.BLOCK_END}{key}\n"
    )
    status = subprocess.run(
        ["git", "-C", str(project), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
    ).stdout
    assert status == ""


def test_rewriting_the_same_files_changes_no_bytes_and_an_empty_set_drops_the_block(
    tmp_path: Path,
) -> None:
    project = _repo(tmp_path / "p")
    original = "*.log"  # no trailing newline: kept exactly
    _exclude(project).write_text(original, encoding="utf-8")
    overlay.sync_exclude(project, [".cursor/a.mdc"])
    once = _exclude(project).read_bytes()

    overlay.sync_exclude(project, [".cursor/a.mdc"])
    assert _exclude(project).read_bytes() == once

    overlay.sync_exclude(project, [])
    assert _exclude(project).read_text(encoding="utf-8") == original + "\n"


def test_each_worktree_keeps_its_own_block_in_the_shared_exclude(tmp_path: Path) -> None:
    main = _repo(tmp_path / "main")
    _commit(main, "README.md")
    subprocess.run(
        [
            "git",
            "-C",
            str(main),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "init",
        ],
        check=True,
    )
    other = tmp_path / "other"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(other)], check=True)
    overlay.sync_exclude(main, [".cursor/main.mdc"])
    main_block = _exclude(main).read_text(encoding="utf-8")

    overlay.sync_exclude(other, [".claude/other.md"])
    overlay.sync_exclude(other, [])

    assert _exclude(main).read_text(encoding="utf-8") == main_block


def test_special_characters_are_escaped_so_a_pattern_names_one_file() -> None:
    assert overlay.exclude_pattern("a/[x]*?.md") == "/a/\\[x]\\*\\?.md"
    assert overlay.exclude_pattern("#hash") == "/#hash"
    assert overlay.exclude_pattern("trail ") == "/trail\\ "


def test_outside_git_there_is_nothing_to_exclude(tmp_path: Path) -> None:
    assert overlay.sync_exclude(tmp_path, [".cursor/a.mdc"]) is None


def test_a_tracked_destination_is_named_with_its_fix(tmp_path: Path) -> None:
    project = _repo(tmp_path / "p")
    _commit(project, ".agents/skills/review/SKILL.md")
    mine = _out(".agents/skills/review/SKILL.md", skill="review")
    tracked = overlay.tracked_paths(project, [mine.destination, ".cursor/x.mdc"])

    plan = overlay.plan_personal([], [mine], team_harnesses=["claude"], tracked=tracked)

    assert tracked == {".agents/skills/review/SKILL.md"}
    assert overlay.withheld_lines(plan) == [
        "Not written for your cursor: .agents/skills/review/SKILL.md "
        "(git tracks it; to share it, run: apm targets add cursor)"
    ]


def _written(root: Path, relative: str, text: str = "mine\n") -> overlay.ReceiptEntry:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return overlay.ReceiptEntry("cursor", overlay.file_digest(path))


def test_retire_removes_only_unchanged_personal_files_and_keeps_edited_ones(
    tmp_path: Path, home: Path
) -> None:
    project = _repo(tmp_path / "p")
    team = _written(project, ".claude/skills/review/SKILL.md", "team\n")
    receipt = {
        ".cursor/rules/a.mdc": _written(project, ".cursor/rules/a.mdc"),
        ".cursor/rules/b.mdc": _written(project, ".cursor/rules/b.mdc"),
        ".cursor/gone.mdc": overlay.ReceiptEntry("cursor", "0" * 64),
    }
    overlay.save_receipt(project, receipt)
    (project / ".cursor/rules/b.mdc").write_text("edited by me\n", encoding="utf-8")

    result = overlay.retire_personal(project, keep=[])

    assert result == overlay.RetireResult((".cursor/rules/a.mdc",), (".cursor/rules/b.mdc",))
    assert not (project / ".cursor/rules/a.mdc").exists()
    assert (project / ".cursor/rules/b.mdc").read_text(encoding="utf-8") == "edited by me\n"
    assert overlay.file_digest(project / ".claude/skills/review/SKILL.md") == team.sha256
    assert set(overlay.load_receipt(project)) == {".cursor/rules/b.mdc"}
    assert "/.cursor/rules/b.mdc" in _exclude(project).read_text(encoding="utf-8")


def test_retire_prunes_only_folders_it_emptied(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/rules/a.mdc": _written(project, ".cursor/rules/a.mdc")})
    _written(project, ".cursor/mine.txt", "user\n")

    overlay.retire_personal(project, keep=[])

    assert not (project / ".cursor" / "rules").exists()
    assert (project / ".cursor" / "mine.txt").is_file()
    assert overlay.sync_exclude(project, []) is not None
    assert overlay.BLOCK_START not in _exclude(project).read_text(encoding="utf-8")


def test_reconcile_writes_reads_the_disk_not_the_receipt(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    ours = _written(project, ".cursor/ours.mdc", "old\n")
    same = _written(project, ".cursor/same.mdc", "planned\n")
    _written(project, ".cursor/user.mdc", "user\n")
    receipt = {".cursor/ours.mdc": ours}
    planned = [
        _out(".cursor/absent.mdc", "p1"),
        _out(".cursor/same.mdc", same.sha256),
        _out(".cursor/ours.mdc", "p2"),
        _out(".cursor/user.mdc", "p3"),
    ]

    write, adopt, withheld = overlay.reconcile_writes(project, planned, receipt)

    assert [o.destination for o in write] == [".cursor/absent.mdc", ".cursor/ours.mdc"]
    assert [o.destination for o in adopt] == [".cursor/same.mdc"]
    assert [(w.output.destination, w.reason) for w in withheld] == [
        (".cursor/user.mdc", overlay.WITHHELD_EDITED)
    ]


def test_a_moved_git_clone_keeps_its_personal_receipt(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    moved = tmp_path / "moved"
    project.rename(moved)

    result = overlay.retire_personal(moved, keep=[])

    assert result.deleted == (".cursor/a.mdc",)


def test_a_new_project_at_a_moved_projects_old_path_is_never_cross_deleted(
    tmp_path: Path, home: Path
) -> None:
    old = tmp_path / "plain"
    old.mkdir()
    overlay.save_receipt(old, {".cursor/a.mdc": _written(old, ".cursor/a.mdc")})
    old.rename(tmp_path / "plain-moved")
    old.mkdir()
    _written(old, ".cursor/a.mdc")  # same bytes, a different project

    result = overlay.retire_personal(old, keep=[])

    assert result == overlay.RetireResult()
    assert (old / ".cursor/a.mdc").is_file()
    moved = tmp_path / "plain-moved"
    assert overlay.load_receipt(moved) == {}  # keyed by its new real path
    # Not orphaned: the next plan adopts the identical file instead of refusing it.
    digest = overlay.file_digest(moved / ".cursor/a.mdc")
    _, adopt, withheld = overlay.reconcile_writes(moved, [_out(".cursor/a.mdc", digest)], {})
    assert [o.destination for o in adopt] == [".cursor/a.mdc"] and withheld == ()


def test_adding_a_local_harness_saves_it_for_this_clone_only(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_choice(project, ["codex"])

    harnesses, unchanged = overlay.add_personal_target(project, ["cursor", "codex"])

    assert harnesses == ["codex", "cursor"] and unchanged == ["codex"]
    assert overlay.read_saved_choice(project) == ("codex", "cursor")


def test_removing_a_local_harness_retires_only_its_files(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_choice(project, ["codex", "cursor"])
    cursor_file = _written(project, ".cursor/rules/a.mdc")
    codex_file = overlay.ReceiptEntry("codex", _written(project, ".codex/AGENTS.md").sha256)
    overlay.save_receipt(
        project, {".cursor/rules/a.mdc": cursor_file, ".codex/AGENTS.md": codex_file}
    )

    harnesses, unchanged, retired = overlay.remove_personal_target(project, ["cursor", "claude"])

    assert harnesses == ["codex"] and unchanged == ["claude"]
    assert retired.deleted == (".cursor/rules/a.mdc",)
    assert (project / ".codex/AGENTS.md").is_file()
    assert set(overlay.load_receipt(project)) == {".codex/AGENTS.md"}


def test_targets_add_local_never_touches_apm_yml(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    project = _repo(tmp_path / "p")
    manifest = project / "apm.yml"
    manifest.write_text("name: t\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8")
    before = manifest.read_bytes()
    monkeypatch.chdir(project)

    result = CliRunner().invoke(targets, ["add", "cursor", "--local"])

    assert result.exit_code == 0, result.output
    assert "Your harnesses in this clone: cursor" in result.output
    assert manifest.read_bytes() == before
    assert overlay.read_saved_choice(project) == ("cursor",)


@pytest.mark.parametrize(
    ("home_dir", "expected"),
    [(".gemini/config", ("gemini",)), (".grok", ("grok-build",))],
    ids=["gemini-config-is-not-antigravity", "grok-is-not-grok-cloud"],
)
def test_home_folders_select_only_what_auto_detect_selects(
    tmp_path: Path, home: Path, home_dir: str, expected: tuple[str, ...]
) -> None:
    project = _repo(tmp_path / "p")
    (home / home_dir).mkdir(parents=True)

    choice = overlay.personal_choice(project, env={}, home=home)

    assert choice == PersonalChoice(expected, overlay.SOURCE_HOME)


def test_an_opt_in_target_is_personal_only_when_named(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    (project / "copilot-cowork").mkdir()

    assert overlay.personal_choice(project, env={}, home=home).harnesses == ()
    overlay.add_personal_target(project, ["antigravity"])
    assert overlay.read_saved_choice(project) == ("antigravity",)


def test_the_apm_config_default_ranks_after_the_saved_choice(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _repo(tmp_path / "p")
    (home / ".claude").mkdir()
    monkeypatch.setattr("apm_cli.config.get_install_target", lambda **_: "cursor,all,bogus")

    assert overlay.personal_choice(project, env={}, home=home) == PersonalChoice(
        ("cursor",), overlay.SOURCE_CONFIG
    )
    overlay.save_choice(project, ["codex"])
    assert overlay.personal_choice(project, env={}, home=home).source == overlay.SOURCE_SAVED


def test_a_newly_found_harness_is_named_with_its_add_command_never_added_silently() -> None:
    detected = PersonalChoice(("claude", "codex", "cursor"), overlay.SOURCE_HOME)

    hints = overlay.new_harness_hints(["cursor"], ["claude"], detected)

    assert hints == [
        "Found codex (installed in your home folder); to deploy to it too, run: "
        "apm targets add codex --local"
    ]
