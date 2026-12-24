"""``targets: []``: the team commits no harness files (amendment 0.1.89, editor's draft; #6615).

Every harness is the developer's own. The team lockfile records the dependency
graph and no harness output; a hand edit to ``[]`` preserves what the lockfile
already records, and removing the last team harness is the explicit migration
that retires its unchanged files. An absent ``targets:`` keeps its inferred
meaning and is never an empty team.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.oracles import unowned_manifest_bytes_kept
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5", "P-INV-I7")]

_HARNESS_OUTPUT = (
    "deployed_files",
    "local_deployed_files",
    "deployed_file_hashes",
    "native_plugin",
)


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name}\n---\nDo {name}.\n"


def _team(world: TeamWorld, targets: str | None, harness: str | None = "claude") -> Dev:
    ana = world.dev("ana", harness=harness)
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    for name in ("review", "lint"):
        ana.write(f"packages/{name}/SKILL.md", _skill(name))
    declared = "" if targets is None else f"targets: {targets}\n"
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{declared}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n    - path: ./packages/lint\n",
    )
    return ana


def _evidence(who: str, result) -> tuple:
    return (
        who,
        result.command[-3:],
        result.returncode,
        result.stdout[-1500:],
        result.stderr[-800:],
    )


@pytest.mark.req("req-mf-030")
def test_an_empty_team_locks_the_graph_and_no_harness_output(tmp_path: Path) -> None:
    """req-mf-030 (a)(b): with no harness of her own, ana's install selects no team
    target, deploys nothing, and locks the dependencies with no harness output field."""
    ana = _team(TeamWorld(tmp_path), "[]", harness=None)

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, f"empty team set refused: {args}"
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "packages/review" in lock and "packages/lint" in lock, f"empty team set: {args}"
    recorded = [field for field in _HARNESS_OUTPUT if f"{field}:" in lock]
    assert recorded == [], f"empty team set lock records harness output {recorded}: {args}"
    assert not (ana.project / ".claude" / "skills").exists(), f"empty team set deployed: {args}"


def test_an_empty_team_outside_git_locks_no_harness_output(tmp_path: Path) -> None:
    """req-mf-030 (b) in a source archive: with no git there is no personal routing,
    yet ``targets: []`` plus ``--target claude`` still locks no harness output."""
    import shutil

    ana = _team(TeamWorld(tmp_path), "[]")
    shutil.rmtree(ana.project / ".git")

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, f"empty team outside git refused: {args}"
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "packages/review" in lock and "packages/lint" in lock, f"graph not locked: {args}"
    recorded = [field for field in _HARNESS_OUTPUT if f"{field}:" in lock]
    assert recorded == [], f"empty team outside git locks harness output {recorded}: {args}"


@pytest.mark.req("req-mf-030")
def test_compile_global_rejects_an_empty_user_target_list(tmp_path: Path) -> None:
    """req-mf-030 (g) on the compile path: ``apm compile -g`` with ``targets: []`` in
    the user manifest is rejected before any write, as ``apm install -g`` rejects it,
    never read as "nothing declared" (which compiles into every home harness)."""
    ana = _team(TeamWorld(tmp_path), "[claude]")
    user = ana.home / ".apm"
    (user / "apm.yml").write_text("name: me\nversion: 1.0.0\ntargets: []\n", encoding="utf-8")
    (user / "apm_modules").mkdir()
    before = _harness_home(ana)

    result = ana.apm("compile", "-g", scope="user")

    args = _evidence("ana", result)
    assert result.returncode == 1, f"compile -g accepted a user-scope empty list: {args}"
    assert "'targets: []' in the user manifest" in result.stdout + result.stderr, args
    after = _harness_home(ana)
    assert after == before, f"compile -g wrote before refusing: {set(after) - set(before)}"


def _harness_home(dev: Dev) -> list[Path]:
    """Every path in *dev*'s HOME but APM's own state (its locks and caches)."""
    own = {".apm", ".apm-local", ".cache"}
    return sorted(
        path.relative_to(dev.home)
        for path in dev.home.rglob("*")
        if path.relative_to(dev.home).parts[0] not in own
    )


def test_an_empty_team_retires_a_personal_output_its_package_dropped(tmp_path: Path) -> None:
    """With the stale pass skipped for an empty team (req-mf-030 (c) keeps team records),
    a personal output its package no longer ships is still retired, by the overlay's
    receipts, and the one it still ships stays."""
    ana = _team(TeamWorld(tmp_path), "[]")
    ana.write("packages/kit/apm.yml", "name: kit\nversion: 1.0.0\n")
    for name in ("keep", "drop"):
        ana.write(f"packages/kit/.apm/skills/{name}/SKILL.md", _skill(name))
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/kit\n")
    first = ana.apm("install")
    skills = ana.project / ".claude" / "skills"
    assert first.returncode == 0 and (skills / "drop" / "SKILL.md").is_file(), _evidence(
        "ana", first
    )
    shutil.rmtree(ana.project / "packages" / "kit" / ".apm" / "skills" / "drop")

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not (skills / "drop").exists(), f"dropped personal output lingers: {args}"
    assert (skills / "keep" / "SKILL.md").is_file(), args
    assert [line for line in ana.status() if ".claude" in line] == [], args


def _harness_records(dev: Dev) -> dict:
    """Each dependency's harness output fields in apm.lock.yaml, as parsed."""
    import yaml

    lock = yaml.safe_load((dev.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    return {
        str(entry.get("repo_url") or entry.get("local_path") or index): {
            field: entry[field] for field in _HARNESS_OUTPUT if field in entry
        }
        for index, entry in enumerate(lock.get("dependencies") or [])
    }


def test_a_source_update_outside_git_keeps_the_preserved_team_record(tmp_path: Path) -> None:
    """req-mf-030 (c) outside git: after a hand edit to [], an ``install --target claude``
    that follows a source update keeps every prior harness record byte for byte (the
    prior record wins over the one this run made)."""
    ana = _team(TeamWorld(tmp_path), "[claude]")
    assert ana.apm("install").returncode == 0
    shutil.rmtree(ana.project / ".git")
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))
    before = _harness_records(ana)
    assert any(before.values()), before
    preserved = ana.project / ".claude" / "skills" / "review" / "SKILL.md"
    deployed = preserved.read_bytes()
    ana.write("packages/review/SKILL.md", _skill("review") + "Also check the tests.\n")

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert _harness_records(ana) == before, f"a preserved team record changed: {args}"
    assert preserved.read_bytes() == deployed, f"a preserved team file was rewritten: {args}"
    assert "Kept .claude/skills/review" in result.stdout + result.stderr, args


