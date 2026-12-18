"""Gather the inferred team's inputs from git and say so once per clone (#5955).

``gather_team_inputs`` reads the COMMITTED ``apm.lock.yaml`` (``HEAD``, never
the working tree) and the git-tracked harness root markers, for
``infer_team_set``. ``inferred_team_notice`` claims this clone's one ``[i]``
line in the per-clone state dir the personal overlay owns.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.core.deployment_state import (
    DeploymentLedger,
    DeploymentLocator,
    DeploymentRecord,
    LocatorKind,
)
from apm_cli.core.target_detection import FLAG_TARGET_SOURCE, EffectiveTargetDecision
from apm_cli.core.team_inference import (
    INFERRED_FROM_LOCK,
    INFERRED_FROM_LOCK_AND_MARKERS,
    InferredTeam,
    infer_team_set,
)
from apm_cli.core.team_inputs import gather_team_inputs, inferred_team_notice
from apm_cli.deps.lockfile import LockFile

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-inferred-team-harness-set", "P-LAW-team.upgrade_is_silent"),
]


@pytest.fixture(autouse=True)
def _host_safe_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git discovery stops at tmp_path; no inherited GIT_* routing or host config."""
    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))
    monkeypatch.setenv("APM_HOME", str(tmp_path / "host-home" / ".apm"))


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "--quiet")
    return root


def _write(root: Path, relative: str, text: str = "x\n") -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _lock_text(*targets: str) -> str:
    lock = LockFile()
    records = {}
    for target in targets:
        locator = DeploymentLocator(
            kind=LocatorKind.PROJECT_RELATIVE,
            target=target,
            value=f".{target}/rules/a.md",
            runtime=None,
            scope="project",
        )
        records[locator.key] = DeploymentRecord(
            locator=locator, owners=("pkg",), active_owner="pkg", content_hash=None
        )
    lock.deployment_ledger = DeploymentLedger(records=records)
    return lock.to_yaml()


def _commit(root: Path, *relatives: str) -> None:
    _git(root, "add", "--", *relatives)
    _git(root, "commit", "--quiet", "-m", "c")


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(root).parts
    }


def _assert_tree_unchanged(root: Path, before: dict[str, str]) -> None:
    assert _tree(root) == before


def test_outside_git_keeps_todays_behaviour(tmp_path: Path) -> None:
    project = tmp_path / "plain"
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _write(project, ".claude/settings.json")
    before = _tree(project)

    inputs = gather_team_inputs(project)

    assert inputs == (None, None)
    assert infer_team_set(*inputs) is None
    _assert_tree_unchanged(project, before)


def test_an_uncommitted_lock_keeps_its_harnesses_on_the_team(tmp_path: Path) -> None:
    """INT on #6616 (7778116911, T13): the lock APM wrote stands in for the committed
    one until one is committed, so a gitignored lock's rows are never demoted."""
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _write(project, "README.md")
    _commit(project, "README.md")
    before = _tree(project)

    inferred = infer_team_set(*gather_team_inputs(project))

    assert inferred == InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK)
    _assert_tree_unchanged(project, before)


def test_a_tracked_marker_without_any_lock_is_the_team(tmp_path: Path) -> None:
    """INT on #6616: with no lock anywhere the lock part is empty, so the team is the
    harness folders git tracks."""
    project = _repo(tmp_path / "repo")
    _write(project, ".claude/settings.json")
    _commit(project, ".claude/settings.json")
    before = _tree(project)

    lock_records, markers = gather_team_inputs(project)
    inferred = infer_team_set(lock_records, markers)

    assert lock_records == {}
    assert inferred == InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK_AND_MARKERS)
    _assert_tree_unchanged(project, before)


def test_an_untracked_marker_without_any_lock_is_personal(tmp_path: Path) -> None:
    """INT on #6616: no lock and an untracked .claude/: the team is empty and claude
    comes in as personal through detection."""
    from apm_cli.core.target_detection import split_declared_targets
    from apm_cli.install.harness_overlay import detected_choice, personal_targets

    project = _repo(tmp_path / "repo")
    _write(project, "README.md")
    _commit(project, "README.md")
    _write(project, ".claude/settings.json")
    before = _tree(project)

    inferred = infer_team_set(*gather_team_inputs(project))
    split = split_declared_targets(None, None, inferred)

    assert inferred == InferredTeam(frozenset(), INFERRED_FROM_LOCK)
    assert split.mode == "inferred"
    assert personal_targets(
        split, detected_choice(project, env={}, home=tmp_path / "host-home")
    ).harnesses == ("claude",)
    _assert_tree_unchanged(project, before)


