"""The personal harness overlay owner: source order, per-clone choice, joint plan (#5955)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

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


_HOST_ROOT = Path(__file__).resolve().parents[2]


def _host_exclude() -> Path | None:
    git = _HOST_ROOT / ".git"
    if git.is_dir():
        return git / "info" / "exclude"
    if git.is_file():  # a worktree: its exclude lives in the common git dir
        pointer = git.read_text(encoding="utf-8").split(":", 1)[1].strip()
        return (_HOST_ROOT / pointer).resolve().parents[1] / "info" / "exclude"
    return None


@pytest.fixture(autouse=True)
def host_safe_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """No cell may touch the git dir of the clone the suite runs in (QL host safety).

    Inherited GIT_* routing is dropped and git discovery stops at tmp_path; the
    host clone's shared info/exclude must keep its bytes.
    """
    import os

    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))
    exclude = _host_exclude()
    before = exclude.read_bytes() if exclude is not None and exclude.is_file() else None
    yield
    after = exclude.read_bytes() if exclude is not None and exclude.is_file() else None
    assert after == before, f"a cell changed the host clone's exclude file {exclude}"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    return home


def _out(destination: str, digest: str = "a", **kw) -> PlannedOutput:
    return PlannedOutput(
        harness=kw.pop("harness", "cursor"), destination=destination, digest=digest, **kw
    )


def test_a_tracked_project_folder_is_the_teams_signal_never_a_personal_one(
    tmp_path: Path, home: Path
) -> None:
    project = _repo(tmp_path / "p")
    _commit(project, ".claude/settings.json")
    (project / ".cursor").mkdir()

    choice = overlay.personal_choice(project, env={}, home=home)

    assert choice == PersonalChoice(("cursor",), overlay.SOURCE_UNTRACKED)
    assert not overlay.choice_path(project).exists()  # probing saves nothing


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

    assert home / ".apm" / "projects" in path.parents and path.is_file()
    assert overlay.read_saved_choice(project) == ()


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


def test_a_tracked_destination_is_named_with_its_fix(tmp_path: Path) -> None:
    project = _repo(tmp_path / "p")
    _commit(project, ".agents/skills/review/SKILL.md")
    mine = _out(".agents/skills/review/SKILL.md", skill="review")
    tracked = overlay.tracked_paths(project, [mine.destination, ".cursor/x.mdc"])

    plan = overlay.plan_personal([], [mine], team_harnesses=["claude"], tracked=tracked)

    assert tracked == {".agents/skills/review/SKILL.md"}
    assert (project / mine.destination).read_text(encoding="utf-8") == "x\n"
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
    assert not (moved / ".cursor/a.mdc").exists()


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
    assert overlay.choice_path(project).is_file()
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


def test_a_project_in_a_monorepo_subfolder_compares_and_excludes_its_own_paths(
    tmp_path: Path, home: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    _commit(repo, "sub/.claude/settings.json")
    project = repo / "sub"
    (project / ".cursor").mkdir()
    (project / ".cursor" / "a.mdc").write_text("x\n", encoding="utf-8")

    tracked = overlay.tracked_paths(project, [".claude/settings.json", ".cursor/a.mdc"])
    overlay.sync_exclude(project, [".cursor/a.mdc"])

    assert tracked == {".claude/settings.json"}
    assert "\n/sub/.cursor/a.mdc\n" in _exclude(repo).read_text(encoding="utf-8")
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
    ).stdout
    assert ".cursor/a.mdc" not in status


def test_a_personal_claude_merges_hooks_into_its_own_local_settings_file() -> None:
    from apm_cli.integration.hook_integrator import native_hook_config

    assert native_hook_config("claude").config_filename == "settings.json"
    overlay._RUN_PERSONAL[0] = frozenset({"claude", "cursor"})
    try:
        assert native_hook_config("claude").config_filename == "settings.local.json"
        assert native_hook_config("cursor").config_filename == "hooks.json"
    finally:
        overlay._RUN_PERSONAL[0] = frozenset()
    assert native_hook_config("claude").config_filename == "settings.json"


def test_retire_never_deletes_a_file_apm_merged_entries_into(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    merged = _written(project, ".claude/settings.local.json", '{"permissions": {}, "hooks": {}}\n')
    overlay.save_receipt(
        project,
        {".claude/settings.local.json": overlay.ReceiptEntry("claude", merged.sha256, merged=True)},
    )

    result = overlay.retire_personal(project, keep=[])

    assert result == overlay.RetireResult()
    assert (project / ".claude/settings.local.json").is_file()
    assert overlay.load_receipt(project)[".claude/settings.local.json"].merged