def test_a_hand_edit_to_an_empty_team_changes_nothing_on_disk(tmp_path: Path) -> None:
    """req-mf-030 (c), negative control for the migration: editing apm.yml to []
    keeps every deployed file and the records the lockfile already holds."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team on claude")
    lock_before = world.lock_bytes(ana)
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))
    before = {k: v for k, v in ana.snapshot().items() if k != "apm.yml"}

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, f"empty team set refused: {args}"
    after = {k: v for k, v in ana.snapshot().items() if k != "apm.yml"}
    assert after == before, f"empty team set hand edit changed files: {args}"
    assert world.lock_bytes(ana) == lock_before, f"empty team set hand edit moved the lock: {args}"


def test_removing_the_last_team_harness_retires_its_unchanged_files(tmp_path: Path) -> None:
    """req-mf-030 (d): removing the last team harness declares [], deletes the team
    files whose bytes are unchanged, keeps and names an edited one, and leaves a
    lockfile with no harness output records."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team on claude")
    edited = ana.project / ".claude" / "skills" / "lint" / "SKILL.md"
    assert edited.is_file()
    edited.write_text(_skill("lint") + "My local note.\n", encoding="utf-8")

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    output = result.stdout + result.stderr
    assert result.returncode == 0, f"empty team set refused: {args}"
    assert "targets: []" in (ana.project / "apm.yml").read_text(encoding="utf-8"), args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    recorded = [field for field in _HARNESS_OUTPUT if f"{field}:" in lock]
    assert recorded == [], f"empty team set migration kept records {recorded}: {args}"
    unchanged = ana.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert not unchanged.exists(), f"empty team set migration kept an unchanged file: {args}"
    assert edited.is_file(), f"empty team set migration deleted an edited file: {args}"
    assert output.count(".claude/skills/lint/SKILL.md") == 1, f"empty team set: {args}"


def test_migrating_an_older_lock_records_no_removed_shared_root_file(tmp_path: Path) -> None:
    """FSjV6: an older lock (no deployments rows) attributes .agents/skills files to
    `legacy`. The migration deletes them, and no lock row may name them afterwards."""
    from apm_cli.utils.yaml_io import dump_yaml, load_yaml

    world = TeamWorld(tmp_path)
    ana = _team(world, "[agent-skills]")
    assert ana.apm("install").returncode == 0
    removed = ana.project / ".agents" / "skills" / "review" / "SKILL.md"
    assert removed.is_file()
    lock_path = ana.project / "apm.lock.yaml"
    older = load_yaml(lock_path)
    assert older.pop("deployments", None) is not None
    dump_yaml(older, lock_path)

    result = ana.apm("targets", "remove", "agent-skills")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not removed.exists(), args
    lock = lock_path.read_text(encoding="utf-8")
    assert ".agents/skills/" not in lock, f"a removed harness file is still recorded: {args}"
    recorded = [field for field in _HARNESS_OUTPUT if f"{field}:" in lock]
    assert recorded == [], f"migration kept records {recorded}: {args}"