def test_an_unborn_head_with_a_staged_marker_is_the_team(tmp_path: Path) -> None:
    """INT on #6616: before the first commit HEAD holds nothing, so the lock part is
    empty and the harness folder git tracks (staged) is the team."""
    project = _repo(tmp_path / "repo")
    _write(project, ".claude/settings.json")
    _git(project, "add", "--", ".claude/settings.json")
    before = _tree(project)

    inferred = infer_team_set(*gather_team_inputs(project))

    assert inferred == InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK_AND_MARKERS)
    _assert_tree_unchanged(project, before)


def test_an_unreadable_committed_lock_never_falls_back_to_the_working_tree(
    tmp_path: Path,
) -> None:
    """QL (1) on #6616: HEAD's lock always wins; an unreadable one makes the team
    unknown even when the working-tree lock reads fine."""
    from apm_cli.core.team_inputs import TeamInputsUnknown

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", "lockfile_version: [unclosed\n")
    _commit(project, "apm.lock.yaml")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    before = _tree(project)

    with pytest.raises(TeamInputsUnknown, match=r"committed apm\.lock\.yaml cannot be read"):
        gather_team_inputs(project)
    _assert_tree_unchanged(project, before)


def test_an_unreadable_uncommitted_lock_makes_the_team_unknown(tmp_path: Path) -> None:
    """QL (1) on #6616: with no lock in HEAD, an unreadable working-tree lock never
    reads as "no lock": the team is unknown."""
    from apm_cli.core.team_inputs import TeamInputsUnknown

    project = _repo(tmp_path / "repo")
    _write(project, "README.md")
    _commit(project, "README.md")
    _write(project, "apm.lock.yaml", "lockfile_version: [unclosed\n")
    before = _tree(project)

    with pytest.raises(TeamInputsUnknown, match=r"apm\.lock\.yaml cannot be read"):
        gather_team_inputs(project)
    _assert_tree_unchanged(project, before)


def test_only_the_committed_lock_names_the_team(tmp_path: Path) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("copilot"))
    _commit(project, "apm.lock.yaml")
    # This developer's own uncommitted install added a personal harness row.
    _write(project, "apm.lock.yaml", _lock_text("copilot", "cursor"))
    before = _tree(project)

    inferred = infer_team_set(*gather_team_inputs(project))

    assert inferred == InferredTeam(frozenset({"copilot"}), INFERRED_FROM_LOCK)
    _assert_tree_unchanged(project, before)


def test_tracked_markers_join_and_untracked_or_home_folders_stay_personal(
    tmp_path: Path,
) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text())
    _write(project, ".claude/settings.json")
    _write(project, "GEMINI.md")
    _commit(project, "apm.lock.yaml", ".claude/settings.json", "GEMINI.md")
    _write(project, ".cursor/rules/mine.mdc")
    _write(tmp_path / "host-home", ".cursor/rules/global.mdc")
    before = _tree(project)

    lock_records, markers = gather_team_inputs(project)
    inferred = infer_team_set(lock_records, markers)

    assert lock_records == {}
    assert inferred == InferredTeam(frozenset({"claude", "gemini"}), INFERRED_FROM_LOCK_AND_MARKERS)
    _assert_tree_unchanged(project, before)


