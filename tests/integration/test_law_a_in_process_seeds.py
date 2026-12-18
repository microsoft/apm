"""Law A over in-process product steps no CLI world can reach (seeds 04 and 16b).

PROMISE: P-INV-I5 -- a step never removes or rewrites what its writer does not own
(tests/lifecycle/law_a.py). Each cell runs the product's own step, unpatched, on a
real clone and judges Law A around it (``law_a.guard``), so the red is the law's.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle import law_a
from tests.lifecycle.team_world import TeamWorld

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]

_PROFILE_SKILL = b"---\nname: my-notes\ndescription: Notes\n---\nNotes.\n"
_RULE = '---\napplyTo: "**"\ndescription: Team rule\n---\nWrite the failing test first.\n'


def test_forgetting_a_replaced_personal_copy_keeps_the_teams_deployment_record(
    tmp_path: Path, monkeypatch
) -> None:
    """Seed 04 (t5a): bob deployed a personal Cursor rule; ana's team adopts Cursor with
    other bytes and bob pulls. The forget step releases bob's personal claim on the
    replaced path, but never the deployment record of a path the team lock claims
    (Law A, A9). The same install re-records the team copy, so only the step shows it."""
    from apm_cli.core.receipt_orphans import release_team_replaced

    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write("packages/p/.apm/instructions/p.instructions.md", _RULE)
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
    assert first.returncode == 0, first.stdout + first.stderr
    rule = ".cursor/rules/p.mdc"
    assert (bob.project / rule).is_file(), first.stdout
    ana.write("packages/p/.apm/instructions/p.instructions.md", _RULE + "Also review.\n")
    assert ana.apm("targets", "add", "cursor").returncode == 0
    assert ana.apm("install").returncode == 0
    ana.commit_push("team adopts cursor")
    bob.pull()
    for name, value in bob.env.items():
        monkeypatch.setenv(name, value)

    law_a.guard(bob, "forget step", lambda: release_team_replaced(bob.project, [rule]))

    assert (bob.project / rule).is_file()


def test_a_record_unreadable_mid_command_keeps_the_kept_files_exclude_line(
    tmp_path: Path, monkeypatch
) -> None:
    """Seed 16b (#6938): the scan queues the warned-edit record and the forget step,
    then the record turns unreadable before they run. The kept personal file stays, so
    its exclude line must too, or the user could stage it (Law A, A8)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install import harness_overlay as overlay
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "--quiet", str(repo)], check=True)
    kept, tracked = ".cursor/rules/a.mdc", ".cursor/rules/b.mdc"
    rows = {}
    for rel in (kept, tracked):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text("mine\n", encoding="utf-8")
        rows[rel] = overlay.ReceiptEntry("cursor", overlay.file_digest(repo / rel))
    overlay.save_receipt(repo, rows)
    (repo / kept).write_text("mine, edited\n", encoding="utf-8")
    (repo / tracked).write_text("theirs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", tracked], check=True)
    lines: list[str] = []
    logger = SimpleNamespace(warning=lines.append, warning_once=lines.append)
    ctx = SimpleNamespace(project_root=repo, logger=logger)
    state = repo / ".git" / "apm" / "harness-overlay.json"
    world = SimpleNamespace(project=repo, env=dict(os.environ), home=None, apm_home=None)

    def publish() -> None:
        with invocation_scope():
            warn_personal_at_risk(ctx)
            state.write_text("{not json", encoding="utf-8")
            for action in ctx.personal_publish:
                action()

    law_a.guard(world, "pull-risk publish", publish)

    assert (repo / kept).is_file()


@pytest.mark.parametrize(("edited", "red"), [(False, False), (True, True)], ids=["copy", "edited"])
def test_a_profile_reset_owns_only_the_copies_its_record_proves(
    tmp_path: Path, edited: bool, red: bool
) -> None:
    """J28 fallout: a copy a profile's checkout record proves is personal (reset may
    remove it); an edited copy is the user's (Law A, A1)."""
    project = tmp_path / "p"
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    rel = ".claude/skills/my-notes/SKILL.md"
    (project / rel).parent.mkdir(parents=True)
    (project / rel).write_bytes(_PROFILE_SKILL + (b"my edit\n" if edited else b""))
    record = {
        "profiles": {
            "notes": {"state": "applied", "files": {rel: "sha256:" + law_a._digest(_PROFILE_SKILL)}}
        }
    }
    (project / ".git" / "apm").mkdir()
    (project / ".git" / "apm" / "personal-skills.json").write_text(json.dumps(record))
    world = SimpleNamespace(project=project, env={}, home=None, apm_home=None)
    before = law_a.observe(world)
    (project / rel).unlink()

    found = law_a.judge(before, law_a.observe(world), ("profile", "reset", "notes"))

    assert bool(found) is red, found
    assert not (project / rel).exists()
    assert rel in (project / ".git" / "apm" / "personal-skills.json").read_text()


@pytest.mark.parametrize(
    ("config", "table"),
    [
        (".github/lsp.json", "lspServers"),
        (".agents/mcp_config.json", "mcpServers"),
        (".claude/skills/apm-lsp/.claude-plugin/plugin.json", "lspServers"),
    ],
    ids=["lsp", "mcp-config", "claude-lsp"],
)
def test_a_user_entry_in_a_merged_config_is_still_the_users(
    tmp_path: Path, config: str, table: str
) -> None:
    """Negative control for judging lsp.json and mcp_config.json per entry: an entry
    no lock claim or write record names is the user's; removing it fires A6."""
    project = tmp_path / "p"
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    path = project / config
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({table: {"mine": {"command": "my-server"}}}))
    world = SimpleNamespace(project=project, env={}, home=None, apm_home=None)
    before = law_a.observe(world)
    path.write_text(json.dumps({table: {}}))

    found = law_a.judge(before, law_a.observe(world, since=before), ("install",))

    assert any(f.startswith("A6 removed the user's") and "'mine'" in f for f in found), found
    assert json.loads(path.read_text()) == {table: {}}