@pytest.mark.req("req-mf-030")
def test_ci_with_an_empty_team_verifies_the_graph_and_deploys_no_harness(tmp_path: Path) -> None:
    """#6615 scope: CI and --frozen verify the locked graph, deploy no harness file,
    and say so in one line."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[]")
    assert ana.apm("install").returncode == 0, "empty team set refused at setup"
    ana.commit_push("team with no harness files")
    ci = world.ci()
    before = ci.snapshot()

    result = ci.apm("install", "--frozen")

    args = _evidence("ci", result)
    assert result.returncode == 0, f"empty team set refused in CI: {args}"
    oracles.no_foreign_harness_writes(before, ci.snapshot(), own=[], team=[], args=args)
    lines = [line for line in (result.stdout + result.stderr).splitlines() if "no harness" in line]
    assert len(lines) == 1, f"empty team set not named once: {args}"


def test_an_absent_target_list_is_not_an_empty_team(tmp_path: Path) -> None:
    """req-mf-030 (a), negative control: without targets: the team set is inferred
    from the tracked CLAUDE.md, so claude receives the skills."""
    ana = _team(TeamWorld(tmp_path), None)
    ana.commit_push("team without a declared target list")

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert (ana.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args


@pytest.mark.req("req-mf-030")
def test_a_dependency_with_an_empty_team_installs_like_an_undeclared_one(tmp_path: Path) -> None:
    """Amendment 0.1.89 (editor's draft; req-tg-008 as revised there, not OpenAPM v0.1):
    a dependency whose own team declares targets: [] adds no
    package-side restriction, so the consumer's claude team receives its skill."""
    ana = _team(TeamWorld(tmp_path), "[claude]")
    ana.write("packages/review/apm.yml", "name: review\nversion: 1.0.0\ntargets: []\n")

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, f"empty team set refused in a dependency: {args}"
    assert (ana.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args


def _native_plugin_team(world: TeamWorld, targets: str) -> Dev:
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write(
        "packages/p-native/.claude-plugin/plugin.json",
        '{"name": "p-native", "version": "1.0.0", "description": "Native plugin."}\n',
    )
    ana.write("packages/p-native/skills/p-native/SKILL.md", _skill("p-native"))
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: {targets}\n"
        "dependencies:\n  apm:\n    - path: ./packages/p-native\n",
    )
    return ana


@pytest.mark.req("req-mf-030")
def test_an_empty_team_natively_activates_nothing(tmp_path: Path) -> None:
    """req-mf-030 (f): ana's own claude takes the plugin's skills loose, as personal
    output; nothing is natively activated: no plugin root, no native_plugin record."""
    ana = _native_plugin_team(TeamWorld(tmp_path), "[]")

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not (ana.project / ".agents" / "plugins").exists(), args
    assert (ana.project / ".claude" / "skills" / "p-native" / "SKILL.md").is_file(), args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "packages/p-native" in lock and "native_plugin:" not in lock, args


def test_a_claude_team_natively_activates_the_same_plugin(tmp_path: Path) -> None:
    """Negative control for (f): the same plugin under targets: [claude] is natively
    activated and recorded, so the empty-team cell above is not vacuous."""
    ana = _native_plugin_team(TeamWorld(tmp_path), "[claude]")

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert (ana.project / ".agents" / "plugins" / "p-native" / ".claude-plugin").is_dir(), args
    assert "native_plugin:" in (ana.project / "apm.lock.yaml").read_text(encoding="utf-8"), args


def test_removing_the_last_team_harness_retires_its_native_plugin(tmp_path: Path) -> None:
    """req-mf-030 (d), native: remove-last retires the plugin root APM deployed and its
    harness settings entries, and the lockfile keeps no native_plugin record."""
    world = TeamWorld(tmp_path)
    ana = _native_plugin_team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    assert (ana.project / ".agents" / "plugins" / "p-native").is_dir()

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not (ana.project / ".agents" / "plugins" / "p-native").exists(), args
    settings = ana.project / ".claude" / "settings.json"
    assert not settings.is_file() or "p-native" not in settings.read_text(encoding="utf-8"), args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "packages/p-native" in lock and "native_plugin:" not in lock, args


def test_removing_the_last_team_harness_keeps_an_edited_native_plugin(tmp_path: Path) -> None:
    """req-mf-030 (d), native negative control: an edited plugin root stays and is named."""
    world = TeamWorld(tmp_path)
    ana = _native_plugin_team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    skill = ana.project / ".agents" / "plugins" / "p-native" / "skills" / "p-native" / "SKILL.md"
    skill.write_text(_skill("p-native") + "My note.\n", encoding="utf-8")

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert skill.is_file(), args
    assert "p-native" in result.stdout + result.stderr, args
    assert "native_plugin:" not in (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")


def test_an_empty_team_deploys_a_personal_harness_and_locks_the_graph_only(
    tmp_path: Path,
) -> None:
    """req-mf-030 (e): with targets: [], bob's cursor (untracked .cursor/ plus ~/.cursor)
    gets the team skill personally; the lockfile records the graph only and git status
    stays clean."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[]")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team with no harness files")
    bob = world.dev("bob", harness="cursor")
    (bob.project / ".cursor").mkdir(exist_ok=True)
    lock_before = world.lock_bytes(bob)

    result = bob.apm("install")

    args = _evidence("bob", result)
    assert result.returncode == 0, args
    assert (bob.project / ".cursor" / "skills" / "review" / "SKILL.md").is_file() or any(
        (bob.project / root / "review" / "SKILL.md").is_file()
        for root in (".cursor/skills", ".agents/skills")
    ), args
    assert world.lock_bytes(bob) == lock_before, args
    lock = (bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert [f for f in _HARNESS_OUTPUT if f"{f}:" in lock] == [], args
    assert bob.status() == [], args


def test_a_hand_edit_to_an_empty_team_keeps_the_native_plugin_record(tmp_path: Path) -> None:
    """req-mf-030 (c), native: after a hand edit of [claude] to [], ana's claude is now
    her own harness, yet the plugin root and its native_plugin lock record stay until
    the explicit migration (`apm targets remove`)."""
    world = TeamWorld(tmp_path)
    ana = _native_plugin_team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    ana.commit_push("team on claude")
    lock_before = world.lock_bytes(ana)
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))

    result = ana.apm("install")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert (ana.project / ".agents" / "plugins" / "p-native" / ".claude-plugin").is_dir(), args
    assert world.lock_bytes(ana) == lock_before, f"hand edit dropped the native record: {args}"


def test_a_target_flag_on_an_empty_team_natively_activates_nothing(tmp_path: Path) -> None:
    """req-mf-030 (f): `--target claude` selects ana's own harness, never a team one, so
    the plugin's skills still deploy loose and nothing enters the lockfile natively."""
    ana = _native_plugin_team(TeamWorld(tmp_path), "[]")

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not (ana.project / ".agents" / "plugins").exists(), args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "packages/p-native" in lock and "native_plugin:" not in lock, args


def test_removing_the_last_team_harness_retires_its_root_local_outputs(tmp_path: Path) -> None:
    """req-mf-030 (d), root-local: the project's own .apm/ skills deployed for the last
    team harness retire with it; an edited one is kept and named once."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    for name in ("house", "notes"):
        ana.write(f".apm/skills/{name}/SKILL.md", _skill(name))
    assert ana.apm("install").returncode == 0
    house = ana.project / ".claude" / "skills" / "house" / "SKILL.md"
    notes = ana.project / ".claude" / "skills" / "notes" / "SKILL.md"
    assert house.is_file() and notes.is_file()
    notes.write_text(_skill("notes") + "My local note.\n", encoding="utf-8")

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not house.exists(), f"an unchanged root-local skill stayed deployed: {args}"
    assert notes.is_file(), f"an edited root-local skill was deleted: {args}"
    assert (result.stdout + result.stderr).count(".claude/skills/notes/SKILL.md") == 1, args
    assert "local_deployed_files:" not in (ana.project / "apm.lock.yaml").read_text("utf-8")


_SESSION_HOOK = (
    '{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hooked"}]}]}}\n'
)


def _hooked_team(world: TeamWorld, targets: str) -> Dev:
    ana = _team(world, targets)
    ana.write("packages/hooked/apm.yml", "name: hooked\nversion: 1.0.0\n")
    ana.write("packages/hooked/.apm/hooks/session.json", _SESSION_HOOK)
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "    - path: ./packages/hooked\n")
    assert ana.apm("install").returncode in (0, 1)
    ana.apm("approve", "hooked")
    assert ana.apm("install").returncode == 0
    return ana


def test_removing_the_last_team_harness_disables_its_merge_hooks(tmp_path: Path) -> None:
    """req-mf-030 (d), hooks: a merge hook APM wrote into the last team harness's
    settings leaves with that harness; no hook stays enabled after the migration."""
    ana = _hooked_team(TeamWorld(tmp_path), "[claude]")
    settings = ana.project / ".claude" / "settings.json"
    assert "echo hooked" in settings.read_text(encoding="utf-8")

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not settings.is_file() or "echo hooked" not in settings.read_text("utf-8"), args


def test_the_migration_names_an_orphaned_hook_sidecar_it_removes(tmp_path: Path) -> None:
    """FSjXT, I7: with the harness settings gone but APM's hook sidecar left, the
    migration removes the sidecar and names it, like every other file it changes."""
    ana = _hooked_team(TeamWorld(tmp_path), "[claude]")
    settings = ana.project / ".claude" / "settings.json"
    sidecar = ana.project / ".claude" / "apm-hooks.json"
    assert sidecar.is_file()
    settings.unlink()

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not sidecar.exists(), args
    assert (result.stdout + result.stderr).count(".claude/apm-hooks.json") == 1, args


def test_removing_one_of_two_team_harnesses_keeps_the_other_merge_hooks(tmp_path: Path) -> None:
    """Negative control: narrowing [claude, copilot] to [claude] keeps claude's hook."""
    ana = _hooked_team(TeamWorld(tmp_path), "[claude, copilot]")
    settings = ana.project / ".claude" / "settings.json"
    assert "echo hooked" in settings.read_text(encoding="utf-8")

    result = ana.apm("targets", "remove", "copilot")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert "echo hooked" in settings.read_text(encoding="utf-8"), args


def test_a_malformed_later_hook_config_leaves_every_file_byte_identical(tmp_path: Path) -> None:
    """req-mf-030 (d), all or nothing: when a later harness's hook config is malformed,
    the hooks already disabled in an earlier harness's settings are put back too."""
    ana = _hooked_team(TeamWorld(tmp_path), "[claude, codex]")
    codex = ana.project / ".codex" / "hooks.json"
    assert "echo hooked" in (ana.project / ".claude" / "settings.json").read_text("utf-8")
    assert codex.is_file(), sorted(ana.snapshot())
    codex.write_text("{ not json", encoding="utf-8")
    before = ana.snapshot()

    refused = ana.apm("targets", "remove", "claude", "codex")

    args = _evidence("ana", refused)
    assert refused.returncode == 1, args
    assert "Fix the hook settings above" in refused.stdout + refused.stderr, args
    assert "could not be put back" not in refused.stdout + refused.stderr, args  # restored
    assert ana.snapshot() == before, args


_SETTINGS_RESTORE_FAILS = """
import os as _os
import shutil as _shutil

_real_copy2 = _shutil.copy2


def _copy2(src, dst, *args, **kwargs):
    if "install-snapshots" in _os.fspath(src) and _os.fspath(dst).endswith(
        _os.path.join(".claude", "settings.json")
    ):
        raise PermissionError(13, "Permission denied", _os.fspath(dst))
    return _real_copy2(src, dst, *args, **kwargs)


_shutil.copy2 = _copy2
"""


def test_a_failed_restore_names_exactly_the_files_left_changed(tmp_path: Path) -> None:
    """req-mf-030 (d), the restore's own failure: when putting .claude/settings.json back
    fails, the command exits non-zero and names exactly that file as left changed; every
    other file is byte-identical (the negative control is the cell above)."""
    from tests.lifecycle import driver

    ana = _hooked_team(TeamWorld(tmp_path), "[claude, codex]")
    (ana.project / ".codex" / "hooks.json").write_text("{ not json", encoding="utf-8")
    before = ana.snapshot()

    failed = driver.run(
        ana, ("targets", "remove", "claude", "codex"), preload=_SETTINGS_RESTORE_FAILS, fault=True
    )

    args = _evidence("ana", failed)
    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, args
    assert "no team file was" not in output, args  # never a false "nothing changed"
    named = output.split("could not be put back: ", 1)[1].split(", and apm.yml", 1)[0]
    assert named == ".claude/settings.json", args
    after = ana.snapshot()
    assert oracles.changed(before, after) == [".claude/settings.json"], args


_FAILING_LOCK_WRITE = """
import os as _os

_real_replace = _os.replace


def _replace(src, dst, *args, **kwargs):
    if _os.path.basename(_os.fspath(dst)) == "apm.lock.yaml":
        raise OSError(28, "No space left on device", _os.fspath(dst))
    return _real_replace(src, dst, *args, **kwargs)


_os.replace = _replace
"""


def test_a_failed_lockfile_write_leaves_every_file_byte_identical(tmp_path: Path) -> None:
    """req-mf-030 (d), all or nothing: a lockfile write that fails after the hooks were
    disabled and the files deleted puts every change back, apm.yml included."""
    from tests.lifecycle import driver

    ana = _hooked_team(TeamWorld(tmp_path), "[claude]")
    assert (ana.project / ".claude" / "skills" / "review" / "SKILL.md").is_file()
    before = ana.snapshot()

    failed = driver.run(ana, ("targets", "remove", "claude"), preload=_FAILING_LOCK_WRITE)

    args = _evidence("ana", failed)
    assert failed.returncode == 1, args
    assert "apm.lock.yaml" in failed.stderr, args
    assert ana.snapshot() == before, args


_USER_SAVES = """
import builtins as _builtins
import os as _os

_real_replace, _real_open = _os.replace, _builtins.open


def _user_saves():
    with _real_open("apm.yml", "a", encoding="utf-8") as handle:
        handle.write("# my concurrent save\\n")


def _replace(src, dst, *args, **kwargs):
    if "{failure}" == "lockfile" and _os.path.basename(_os.fspath(dst)) == "apm.lock.yaml":
        _user_saves()
        raise OSError(28, "No space left on device", _os.fspath(dst))
    return _real_replace(src, dst, *args, **kwargs)


_saved = []


def _open(file, *args, **kwargs):
    path = _os.fspath(file) if isinstance(file, (str, bytes, _os.PathLike)) else ""
    if "{failure}" == "migration" and not _saved and str(path).endswith("hooks.json"):
        _saved.append(path)
        _user_saves()  # mid-migration, after the removal wrote apm.yml
    return _real_open(file, *args, **kwargs)


_os.replace, _builtins.open = _replace, _open
"""


@pytest.mark.parametrize("failure", ["lockfile", "migration"])
def test_a_failed_removal_keeps_an_apm_yml_the_user_saved_meanwhile(
    tmp_path: Path, failure: str
) -> None:
    """F3 (team_targets.py:149, data loss): the user saves apm.yml while `apm targets
    remove` runs, then its lockfile commit fails (ENOSPC) or its migration is refused (a
    malformed later hook config). Putting apm.yml back would overwrite that save, so the
    removal keeps it and names it once; it restores only the exact file it wrote (the
    control is test_a_failed_lockfile_write_leaves_every_file_byte_identical).

    Contract: req-mf-030 (d) + G8 C (#6998, QL ruling on the re-key): apm.yml is
    published only with the lockfile commit, so a migration refused before it keeps the
    declared team set; the byte oracle is the expected document plus exactly one user line.
    """
    from tests.lifecycle import driver

    team = "[claude]" if failure == "lockfile" else "[claude, codex]"
    ana = _hooked_team(TeamWorld(tmp_path), team)
    names = ("claude",) if failure == "lockfile" else ("claude", "codex")
    if failure == "migration":
        (ana.project / ".codex" / "hooks.json").write_text("{ not json", encoding="utf-8")
    designed = yaml.safe_load((ana.project / "apm.yml").read_text(encoding="utf-8"))
    if failure == "lockfile":  # the removal published apm.yml with the commit that failed
        designed.pop("target", None)
        designed["targets"] = [t for t in designed.get("targets") or () if t not in names]
    # A refused migration commits nothing, so apm.yml is never published (#6998, G8 C):
    # the team set stays declared and rerunning the removal migrates it (req-mf-030 (d)).

    failed = driver.run(
        ana,
        ("targets", "remove", *names),
        preload=_USER_SAVES.replace("{failure}", failure),
        # The user's concurrent save, which APM keeps; the bytes are pinned below (QL).
        actor_paths=("project:apm.yml",),
    )

    args = _evidence("ana", failed)
    after = (ana.project / "apm.yml").read_text(encoding="utf-8")
    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, args
    saved = "# my concurrent save\n"
    assert after.endswith(saved), f"the user's apm.yml save was overwritten: {args}"
    assert after.count(saved) == 1, args
    # apm.yml is exactly the designed removal edit plus the user's line: nothing else.
    assert yaml.safe_load(after[: -len(saved)]) == designed, f"apm.yml: {after!r} {args}"
    assert output.count("Kept apm.yml: it changed while this command ran") == 1, args
    assert "apm.yml keeps its team targets" not in output, args
    if failure == "lockfile":  # the journal put every file back: no success line claims otherwise
        assert "Removed .claude/" not in output, args
        assert "Disabled APM's hooks" not in output, args


def test_a_failed_commit_whose_restore_fails_keeps_the_recovery_copies(tmp_path: Path) -> None:
    """req-mf-030 (d): when the lockfile commit fails AND putting .claude/settings.json
    back fails, the pre-command copies stay in the named recovery folder, never
    deleted, and hold the settings bytes as they were before the command."""
    from tests.lifecycle import driver

    ana = _hooked_team(TeamWorld(tmp_path), "[claude]")
    settings = (ana.project / ".claude" / "settings.json").read_bytes()

    failed = driver.run(
        ana,
        ("targets", "remove", "claude"),
        preload=_FAILING_LOCK_WRITE + _SETTINGS_RESTORE_FAILS,
        fault=True,
    )

    args = _evidence("ana", failed)
    output = failed.stdout + failed.stderr
    assert failed.returncode == 1, args
    assert "The pre-command copies are kept in " in output, args
    kept = Path(output.split("The pre-command copies are kept in ", 1)[1].split(".\n", 1)[0])
    assert kept.is_dir(), f"recovery folder deleted: {kept} {args}"
    copies = [p.read_bytes() for p in kept.rglob("*") if p.is_file()]
    assert settings in copies, f"no pre-command settings copy in {kept}: {args}"


_INTERRUPT_AT = """
import os as _os

_real_unlink, _real_replace = _os.unlink, _os.replace


def _unlink(path, *args, **kwargs):
    if "{boundary}" == "migration" and _os.fspath(path).endswith("SKILL.md"):
        raise KeyboardInterrupt
    return _real_unlink(path, *args, **kwargs)


def _replace(src, dst, *args, **kwargs):
    if "{boundary}" == "commit" and _os.path.basename(_os.fspath(dst)) == "apm.lock.yaml":
        raise KeyboardInterrupt
    return _real_replace(src, dst, *args, **kwargs)


_os.unlink, _os.replace = _unlink, _replace
"""


@pytest.mark.parametrize("boundary", ["migration", "commit"])
def test_an_interrupted_migration_leaves_manifest_and_lock_consistent(
    tmp_path: Path, boundary: str
) -> None:
    """req-mf-030 (d): a Ctrl-C inside the migration or at the lockfile commit leaves
    apm.yml, apm.lock.yaml and every file as before; the re-run then converges."""
    from tests.lifecycle import driver

    ana = _hooked_team(TeamWorld(tmp_path), "[claude]")
    before = ana.snapshot()

    stopped = driver.run(
        ana, ("targets", "remove", "claude"), preload=_INTERRUPT_AT.replace("{boundary}", boundary)
    )

    args = _evidence("ana", stopped)
    assert stopped.returncode != 0, args
    assert ana.snapshot() == before, args
    again = ana.apm("targets", "remove", "claude")
    args = _evidence("ana", again)
    assert again.returncode == 0, args
    assert not (ana.project / ".claude" / "skills" / "review").exists(), args
    assert "Removed .claude/skills/review/" in again.stdout, args  # once the commit lands
    assert "targets: []" in (ana.project / "apm.yml").read_text(encoding="utf-8"), args


def test_a_refused_hook_retirement_names_the_removal_that_finishes_it(tmp_path: Path) -> None:
    """req-mf-030 (d): a merge hook that cannot be disabled stops the migration with every
    team file in place, and the printed retry, run once the settings are fixed, finishes it.
    `apm install` cannot: it keeps the records of an empty team (req-mf-030 (c))."""
    ana = _hooked_team(TeamWorld(tmp_path), "[claude]")
    settings = ana.project / ".claude" / "settings.json"
    good = settings.read_bytes()
    team_file = ana.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert team_file.is_file()
    settings.write_text("{ not json", encoding="utf-8")
    manifest = (ana.project / "apm.yml").read_bytes()

    refused = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", refused)
    output = refused.stdout + refused.stderr
    assert refused.returncode == 1, args
    assert "Fix the hook settings above, then run: apm targets remove claude" in output, args
    assert "then run: apm install" not in output, args
    assert team_file.is_file(), args
    assert (ana.project / "apm.yml").read_bytes() == manifest, args
    settings.write_bytes(good)

    again = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", again)
    assert again.returncode == 0, args
    assert not team_file.exists(), args
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert [field for field in _HARNESS_OUTPUT if f"{field}:" in lock] == [], args


def test_a_hand_edit_keeps_a_root_local_output_whose_source_was_removed(tmp_path: Path) -> None:
    """req-mf-030 (c), root-local: after a hand edit of [claude] to [] and removing the
    .apm/ source skill, `install --target claude` keeps the preserved deployment and its
    local lock record until the explicit migration (`apm targets remove`)."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    ana.write(".apm/skills/house/SKILL.md", _skill("house"))
    assert ana.apm("install").returncode == 0
    house = ana.project / ".claude" / "skills" / "house" / "SKILL.md"
    deployed = house.read_bytes()
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))
    shutil.rmtree(ana.project / ".apm" / "skills" / "house")

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert house.is_file() and house.read_bytes() == deployed, f"preserved file removed: {args}"
    lock = (ana.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert ".claude/skills/house" in lock, f"the preserved local record was dropped: {args}"


def test_removing_an_absent_harness_from_an_empty_team_changes_nothing(tmp_path: Path) -> None:
    """req-mf-030 (c)(d): after a hand edit to [], `apm targets remove cursor` names cursor
    as no team target and is a no-op: the preserved Claude files and the lock stay."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))
    lock_before = world.lock_bytes(ana)
    before = ana.snapshot()

    result = ana.apm("targets", "remove", "cursor")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert "cursor is not a team target" in result.stdout + result.stderr, args
    assert ana.snapshot() == before, f"removing an absent harness changed files: {args}"
    assert world.lock_bytes(ana) == lock_before, (
        f"removing an absent harness moved the lock: {args}"
    )


def test_targets_json_lists_no_team_harness_for_an_empty_team(tmp_path: Path) -> None:
    """req-mf-030 (a): with targets: [] and a tracked .claude/, `apm targets --json` reports
    no active team harness, as install selects none; auto-detection never stands in."""
    ana = _team(TeamWorld(tmp_path), "[]")
    (ana.project / ".claude").mkdir(exist_ok=True)
    ana.write(".claude/settings.json", "{}\n")

    result = ana.apm("targets", "--json")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    rows = json.loads(result.stdout)
    rows = rows.get("targets", rows) if isinstance(rows, dict) else rows
    active = [row["target"] for row in rows if row.get("status") == "active"]
    assert active == [], f"an empty team reported an active harness: {args}"


def test_a_hand_edit_never_recreates_a_deleted_native_plugin(tmp_path: Path) -> None:
    """req-mf-030 (c)(f): after a hand edit of [claude] to [] and deleting the native root
    and its activation, `install --target claude` (ana's own claude) writes no plugin root
    and no enabledPlugins entry: the empty team activates nothing natively."""
    world = TeamWorld(tmp_path)
    ana = _native_plugin_team(world, "[claude]")
    assert ana.apm("install").returncode == 0
    root = ana.project / ".agents" / "plugins" / "p-native"
    assert root.is_dir()
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))
    shutil.rmtree(root)
    settings = ana.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data.pop("enabledPlugins", None)
    settings.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    result = ana.apm("install", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not root.exists(), f"an empty team recreated the native plugin root: {args}"
    enabled = json.loads(settings.read_text(encoding="utf-8")).get("enabledPlugins", {})
    assert not any(key.startswith("p-native@") for key in enabled), f"re-activated: {args}"
    output = result.stdout + result.stderr
    assert "p-native" in output, f"the missing native root was not named: {args}"
    # A bare `apm targets remove` exits 2 under targets: [], so it is no remedy here.
    assert "apm targets remove" not in output, f"a remedy that cannot run: {args}"


@pytest.mark.parametrize("state", ["malformed", "linked"])
def test_an_unreadable_personal_record_never_aborts_the_graph_only_install(
    tmp_path: Path, state: str
) -> None:
    """req-mf-030 (b): with targets: [], an unreadable clone record (malformed or a link) is
    named once by the overlay state owner and ignored; the graph-only install still locks."""
    ana = _team(TeamWorld(tmp_path), "[]", harness=None)
    record = ana.project / ".git" / "apm" / "harness-overlay.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    if state == "malformed":
        record.write_text("{ not json", encoding="utf-8")
    else:
        target = tmp_path / "elsewhere.json"
        target.write_text("{}\n", encoding="utf-8")
        record.symlink_to(target)

    result = ana.apm("install")

    args = _evidence("ana", result)
    output = result.stdout + result.stderr
    assert result.returncode == 0, args
    assert output.count("Ignoring this clone's personal harness record") == 1, args
    assert (ana.project / "apm.lock.yaml").is_file(), args
    assert not (ana.project / ".claude" / "skills").exists(), args


def test_compile_honors_an_explicit_target_under_an_empty_team(tmp_path: Path) -> None:
    """req-mf-030 (f): with targets: [], `apm compile --target claude` compiles for ana's
    own claude instead of failing on the unused empty manifest selection; with no flag
    it compiles the team's AGENTS.md only (#6981, 0.1.105) and never falls back to
    auto-detection, so no harness root file is written."""
    ana = _team(TeamWorld(tmp_path), "[]")
    ana.write(".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\nBe terse.\n")
    assert ana.apm("install").returncode == 0

    flagged = ana.apm("compile", "--target", "claude")
    bare = ana.apm("compile")

    args = _evidence("ana", flagged)
    assert flagged.returncode == 0, args
    assert "No compile-capable target" not in flagged.stdout + flagged.stderr, args
    assert bare.returncode == 0, _evidence("ana", bare)
    assert "targets: [] (team AGENTS.md only)" in bare.stdout + bare.stderr, _evidence("ana", bare)
    assert (ana.project / "CLAUDE.md").read_text(encoding="utf-8") == "# Team\n"


def test_a_repeated_absent_harness_on_an_empty_team_changes_nothing(tmp_path: Path) -> None:
    """req-mf-030 (c)(d): after a hand edit to [], `apm targets remove cursor cursor` is the
    same no-op as naming cursor once: the preserved Claude files, hooks and lock stay."""
    world = TeamWorld(tmp_path)
    ana = _hooked_team(world, "[claude]")
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))
    lock_before = world.lock_bytes(ana)
    before = ana.snapshot()

    result = ana.apm("targets", "remove", "cursor", "cursor")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert ana.snapshot() == before, f"a repeated absent harness retired files: {args}"
    assert world.lock_bytes(ana) == lock_before, f"a repeated absent harness moved the lock: {args}"