def test_an_unreadable_committed_lock_makes_the_team_unknown(tmp_path: Path) -> None:
    """QL condition (2) on #6616: a committed lock this APM cannot read never reads as
    "no lock" (which would guess the team from markers alone): the team is unknown."""
    from apm_cli.core.team_inputs import TeamInputsUnknown

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", "lockfile_version: [unclosed\n")
    _commit(project, "apm.lock.yaml")
    before = _tree(project)

    with pytest.raises(TeamInputsUnknown, match=r"committed apm\.lock\.yaml cannot be read"):
        gather_team_inputs(project)
    _assert_tree_unchanged(project, before)


def test_git_that_cannot_run_in_a_checkout_makes_the_team_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL condition (2): a checkout (a .git is there) where git cannot run is not
    "outside git": the team is unknown, never guessed."""
    from apm_cli.core.team_inputs import TeamInputsUnknown

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")

    def no_git() -> str:
        raise FileNotFoundError("git")

    monkeypatch.setattr("apm_cli.utils.git_env.get_git_executable", no_git)

    with pytest.raises(TeamInputsUnknown, match="git could not run"):
        gather_team_inputs(project)


def test_an_unknown_team_withholds_personal_output_and_says_why_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """QL condition (2): with the team unknown the split is legacy (no personal
    harness, so no personal file is written), and one [!] line names why."""
    from apm_cli.install.team_split import manifest_split
    from apm_cli.models.apm_package import APMPackage

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", "lockfile_version: [unclosed\n")
    _write(project, "apm.yml", "name: team\nversion: 1.0.0\n")
    _commit(project, "apm.lock.yaml", "apm.yml")
    manifest = APMPackage.from_apm_yml(project / "apm.yml")
    capsys.readouterr()

    first = manifest_split(project, manifest, ["cursor"])
    second = manifest_split(project, manifest, ["cursor"])

    out = capsys.readouterr()
    said = [line for line in (out.out + out.err).splitlines() if "[!]" in line]
    assert first.mode == "legacy" and second.mode == "legacy"
    assert len(said) == 1 and "team" in said[0] and "cannot be read" in said[0], said


def test_the_notice_is_one_line_once_per_clone_outside_the_project(tmp_path: Path) -> None:
    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    before = _tree(project)
    inferred = infer_team_set(*gather_team_inputs(project))
    assert inferred is not None

    first = inferred_team_notice(project, inferred)
    second = inferred_team_notice(project, inferred)

    assert first is not None
    assert "\n" not in first
    assert first.isascii()
    assert "claude" in first
    assert "apm targets add" in first
    assert second is None
    assert (project / ".git" / "apm" / "notices.json").is_file()
    _assert_tree_unchanged(project, before)


def test_a_new_clone_gets_its_own_notice(tmp_path: Path) -> None:
    origin = _repo(tmp_path / "origin")
    _write(origin, "apm.lock.yaml", _lock_text("claude"))
    _commit(origin, "apm.lock.yaml")
    inferred = infer_team_set(*gather_team_inputs(origin))
    assert inferred is not None
    assert inferred_team_notice(origin, inferred) is not None
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "--quiet", str(origin), str(clone)], check=True)
    before = _tree(clone)

    notice = inferred_team_notice(clone, inferred)

    assert notice is not None
    assert inferred_team_notice(clone, inferred) is None
    _assert_tree_unchanged(clone, before)


def test_no_notice_without_an_inferred_team(tmp_path: Path) -> None:
    project = tmp_path / "plain"
    _write(project, "README.md")
    before = _tree(project)

    notice = inferred_team_notice(project, None)

    assert notice is None
    _assert_tree_unchanged(project, before)


_SITES = (
    "unserved_personal",
    "personal_replay_refusal",
    "unstated_receipt",
    "refuse_out_of_team_target",
    "kept_promoted_records",
)


@pytest.mark.parametrize("site", _SITES)
def test_every_manifest_only_split_sees_installs_inferred_team(tmp_path: Path, site: str) -> None:
    """QL condition (3) on #6616: with apm.yml targets: absent, each of the five call
    sites #6608 added decides against install's inferred team (claude), never the
    legacy no-team mode: the saved cursor is personal, the receipted codex is a
    harness a full run retires, a promoted claude file is the team's. The probes
    write nothing (the per-clone state is byte-identical)."""
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.install import overlay_withhold, team_lock
    from apm_cli.install.harness_overlay import save_choice
    from apm_cli.install.mcp.command import refuse_out_of_team_target
    from apm_cli.install.overlay_state import (
        ReceiptEntry,
        file_digest,
        save_receipt,
        state_path,
    )
    from apm_cli.install.team_split import team_split
    from apm_cli.models.apm_package import APMPackage

    project = _repo(tmp_path / "repo")
    _write(project, "apm.yml", "name: team\nversion: 1.0.0\n")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _write(project, ".claude/settings.json")
    _commit(project, "apm.yml", "apm.lock.yaml", ".claude/settings.json")
    save_choice(project, ["cursor"])
    _write(project, ".codex/AGENTS.md", "mine\n")
    _write(project, ".claude/rules/a.md", "edited\n")
    save_receipt(
        project,
        {
            path: ReceiptEntry(harness, file_digest(project / path))
            for path, harness in ((".codex/AGENTS.md", "codex"), (".claude/rules/a.md", "claude"))
        },
    )
    manifest = APMPackage.from_apm_yml(project / "apm.yml")
    ctx = SimpleNamespace(
        project_root=project,
        apm_package=manifest,
        target_override=None,
        target_decision=None,
        scope=InstallScope.PROJECT,
        promoted_kept=(".claude/rules/a.md",),
        promoted_claims={".claude/rules/a.md": ("pkg", "sha256:" + "0" * 64)},
    )
    install = SimpleNamespace(**vars(ctx))
    assert team_split(install).mode == "inferred"
    assert install.inferred_team.team == frozenset({"claude"})
    # The clone already printed its team line (a full run did): the replay check is next.
    assert inferred_team_notice(project, install.inferred_team) is not None
    state = state_path(project)
    assert state is not None
    state_before = state.read_bytes()

    if site == "unserved_personal":
        assert overlay_withhold.unserved_personal(project, manifest) == ["cursor"]
    elif site == "personal_replay_refusal":
        refusal = overlay_withhold.personal_replay_refusal(
            project, manifest, policy_constrains=False, probe_home=False
        )
        assert refusal == "personal harness set changed"
    elif site == "unstated_receipt":
        assert overlay_withhold.unstated_receipt(project, manifest) == {"codex"}
    elif site == "refuse_out_of_team_target":
        # Inferred mode refuses no --target (only a declared team does), as install.
        assert (
            refuse_out_of_team_target(project / "apm.yml", ["cursor"], InstallScope.PROJECT) is None
        )
    else:
        added = team_lock._kept_promoted_records(ctx, {})
        assert [record.locator.target for record in added.values()] == ["claude"], added

    assert state.read_bytes() == state_before


def test_the_service_stage_splits_against_the_lock_inferred_team(tmp_path: Path) -> None:
    """#6616 (Copilot service_integration:100, T8): the MCP/LSP stage runs on the command
    context, which carries no package or run split; a --target outside the lock-inferred
    team stays outside, so its service config never enters the team lock."""
    from types import SimpleNamespace

    from apm_cli.install.overlay_services import team_service_decision
    from apm_cli.install.team_split import split_against_team
    from apm_cli.models.apm_package import APMPackage

    project = _repo(tmp_path / "repo")
    _write(project, "apm.yml", "name: team\nversion: 1.0.0\n")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.yml", "apm.lock.yaml")
    package = APMPackage.from_apm_yml(project / "apm.yml")
    command_ctx = SimpleNamespace(project_root=project, scope=None)
    before = _tree(project)

    split = split_against_team(command_ctx, package, ["cursor"])
    decision = team_service_decision(
        command_ctx, EffectiveTargetDecision(["cursor"], FLAG_TARGET_SOURCE), package
    )

    assert (split.mode, split.outside) == ("inferred", ("cursor",))
    assert "cursor" not in set(decision.canonical_targets or ())
    _assert_tree_unchanged(project, before)


def test_a_committed_lock_git_cannot_show_makes_the_team_unknown(tmp_path: Path) -> None:
    """#6616 (Copilot team_inputs:72): HEAD names a lock whose object is gone; that is
    not "no committed lock", so the working-tree lock never stands in: unknown."""
    from apm_cli.core.team_inputs import TeamInputsUnknown

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    blob = subprocess.run(
        ["git", "-C", str(project), "rev-parse", "HEAD:apm.lock.yaml"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (project / ".git" / "objects" / blob[:2] / blob[2:]).unlink()  # a corrupt object store
    before = _tree(project)

    with pytest.raises(TeamInputsUnknown, match=r"committed apm\.lock\.yaml cannot be read"):
        gather_team_inputs(project)
    _assert_tree_unchanged(project, before)


def test_the_verdict_key_follows_the_git_state_team_inference_reads(tmp_path: Path) -> None:
    """#6616 Copilot verdict_record:742 (QL I): inference reads the index (tracked markers)
    and the lock at HEAD, so the replay key carries both: staging a marker or committing
    changes it, an untouched clone keeps it, and no git process runs to compute it."""
    from apm_cli.install.verdict_inputs import team_git_inputs

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    first = team_git_inputs(project)
    again = team_git_inputs(project)
    _write(project, ".cursor/rules/r.mdc")
    _git(project, "add", "--", ".cursor/rules/r.mdc")
    staged = team_git_inputs(project)
    _git(project, "commit", "--quiet", "-m", "team adopts cursor")

    committed = team_git_inputs(project)

    assert first == again
    assert staged != first
    assert committed not in (first, staged)
    assert (project / ".git" / "index").exists()


def test_the_verdict_git_key_costs_one_index_stat_and_runs_no_git(
    tmp_path: Path, monkeypatch
) -> None:
    """#6616 (QL I cost): one stat of the index, HEAD plus one ref read, no subprocess."""
    import subprocess as sp

    from apm_cli.install.verdict_inputs import team_git_inputs

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    index = os.fspath(project / ".git" / "index")
    stats: list[str] = []
    real_stat = os.stat

    def counted_stat(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == index:
            stats.append(index)
        return real_stat(path, *args, **kwargs)

    def no_git(*args, **kwargs):
        raise AssertionError(f"git spawned: {args}")

    monkeypatch.setattr(os, "stat", counted_stat)
    monkeypatch.setattr(sp, "run", no_git)
    monkeypatch.setattr(sp, "Popen", no_git)

    key = team_git_inputs(project)

    monkeypatch.undo()
    assert stats == [index]
    head = subprocess.run(
        ["git", "-C", str(project), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert key.split(b"|")[1] == head.encode()
    assert (project / ".git" / "index").exists()


@pytest.mark.parametrize("head", ["packed-ref", "detached"])
def test_the_verdict_git_key_reads_a_packed_or_detached_head_without_git(
    tmp_path: Path, head: str
) -> None:
    """#6616 (QL I): HEAD resolves from .git alone whether its ref is packed (no loose
    ref file) or HEAD is detached (a bare commit id), so the key still names the commit."""
    from apm_cli.install.verdict_inputs import team_git_inputs

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    commit = subprocess.run(
        ["git", "-C", str(project), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    if head == "packed-ref":
        _git(project, "pack-refs", "--all", "--prune")
    else:
        _git(project, "checkout", "--quiet", "--detach")

    key = team_git_inputs(project)

    assert key.split(b"|")[1] == commit.encode()
    loose = [p for p in (project / ".git" / "refs" / "heads").rglob("*") if p.is_file()]
    assert (
        (loose == [])
        if head == "packed-ref"
        else (project / ".git" / "HEAD").read_text(encoding="utf-8").strip() == commit
    )


def test_the_verdict_git_key_follows_a_symbolic_branch_ref(tmp_path: Path) -> None:
    """#6616 (Copilot verdict_inputs:277): HEAD -> an alias branch -> the real branch.
    Moving the real branch without touching the index changes the key, so a replay
    never stands in for a run against another committed team lock."""
    from apm_cli.install.verdict_inputs import team_git_inputs

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")

    def out(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
            capture_output=True,
            text=True,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    branch = out("symbolic-ref", "HEAD")
    _git(project, "symbolic-ref", "refs/heads/alias", branch)
    _git(project, "symbolic-ref", "HEAD", "refs/heads/alias")
    before = team_git_inputs(project)
    moved = out("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "moved")
    _git(project, "update-ref", "--no-deref", branch, moved)

    after = team_git_inputs(project)

    assert (project / ".git" / "HEAD").read_text(
        encoding="utf-8"
    ).strip() == "ref: refs/heads/alias"
    assert after != before
    assert after.split(b"|")[1] == moved.encode()


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_a_symlinked_loose_branch_ref_never_keys_a_replay_from_packed_refs(
    tmp_path: Path,
) -> None:
    """#6616 (Copilot verdict_inputs:280): a loose branch ref that is a link is refused,
    and that refusal must not fall back to packed-refs, which still names the commit
    before the team's new lock. Committing through the link leaves the index alone, so
    a key read from packed-refs would not change and a replay would serve the old team.
    Only an absent loose ref reads packed-refs; any other failure declines the replay."""
    from apm_cli.install.verdict_inputs import team_git_inputs

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")

    def out(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
            capture_output=True,
            text=True,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    branch = out("symbolic-ref", "HEAD")
    old = out("rev-parse", "HEAD")
    _git(project, "pack-refs", "--all", "--prune")
    _write(project, "apm.lock.yaml", _lock_text("cursor"))
    _git(project, "add", "--", "apm.lock.yaml")
    new = out("commit-tree", out("write-tree"), "-p", old, "-m", "the team adopts cursor")
    loose = project / ".git" / branch
    target = loose.parent / "linked-target"
    target.write_text(old + "\n", encoding="ascii")
    loose.symlink_to(target.name)
    target.write_text(new + "\n", encoding="ascii")  # a commit through the link

    with pytest.raises(OSError):
        team_git_inputs(project)  # the replay declines: never the stale packed commit
    assert loose.is_symlink() and loose.read_text(encoding="ascii").strip() == new
    assert f"{old} {branch}" in (project / ".git" / "packed-refs").read_text(encoding="ascii")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX-only")
def test_a_fifo_at_packed_refs_never_blocks_the_verdict_git_key(tmp_path: Path) -> None:
    """#6616 (Copilot verdict_inputs:299): a FIFO where git keeps packed-refs is no
    regular file. The replay key reads none of it (a missed replay, never a hit) and
    never blocks the install on an open read."""
    import threading

    from apm_cli.install.verdict_inputs import team_git_inputs

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    _git(project, "pack-refs", "--all", "--prune")
    fifo = project / ".git" / "packed-refs"
    fifo.unlink()
    os.mkfifo(fifo)
    results: list[bytes] = []
    worker = threading.Thread(target=lambda: results.append(team_git_inputs(project)), daemon=True)
    worker.start()
    worker.join(timeout=5)
    blocked = worker.is_alive()
    if blocked:  # release the blocked reader so the run can end
        with open(fifo, "w", encoding="utf-8"):
            pass
        worker.join(timeout=5)

    assert not blocked, "the verdict git key blocked on a FIFO packed-refs"
    assert len(results) == 1 and results[0].split(b"|")[1] == b""
    assert fifo.exists() and not fifo.is_file()


@pytest.mark.parametrize("head", ["dotdot", "absolute", "linked-ref"])
def test_the_verdict_git_key_never_reads_outside_the_git_dir(tmp_path: Path, head: str) -> None:
    """#6616 (QL I hardening): HEAD naming a ref that leaves the git dir (``..``, an
    absolute path, or a loose ref linked outside it) is never read: the key carries no
    outside bytes, so the replay misses and the full run decides."""
    from apm_cli.install.verdict_inputs import team_git_inputs

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    outside = tmp_path / "outside"
    outside.write_text("outside-bytes\n", encoding="utf-8")
    git = project / ".git"
    if head == "dotdot":
        (git / "HEAD").write_text("ref: ../../outside\n", encoding="utf-8")
    elif head == "absolute":
        (git / "HEAD").write_text(f"ref: {outside}\n", encoding="utf-8")
    else:
        if os.name == "nt":
            pytest.skip("symlinks need privileges on Windows")
        (git / "refs" / "heads" / "evil").symlink_to(outside)
        (git / "HEAD").write_text("ref: refs/heads/evil\n", encoding="utf-8")

    if head == "linked-ref":  # a refused loose ref declines the replay outright (#6616)
        with pytest.raises(OSError, match="outside the git dir"):
            team_git_inputs(project)
        assert outside.read_text(encoding="utf-8") == "outside-bytes\n"
        return

    key = team_git_inputs(project)

    assert b"outside-bytes" not in key
    assert outside.read_text(encoding="utf-8") == "outside-bytes\n"


@pytest.mark.parametrize("widened", [False, True], ids=["settled", "team-widened"])
def test_a_personal_aware_target_line_settles_the_verdict_record(
    tmp_path: Path, monkeypatch, widened: bool
) -> None:
    """#6616 parity[subdirectory] (QL, probe #6893): the record writer's A1 check compares
    the run's announced line with the line a replay announces now, through the same owner
    (fast_output.announced_line). A run naming a personal harness therefore settles and
    gets its record, so the next install can be a no-op. Negative control: the team set
    widening during the install (here, the lock gaining a harness) still declines it."""
    from types import SimpleNamespace

    from apm_cli.install.fast_output import install_targets
    from apm_cli.install.harness_overlay import SOURCE_SAVED, save_choice, selection_line
    from apm_cli.install.team_split import manifest_split
    from apm_cli.install.verdict_write import _targets_settled
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.models.apm_package import APMPackage

    for name in CI_ENV_VARS:  # a replay announces the overlay line only outside CI
        monkeypatch.delenv(name, raising=False)
    project = _repo(tmp_path / "repo")
    _write(project, "apm.yml", "name: p\nversion: 1.0.0\n")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.yml", "apm.lock.yaml")
    save_choice(project, ["cursor"])
    manifest = APMPackage.from_apm_yml(project / "apm.yml")
    split = manifest_split(project, manifest)
    run = SimpleNamespace(
        target_split=split, personal_targets=("cursor",), personal_source=SOURCE_SAVED
    )
    announced = selection_line(install_targets(project, manifest), run)
    assert "cursor yours" in announced, announced
    if widened:
        _write(project, "apm.lock.yaml", _lock_text("claude", "copilot"))
        _commit(project, "apm.lock.yaml")
    monkeypatch.chdir(project)

    settled = _targets_settled(announced)

    assert settled is not widened
    assert (project / "apm.lock.yaml").exists()


def test_a_structurally_malformed_committed_lock_makes_the_team_unknown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6616 (Copilot team_inputs:105): a committed lock that parses as YAML but not as a
    lock (a dependency row without repo_url) is unknown, never an aborted install, even
    after the working-tree lock is repaired: the split falls back to legacy and says why."""
    from apm_cli.core.team_inputs import TeamInputsUnknown
    from apm_cli.install.team_split import manifest_split
    from apm_cli.models.apm_package import APMPackage

    project = _repo(tmp_path / "repo")
    _write(project, "apm.yml", "name: team\nversion: 1.0.0\n")
    _write(project, "apm.lock.yaml", "lockfile_version: '1'\ndependencies:\n- {}\n")
    _commit(project, "apm.yml", "apm.lock.yaml")
    _write(project, "apm.lock.yaml", _lock_text("claude"))  # repaired, not yet committed
    manifest = APMPackage.from_apm_yml(project / "apm.yml")
    before = _tree(project)
    capsys.readouterr()

    with pytest.raises(TeamInputsUnknown, match=r"committed apm\.lock\.yaml cannot be read"):
        gather_team_inputs(project)
    split = manifest_split(project, manifest, ["cursor"])

    out = capsys.readouterr()
    said = [line for line in (out.out + out.err).splitlines() if "[!]" in line]
    assert split.mode == "legacy"
    assert len(said) == 1 and "cannot be read" in said[0], said
    _assert_tree_unchanged(project, before)


def _linked_git_project(tmp_path: Path) -> tuple[Path, InferredTeam]:
    real = _repo(tmp_path / "real")
    _write(real, "apm.lock.yaml", _lock_text("claude"))
    _commit(real, "apm.lock.yaml")
    inferred = infer_team_set(*gather_team_inputs(real))
    assert inferred is not None
    project = tmp_path / "project"
    project.mkdir()
    try:
        os.symlink(real / ".git", project / ".git", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable on this host")
    return project, inferred


def test_a_linked_git_marker_withholds_the_notice_and_never_raises(tmp_path: Path) -> None:
    """#6616 (Copilot team_inputs:213/:189): a .git that is a link is refused by checkout
    discovery (ProfileError); an informational line is withheld, never an aborted install."""
    from apm_cli.core.team_inputs import team_notice_pending, uncommitted_harness_hint

    project, inferred = _linked_git_project(tmp_path)
    _write(project, ".cursor/rules/a.md")
    before = _tree(project)

    notice = inferred_team_notice(project, inferred)
    hint = uncommitted_harness_hint(project, inferred)
    pending = team_notice_pending(project)

    assert (notice, hint, pending) == (None, None, False)
    assert not (tmp_path / "real" / ".git" / "apm" / "notices.json").exists()
    _assert_tree_unchanged(project, before)


def test_each_project_in_one_checkout_gets_its_own_first_notice(tmp_path: Path) -> None:
    """#6616 (Copilot team_inputs:220): the projects of a monorepo share the clone's
    notices file; each project claims its own line, identical teams included, and the
    pending check reads that project's claim."""
    from apm_cli.core.team_inputs import team_notice_pending

    repo = _repo(tmp_path / "repo")
    for name in ("a", "b"):
        _write(repo, f"{name}/apm.lock.yaml", _lock_text("claude"))
    _commit(repo, "a/apm.lock.yaml", "b/apm.lock.yaml")
    first, second = repo / "a", repo / "b"
    inferred = infer_team_set(*gather_team_inputs(first))
    assert inferred is not None and inferred == infer_team_set(*gather_team_inputs(second))
    before = _tree(repo)

    claimed_first = inferred_team_notice(first, inferred)
    pending_second = team_notice_pending(second)
    claimed_second = inferred_team_notice(second, inferred)

    assert claimed_first is not None and claimed_second is not None
    assert pending_second is True
    assert (team_notice_pending(first), team_notice_pending(second)) == (False, False)
    assert inferred_team_notice(first, inferred) is None
    assert inferred_team_notice(second, inferred) is None
    _assert_tree_unchanged(repo, before)


@pytest.mark.parametrize(
    ("source", "expected"),
    [(FLAG_TARGET_SOURCE, ["cursor"]), ("apm config target", ["claude"])],
    ids=["target-flag-selects-the-team", "saved-config-gives-way-to-the-team"],
)
def test_a_new_projects_target_flag_selects_the_service_team_too(
    tmp_path: Path, source: str, expected: list[str]
) -> None:
    """#6616 (Copilot team_split:167): in a new project (no lock anywhere) a real
    --target selects the team for the package split (P01), and the MCP/LSP stage,
    whose command context carries no package, makes the same decision: Cursor's
    servers land in Cursor, never in the tracked marker's Claude. A saved config
    choice is no flag: the services keep the inferred team."""
    from types import SimpleNamespace

    from apm_cli.install.overlay_services import team_service_decision
    from apm_cli.install.team_split import manifest_split
    from apm_cli.models.apm_package import APMPackage

    project = _repo(tmp_path / "repo")
    _write(project, "apm.yml", "name: team\nversion: 1.0.0\n")
    _write(project, "CLAUDE.md")
    _commit(project, "apm.yml", "CLAUDE.md")
    package = APMPackage.from_apm_yml(project / "apm.yml")
    command_ctx = SimpleNamespace(project_root=project, scope=None)
    decision = EffectiveTargetDecision(["cursor"], source)
    before = _tree(project)

    package_split = manifest_split(project, package, ["cursor"] if decision.from_flag else None)
    service = team_service_decision(command_ctx, decision, package)

    assert sorted(service.canonical_targets or ()) == expected
    if decision.from_flag:
        assert package_split.mode != "inferred"  # the package split: the flag is the team
    _assert_tree_unchanged(project, before)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX-only")
def test_a_fifo_notices_file_never_blocks_the_notice_or_its_check(tmp_path: Path) -> None:
    """#6616 (Copilot team_inputs:196/231): a FIFO where the clone's notices file belongs
    is no regular file. The pending check and the claim refuse it at once (the notice
    is withheld), never block the replay check or the install on an open read."""
    import threading

    from apm_cli.core.team_inputs import team_notice_pending

    project = _repo(tmp_path / "repo")
    _write(project, "apm.lock.yaml", _lock_text("claude"))
    _commit(project, "apm.lock.yaml")
    inferred = infer_team_set(*gather_team_inputs(project))
    assert inferred is not None
    fifo = project / ".git" / "apm" / "notices.json"
    fifo.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(fifo)
    results: list[object] = []

    def ask() -> None:
        results.append(team_notice_pending(project))
        results.append(inferred_team_notice(project, inferred))

    worker = threading.Thread(target=ask, daemon=True)
    worker.start()
    worker.join(timeout=5)
    blocked = worker.is_alive()
    if blocked:  # release the blocked reader so the run can end
        with open(fifo, "w", encoding="utf-8"):
            pass
        worker.join(timeout=5)

    assert not blocked, "a read blocked on the FIFO notices file"
    assert results == [False, None]
    assert fifo.exists() and not fifo.is_file()


class _Lines:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, line: str) -> None:
        self.lines.append(line)


def _announcing(tmp_path: Path, notice: str):
    """A clone whose install names *notice* (the inferred team set, or an uncommitted
    harness folder of a new project), and that install's context."""
    from types import SimpleNamespace

    project = _repo(tmp_path / "repo")
    if notice == "team-set":
        _write(project, "apm.lock.yaml", _lock_text("claude"))
        _commit(project, "apm.lock.yaml")
    else:  # no lock anywhere: a committed team marker beside an uncommitted harness
        _write(project, ".claude/rules/team.md")
        _commit(project, ".claude/rules/team.md")
        _write(project, ".cursor/rules/mine.mdc")
    inferred = infer_team_set(*gather_team_inputs(project))
    assert inferred is not None
    ctx = SimpleNamespace(
        project_root=project,
        inferred_team=inferred,
        logger=_Lines(),
        dry_run=False,
        lockfile_only=False,
        personal_publish=[],
    )
    return project, ctx


_TEAM_LINE = "Team harnesses inferred from "


def _where(monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    """A developer machine (every CI variable cleared) or a CI run (CI=true)."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in CI_ENV_VARS:  # from the CI predicate's owner, never a copy
        monkeypatch.delenv(name, raising=False)
    if where == "ci":
        monkeypatch.setenv("CI", "true")


def _team_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith(_TEAM_LINE)]


@pytest.mark.parametrize("where", ["dev", "ci"])
@pytest.mark.parametrize("notice", ["team-set", "uncommitted-harness"])
def test_a_refused_install_names_its_notice_but_claims_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notice: str, where: str
) -> None:
    """Law C (#6980): the install names its [i] line before the policy gate, but the
    clone's claim, and the .git/apm folder holding it, persist only once it commits; a
    refused install leaves no .git/apm at all, so the next run names the line again.
    CI pair (#7008): CI prints no inferred-team line and claims nothing either."""
    from apm_cli.install.frozen_withdrawal import held_until_released
    from apm_cli.install.harness_overlay import publish_personal
    from apm_cli.install.team_split import announce_inferred_team

    project, ctx = _announcing(tmp_path, notice)
    _where(monkeypatch, where)

    with pytest.raises(RuntimeError, match="refused"), held_until_released():
        announce_inferred_team(ctx)
        publish_personal(ctx)  # post_deps_local publishes the run's personal state
        raise RuntimeError("refused by policy")  # check_before_release

    if where == "dev":
        assert _team_lines(ctx.logger.lines), ctx.logger.lines
    else:
        assert _team_lines(ctx.logger.lines) == [], ctx.logger.lines
    assert not (project / ".git" / "apm").exists()


@pytest.mark.parametrize("where", ["dev", "ci"])
@pytest.mark.parametrize("notice", ["team-set", "uncommitted-harness"])
def test_an_install_that_commits_claims_its_notice_exactly_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, notice: str, where: str
) -> None:
    """Law C (#6980): the line is claimed once the install commits, and only once.
    CI pair (#7008): CI shows no inferred-team line, so it claims nothing."""
    from types import SimpleNamespace

    from apm_cli.install.harness_overlay import publish_personal
    from apm_cli.install.team_split import announce_inferred_team

    project, ctx = _announcing(tmp_path, notice)
    _where(monkeypatch, where)

    announce_inferred_team(ctx)
    assert not (project / ".git" / "apm").exists()  # nothing before the commit
    publish_personal(ctx)  # the install commits
    again = SimpleNamespace(**{**vars(ctx), "logger": _Lines(), "personal_publish": []})
    announce_inferred_team(again)

    claimed = (project / ".git" / "apm" / "notices.json").is_file()
    if where == "dev":
        assert _team_lines(ctx.logger.lines), ctx.logger.lines
        assert claimed
        assert again.logger.lines == []
    else:
        assert _team_lines(ctx.logger.lines + again.logger.lines) == [], ctx.logger.lines
        assert not claimed, "CI showed no inferred-team line, so it claims nothing"
