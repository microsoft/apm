"""The team world and its oracles: API smoke plus one negative control per oracle (Refs #5955).

No APM command runs here: the world is plain git plus isolated homes, and
each oracle is shown both passing on a sound state and failing on a broken one.
"""

from __future__ import annotations

import os
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import TeamWorld, harness_home_dir
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5", "P-INV-I7")]


def _result(stdout: str = "", stderr: str = "") -> CommandResult:
    return CommandResult(
        command=("apm", "install"), cwd=Path("."), returncode=0, stdout=stdout, stderr=stderr
    )


def test_developers_share_one_remote_with_their_own_homes(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write("README.md", "team\n")
    ana.commit_push("init")
    bob = world.dev("bob", harness=("cursor", "copilot"))
    bob.write("notes.txt", "bob\n")
    bob.commit_push("bob notes")
    ana.pull()
    ci = world.ci()

    assert (bob.project / "README.md").read_text(encoding="utf-8") == "team\n"
    assert (ana.project / "notes.txt").read_text(encoding="utf-8") == "bob\n"
    assert (ci.project / "notes.txt").is_file()
    assert (ana.home / harness_home_dir("claude")).is_dir()
    assert not (bob.home / harness_home_dir("claude")).exists()
    assert (bob.home / harness_home_dir("cursor")).is_dir()
    assert (bob.home / harness_home_dir("copilot")).is_dir()
    assert ana.env["HOME"] != bob.env["HOME"] != ci.env["HOME"]
    assert ci.env["CI"] == "true" and "CI" not in ana.env
    assert "CLAUDE_CONFIG_DIR" in ana.env and "CLAUDE_CONFIG_DIR" not in bob.env
    assert not list(ci.home.iterdir()) or [p.name for p in ci.home.iterdir()] == [".apm"]
    assert world.lock_bytes(ana) is None
    assert bob.snapshot()["README.md"] == ana.snapshot()["README.md"]


def test_team_lock_stable_negative_control() -> None:
    oracles.team_lock_stable(b"lock", b"lock", who="bob", args="install")
    with pytest.raises(AssertionError, match=r"lock\.team_stable:\n  bob changed apm\.lock\.yaml"):
        oracles.team_lock_stable(b"lock", b"lock2", who="bob", args="install")


def test_team_locks_agree_negative_control(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana, bob = world.dev("ana"), world.dev("bob")
    ana.write("apm.lock.yaml", "a\n")
    bob.write("apm.lock.yaml", "a\n")
    oracles.team_locks_agree([ana, bob], args="pull")
    bob.write("apm.lock.yaml", "b\n")
    with pytest.raises(AssertionError, match=r"lock\.team_stable:\n  lockfiles differ"):
        oracles.team_locks_agree([ana, bob], args="pull")


def test_no_personal_files_negative_control(tmp_path: Path) -> None:
    bob = TeamWorld(tmp_path).dev("bob", harness="cursor")
    bob.write(".claude/skills/review/SKILL.md", "team\n")
    oracles.no_personal_files(bob, ["cursor"], team=["claude"], args="install")
    bob.write(".agents/skills/review/SKILL.md", "personal copy\n")
    with pytest.raises(AssertionError, match=r"git\.no_personal_files:\n  bob: \?\? \.agents/"):
        oracles.no_personal_files(bob, ["cursor"], team=["claude"], args="install")
    # A shared folder a team target also deploys to holds team outputs.
    oracles.no_personal_files(bob, ["cursor"], team=["copilot"], args="install")
    bob.write(".cursor/rules/review.mdc", "personal\n")
    with pytest.raises(AssertionError, match=r"git\.no_personal_files:\n  bob: \?\? \.cursor/"):
        oracles.no_personal_files(bob, ["cursor"], team=["copilot"], args="install")


def test_selection_names_source_negative_control() -> None:
    named = _result(stdout="[i] Targets: claude, cursor  (source: apm.yml)")
    oracles.selection_names_source(named, ["claude", "cursor"], args="install")
    partial = _result(stdout="[i] Targets: copilot  (source: config)\nReading apm.yml")
    with pytest.raises(AssertionError, match=r"selection\.names_source:\n  harness 'pi'"):
        oracles.selection_names_source(partial, ["pi"], args="install")
    with pytest.raises(AssertionError, match=r"selection\.names_source:\n  no 'Targets"):
        oracles.selection_names_source(_result(stdout="claude from apm.yml"), [], args="install")


def test_ci_team_only_negative_control() -> None:
    before = {"apm.yml": "1"}
    oracles.ci_team_only(
        before, {**before, ".claude/skills/r/SKILL.md": "2"}, ["claude"], args="ci"
    )
    # APM's per-installation bookkeeping is not a harness write.
    bookkeeping = {".apm-local/.gitignore": "1", ".apm-local/installation": "2"}
    oracles.ci_team_only(before, {**before, **bookkeeping}, ["claude"], args="ci")
    with pytest.raises(AssertionError, match=r"ci\.team_only:\n  CI wrote \.cursor/rules/r\.mdc"):
        oracles.ci_team_only(before, {**before, ".cursor/rules/r.mdc": "2"}, ["claude"], args="ci")


def test_ci_team_only_allows_shared_root_files_a_team_target_writes() -> None:
    """.mcp.json (claude, copilot MCP) and AGENTS.md (agents/vscode compile) are team
    outputs only when a team target writes them."""
    before = {"apm.yml": "1"}
    oracles.ci_team_only(before, {**before, ".mcp.json": "2"}, ["claude"], args="ci")
    oracles.ci_team_only(
        before, {**before, ".mcp.json": "2", "AGENTS.md": "2"}, ["copilot"], args="ci"
    )
    with pytest.raises(AssertionError, match=r"ci\.team_only:\n  CI wrote \.mcp\.json"):
        oracles.ci_team_only(before, {**before, ".mcp.json": "2"}, ["cursor"], args="ci")
    with pytest.raises(AssertionError, match=r"ci\.team_only:\n  CI wrote AGENTS\.md"):
        oracles.ci_team_only(before, {**before, "AGENTS.md": "2"}, ["claude"], args="ci")


def test_no_foreign_harness_writes_negative_control() -> None:
    before: dict[str, str] = {}
    oracles.no_foreign_harness_writes(
        before,
        {".cursor/rules/r.mdc": "1", ".claude/x.md": "1"},
        own=["cursor"],
        team=["claude"],
        args="install",
    )
    with pytest.raises(
        AssertionError, match=r"team\.no_foreign_harness_writes:\n  wrote \.windsurf/"
    ):
        oracles.no_foreign_harness_writes(
            before, {".windsurf/rules/r.md": "1"}, own=["cursor"], team=["claude"], args="install"
        )
    with pytest.raises(
        AssertionError, match=r"team\.no_foreign_harness_writes:\n  wrote agent-data/"
    ):
        oracles.no_foreign_harness_writes(
            before,
            {"agent-data/workflows/r/SKILL.md": "1"},
            own=["cursor"],
            team=["claude"],
            args="install",
        )
    # A shared folder is owned only along the mapped subtree: cursor owns .agents/skills,
    # while the rest of .agents is antigravity's.
    oracles.no_foreign_harness_writes(
        before, {".agents/skills/r/SKILL.md": "1"}, own=["cursor"], team=["claude"], args="x"
    )
    for path in (".agents/hooks.json", ".agents/rules/r.md"):
        with pytest.raises(
            AssertionError, match=rf"team\.no_foreign_harness_writes:\n  wrote {re.escape(path)}"
        ):
            oracles.no_foreign_harness_writes(
                before, {path: "1"}, own=["cursor"], team=["claude"], args="install"
            )


def test_no_cross_dev_deletes_negative_control(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write("shared.md", "team\n")
    ana.commit_push("shared")
    bob = world.dev("bob")
    oracles.no_cross_dev_deletes(bob, args="install")
    (bob.project / "shared.md").unlink()
    with pytest.raises(AssertionError, match=r"team\.no_cross_dev_deletes:\n  bob:  D shared\.md"):
        oracles.no_cross_dev_deletes(bob, args="install")


def test_harness_receives_negative_control(tmp_path: Path) -> None:
    bob = TeamWorld(tmp_path).dev("bob", harness="cursor")
    with pytest.raises(
        AssertionError, match=r"team\.harness_receives:\n  bob's cursor has no review"
    ):
        oracles.harness_receives(bob, "cursor", ["review"], args="install")
    # The reader catalog, not the deploy folder: cursor reads .claude/skills, gemini does not.
    bob.write(".claude/skills/review/SKILL.md", "skill\n")
    oracles.harness_receives(bob, "cursor", ["review"], args="install")
    with pytest.raises(AssertionError, match=r"team\.harness_receives:\n  bob's gemini has no"):
        oracles.harness_receives(bob, "gemini", ["review"], args="install")
    bob.write(".agents/skills/review/SKILL.md", "skill\n")
    oracles.harness_receives(bob, "gemini", ["review"], args="install")
    # The catalog's skill folder, not a guessed one: grok-bot reads agent-data/workflows.
    bob.write("agent-data/skills/review/SKILL.md", "unread\n")
    with pytest.raises(AssertionError, match=r"team\.harness_receives:\n  bob's grok-bot has no"):
        oracles.harness_receives(bob, "grok-bot", ["review"], args="install")
    bob.write("agent-data/workflows/review/SKILL.md", "read\n")
    oracles.harness_receives(bob, "grok-bot", ["review"], args="install")


def test_archive_team_only_negative_control(tmp_path: Path) -> None:
    sound = tmp_path / "web-1.0.0.tar.gz"
    with tarfile.open(sound, "w:gz") as bundle:
        for name in ("web-1.0.0/apm.yml", "web-1.0.0/.claude/skills/r/SKILL.md"):
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x\n", encoding="utf-8")
            bundle.add(path, arcname=name)
    entries = oracles.archive_entries(sound)
    assert entries == ["web-1.0.0/.claude/skills/r/SKILL.md", "web-1.0.0/apm.yml"]
    oracles.archive_team_only(entries, personal=["cursor"], team=["claude"], args="pack")
    leaked = tmp_path / "leaked.zip"
    with zipfile.ZipFile(leaked, "w") as bundle:
        bundle.writestr(".cursor/rules/mine.mdc", "x\n")
        bundle.writestr("web/.agents/skills/r/SKILL.md", "x\n")
    with pytest.raises(
        AssertionError,
        match=r"archive\.team_only:\n  archive holds \.cursor/rules/mine\.mdc\n"
        r"  archive holds web/\.agents/skills/r/SKILL\.md\n",
    ):
        oracles.archive_team_only(
            oracles.archive_entries(leaked), personal=["cursor"], team=["claude"], args="pack"
        )
    # A folder the team's harness also deploys to is team output, not a leak.
    oracles.archive_team_only(
        [".agents/skills/r/SKILL.md"], personal=["cursor"], team=["codex"], args="pack"
    )


def _symlink(link: Path, target: str) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target)
    except OSError as error:  # Windows without the symlink privilege
        pytest.skip(f"symlinks unavailable: {error}")


def test_archive_team_only_sees_links(tmp_path: Path) -> None:
    """Negative control: a personal output shipped as a link is still caught."""
    source = tmp_path / "src"
    rule = source / "rule.mdc"
    rule.parent.mkdir()
    rule.write_text("x\n", encoding="utf-8")
    _symlink(source / "linked.mdc", "rule.mdc")
    tarred = tmp_path / "links.tar"
    with tarfile.open(tarred, "w") as bundle:
        bundle.add(rule, arcname="web/apm.yml")
        bundle.add(source / "linked.mdc", arcname="web/.cursor/rules/linked.mdc")
        hard = tarfile.TarInfo("web/.cursor/rules/hard.mdc")
        hard.type, hard.linkname = tarfile.LNKTYPE, "web/apm.yml"
        bundle.addfile(hard)
    with pytest.raises(
        AssertionError,
        match=r"archive\.team_only:\n  archive holds web/\.cursor/rules/hard\.mdc\n"
        r"  archive holds web/\.cursor/rules/linked\.mdc\n",
    ):
        oracles.archive_team_only(
            oracles.archive_entries(tarred), personal=["cursor"], team=["claude"], args="pack"
        )
    folder = tmp_path / "bundle"
    _symlink(folder / ".cursor" / "skills" / "review", str(source))
    _symlink(folder / ".cursor" / "rules" / "gone.mdc", "missing.mdc")
    assert oracles.archive_entries(folder) == [
        ".cursor/rules/gone.mdc",
        ".cursor/skills/review",
    ]
    with pytest.raises(AssertionError, match=r"archive holds \.cursor/skills/review"):
        oracles.archive_team_only(
            oracles.archive_entries(folder), personal=["cursor"], team=["claude"], args="pack"
        )


def test_snapshot_records_links_without_following_them(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="cursor")
    ana.write("skills/review/SKILL.md", "review\n")
    before = ana.snapshot()
    _symlink(ana.project / ".cursor" / "skills" / "review", "../../skills/review")
    _symlink(ana.project / ".cursor" / "rules" / "gone.mdc", "missing.mdc")
    after = ana.snapshot()
    assert oracles.changed(before, after) == [".cursor/rules/gone.mdc", ".cursor/skills/review"]
    assert after[".cursor/skills/review"] == "symlink:../../skills/review"
    assert (ana.project / "skills/review/SKILL.md").read_bytes() == b"review\n"


def test_shared_files_untouched_negative_control() -> None:
    team = {"AGENTS.md": "a", ".mcp.json": "m", ".claude/skills/r/SKILL.md": "s"}
    oracles.shared_files_untouched(
        team, {**team, ".cursor/rules/r.mdc": "c"}, who="ben", args="install"
    )
    with pytest.raises(
        AssertionError,
        match=r"shared\.files_untouched:\n  ben rewrote AGENTS\.md\n  ben removed \.mcp\.json\n",
    ):
        after = {key: value for key, value in team.items() if key != ".mcp.json"}
        oracles.shared_files_untouched(team, {**after, "AGENTS.md": "b"}, who="ben", args="x")
    with pytest.raises(AssertionError, match=r"  ben wrote \.mcp\.json\n"):
        oracles.shared_files_untouched({}, {".mcp.json": "m"}, who="ben", args="x")


def test_committed_files_path_independent_negative_control(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write("apm.yml", "name: team\n")
    ana.commit_push("init")
    bob = world.dev("bob", harness="claude")
    oracles.committed_files_path_independent([ana, bob], args="clone")
    bob.write("apm.yml", f"name: team\nroot: {bob.project}\n")
    bob.git("commit", "--quiet", "-am", "an absolute path")
    with pytest.raises(
        AssertionError,
        match=r"team\.committed_files_path_independent:\n  apm\.yml differs between ana and bob\n"
        r"  bob: apm\.yml holds bob's checkout path ",
    ):
        oracles.committed_files_path_independent([ana, bob], args="clone")


def test_a_base_world_lends_its_packages_and_services(tmp_path: Path, lifecycle_world) -> None:
    """With base=lifecycle_world, each developer reaches the world's packages and git
    rewrites from its own HOME, and no base-home path leaks into its environment."""
    world = TeamWorld(tmp_path, base=lifecycle_world)
    ana = world.dev("ana", harness="claude")

    assert world.packages == lifecycle_world.packages and world.packages
    assert ana.env["HOME"] == str(ana.home)
    assert not [k for k, v in ana.env.items() if str(lifecycle_world.home) in v]
    inherited = Path(lifecycle_world.env["GIT_CONFIG_GLOBAL"]).read_text(encoding="utf-8")
    assert inherited in Path(ana.env["GIT_CONFIG_GLOBAL"]).read_text(encoding="utf-8")


def test_harness_root_files_follow_one_path_model(tmp_path: Path) -> None:
    """opencode.json is OpenCode's: a foreign write without it, a personal file with it."""
    before: dict[str, str] = {}
    oracles.no_foreign_harness_writes(
        before, {"opencode.json": "1"}, own=["opencode"], team=["claude"], args="install"
    )
    with pytest.raises(
        AssertionError, match=r"team\.no_foreign_harness_writes:\n  wrote opencode\.json"
    ):
        oracles.no_foreign_harness_writes(
            before, {"opencode.json": "1"}, own=["cursor"], team=["claude"], args="install"
        )
    bob = TeamWorld(tmp_path).dev("bob", harness="opencode")
    bob.write("opencode.json", "{}\n")
    with pytest.raises(
        AssertionError, match=r"git\.no_personal_files:\n  bob: \?\? opencode\.json"
    ):
        oracles.no_personal_files(bob, ["opencode"], team=["claude"], args="install")


def test_a_symlink_into_another_harness_is_a_foreign_write(tmp_path: Path) -> None:
    """The snapshot records links, not what they reach: a .windsurf/skills link to the
    team's .claude/skills (or a broken link) is a write into a foreign harness folder."""
    bob = TeamWorld(tmp_path).dev("bob", harness="cursor")
    bob.write(".claude/skills/review/SKILL.md", "team\n")
    before = bob.snapshot()
    (bob.project / ".windsurf").mkdir()
    (bob.project / ".windsurf" / "skills").symlink_to("../.claude/skills")
    (bob.project / ".windsurf" / "rules.md").symlink_to("../missing.md")
    after = bob.snapshot()

    assert after[".windsurf/skills"] == "symlink:../.claude/skills", after
    assert after[".windsurf/rules.md"] == "symlink:../missing.md", after
    with pytest.raises(
        AssertionError,
        match=r"team\.no_foreign_harness_writes:\n  wrote \.windsurf/rules\.md\n  wrote \.windsurf/skills",
    ):
        oracles.no_foreign_harness_writes(
            before, after, own=["cursor"], team=["claude"], args="install"
        )


def test_a_team_world_commit_never_starts_git_auto_maintenance(tmp_path: Path) -> None:
    """#7035: a base-less TeamWorld dev's git starts no detached auto-maintenance.

    That child creates and removes .git/objects/maintenance.lock while the Law C
    snapshot walks the project (#6961 fixed only the builder world). git's trace2
    log shows the child the commit spawns, so the cell does not depend on the race.
    """
    bob = TeamWorld(tmp_path).dev("bob")
    bob.write("README.md", "team\n")
    bob.git("add", "-A")
    trace = tmp_path / "trace2.jsonl"
    subprocess.run(
        ["git", "commit", "--quiet", "-m", "init"],
        cwd=bob.project,
        env={**bob.env, "GIT_TRACE2_EVENT": str(trace)},
        capture_output=True,
        check=True,
    )
    events = trace.read_text(encoding="utf-8").splitlines()
    spawned = [e for e in events if '"child_start"' in e and '"maintenance"' in e]

    assert spawned == [], spawned
    assert not (bob.project / ".git" / "objects" / "maintenance.lock").exists()


def test_every_isolated_environment_quiets_git_maintenance(tmp_path: Path) -> None:
    """#7035: IsolatedApmEnvironment.create is the one owner of the world's git
    maintenance keys, so every world built on it (builder, TeamWorld, GateWorld,
    scenarios) runs git with auto-maintenance off.
    Control: the same git without the environment's config reports both unset.
    The probes run outside any repository (cwd=tmp_path): a CI checkout's local
    gc.auto=0 (actions/checkout writes it) would answer them otherwise, as the
    CI-shaped control shows. GIT_CEILING_DIRECTORIES stops repository discovery
    above tmp_path, so no enclosing checkout can answer either."""
    created = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = {**created.subprocess_env(), "GIT_CEILING_DIRECTORIES": str(tmp_path.parent)}
    bare = {**env, "GIT_CONFIG_GLOBAL": os.devnull}
    checkout = tmp_path / "checkout"
    subprocess.run(("git", "init", "-q", str(checkout)), env=env, check=True)
    with (checkout / ".git" / "config").open("a", encoding="utf-8") as local:
        local.write("[gc]\n\tauto = 0\n")

    def probe(key: str, probe_env: dict[str, str], cwd: Path) -> tuple[int, str]:
        read = subprocess.run(
            ("git", "config", "--get", key),
            cwd=cwd,
            env=probe_env,
            capture_output=True,
            text=True,
            check=False,
        )
        return read.returncode, read.stdout.strip()

    outside = subprocess.run(
        ("git", "rev-parse", "--is-inside-work-tree"),
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert outside.returncode != 0, outside.stdout
    for key, wanted in (("maintenance.auto", "false"), ("gc.auto", "0")):
        assert probe(key, env, tmp_path) == (0, wanted), key
        assert probe(key, bare, tmp_path) == (1, ""), key
    # CI-shaped control: inside a checkout with a local gc.auto=0, the /dev/null
    # control no longer reads unset, so it could not prove create's keys there
    # (its .git is below the ceiling, so discovery still finds it).
    assert probe("gc.auto", bare, checkout) == (0, "0")