def test_removing_the_recorded_harness_after_a_hand_edit_migrates(tmp_path: Path) -> None:
    """req-mf-030 (d): after a hand edit of [claude] to [], `apm targets remove claude`
    is the explicit migration of the records the lock holds for claude: its merge hook
    is disabled and the lock records no deployed harness file."""
    world = TeamWorld(tmp_path)
    ana = _hooked_team(world, "[claude]")
    settings = ana.project / ".claude" / "settings.json"
    assert "echo hooked" in settings.read_text(encoding="utf-8")
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest.replace("targets: [claude]", "targets: []"))

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not settings.is_file() or "echo hooked" not in settings.read_text("utf-8"), args
    assert not any(_harness_records(ana).values()), f"the lock kept harness records: {args}"


@pytest.mark.req("req-mf-030")
def test_a_personal_compile_under_an_empty_team_is_never_stageable(tmp_path: Path) -> None:
    """req-mf-030 (e): with targets: [], `apm compile --local-only --target claude` compiles
    for ana's own claude only; nothing it writes is stageable for the team (withheld, or
    excluded by git)."""
    ana = _team(TeamWorld(tmp_path), "[]", harness=None)
    (ana.project / "CLAUDE.md").unlink()  # no team-authored root file to mistake for output
    ana.write(".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\nBe terse.\n")
    assert ana.apm("install").returncode == 0
    before = set(ana.status())

    result = ana.apm("compile", "--local-only", "--target", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    stageable = sorted(set(ana.status()) - before)
    assert stageable == [], f"a personal compile left stageable files {stageable}: {args}"


@pytest.mark.req("req-mf-030")
def test_a_plain_compile_under_an_empty_team_writes_only_the_team_agents_md(
    tmp_path: Path,
) -> None:
    """#6981 (2), amendment 0.1.105: AGENTS.md is harness-neutral team content, so with
    targets: [] a plain `apm compile` writes it (instead of exiting 2) and nothing else
    the team could stage: no harness root file (CLAUDE.md, GEMINI.md, Copilot's)."""
    ana = _team(TeamWorld(tmp_path), "[]", harness=None)
    ana.write(".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\nBe terse.\n")
    assert ana.apm("install").returncode == 0
    before = set(ana.status())

    result = ana.apm("compile")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert sorted(set(ana.status()) - before) == ["?? AGENTS.md"], args
    agents_md = (ana.project / "AGENTS.md").read_text(encoding="utf-8")
    assert "Generated by APM CLI" in agents_md and "Be terse." in agents_md, args
    assert (ana.project / "CLAUDE.md").read_text(encoding="utf-8") == "# Team\n", args
    assert not (ana.project / "GEMINI.md").exists(), args
    assert not (ana.project / ".github" / "copilot-instructions.md").exists(), args


@pytest.mark.req("req-mf-030")
def test_a_plain_compile_under_an_empty_team_keeps_a_hand_written_agents_md(
    tmp_path: Path,
) -> None:
    """#6981 (2), law A: a hand-written AGENTS.md without markers is never touched; compile
    names the markers that let APM write the team's section into it."""
    ana = _team(TeamWorld(tmp_path), "[]", harness=None)
    ana.write(".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\nBe terse.\n")
    ana.write("AGENTS.md", "# Team agents\n\nOn-call: ping #platform.\n")
    assert ana.apm("install").returncode == 0

    result = ana.apm("compile")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert (ana.project / "AGENTS.md").read_text(encoding="utf-8") == (
        "# Team agents\n\nOn-call: ping #platform.\n"
    ), args
    output = result.stdout + result.stderr
    assert "'<!-- apm:start -->' and '<!-- apm:end -->'" in output, args
    assert "compilation.agents_md.mode: managed_section" in output, args


def test_a_plain_compile_under_an_empty_team_touches_no_personal_file(tmp_path: Path) -> None:
    """#6981 (2), J34 step 11: with targets: [], a plain `apm compile` writes only the
    team's AGENTS.md. A teammate's personal harness file (CLAUDE.local.md) belongs to
    `apm compile --target claude`, so the plain compile leaves it unwritten."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[]")
    ana.write(".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\nBe terse.\n")
    ana.write("AGENTS.md", "# Team agents\n\nOn-call: ping #platform.\n")
    ana.git("add", "-A")
    ana.git("commit", "--quiet", "-m", "team")
    assert ana.apm("install").returncode == 0
    before = ana.snapshot()

    result = ana.apm("compile")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    assert not (ana.project / "CLAUDE.local.md").exists(), args
    assert ana.snapshot() == before, (args, set(ana.snapshot().items()) ^ set(before.items()))


def _compiled_claude_team(world: TeamWorld) -> Dev:
    """A claude team with a hand-written AGENTS.md whose `apm compile` wrote CLAUDE.md."""
    ana = _team(world, "[claude]")
    (ana.project / "CLAUDE.md").unlink()
    ana.write("AGENTS.md", "# Team agents\n\nHand-written by the team.\n")
    ana.write(".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\nBe terse.\n")
    assert ana.apm("install").returncode == 0
    compiled = ana.apm("compile")
    assert compiled.returncode == 0, _evidence("ana", compiled)
    assert "<!-- Generated by APM CLI -->" in (ana.project / "CLAUDE.md").read_text("utf-8")
    ana.commit_push("team on claude with a compiled CLAUDE.md")
    return ana


def test_removing_the_last_team_harness_retires_its_compiled_claude_md(tmp_path: Path) -> None:
    """G1 S12 (#6976): the migration retires the APM-compiled CLAUDE.md no lockfile record
    names (its header is intact, its Build ID matches) and never touches the team's
    hand-written AGENTS.md."""
    ana = _compiled_claude_team(TeamWorld(tmp_path))
    agents = (ana.project / "AGENTS.md").read_bytes()

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    output = result.stdout + result.stderr
    assert result.returncode == 0, args
    assert not (ana.project / "CLAUDE.md").exists(), f"the compiled CLAUDE.md stayed: {args}"
    assert "Removed CLAUDE.md: no team harness uses it now" in output, args
    assert (ana.project / "AGENTS.md").read_bytes() == agents, f"AGENTS.md changed: {args}"


def test_removing_the_last_team_harness_keeps_the_team_agents_md(tmp_path: Path) -> None:
    """#6981 x G1 S12 (QL): targets: [] still compiles the team's harness-neutral
    AGENTS.md, so removing the last harnesses keeps it byte for byte while their own
    compiled root (CLAUDE.md) retires, and the next plain compile leaves it as it is."""
    ana = _team(TeamWorld(tmp_path), "[claude, copilot]")
    (ana.project / "CLAUDE.md").unlink()
    ana.write(".apm/instructions/style.instructions.md", "---\napplyTo: '**'\n---\nBe terse.\n")
    assert ana.apm("install").returncode == 0
    compiled = ana.apm("compile")
    assert compiled.returncode == 0, _evidence("ana", compiled)
    agents = (ana.project / "AGENTS.md").read_bytes()
    assert b"Be terse." in agents and (ana.project / "CLAUDE.md").is_file()
    ana.commit_push("team on claude and copilot with compiled roots")

    result = ana.apm("targets", "remove", "claude", "copilot")

    args = _evidence("ana", result)
    output = result.stdout + result.stderr
    assert result.returncode == 0, args
    assert (ana.project / "AGENTS.md").read_bytes() == agents, f"AGENTS.md changed: {args}"
    assert "Removed AGENTS.md" not in output, args
    assert not (ana.project / "CLAUDE.md").exists(), f"the compiled CLAUDE.md stayed: {args}"
    assert "Removed CLAUDE.md: no team harness uses it now" in output, args
    again = ana.apm("compile")
    assert again.returncode == 0, _evidence("ana", again)
    assert (ana.project / "AGENTS.md").read_bytes() == agents, _evidence("ana", again)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        ("edited", "Kept CLAUDE.md: it changed since APM compiled it."),
        ("hand-written", "Kept CLAUDE.md: it has no APM header"),
    ],
)
def test_the_migration_keeps_and_names_an_edited_or_hand_written_claude_md(
    tmp_path: Path, content: str, reason: str
) -> None:
    """G1 S12, Law A: an edited compiled CLAUDE.md, or a hand-written one, is never
    deleted by the migration; it stays and is named once."""
    ana = _compiled_claude_team(TeamWorld(tmp_path))
    claude = ana.project / "CLAUDE.md"
    text = claude.read_text("utf-8") + "\nMy own note.\n" if content == "edited" else "# Ours\n"
    claude.write_text(text, encoding="utf-8")

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    output = result.stdout + result.stderr
    assert result.returncode == 0, args
    assert claude.read_text("utf-8") == text, f"the {content} CLAUDE.md changed: {args}"
    assert output.count(reason) == 1, args
    assert "Removed CLAUDE.md" not in output, args


@pytest.mark.parametrize("team_lines", ["*.png binary\n", None], ids=["team-lines", "apm-only"])
def test_the_migration_retires_its_gitattributes_marking_for_every_teammate(
    tmp_path: Path, team_lines: str | None
) -> None:
    """G1 S5 (#6976): removing the last team harness rewrites the .gitattributes block
    from the retired lock (the team's own lines stay; a file holding only APM's block
    goes), so a teammate's fresh-clone personal install leaves git status empty: no
    `D .gitattributes`, no rewritten block."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    if team_lines is not None:
        ana.write(".gitattributes", team_lines)
    assert ana.apm("install").returncode == 0
    attributes = ana.project / ".gitattributes"
    assert "linguist-generated" in attributes.read_text("utf-8")
    ana.commit_push("team on claude")

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    assert result.returncode == 0, args
    if team_lines is None:
        assert not attributes.exists(), f"an APM-only .gitattributes stayed: {args}"
    else:
        assert attributes.read_text("utf-8") == team_lines, f"a stale marking: {args}"
    ana.commit_push("the team commits no harness files")
    bob = world.dev("bob", harness="claude")

    installed = bob.apm("install")

    args = _evidence("bob", installed)
    assert installed.returncode == 0, args
    assert bob.status() == [], f"a personal install changed team files: {args}"


def test_removing_the_last_team_target_names_an_edited_skill_once(tmp_path: Path) -> None:
    """G1 S7 (#6976, I9): the migration keeps an edited skill file and its folder, and
    names the file once; the folder that only holds it is never a second Kept line."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    (ana.project / "CLAUDE.md").unlink()
    assert ana.apm("install").returncode == 0
    ana.commit_push("team on claude")
    edited = ana.project / ".claude" / "skills" / "lint" / "SKILL.md"
    edited.write_text(_skill("lint") + "My local note.\n", encoding="utf-8")

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    output = result.stdout + result.stderr
    assert result.returncode == 0, args
    assert edited.is_file(), args
    kept = [line for line in output.splitlines() if "Kept " in line]
    assert kept == [
        "Kept .claude/skills/lint/SKILL.md: it changed since APM deployed it. "
        "Delete it, or keep it as yours."
    ], f"the kept skill is not named exactly once: {args}"


def test_removing_the_last_team_harness_keeps_the_users_apm_yml_comments(tmp_path: Path) -> None:
    """S1 (QL 21:47): `apm targets remove` that empties the team rewrites only
    ``targets:``; the user's comments and every other key keep their bytes."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[claude]")
    # A block list: ruamel hangs the item's note and the comment after the list on
    # the item the removal drops (the S1 shape; a flow list holds no item comment).
    manifest = ana.project / "apm.yml"
    before = manifest.read_text(encoding="utf-8").replace(
        "targets: [claude]\n",
        "targets:\n  - claude  # the team harness\n# a trailing user comment\n",
    )
    assert "  - claude  # the team harness\n" in before
    manifest.write_text(before, encoding="utf-8")
    assert ana.apm("install").returncode == 0
    assert manifest.read_text(encoding="utf-8") == before

    result = ana.apm("targets", "remove", "claude")

    args = _evidence("ana", result)
    after = manifest.read_text(encoding="utf-8")
    assert result.returncode == 0, f"empty team set refused: {args}"
    assert "targets: []" in after, args
    assert unowned_manifest_bytes_kept(before, after, {"targets"}) == [], (after, args)


def test_targets_lists_a_deployed_personal_harness_as_personal_under_an_empty_team(
    tmp_path: Path,
) -> None:
    """D8 (#6976): under targets: [], `apm targets` shows bob's deployed claude as his
    personal harness, never as inactive, in the table and in --json; the team set stays
    empty and nothing is written."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[]", harness=None)
    assert ana.apm("install").returncode == 0
    ana.commit_push("team with no harness files")
    bob = world.dev("bob", harness="claude")
    installed = bob.apm("install")
    assert installed.returncode == 0, _evidence("bob", installed)
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file()
    before = bob.snapshot()

    table = bob.apm("targets")
    listed = bob.apm("targets", "--json")

    args = (_evidence("bob", table), _evidence("bob", listed))
    assert table.returncode == 0 and listed.returncode == 0, args
    rows = {row["target"]: row for row in json.loads(listed.stdout)}
    assert rows["claude"]["status"] == "personal", args
    assert [name for name, row in rows.items() if row["status"] == "active"] == [], args
    line = next(line for line in table.stdout.splitlines() if line.split()[:1] == ["claude"])
    assert "personal" in line and "inactive" not in line, args
    assert bob.snapshot() == before, args


def test_a_harness_the_team_adopts_then_drops_is_personal_again(tmp_path: Path) -> None:
    """#6976 (D8 family): bob's personal claude is adopted by `apm targets add claude`,
    installed for the team, then dropped by `apm targets remove claude`. The removal
    retires the team copies, and bob's next install deploys his own claude again: it is
    listed as personal and his git status stays clean."""
    world = TeamWorld(tmp_path)
    ana = _team(world, "[]", harness=None)
    assert ana.apm("install").returncode == 0
    ana.commit_push("team with no harness files")
    bob = world.dev("bob", harness="claude")
    assert bob.apm("install").returncode == 0
    skill = bob.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert skill.is_file()
    assert bob.apm("targets", "add", "claude").returncode == 0
    assert bob.apm("install").returncode == 0
    removed = bob.apm("targets", "remove", "claude")
    assert removed.returncode == 0, _evidence("bob", removed)
    bob.git("checkout", "--", "apm.yml", "apm.lock.yaml")  # bob keeps the team's files

    installed = bob.apm("install")

    args = _evidence("bob", installed)
    assert installed.returncode == 0, args
    assert skill.is_file(), f"bob's personal claude was not deployed again: {args}"
    listed = {
        row["target"]: row["status"] for row in json.loads(bob.apm("targets", "--json").stdout)
    }
    assert listed["claude"] == "personal", (listed, args)
    assert bob.status() == [], (bob.status(), args)


_HELD_WRITE_FAILS = """
import apm_cli.install.overlay_choice as _choice

_real = _choice._write_state


def _fail_held(project_root, key, value):
    if key == "team_held":
        raise OSError(28, "No space left on device")
    return _real(project_root, key, value)


_choice._write_state = _fail_held
"""


def test_a_rerun_removal_still_releases_a_harness_the_team_no_longer_has(tmp_path: Path) -> None:
    """#6976 (PGM review, QL fold): the release of a harness the team dropped fails after
    apm.yml committed (the held-state write raises). Rerunning `apm targets remove claude`
    releases it, so bob's next install deploys his own claude again, and a second rerun
    changes nothing."""
    from tests.lifecycle import driver

    world = TeamWorld(tmp_path)
    ana = _team(world, "[]", harness=None)
    assert ana.apm("install").returncode == 0
    ana.commit_push("team with no harness files")
    bob = world.dev("bob", harness="claude")
    assert bob.apm("install").returncode == 0
    assert bob.apm("targets", "add", "claude").returncode == 0  # claude is held
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    plain = dict(bob.env)
    bob.env = {**plain, "APM_TEST_PRELOAD_FAULT": "1"}  # an injected fault (Law C marker)
    try:
        failed = driver.run(bob, ("targets", "remove", "claude"), preload=_HELD_WRITE_FAILS)
    finally:
        bob.env = plain
    assert failed.returncode != 0, _evidence("bob", failed)
    assert "claude" not in (bob.project / "apm.yml").read_text("utf-8"), _evidence("bob", failed)

    rerun = bob.apm("targets", "remove", "claude")

    args = _evidence("bob", rerun)
    assert rerun.returncode == 0, args
    released = state.read_bytes()
    again = bob.apm("targets", "remove", "claude")
    assert again.returncode == 0 and state.read_bytes() == released, _evidence("bob", again)
    installed = bob.apm("install")
    assert installed.returncode == 0, _evidence("bob", installed)
    listed = {r["target"]: r["status"] for r in json.loads(bob.apm("targets", "--json").stdout)}
    assert listed["claude"] == "personal", (listed, args)
    assert (bob.project / ".claude" / "skills" / "review" / "SKILL.md").is_file(), args