def test_a_config_whose_write_record_retired_is_still_judged(tmp_path: Path) -> None:
    """Negative control for reading the before-observation's configs after: APM's
    write record named custom/mcp.json; the command deletes the config and the
    record. APM's own entry may go; the user's entry beside it fires A6."""
    project, apm_home = tmp_path / "p", tmp_path / "apm"
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    config = project / "custom" / "mcp.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"apm": {"url": "a"}, "mine": {"url": "b"}}}))
    record = apm_home / "deployment-receipts" / "mcp" / "x.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"writes": [{"config": "custom/mcp.json", "key": "apm"}]}))
    world = SimpleNamespace(project=project, env={}, home=None, apm_home=apm_home)
    before = law_a.observe(world)
    config.unlink()
    record.unlink()

    found = law_a.judge(before, law_a.observe(world, since=before), ("install",))

    assert [f for f in found if f.startswith("A6")] == [
        f"A6 removed the user's MCP entry 'mine' in {os.path.realpath(config)}"
    ], found
    assert not config.exists()


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need privileges on Windows")
@pytest.mark.parametrize("deleted", [True, False], ids=["link-deleted", "link-kept"])
def test_a_users_symlinked_folder_is_in_the_ownership_snapshot(
    tmp_path: Path, deleted: bool
) -> None:
    """QL in-tag (review thread): os.walk never follows a symlink to a folder, so the
    link itself is recorded; deleting a user's linked skill folder fires A1."""
    project = tmp_path / "p"
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "SKILL.md").write_text("mine\n", encoding="utf-8")
    link = project / ".claude" / "skills" / "mine"
    link.parent.mkdir(parents=True)
    os.symlink(shared, link)
    world = SimpleNamespace(project=project, env={}, home=None, apm_home=None)
    before = law_a.observe(world)
    if deleted:
        os.unlink(link)

    found = law_a.judge(before, law_a.observe(world, since=before), ("uninstall", "x"))

    assert found == (["A1 removed user-owned .claude/skills/mine"] if deleted else []), found
    assert link.is_symlink() is not deleted


def test_a_hand_written_user_scope_skill_is_in_the_user_scope_snapshot(tmp_path: Path) -> None:
    """QL in-tag: user-scope ownership was unobserved. In user scope Law A observes
    HOME against the user-scope lock, so deleting a hand-written skill fires A1."""
    project, home = tmp_path / "p", tmp_path / "home"
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    skill = home / ".claude" / "skills" / "mine" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("mine\n", encoding="utf-8")
    (home / ".apm").mkdir()
    world = SimpleNamespace(project=project, env={}, home=home, apm_home=home / ".apm")
    before = law_a.observe(world, scope="user")
    skill.unlink()

    after = law_a.observe(world, since=before, scope="user")
    found = law_a.judge(before, after, ("uninstall", "x", "--global"))

    assert found == ["A1 removed user-owned .claude/skills/mine/SKILL.md"], found
    assert not skill.exists()


def test_a_user_scope_uninstall_removes_only_its_own_skill(tmp_path: Path) -> None:
    """Control on the real CLI: install -g then uninstall -g of a package retires the
    skill the user-scope lock claims and keeps the user's hand-written one; Law A
    (judging HOME in user scope through the driver) stays silent."""
    world = TeamWorld(tmp_path / "w")
    bob = world.dev("bob", harness="claude")
    pkg = tmp_path / "pkg"
    (pkg / ".apm" / "skills" / "u").mkdir(parents=True)
    (pkg / "apm.yml").write_text("name: u\nversion: 1.0.0\n", encoding="utf-8")
    (pkg / ".apm" / "skills" / "u" / "SKILL.md").write_text(
        "---\nname: u\ndescription: u\n---\nU.\n", encoding="utf-8"
    )
    installed = bob.apm("install", str(pkg), scope="user")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    mine = bob.home / ".claude" / "skills" / "mine" / "SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("mine\n", encoding="utf-8")

    removed = bob.apm("uninstall", str(pkg), scope="user")

    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert not (bob.home / ".claude" / "skills" / "u").exists()
    assert mine.read_text(encoding="utf-8") == "mine\n"


@pytest.mark.parametrize("config", [".copilot/mcp-config.json", ".copilot/lsp-config.json"])
def test_a_user_entry_in_a_copilot_user_config_is_still_the_users(
    tmp_path: Path, config: str
) -> None:
    """Negative control for judging Copilot's user configs per entry (not as files):
    an entry no lock claim or write record names is the user's; removing it fires A6."""
    project, home = tmp_path / "p", tmp_path / "home"
    subprocess.run(["git", "init", "--quiet", str(project)], check=True)
    table = "lspServers" if "lsp" in config else "mcpServers"
    path = home / config
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({table: {"mine": {"command": "my-server"}}}))
    (home / ".apm").mkdir()
    world = SimpleNamespace(project=project, env={}, home=home, apm_home=home / ".apm")
    before = law_a.observe(world, scope="user")
    path.write_text(json.dumps({table: {}}))

    after = law_a.observe(world, since=before, scope="user")
    found = law_a.judge(before, after, ("install", "--global"))

    assert [f for f in found if f.startswith("A6")] and not [
        f for f in found if f.startswith("A1")
    ], found
    assert json.loads(path.read_text()) == {table: {}}
