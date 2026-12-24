"""Ownership: unmanaged and sibling assets survive every removal path (#4101).

PROMISE: P-LAW-ownership.preserve_unowned -- APM removes only what it
deployed; user files and other packages' files beside a removed package
survive byte for byte (source: tests/fixtures/lifecycle_bug_ledger/).
PROMISE: P-OWN-file-level-deploy-sync-cleanup -- a stale skill directory left
only for user content is released, not deleted (source: integration/base_integrator.py).
PROMISE: P-OWN-orphan-package-selection -- uninstall, prune and install
cleanup remove only orphaned packages (source: install/orphans.py).
PROMISE: P-OWN-target-scoped-deployed-file-contraction -- narrowing targets
removes only the dropped target's deployed files (source: install/manifest_reconcile.py).
PROMISE: P-OWN-legacy-mcp-ownership-key-migration -- MCP removal deletes only
the exact keys APM wrote (source: install/mcp/ownership.py).

Each row seeds unmanaged assets next to a victim package and a sibling
package, drives one removal path through ``driver.run`` with org policy on,
applies I1-I9 after every step and pins the exact changed set of the removal.

T-6b (#4564, #4565) crosses DEPLOYED in {edited, unowned,
present-provenance-unknown} with every other factor. The user's bytes are
declared (``Scenario.user_write``) and must survive (I1-X2). A gate that
keeps them is exempt from I4 only when announced and detected (I4-X2). A
refusal earns credit only when its pair is in ``EXPECTED_REFUSALS``. TGT
reads the declared target set before the step (one target is single, two or
more are multi): narrowed = the step drops at least one previously declared
target; it may add others (a switch counts as narrowed); widened = it adds
at least one and drops none. A native plugin under ~/.agents/plugins is an
APM-managed, fingerprinted unit, so an edit inside it is restored and
announced. Hooks, canvas and LSP entries deploy into the user's project
config, where an edit is user content (#4626).
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
import subprocess
from pathlib import PurePosixPath

import pytest
import yaml

from tests.lifecycle.scenarios._kit import (
    PROJECT_HOME_ALLOWED,
    Scenario,
    Tree,
    assert_changes,
    credits,
    serve_repository,
)
from tests.lifecycle.world import use_policy, use_registry
from tests.lifecycle.world.packages import INERT_COMMAND, LSP_SERVER
from tests.lifecycle.world.services import REGISTRY_SERVER
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I4",
        "P-INV-I5",
        "P-LAW-ownership.preserve_unowned",
        "P-OWN-file-level-deploy-sync-cleanup",
        "P-OWN-orphan-package-selection",
        "P-OWN-target-scoped-deployed-file-contraction",
        "P-OWN-legacy-mcp-ownership-key-migration",
    ),
]

USER_MCP = "user-mcp"
_USER_SKILL = "---\nname: user-own\ndescription: The user's own skill.\n---\n\nMine.\n"


def _unmanaged(project) -> Tree:
    """User files a removal must never touch, seeded before any install."""
    tree = Tree(project)
    tree.write(".agents/skills/user-own/SKILL.md", _USER_SKILL)
    tree.write(".claude/skills/user-own/SKILL.md", _USER_SKILL)
    tree.write(".github/hooks/user-hook.json", '{"hooks": {}}\n')
    tree.write(".github/instructions/user.instructions.md", "# Mine\n")
    servers = {"mcpServers": {USER_MCP: {"command": "user-server", "args": []}}}
    (project / ".mcp.json").write_text(json.dumps(servers, indent=2) + "\n", encoding="ascii")
    return tree


def _mcp_servers(project) -> set[str]:
    path = project / ".mcp.json"
    return set(json.loads(path.read_text(encoding="utf-8")).get("mcpServers", {}))


def _start(world, packages, **kwargs) -> tuple[Scenario, Tree]:
    use_policy(world, "allow")
    tree = _unmanaged(world.project)
    _track(world, ".claude/skills/user-own/SKILL.md")
    return Scenario(world, packages, policy="allow", **kwargs), tree


def _track(world, *paths: str) -> None:
    """Commit the user's own files: a tracked harness folder is the team's, never a
    developer's personal harness (harness_overlay.detected_choice)."""
    for args in (("add", "--", *paths), ("commit", "-q", "-m", "the user's own files")):
        subprocess.run(
            ("git", "-c", "user.name=user", "-c", "user.email=user@example.invalid", *args),
            cwd=world.project,
            env=world.env,
            capture_output=True,
            check=True,
        )


def _note(scenario: Scenario, tree: Tree, package: str) -> None:
    """A user note inside a managed skill directory, written after its deploy."""
    assert (scenario.world.project / f".agents/skills/{package}/SKILL.md").is_file()
    tree.write(f".agents/skills/{package}/NOTES.md", "my notes\n")


def _survives(scenario: Scenario, tree: Tree, label: str, *mcp: str) -> None:
    tree.assert_intact(label)
    servers = _mcp_servers(scenario.world.project)
    assert {USER_MCP, *mcp} <= servers, f"{label}: MCP entries lost: {sorted(servers)}"
    scenario.assert_deployed()
    scenario.finish()


@pytest.mark.parametrize("note", [False, True], ids=["clean-skill-dir", "user-note-in-skill-dir"])
def test_uninstall_keeps_unmanaged_and_sibling(lifecycle_world, note) -> None:
    scenario, tree = _start(lifecycle_world, ("p-skill", "p-exec"))
    scenario.run("install p-skill p-exec")
    scenario.run("approve p-exec")
    scenario.run("install")
    if note:
        _note(scenario, tree, "p-skill")

    # A user note in the skill directory is kept; the uninstall still succeeds.
    step = scenario.run("uninstall p-skill")
    assert_changes(
        step.changed,
        (
            "project:apm.yml",
            "project:apm.lock.yaml",
            "project:apm_modules/_local/p-skill*",
            "project:.agents/skills/p-skill/SKILL.md",
        ),
        label="uninstall p-skill",
    )
    tree.assert_intact("uninstall")
    _survives(scenario, tree, "uninstall", "p-exec-mcp")
    scenario.finish()


@pytest.mark.parametrize(
    ("removed", "survivor_mcp"),
    [("p-exec", ()), ("p-kit", ("p-exec-mcp",))],
    ids=["remove-exec-keep-kit", "remove-kit-keep-exec"],
)
def test_uninstalling_one_gated_package_keeps_the_gated_survivor(
    lifecycle_world, removed, survivor_mcp
) -> None:
    """Uninstall re-reads apm.yml after rewriting it (survivor gating, MCP and LSP
    sync); the approved survivor keeps its hooks, MCP and LSP servers, and only the
    removed package's leave."""
    scenario, tree = _start(lifecycle_world, ("p-exec", "p-kit"))
    scenario.run("install p-exec p-kit")
    scenario.run("approve p-exec")
    scenario.run("approve p-kit")
    scenario.run("install")

    scenario.run(f"uninstall {removed}")
    _survives(scenario, tree, f"uninstall {removed}", *survivor_mcp)
    mcp = json.loads((scenario.world.project / ".mcp.json").read_text(encoding="utf-8"))
    assert ("p-exec-mcp" in mcp["mcpServers"]) is (removed != "p-exec"), mcp


def test_an_edited_survivor_file_is_kept_when_a_sibling_is_uninstalled(
    lifecycle_world,
) -> None:
    """The survivor rebuild owns only the files still holding the lock's bytes: a
    survivor hook the user edited is kept byte-for-byte and reported, never rewritten."""
    scenario, tree = _start(lifecycle_world, ("p-exec", "p-kit"))
    scenario.run("install p-exec p-kit")
    scenario.run("approve p-exec")
    scenario.run("approve p-kit")
    scenario.run("install")
    hook = ".github/hooks/p-kit-session.json"
    edited = '{"hooks": {}, "version": 1}\n'
    scenario.user_write(hook, edited)

    step = scenario.run("uninstall p-exec")
    assert (scenario.world.project / hook).read_text(encoding="ascii") == edited
    # Kept, and never silently: the collision summary reports the kept file.
    assert "1 file skipped -- local files exist" in " ".join(step.output.split()), step.output
    tree.assert_intact("uninstall p-exec")
    scenario.finish()


def test_prune_keeps_unmanaged_and_sibling(lifecycle_world) -> None:
    scenario, tree = _start(lifecycle_world, ("p-skill", "p-exec"))
    scenario.run("install p-skill p-exec")
    scenario.run("approve p-exec")
    scenario.run("install")
    _note(scenario, tree, "p-skill")
    scenario.drop_from_manifest("p-skill")

    step = scenario.run("prune")
    assert_changes(
        step.changed,
        (
            "project:apm.lock.yaml",
            "project:apm_modules/_local/p-skill*",
            "project:.agents/skills/p-skill/SKILL.md",
        ),
        label="prune",
    )
    _survives(scenario, tree, "prune", "p-exec-mcp")


@pytest.mark.home_harnesses  # QL (#6608): home detection stays covered beside the default
def test_prune_keeps_unmanaged_and_sibling_with_home_harnesses(lifecycle_world) -> None:
    """The same cell with the developer's harness homes present: claude is personal, so
    prune also retires the dropped package's personal claude copy (its receipt and
    exclude line go with it); every unmanaged and sibling file still survives."""
    scenario, tree = _start(lifecycle_world, ("p-skill", "p-exec"))
    scenario.run("install p-skill p-exec")
    scenario.run("approve p-exec")
    scenario.run("install")
    _note(scenario, tree, "p-skill")
    scenario.drop_from_manifest("p-skill")

    step = scenario.run("prune")
    assert_changes(
        step.changed,
        (
            "project:apm.lock.yaml",
            "project:apm_modules/_local/p-skill*",
            "project:.agents/skills/p-skill/SKILL.md",
            "project:.claude/skills/p-skill/SKILL.md",
            _OVERLAY_STATE,
            "project:.git/info/exclude",
        ),
        label="prune",
    )
    _survives(scenario, tree, "prune", "p-exec-mcp")


def test_prune_retires_a_dropped_packages_personal_copy(lifecycle_world) -> None:
    """#5955 S4: the user's own untracked .claude makes claude a personal harness;
    prune retires a dropped package's personal copy as uninstall does, and the
    user's own skill beside it keeps its bytes."""
    use_policy(lifecycle_world, "allow")
    tree = _unmanaged(lifecycle_world.project)
    scenario = Scenario(lifecycle_world, ("p-skill",), policy="allow")
    scenario.run("install p-skill")
    personal = lifecycle_world.project / ".claude/skills/p-skill/SKILL.md"
    assert personal.is_file(), "the personal claude copy was not deployed"
    scenario.drop_from_manifest("p-skill")

    step = scenario.run("prune")

    assert step.result.returncode == 0, step.output
    assert not personal.exists(), step.output
    user_own = lifecycle_world.project / ".claude/skills/user-own/SKILL.md"
    assert user_own.read_text(encoding="utf-8") == _USER_SKILL
    tree.assert_intact("prune")
    scenario.finish()


def test_update_keeps_unmanaged_and_sibling(lifecycle_world) -> None:
    """``lifecycle/o-multi`` v1.1.0 drops skill o-gone; update retires only it."""
    repos = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    factory = LocalPackageFactory(lifecycle_world.root / "owned")
    multi = factory.create("o-multi", version="1.0.0")
    for name in ("o-multi", "o-gone"):
        body = f"---\nname: {name}\ndescription: Scenario skill {name}.\n---\n\nUse {name}.\n"
        factory.add_skill(multi, name, body)
    repository = repos.create("o-multi", source_tree=multi.root)
    repos.tag(repository, "v1.0.0", repos.commit(repository, message="o-multi v1.0.0"))
    serve_repository(lifecycle_world, "lifecycle/o-multi", repository.origin)
    specs = {
        "o-multi": "lifecycle/o-multi#^1.0.0",
        "p-skill": lifecycle_world.packages["p-skill"].spec,
    }
    scenario, tree = _start(lifecycle_world, specs, kinds={"o-multi": ("skill",)})
    scenario.run("install o-multi p-skill")
    _note(scenario, tree, "o-multi")
    gone = lifecycle_world.project / ".agents/skills/o-gone/SKILL.md"
    assert gone.is_file()
    shutil.rmtree(repository.worktree / "skills" / "o-gone")
    repos.tag(repository, "v1.1.0", repos.commit(repository, message="o-multi v1.1.0"))
    scenario.source_moved()

    step = scenario.run("update --yes")
    assert_changes(
        step.changed,
        (
            "project:apm.lock.yaml",
            "project:apm_modules/lifecycle/o-multi*",
            "project:.agents/skills/o-gone*",
        ),
        label="update drops o-gone",
    )
    assert not gone.exists()
    _survives(scenario, tree, "update")


def _personal_receipt(world) -> set[str]:
    """Paths the clone's personal receipt owns (.git/apm/harness-overlay.json)."""
    path = world.project / ".git/apm/harness-overlay.json"
    if not path.is_file():
        return set()
    state = json.loads(path.read_text(encoding="utf-8"))
    return set((state.get("receipt") or {}).get("files") or {})


def _served_o_multi(world):
    """lifecycle/o-multi v1.0.0 with skills o-multi and o-gone; returns (repos, repository)."""
    repos = LocalGitRepositoryFactory(world.root / "repos", env=world.env)
    factory = LocalPackageFactory(world.root / "owned")
    multi = factory.create("o-multi", version="1.0.0")
    for name in ("o-multi", "o-gone"):
        body = f"---\nname: {name}\ndescription: Scenario skill {name}.\n---\n\nUse {name}.\n"
        factory.add_skill(multi, name, body)
    repository = repos.create("o-multi", source_tree=multi.root)
    repos.tag(repository, "v1.0.0", repos.commit(repository, message="o-multi v1.0.0"))
    serve_repository(world, "lifecycle/o-multi", repository.origin)
    return repos, repository


@pytest.mark.parametrize("op", ["uninstall", "update", "target-narrow"])
def test_an_untracked_claude_keeps_the_users_skill(lifecycle_world, op) -> None:
    """QL ruling A, the realistic clone: the user's own .claude is untracked.

    uninstall/update: that folder makes claude a personal harness (#6608 T13);
    APM's personal copy is receipt-owned and the same command retires it.
    target-narrow: claude was the team's, so it leaves through left_team and
    never turns personal. Every way, the user's own skill keeps its bytes.
    """
    world = lifecycle_world
    use_policy(world, "allow")
    tree = _unmanaged(world.project)
    if op == "update":
        repos, repository = _served_o_multi(world)
        specs = {"o-multi": "lifecycle/o-multi#^1.0.0"}
        scenario = Scenario(world, specs, policy="allow", kinds={"o-multi": ("skill",)})
        scenario.run("install o-multi")
        mine = ".claude/skills/o-gone/SKILL.md"
    else:
        targets = ("copilot", "claude") if op == "target-narrow" else ("copilot",)
        scenario = Scenario(world, ("p-skill",), policy="allow", targets=targets)
        scenario.run("install p-skill")
        mine = ".claude/skills/p-skill/SKILL.md"
    copy = world.project / mine
    assert copy.is_file(), f"{op}: APM's claude copy was not deployed"
    if op != "target-narrow":
        assert mine in _personal_receipt(world), f"{op}: the personal copy has no receipt"

    if op == "uninstall":
        step = scenario.run("uninstall p-skill")
    elif op == "update":
        shutil.rmtree(repository.worktree / "skills" / "o-gone")
        repos.tag(repository, "v1.1.0", repos.commit(repository, message="o-multi v1.1.0"))
        scenario.source_moved()
        step = scenario.run("update --yes")
    else:
        scenario.set_targets("copilot")
        step = scenario.run("install")

    assert step.result.returncode == 0, step.output
    assert not copy.exists(), step.output
    assert mine not in _personal_receipt(world), step.output
    user_own = world.project / ".claude/skills/user-own/SKILL.md"
    assert user_own.read_text(encoding="utf-8") == _USER_SKILL
    tree.assert_intact(op)
    scenario.finish()


def test_target_narrow_keeps_unmanaged_and_sibling(lifecycle_world) -> None:
    scenario, tree = _start(lifecycle_world, ("p-skill", "p-child"), targets=("copilot", "claude"))
    scenario.run("install p-skill p-child")
    scenario.assert_deployed()

    scenario.set_targets("copilot")
    step = scenario.run("install")
    assert_changes(
        step.changed,
        (
            "project:apm.lock.yaml",
            "project:.claude/skills/p-skill*",
            "project:.claude/skills/p-child*",
            _OVERLAY_STATE,
        ),
        label="narrow to copilot",
    )
    _assert_left_team(scenario, "claude")
    _survives(scenario, tree, "target narrow")


# Clone-local overlay state: the narrow records the harness the team dropped, so
# APM's own leftovers never read as a personal harness (#5955 T13).
_OVERLAY_STATE = "project:.git/apm/harness-overlay.json"


def _assert_left_team(scenario: Scenario, *dropped: str) -> None:
    """left_team names exactly *dropped*, and a following install rewrites nothing (T1)."""
    path = scenario.world.project / ".git/apm/harness-overlay.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    assert state.get("left_team") == sorted(dropped), state
    again = scenario.run("install")
    assert_changes(again.changed, (), label="install after the narrow")


def _left_team(world) -> list:
    path = world.project / ".git/apm/harness-overlay.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return state.get("left_team") or []


def test_a_codex_narrow_keeps_a_shared_skill_root_for_the_remaining_team(lifecycle_world) -> None:
    """#6608 T13 (QL step C, shared-root safety): codex and copilot both deploy skills
    under .agents/skills. Narrowing [copilot, codex] to [copilot] remembers codex as
    left the team (its lock records, whatever folder they live in), so the empty
    .codex config folder never makes it personal, and copilot's shared skill keeps
    its bytes."""
    world = lifecycle_world
    use_policy(world, "allow")
    scenario = Scenario(world, ("p-skill",), policy="allow", targets=("copilot", "codex"))
    scenario.run("install p-skill")
    shared = world.project / ".agents/skills/p-skill/SKILL.md"
    before = shared.read_bytes()
    (world.project / ".codex").mkdir(exist_ok=True)  # codex's config dir, made on first run

    scenario.set_targets("copilot")
    step = scenario.run("install")

    assert step.result.returncode == 0, step.output
    assert shared.read_bytes() == before, step.output
    assert "codex yours" not in " ".join(step.output.split()), step.output
    assert _left_team(world) == ["codex"], step.output
    scenario.finish()


def test_a_codex_narrow_retires_its_own_skills_and_keeps_an_edited_one(lifecycle_world) -> None:
    """#6608 T13 (QL step C): narrowing [claude, codex] to [claude] retires codex's
    .agents/skills copies as a team narrow (a lock-recorded harness is never demoted
    to personal by its empty .codex folder); a codex copy the user edited is kept."""
    world = lifecycle_world
    use_policy(world, "allow")
    scenario = Scenario(world, ("p-skill", "p-child"), policy="allow", targets=("claude", "codex"))
    scenario.run("install p-skill p-child")
    gone = world.project / ".agents/skills/p-skill/SKILL.md"
    claude_copy = world.project / ".claude/skills/p-skill/SKILL.md"
    assert gone.is_file() and claude_copy.is_file()
    claude_before = claude_copy.read_bytes()
    (world.project / ".codex").mkdir(exist_ok=True)  # codex's config dir, made on first run
    edited = ".agents/skills/p-child/SKILL.md"
    mine = "---\nname: p-child\ndescription: My edit.\n---\n\nMine now.\n"
    scenario.user_write(edited, mine)

    scenario.set_targets("claude")
    step = scenario.run("install")

    assert step.result.returncode == 0, step.output
    assert not gone.exists(), step.output
    assert (world.project / edited).read_text(encoding="utf-8") == mine, step.output
    assert claude_copy.read_bytes() == claude_before, step.output
    assert "codex yours" not in " ".join(step.output.split()), step.output
    assert _left_team(world) == ["codex"], step.output
    scenario.finish()


_PLUGIN_ROOT = ".agents/plugins/p-native-claude-bin"
_PLUGIN_BIN = f"{_PLUGIN_ROOT}/bin/p-native-claude-bin"


# How the first commands after dropping claude reach the lock: a full install; `apm
# lock` (keeps the plugin, it touches no deployed state) then install; a partial
# install of another package, which merges the untouched plugin's row (#4744).
_NARROW_PATHS = {
    "install": ((), "install --trust-bin", ()),
    "lock-then-install": (("lock",), "install --trust-bin", ()),
    "partial-install": (
        (),
        "install --trust-bin p-skill",
        ("home:.apm/apm.yml", "home:.apm/apm_modules/*", "home:.agents/skills/p-skill*"),
    ),
}


def _deployed_plugin_bin(world) -> Scenario:
    """User scope, targets [copilot, claude]: p-native-claude-bin deployed with its bin/."""
    use_policy(world, "allow")
    specs = {
        "p-native-claude-bin": world.packages["p-native-claude-bin:git"].spec,
        "p-skill": world.packages["p-skill"].spec,
    }
    scenario = Scenario(world, specs, scope="user", targets=("copilot", "claude"), policy="allow")
    scenario.run("install p-native-claude-bin")
    scenario.run("approve p-native-claude-bin")
    scenario.run("install --trust-bin")
    assert (world.home / _PLUGIN_BIN).is_file()
    return scenario


def _assert_plugin_unowned(scenario: Scenario) -> None:
    lock = scenario.lock_path.read_text(encoding="utf-8")
    assert _PLUGIN_ROOT not in lock, "the lock still claims the retired plugin files"
    settings_path = scenario.world.home / ".claude/settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert not settings.get("enabledPlugins"), settings


@pytest.mark.parametrize("path", sorted(_NARROW_PATHS))
def test_target_narrow_retires_a_user_scope_plugin_bin(lifecycle_world, path) -> None:
    """#4744: dropping claude retires the plugin bin/ only claude received; the rest stays."""
    scenario = _deployed_plugin_bin(lifecycle_world)
    home = lifecycle_world.home
    kept = sorted(
        item.relative_to(home).as_posix()
        for item in (home / ".agents/skills").rglob("*")
        if item.is_file()
    )

    scenario.set_targets("copilot")
    before, line, extra = _NARROW_PATHS[path]
    for command in before:
        scenario.run(command)
        assert (home / _PLUGIN_BIN).is_file(), f"{command} touched deployed state"
        lock = scenario.lock_path.read_text(encoding="utf-8")
        assert _PLUGIN_ROOT in lock, f"{command} dropped the ownership of a deployed plugin"
    step = scenario.run(line)
    assert not (home / _PLUGIN_BIN).exists(), f"dropping claude left the plugin bin\n{step.output}"
    _assert_plugin_unowned(scenario)
    # The plugin root and its Claude registration (catalog and settings) retire together.
    assert_changes(
        step.changed,
        (
            "home:.apm/apm.lock.yaml",
            "home:.agents/plugins/*",
            "home:.claude/settings.json",
            *extra,
        ),
        label=path,
    )
    for item in kept:
        assert (home / item).is_file(), f"narrowing removed the copilot output {item}"
    scenario.finish()


def test_target_narrow_keeps_an_edited_plugin_bin_and_says_so(lifecycle_world) -> None:
    """#4744 control: a bin/ the user edited is kept and reported; ownership still retires."""
    scenario = _deployed_plugin_bin(lifecycle_world)
    edited = (lifecycle_world.home / _PLUGIN_BIN).read_text(encoding="ascii") + "# mine\n"
    scenario.user_write(_PLUGIN_BIN, edited)
    scenario.set_targets("copilot")
    step = scenario.run("install --trust-bin")
    assert (lifecycle_world.home / _PLUGIN_BIN).read_text(encoding="ascii") == edited
    assert "Kept ~/.agents/plugins/p-native-claude-bin: its files changed" in step.output, (
        step.output
    )
    _assert_plugin_unowned(scenario)
    scenario.finish()


def test_frozen_refuses_a_dropped_claude_native_plugin(lifecycle_world) -> None:
    """#4744: --frozen refuses the target mismatch (as for files, #4517) and changes nothing."""
    scenario = _deployed_plugin_bin(lifecycle_world)
    scenario.set_targets("copilot")
    step = scenario.run("install --frozen", exit=1)
    assert "no longer declares target(s) claude" in step.output, step.output
    assert _PLUGIN_ROOT in step.output, step.output
    assert_changes(step.changed, (), label="frozen refusal")
    assert (lifecycle_world.home / _PLUGIN_BIN).is_file()
    scenario.run("install --trust-bin")
    assert not (lifecycle_world.home / _PLUGIN_BIN).exists()
    _assert_plugin_unowned(scenario)
    scenario.finish()


_NATIVE = "p-native-claude"
# Harness -> the project settings file that enables a whole-deployed plugin (#4559).
_NATIVE_SETTINGS = {"claude": ".claude/settings.json", "copilot": ".github/copilot/settings.json"}
_USER_PLUGIN = "user-own@user-marketplace"
# TGT -> (declared targets before the install, after it).
_NATIVE_NARROWINGS = {
    "single-narrowed": (("copilot",), ("claude",)),
    "multi-narrowed": (("copilot", "claude"), ("copilot",)),
}


def _native_unit(tgt: str) -> dict[str, str]:
    return {"OP": "install", "TGT": tgt, "SRC": "native-plugin", "PRIM": "skill"}


def _settings(scenario: Scenario, harness: str) -> dict:
    path = scenario.deploy_root / _NATIVE_SETTINGS[harness]
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


@pytest.mark.parametrize("tgt", sorted(_NATIVE_NARROWINGS))
def test_a_narrowed_target_retires_a_whole_plugins_enable_entry(lifecycle_world, tgt) -> None:
    """#4874: narrowing targets drops the dropped harness's APM enable entry and its
    marketplace; the remaining harness keeps the plugin and the user's own entries stay."""
    before, after = _NATIVE_NARROWINGS[tgt]
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, (_NATIVE,), targets=before, policy="allow")
    scenario.run(f"install {_NATIVE}")
    scenario.run(f"approve {_NATIVE}")
    scenario.run("install")
    for harness in _NATIVE_SETTINGS:
        document = _settings(scenario, harness)
        mine = [on for key, on in document.get("enabledPlugins", {}).items() if _NATIVE in key]
        assert mine == ([True] if harness in before else []), (harness, document)
        document.setdefault("enabledPlugins", {})[_USER_PLUGIN] = True
        path = scenario.deploy_root / _NATIVE_SETTINGS[harness]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")

    scenario.set_targets(*after)
    step = scenario.run("install", credit=[_native_unit(tgt)])
    assert (scenario.deploy_root / f".agents/plugins/{_NATIVE}").is_dir(), step.output
    for harness in _NATIVE_SETTINGS:
        document = _settings(scenario, harness)
        enabled = document.get("enabledPlugins", {})
        assert enabled.get(_USER_PLUGIN) is True, f"{harness} lost the user's entry: {enabled}"
        mine = {key: on for key, on in enabled.items() if key.split("@")[0] == _NATIVE}
        if harness in after:
            assert list(mine.values()) == [True], f"{harness}: {enabled}\n{step.output}"
            continue
        # A Copilot false is APM's suppression of a Claude-only plugin (registrar._suppression).
        assert True not in mine.values(), f"dropped {harness} still enables: {enabled}"
        markets = document.get("extraKnownMarketplaces", {})
        assert not [name for name in markets if name.startswith("apm-p-")], (harness, markets)
    scenario.finish()


def _deployed_native(world, targets: tuple[str, ...]) -> Scenario:
    use_policy(world, "allow")
    scenario = Scenario(world, (_NATIVE,), targets=targets, policy="allow")
    scenario.run(f"install {_NATIVE}")
    scenario.run(f"approve {_NATIVE}")
    scenario.run("install")
    return scenario


@pytest.mark.parametrize("clone", ["tracked", "untracked"])
def test_a_users_enable_in_an_undeclared_harness_is_kept(lifecycle_world, clone) -> None:
    """#4874 control: the user enables APM's plugin in Claude, which APM never declared
    it to; an install keeps that entry and its marketplace byte for byte.

    untracked: the user's own .claude then makes claude a personal harness (#6608
    T13), which never reaches the team's state: apm.lock.yaml keeps its bytes and
    native_declared stays the team's [copilot] (T1, P1).
    """
    scenario = _deployed_native(lifecycle_world, ("copilot",))
    copilot = _settings(scenario, "copilot")
    (key,) = [key for key in copilot["enabledPlugins"] if key.startswith(f"{_NATIVE}@")]
    market = key.split("@")[1]
    mine = {
        "enabledPlugins": {key: True},
        "extraKnownMarketplaces": {market: copilot["extraKnownMarketplaces"][market]},
    }
    scenario.user_write(_NATIVE_SETTINGS["claude"], json.dumps(mine, indent=2) + "\n")
    if clone == "tracked":
        _track(lifecycle_world, _NATIVE_SETTINGS["claude"])
    lock_path = lifecycle_world.project / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    settings = scenario.deploy_root / _NATIVE_SETTINGS["claude"]
    settings_before = settings.read_bytes()
    step = scenario.run("install")
    withheld = f"Not deploying {_NATIVE} to your claude: it is a native plugin"
    text = " ".join(step.output.split())
    if clone == "tracked":
        assert_changes(step.changed, (), label="install beside the user's enable")
        assert withheld not in text, step.output
    else:
        # The only write is the clone-local overlay state saving the personal choice.
        assert_changes(step.changed, (_OVERLAY_STATE,), label="install beside the user's enable")
        # A personal claude gets no native-plugin enable (QL P2); the run says so once.
        assert text.count(withheld) == 1, step.output
    lock_after = lock_path.read_bytes()
    assert lock_after == lock_before, "".join(
        difflib.unified_diff(
            lock_before.decode().splitlines(True), lock_after.decode().splitlines(True)
        )
    )
    assert settings.read_bytes() == settings_before, step.output
    lock = scenario.lock()
    (row,) = [dep for dep in lock.dependencies.values() if dep.native_plugin is not None]
    assert row.native_declared == ["copilot"], row.native_declared
    scenario.finish()


def test_frozen_refuses_a_narrowed_native_harness(lifecycle_world) -> None:
    """#4874: --frozen refuses retiring a dropped harness's enable entry and writes nothing."""
    scenario = _deployed_native(lifecycle_world, ("copilot", "claude"))
    scenario.set_targets("copilot")
    step = scenario.run("install --frozen", exit=1)
    assert "no longer declares target(s) claude" in step.output, step.output
    assert _NATIVE_SETTINGS["claude"] in step.output, step.output
    assert_changes(step.changed, (), label="frozen refusal")
    scenario.run("install")
    assert not _settings(scenario, "claude").get("enabledPlugins")
    scenario.finish()


_CI_MODES = pytest.mark.parametrize("ci", [False, True], ids=["local", "ci"])


@_CI_MODES
def test_frozen_replays_a_native_harness_its_target_flag_still_names(lifecycle_world, ci) -> None:
    """#4874 control: apm.yml declares claude and copilot and a --target run declared the
    plugin to claude; repeating that run with --frozen keeps Claude's entry and changes
    nothing. (#6608 T13/T1: claude must be the team's for APM to own its enable, so the
    world declares it; QL rule (e), a world input.)"""
    scenario = _deployed_native(lifecycle_world, ("copilot", "claude"))
    if ci:
        lifecycle_world.env["CI"] = "true"
    scenario.source_moved()  # The model has no --target override; this run widens.
    scenario.run("install --target claude,copilot")
    enabled = _settings(scenario, "claude").get("enabledPlugins", {})
    assert [on for key, on in enabled.items() if key.startswith(f"{_NATIVE}@")] == [True]
    step = scenario.run("install --frozen --target claude,copilot", exit=0)
    assert_changes(step.changed, (), label="frozen replay")
    assert _settings(scenario, "claude").get("enabledPlugins") == enabled
    scenario.finish()


@_CI_MODES
def test_a_personal_target_flag_gets_no_native_enable_and_replays_unchanged(
    lifecycle_world, ci
) -> None:
    """#6608 P2/T1 (QL rule (e)): with team [copilot], --target claude is the developer's
    personal harness. It gets no native-plugin enable (the enable lives in a shared
    settings file), the run says so once, the team lock keeps native_declared
    ["copilot"], and a --frozen replay of the same command changes nothing."""
    scenario = _deployed_native(lifecycle_world, ("copilot",))
    if ci:
        lifecycle_world.env["CI"] = "true"
    settings = scenario.deploy_root / _NATIVE_SETTINGS["claude"]
    withheld = f"Not deploying {_NATIVE} to your claude: it is a native plugin"
    override = "--target claude is outside this project's team targets"
    scenario.source_moved()  # The model has no --target override; this run widens.

    step = scenario.run("install --target claude,copilot")

    text = " ".join(step.output.split())
    assert step.result.returncode == 0, step.output
    enabled = _settings(scenario, "claude").get("enabledPlugins", {})
    assert not [key for key in enabled if key.startswith(f"{_NATIVE}@")], enabled
    assert text.count(withheld) == 1, step.output
    (row,) = [dep for dep in scenario.lock().dependencies.values() if dep.native_plugin]
    assert row.native_declared == ["copilot"], row.native_declared
    before = settings.read_bytes() if settings.is_file() else None

    frozen = scenario.run("install --frozen --target claude,copilot", exit=0)

    assert " ".join(frozen.output.split()).count(override) == 1, frozen.output
    assert_changes(frozen.changed, (), label="frozen replay of a personal --target")
    assert (settings.read_bytes() if settings.is_file() else None) == before
    scenario.finish()


def test_mcp_only_package_removal_keeps_unmanaged_and_sibling(lifecycle_world) -> None:
    factory = LocalPackageFactory(lifecycle_world.root / "owned")
    server = {
        "name": "o-mcp-mcp",
        "registry": False,
        "transport": "stdio",
        "command": "apm-lifecycle-inert-server",
        "args": ["--stdio"],
    }
    only = factory.create("o-mcp", version="1.0.0", mcp_dependencies=[server])
    specs = {"o-mcp": str(only.root), "p-exec": lifecycle_world.packages["p-exec"].spec}
    scenario, tree = _start(lifecycle_world, specs, kinds={"o-mcp": ("mcp",)})
    scenario.run("install o-mcp p-exec")
    scenario.run("approve o-mcp")
    scenario.run("approve p-exec")
    scenario.run("install")
    assert {"o-mcp-mcp", "p-exec-mcp"} <= _mcp_servers(lifecycle_world.project)
    (row,) = [r for r in scenario.lock().get_package_dependencies() if r.name == "o-mcp"]
    assert not row.deployed_files, "the MCP-only package owns no files"

    step = scenario.run("uninstall o-mcp")
    assert_changes(
        step.changed,
        (
            "project:apm.yml",
            "project:apm.lock.yaml",
            "project:apm_modules/_local/o-mcp*",
            "project:.mcp.json",
        ),
        label="uninstall MCP-only package",
    )
    assert "o-mcp-mcp" not in _mcp_servers(lifecycle_world.project)
    _survives(scenario, tree, "MCP-only uninstall", "p-exec-mcp")


# -- DEPLOYED x operation pairs (#4101) ------------------------------------------
#
# Each row puts p-skill's deployed skill in one DEPLOYED state the user made
# (Scenario.user_write, I1-X2) and drives one operation. A credited step
# proves the pair: the user's bytes survive (keep) and the step changes
# exactly the pinned set; a declared refusal (EXPECTED_REFUSALS) changes
# nothing and names its cause.

_SKILL = ".agents/skills/p-skill/SKILL.md"
_KEEP = {"project": (_SKILL,)}
# The p-skill unit every subject step acts on: a local-path skill, one target.
# A plain file with no executable beside it reads GATE=none (U2).
_UNIT = {
    "SRC": "local-path",
    "PRIM": "skill",
    "SCOPE": "project",
    "TGT": "single-unchanged",
    "GATE": "none",
}


def _pair(deployed: str, **factors: str) -> dict[str, str]:
    return {"DEPLOYED": deployed, **factors}


_EDITED_OPS = {
    "install": _pair("edited", OP="install", LOCK="consistent", **_UNIT),
    "dry-run": _pair("edited", DRYRUN="on"),
    "update-flag": _pair("edited", UPDATE="on"),
    "select": _pair("edited", SELECT="on"),
    "audit": _pair("edited", OP="audit"),
    "compile": _pair("edited", OP="compile"),
    "lock": _pair("edited", OP="lock"),
    "update": _pair("edited", OP="update"),
    "frozen": _pair("edited", FROZEN="on"),
    "uninstall": _pair("edited", OP="uninstall"),
    "prune": _pair("edited", OP="prune"),
}


def _edited(world) -> Scenario:
    use_policy(world, "allow")
    scenario = Scenario(world, ("p-skill", "p-child"), policy="allow")
    scenario.run("install p-skill")
    edited = (world.project / _SKILL).read_text(encoding="ascii") + "\nMy own note.\n"
    scenario.user_write(_SKILL, edited)
    scenario.source_moved()
    return scenario


def _still(scenario: Scenario, line: str, credit: dict[str, str], **kwargs) -> None:
    """A step that keeps the user's bytes and changes nothing durable."""
    step = scenario.run(line, credit=[credit], keep=_KEEP, **kwargs)
    assert_changes(step.changed, (), label=line)


def test_an_edited_deployed_skill_survives_every_operation(lifecycle_world) -> None:
    scenario = _edited(lifecycle_world)
    ops = _EDITED_OPS
    _still(scenario, "install", ops["install"])
    _still(scenario, "install --dry-run", ops["dry-run"])
    _still(scenario, "install --update", ops["update-flag"])
    _still(scenario, "install p-skill", ops["select"])
    _still(scenario, "audit", ops["audit"], read_only=True)
    _still(scenario, "compile", ops["compile"], read_only=True)
    _still(scenario, "lock", ops["lock"])
    _still(scenario, "update --yes", ops["update"])
    scenario.source_moved()
    scenario.run("install --frozen", exit=1, credit=[ops["frozen"]], keep=_KEEP, refusal=True)
    scenario.run("uninstall p-skill", exit=1, credit=[ops["uninstall"]], keep=_KEEP, refusal=True)

    # Orphaned by hand, the package is pruned; the edited skill stays the user's.
    scenario.drop_from_manifest("p-skill")
    step = scenario.run("prune", credit=[ops["prune"]], keep=_KEEP)
    assert_changes(
        step.changed,
        ("project:apm.lock.yaml", "project:apm_modules/_local/p-skill*"),
        label="prune an edited orphan",
    )
    scenario.finish()


def test_force_replaces_an_edited_deployed_skill(lifecycle_world) -> None:
    scenario = _edited(lifecycle_world)
    scenario.release_user_write(_SKILL)  # the user asks APM to overwrite it
    step = scenario.run("install --force", credit=[_pair("edited", FORCE="on")])
    assert_changes(step.changed, (f"project:{_SKILL}",), label="install --force")
    assert "My own note." not in (lifecycle_world.project / _SKILL).read_text(encoding="ascii")
    scenario.finish()


_USER_SKILL_AT_PATH = "---\nname: p-skill\ndescription: The user's own p-skill.\n---\n\nMine.\n"
_UNOWNED_OPS = {
    "dry-run": _pair("unowned", DRYRUN="on", LOCK="consistent", **_UNIT),
    "install": _pair("unowned", OP="install"),
    "frozen": _pair("unowned", FROZEN="on"),
    "update-flag": _pair("unowned", UPDATE="on"),
    "select": _pair("unowned", SELECT="on"),
    "audit": _pair("unowned", OP="audit"),
    "compile": _pair("unowned", OP="compile"),
    "lock": _pair("unowned", OP="lock"),
    "update": _pair("unowned", OP="update"),
    "uninstall": _pair("unowned", OP="uninstall"),
    "prune": _pair("unowned", OP="prune"),
}


def test_a_user_file_at_a_package_path_survives_every_operation(lifecycle_world) -> None:
    """The user's own file sits where p-skill would deploy; APM never adopts it."""
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, ("p-skill", "p-child"), policy="allow")
    scenario.user_write(_SKILL, _USER_SKILL_AT_PATH)
    scenario.run("install p-child")
    ops = _UNOWNED_OPS
    _still(scenario, "install --dry-run p-skill", ops["dry-run"])
    scenario.run("install p-skill", exit=1, credit=[ops["install"]], keep=_KEEP, refusal=True)
    _still(scenario, "install --frozen", ops["frozen"])
    _still(scenario, "install --update", ops["update-flag"])
    _still(scenario, "install p-child", ops["select"])
    _still(scenario, "audit", ops["audit"], read_only=True)
    _still(scenario, "compile", ops["compile"], read_only=True)
    _still(scenario, "lock", ops["lock"])
    _still(scenario, "update --yes", ops["update"])
    step = scenario.run("uninstall p-child", credit=[ops["uninstall"]], keep=_KEEP)
    assert_changes(
        step.changed,
        (
            "project:apm.yml",
            "project:apm.lock.yaml",
            "project:apm_modules/_local/p-child*",
            "project:.agents/skills/p-child*",
        ),
        label="uninstall beside a user file",
    )
    _still(scenario, "prune", ops["prune"])
    scenario.finish()


_UNKNOWN_OPS = {
    "dry-run": _pair("present-provenance-unknown", DRYRUN="on", **_UNIT),
    "audit": _pair("present-provenance-unknown", OP="audit"),
    "compile": _pair("present-provenance-unknown", OP="compile"),
    "frozen": _pair("present-provenance-unknown", FROZEN="on"),
    "install": _pair("present-provenance-unknown", OP="install"),
    "lock": _pair("present-provenance-unknown", OP="lock"),
    "update-flag": _pair("present-provenance-unknown", UPDATE="on"),
    "select": _pair("present-provenance-unknown", SELECT="on"),
    "force": _pair("present-provenance-unknown", FORCE="on"),
}


def _forget_lock(scenario: Scenario) -> None:
    """The lockfile is lost (a fresh checkout without it): deployed files, provenance unknown."""
    scenario.lock_path.unlink()
    scenario.model = scenario.model.with_lock("absent")


def test_deployed_files_without_a_lock_survive_every_operation(lifecycle_world) -> None:
    """Without a lockfile APM cannot prove it wrote p-skill's files; it keeps their bytes."""
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, ("p-skill",), policy="allow")
    scenario.run("install p-skill")
    scenario.user_write(_SKILL, (lifecycle_world.project / _SKILL).read_text(encoding="ascii"))
    _forget_lock(scenario)
    ops = _UNKNOWN_OPS
    _still(scenario, "install --dry-run", ops["dry-run"])
    _still(scenario, "audit", ops["audit"], read_only=True)
    _still(scenario, "compile", ops["compile"], read_only=True)
    scenario.run("install --frozen", exit=1, credit=[ops["frozen"]], keep=_KEEP, refusal=True)
    for line, key in (
        ("lock", "lock"),
        ("install", "install"),
        ("install --update", "update-flag"),
        ("install p-skill", "select"),
        ("install --force", "force"),
    ):
        step = scenario.run(line, credit=[ops[key]], keep=_KEEP)
        assert_changes(step.changed, ("project:apm.lock.yaml",), label=line)
        _forget_lock(scenario)
    scenario.finish()


_DEPLOYED_STATES = ("edited", "unowned", "present-provenance-unknown")
# Operations that act beside p-skill, never on it.
_BESIDE_OPS = ("mcp-install", "bundle-install", "approve-deny", "marketplace", "pack")


def _beside_credits(deployed: str) -> list[dict[str, str]]:
    git = {"SRC": "git", "PRIM": "skill"}
    rows = [_pair(deployed, OP=op) for op in _BESIDE_OPS]
    return [_pair(deployed, **git), *rows] if deployed != "unowned" else rows


def _git_skill_in(world, deployed: str) -> Scenario:
    """p-skill from git, its deployed skill in *deployed* state (the user's bytes)."""
    use_policy(world, "allow")
    specs = {
        "p-skill": world.packages["p-skill:git"].spec,
        "p-exec": world.packages["p-exec"].spec,
        "p-exec-bundle": world.packages["p-exec:bundle"].spec,
    }
    kinds = {"p-exec-bundle": ("hook", "mcp", "bin")}
    scenario = Scenario(world, specs, policy="allow", kinds=kinds)
    if deployed == "unowned":
        scenario.user_write(_SKILL, _USER_SKILL_AT_PATH)
        return scenario
    scenario.run("install p-skill")
    text = (world.project / _SKILL).read_text(encoding="ascii")
    scenario.user_write(_SKILL, text + "\nMy own note.\n" if deployed == "edited" else text)
    if deployed == "present-provenance-unknown":
        _forget_lock(scenario)
    scenario.source_moved()
    return scenario


@pytest.mark.parametrize("deployed", _DEPLOYED_STATES)
def test_operations_beside_a_users_skill_keep_its_bytes(lifecycle_world, deployed) -> None:
    scenario = _git_skill_in(lifecycle_world, deployed)
    credit = {row.get("OP", "subject"): row for row in _beside_credits(deployed)}
    unknown = deployed == "present-provenance-unknown"

    def act(line: str, key: str, changes: tuple[str, ...], **kwargs) -> None:
        scenario.source_moved()  # the user asks for something new
        step = scenario.run(line, credit=[credit[key]], keep=_KEEP, **kwargs)
        assert_changes(step.changed, changes, label=f"{line}\n{step.output}")
        if unknown and scenario.lock_path.exists():
            _forget_lock(scenario)  # stay without a lockfile for the next row

    if "subject" in credit:
        act("install", "subject", ("project:apm.lock.yaml",) if unknown else ())
    if deployed == "edited":
        # pack verifies every installed file against the lock before it writes.
        scenario.run("pack", exit=1, credit=[credit["pack"]], keep=_KEEP, refusal=True)
    elif unknown:
        # #7443: declared dependencies and no lock -- pack refuses, naming its remedy;
        # the remedy run as printed locks them, and pack then builds, the skill kept.
        refused = scenario.run(
            "pack",
            exit=1,
            credit=[credit["pack"]],
            keep=_KEEP,
            refusal=True,
            says=("apm.lock.yaml not found -- run 'apm install'",),
        )
        assert "then pack again" in refused.output, refused.output
        locked = scenario.run("install", keep=_KEEP)
        assert_changes(locked.changed, ("project:apm.lock.yaml",), label=locked.output)
        packed = scenario.run("pack", exit=0, keep=_KEEP)
        assert_changes(packed.changed, ("project:.github/plugin*", "project:build*"), label="pack")
        _forget_lock(scenario)  # stay without a lockfile for the next row
    else:
        act("pack", "pack", ("project:.github/plugin*", "project:build*"))
    inline = f"install --mcp p-inline -- {INERT_COMMAND} --stdio"
    # The first MCP write records its evidence against this checkout's
    # installation identity, created here when nothing was deployed before (#4737).
    identity = ("project:.apm-local*",) if deployed == "unowned" else ()
    act(
        inline,
        "mcp-install",
        ("project:.mcp.json", "project:apm.yml", "project:apm.lock.yaml", *identity),
    )
    act("install p-exec-bundle", "bundle-install", ("project:apm_modules*",))
    scenario.run("install p-exec")
    if unknown:
        _forget_lock(scenario)
    if unknown:
        # Without a lockfile APM cannot show p-exec installed, so it approves nothing.
        scenario.run("approve p-exec", exit=1, credit=[credit["approve-deny"]], refusal=True)
    else:
        act("approve p-exec", "approve-deny", ("project:apm.yml",))
    act(
        f"marketplace add {lifecycle_world.services.marketplace_url}",
        "marketplace",
        ("home:.apm/cache*", "home:.apm/marketplaces.json", "home:.apm/marketplaces.lock"),
        forbidden={"project": ("*",)},
        allowed={},
    )
    scenario.finish()


# -- executable primitives --------------------------------------------------------

_HOOK = ".github/hooks/p-exec-session.json"
_CANVAS = ".github/extensions/p-canvas/extension.mjs"
_LSP = ".github/lsp.json"
_EXEC = ("p-exec", "p-canvas", "p-lsp")


def _deployed_executables(world, packages=_EXEC) -> Scenario:
    """*packages* installed and approved: every executable deployed (GATE=allowed)."""
    use_policy(world, "allow")
    scenario = Scenario(world, packages, policy="allow")
    scenario.run("install " + " ".join(packages))
    for package in packages:
        scenario.run(f"approve {package}")
    scenario.run("install")
    return scenario


def _with(path: str, old: str, new: str, world) -> str:
    text = (world.project / path).read_text(encoding="ascii")
    assert old in text, (path, text)
    return text.replace(old, new)


_EDITED_EXEC = [
    _pair("edited", PRIM=prim, GATE="allowed", SRC="local-path")
    for prim in ("hook", "canvas", "lsp")
]


def test_edited_executable_files_are_kept(lifecycle_world) -> None:
    """#4626: install keeps an edited hook, canvas or LSP entry and names each one."""
    scenario = _deployed_executables(lifecycle_world)
    world = lifecycle_world
    scenario.user_write(_HOOK, _with(_HOOK, "echo p-exec", "echo my-own-hook", world))
    scenario.user_write(_CANVAS, _with(_CANVAS, "'p-canvas'", "'my-canvas'", world))
    scenario.user_write(_LSP, _with(_LSP, '"--stdio"', '"--my-flag"', world))
    scenario.source_moved()
    step = scenario.run("install", credit=_EDITED_EXEC)
    assert step.result.returncode == 0, step.output
    for subject in (_HOOK, _CANVAS, f"LSP server '{LSP_SERVER}' in {_LSP}"):
        assert f"Kept {subject}:" in step.output, (subject, step.output)
    scenario.finish()


def _drop_approval(scenario: Scenario, package: str) -> None:
    """The user drops *package*'s approval from apm.yml; the gate stays on."""
    manifest = scenario.world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["executables"]["allow"] = {
        key: value for key, value in data["executables"]["allow"].items() if package not in key
    }
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    scenario.model = scenario.model.revoke(package, scenario.kinds[package])


_SOLO_HOOK = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo h"}]}]}}


def _hook_package(world) -> Scenario:
    """h-hook: one hook and nothing else, installed and approved."""
    factory = LocalPackageFactory(world.root / "hook-only")
    package = factory.create("h-hook", version="1.0.0")
    factory.add_hook(package, "session", _SOLO_HOOK)
    use_policy(world, "allow")
    kinds = {"h-hook": ("hook",)}
    scenario = Scenario(world, {"h-hook": str(package.root)}, kinds=kinds, policy="allow")
    scenario.run("install h-hook")
    scenario.run("approve h-hook")
    scenario.run("install")
    return scenario


def _deny_in_manifest(scenario: Scenario, package: str) -> None:
    """A deny for *package* arrives in apm.yml (a teammate's commit), replacing its approval."""
    manifest = scenario.world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    allow = data["executables"]["allow"]
    keys = [key for key in allow if package in key]
    assert keys, f"no approval of {package} in {allow}"
    deny = data["executables"].setdefault("deny", {})
    for key in keys:
        del allow[key]
        deny[key] = {"hooks": True}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    scenario.model = scenario.model.deny(package, scenario.kinds[package])


# GATE level -> the gate change, made before (revoked, unapproved) or after
# (denied) the lockfile is lost: a deny that arrives with no lockfile finds no
# recorded deployment, so it reads as denied-executable.
_CLOSED_GATES = ("denied-executable", "revoked-after-deploy", "unapproved-exec")


@pytest.mark.parametrize("gate", _CLOSED_GATES)
def test_a_closed_gate_retires_a_hook_without_a_lock(lifecycle_world, gate) -> None:
    scenario = _hook_package(lifecycle_world)
    hook = lifecycle_world.project / ".github/hooks/h-hook-session.json"
    assert hook.is_file()
    if gate == "revoked-after-deploy":
        scenario.run("deny h-hook")
    elif gate == "unapproved-exec":
        _drop_approval(scenario, "h-hook")
    _forget_lock(scenario)
    if gate == "denied-executable":
        _deny_in_manifest(scenario, "h-hook")
    step = scenario.run("install", credit=_closed_gate_credit(gate))
    assert not hook.exists(), step.output
    scenario.finish()


def _closed_gate_credit(gate: str) -> list[dict[str, str]]:
    return [
        _pair("present-provenance-unknown", PRIM="hook", GATE=gate),
        {"LOCK": "absent", "PRIM": "hook", "GATE": gate},
    ]


_WITHHELD_GATE = "denied-executable"


def test_a_withheld_hook_a_checkout_brings_back_is_kept_announced_and_detected(
    lifecycle_world,
) -> None:
    """A gated package's hook file restored by a checkout without a lockfile stays put.

    No lock record proves APM wrote it, so install keeps it but names it, and
    ``audit --ci`` fails naming it until the file is gone.
    """
    scenario = _hook_package(lifecycle_world)
    rel = ".github/hooks/h-hook-session.json"
    hook = lifecycle_world.project / rel
    committed = hook.read_bytes()
    scenario.run("deny h-hook")
    scenario.run("install")
    assert not hook.exists()
    scenario.user_write(rel, committed.decode("ascii"))
    _forget_lock(scenario)
    # The deny is recorded and nothing of h-hook is deployed: a denied executable.
    assert scenario.model.gate("h-hook", "hook") == "denied"
    install = scenario.run(
        "install",
        credit=[_pair("present-provenance-unknown", PRIM="hook", GATE=_WITHHELD_GATE)],
        keep={"project": (rel,)},
        says=[rf"Kept {re.escape(rel)}: APM has no record"],
    )
    assert hook.read_bytes() == committed
    said = " ".join(install.output.split())
    assert (
        f"Kept {rel}: APM has no record of who wrote this file (it may be yours), and any "
        f"hook in it still runs. If you do not want it to run, delete {rel}. A later install "
        "writes it again if h-hook's hooks are allowed."
    ) in said, said
    audit = scenario.run("audit --ci", read_only=True, exit=1)
    text = " ".join(audit.output.split())
    assert re.search(rf"{re.escape(rel)}: hook path of \S*h-hook \(hooks denied\)", text), text
    assert "delete each named file you did not write yourself" in text, text
    # The printed remedy: delete the file, then the advised audit passes.
    hook.unlink()
    scenario.release_user_write(rel)
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


@pytest.mark.parametrize("gate", ["revoked-after-deploy", "unapproved-exec"])
def test_an_edited_hook_outlives_a_closed_gate_announced_and_detected(
    lifecycle_world, gate
) -> None:
    """A closed gate removes the package's executables but keeps the user's edit.

    The kept hook holds the user's bytes only; install says it kept it and
    ``audit --ci`` fails naming it, so the user is never left unaware.
    """
    scenario = _deployed_executables(lifecycle_world, ("p-exec",))
    scenario.user_write(_HOOK, _with(_HOOK, "echo p-exec", "echo my-own-hook", lifecycle_world))
    if gate == "revoked-after-deploy":
        scenario.run("deny p-exec")
    else:
        _drop_approval(scenario, "p-exec")
    scenario.source_moved()
    scenario.run(
        "install",
        credit=[_pair("edited", PRIM="hook", GATE=gate, SRC="local-path")],
        keep={"project": (_HOOK,)},
        says=[rf"Kept {re.escape(_HOOK)}: edited since APM deployed it"],
    )
    # APM's last entry left the .mcp.json it created: the file goes (#4852).
    config = lifecycle_world.project / ".mcp.json"
    mcp = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
    assert "p-exec-mcp" not in mcp.get("mcpServers", {}), mcp
    audit = scenario.run("audit --ci", read_only=True, exit=1)
    assert re.search(rf"orphaned.*{re.escape(_HOOK)}", " ".join(audit.output.split())), audit.output
    if gate == "revoked-after-deploy":
        # The next install runs with the deny in place: the edit is still kept and said.
        scenario.run(
            "install",
            credit=[_pair("edited", PRIM="hook", GATE="denied-executable", SRC="local-path")],
            keep={"project": (_HOOK,)},
            says=[rf"Kept {re.escape(_HOOK)}: edited since APM deployed it"],
        )
    scenario.finish()


def test_an_edited_mcp_entry_is_refused_not_overwritten(lifecycle_world) -> None:
    scenario = _deployed_executables(lifecycle_world, ("p-exec",))
    mcp = _with(".mcp.json", '"--stdio"', '"--my-flag"', lifecycle_world)
    scenario.user_write(".mcp.json", mcp)
    scenario.source_moved()
    step = scenario.run(
        "install",
        exit=1,
        credit=[_pair("edited", PRIM="mcp")],
        keep={"project": (".mcp.json",)},
        refusal=True,
    )
    assert "Preserved that connection" in " ".join(step.output.split()), step.output
    scenario.finish()


def test_audit_reports_a_hand_edited_recorded_mcp_entry(lifecycle_world) -> None:
    """#4757: ``audit --ci`` names a recorded Claude MCP entry the user edited, and the file.

    The unedited entry passes (control); the printed remedy (undo the edit,
    then ``apm install``) makes the audit pass again. Audit never writes.
    User scope (~/.claude.json) is pinned at the owner in
    tests/unit/install/test_mcp_ownership.py: the driver has no user-scope audit.
    """
    config = ".mcp.json"
    factory = LocalPackageFactory(lifecycle_world.root / "owned")
    server = {
        "name": "o-mcp-mcp",
        "registry": False,
        "transport": "stdio",
        "command": "apm-lifecycle-inert-server",
        "args": ["--stdio"],
    }
    package = factory.create("o-mcp", version="1.0.0", mcp_dependencies=[server])
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(
        lifecycle_world,
        {"o-mcp": str(package.root)},
        kinds={"o-mcp": ("mcp",)},
        targets=("claude",),
        policy="allow",
    )
    scenario.run("install o-mcp")
    scenario.run("approve o-mcp")
    scenario.run("install")
    assert "o-mcp-mcp" in scenario.lock().mcp_target_servers.get("claude", [])
    control = scenario.run("audit --ci", read_only=True, exit=0)
    assert "native-mcp-drift" not in control.output, control.output

    path = scenario.deploy_root / config
    original = path.read_text(encoding="utf-8")
    data = json.loads(original)
    data["mcpServers"]["o-mcp-mcp"] = {"command": "personal"}
    edited = json.dumps(data, indent=2) + "\n"
    scenario.user_write(config, edited)
    scenario.source_moved()
    keep = {"project": (config,)}
    audit = scenario.run("audit --ci", read_only=True, exit=1, keep=keep)
    text = " ".join(audit.output.split())
    assert re.search(rf"native-mcp-drift.*'o-mcp-mcp' in \S*{re.escape(config)}", text), text
    # install --frozen refuses the same entry, keeping the user's bytes.
    scenario.run("install --frozen", exit=1, keep=keep)
    assert path.read_text(encoding="utf-8") == edited

    # The printed remedy: undo the edit, then apm install; the audit passes again.
    assert "undo your edit to each entry or remove the entry, then run 'apm install'" in text
    scenario.user_write(config, original)
    scenario.source_moved()
    scenario.run("install")
    scenario.run("audit --ci", read_only=True, exit=0)
    scenario.finish()


_UNOWNED_EXEC = {
    "unapproved": [
        _pair("unowned", PRIM="hook", GATE="unapproved-exec", SRC="local-path"),
        _pair("unowned", PRIM="canvas", GATE="unapproved-exec"),
    ],
    "allowed": [_pair("unowned", PRIM="canvas", GATE="allowed")],
    "revoked": [_pair("unowned", PRIM="hook", GATE="revoked-after-deploy")],
    "denied": [_pair("unowned", PRIM="hook", GATE="denied-executable")],
}


def test_users_own_executable_files_at_package_paths_survive(lifecycle_world) -> None:
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, ("p-exec", "p-canvas"), policy="allow")
    scenario.user_write(_HOOK, '{"hooks": {}, "version": 1}\n')
    scenario.user_write(_CANVAS, "export default function render() { return 'mine'; }\n")
    keep = {"project": (_HOOK, _CANVAS)}
    rows = _UNOWNED_EXEC
    scenario.run("install p-exec p-canvas", credit=rows["unapproved"], keep=keep)
    scenario.run("approve p-canvas")
    step = scenario.run("install", credit=rows["allowed"], keep=keep)
    assert "local file exists at .github/extensions/p-canvas/extension.mjs" in step.output
    scenario.run("approve p-exec")
    scenario.run("install", keep=keep)  # deploys p-exec's MCP server; the hook stays the user's
    scenario.run("deny p-exec")
    scenario.run("install", credit=rows["revoked"], keep=keep)
    scenario.source_moved()
    scenario.run("install", credit=rows["denied"], keep=keep)
    scenario.finish()


@pytest.mark.parametrize("src", ["inline-mcp", "mcp-registry"])
def test_a_users_mcp_entry_blocks_a_server_of_the_same_name(lifecycle_world, src) -> None:
    """A user's MCP entry of the same name is never taken over.

    An inline server refuses before any write: apm.yml, .github/ and the
    user's .mcp.json stay byte-identical (#4759, I7); a registry server keeps
    the user's entry and says it skipped.
    """
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, (), policy="allow")
    name = "p-inline" if src == "inline-mcp" else REGISTRY_SERVER
    servers = {"mcpServers": {name: {"command": "my-own-server", "args": []}}}
    scenario.user_write(".mcp.json", json.dumps(servers, indent=2) + "\n")
    scenario.source_moved()
    if src == "inline-mcp":
        manifest = (lifecycle_world.project / "apm.yml").read_bytes()
        step = scenario.run(
            _MCP_SOURCES[src],
            exit=1,
            credit=[_pair("unowned", SRC=src)],
            keep={"project": (".mcp.json",)},
            refusal=True,
        )
        assert "MCP server 'p-inline' conflicts with the existing copilot" in step.output
        assert "Preserved that connection" in step.output, step.output
        assert (lifecycle_world.project / "apm.yml").read_bytes() == manifest
        assert not (lifecycle_world.project / ".github").exists(), step.output
        assert_changes(step.changed, (), label=step.line)
    else:
        step = scenario.run(
            _MCP_SOURCES[src],
            credit=[_pair("unowned", PRIM="mcp", SRC=src)],
            keep={"project": (".mcp.json",)},
            says=[rf"{re.escape(name)} already configured, skipping"],
        )
    assert '"my-own-server"' in (lifecycle_world.project / ".mcp.json").read_text(
        encoding="utf-8"
    ), step.output
    scenario.finish()


def test_a_users_lsp_entry_is_never_taken_over(lifecycle_world) -> None:
    """T-6b ``pair|PRIM=lsp|DEPLOYED=unowned`` (#4628, #4697): install keeps the user's entry."""
    scenario, tree = _start(lifecycle_world, ("p-lsp",))
    servers = {"lspServers": {LSP_SERVER: {"command": "mine"}, "user-lsp": {"command": "u"}}}
    scenario.user_write(".github/lsp.json", json.dumps(servers, indent=2) + "\n")
    scenario.run("install p-lsp")
    scenario.run("approve p-lsp")

    # A conflict that wrote no server commits nothing: I7 holds the lockfile
    # byte-identical (#4697).
    locked = scenario.lock_path.read_bytes()
    for line in ("install", "install --force"):
        step = scenario.run(line, exit=1, credit=[_pair("unowned", PRIM="lsp")], refusal=True)
        assert f"LSP server '{LSP_SERVER}' conflicts with the existing" in step.output, line
        assert "Preserved that entry" in step.output, line
        tree.assert_intact(line)
        assert scenario.lock_path.read_bytes() == locked, line
        assert_changes(step.changed, (), label=line)
    lock = scenario.lock_path.read_text(encoding="utf-8")
    assert LSP_SERVER not in lock, "the lock claims the user's entry"
    scenario.finish()


_UNKNOWN_EXEC = [
    _pair("present-provenance-unknown", PRIM=prim, GATE="allowed", SRC="local-path")
    for prim in ("hook", "canvas", "lsp", "mcp")
]


def test_deployed_executables_without_a_lock_are_kept(lifecycle_world) -> None:
    scenario = _deployed_executables(lifecycle_world)
    paths = (_HOOK, _CANVAS, _LSP, ".mcp.json")
    for path in paths:
        scenario.user_write(path, (lifecycle_world.project / path).read_text(encoding="ascii"))
    _forget_lock(scenario)
    step = scenario.run("install", credit=_UNKNOWN_EXEC, keep={"project": paths})
    assert_changes(step.changed, ("project:apm.lock.yaml",), label="install without a lock")
    scenario.finish()


# -- target changes ----------------------------------------------------------------
#
# TGT is <shape>-<change>. The shape is the declared target set BEFORE the step
# (one target is single, two or more are multi). narrowed = the step drops at
# least one previously declared target; it may add others (a switch counts as
# narrowed); widened = it adds at least one and drops none.
_TARGET_CHANGES = {
    "single-widened": (("copilot",), ("copilot", "claude")),
    "single-narrowed": (("copilot",), ("claude",)),
    "multi-unchanged": (("copilot", "claude"), ("copilot", "claude")),
    "multi-widened": (("copilot", "claude"), ("copilot", "claude", "cursor")),
    "multi-narrowed": (("copilot", "claude"), ("copilot",)),
}
_TARGET_ROWS = [(deployed, change) for deployed in _DEPLOYED_STATES for change in _TARGET_CHANGES]


def _targets_in(world, deployed: str, before: tuple[str, ...]) -> Scenario:
    """p-skill's copilot skill in *deployed* state; p-child deployed beside it."""
    use_policy(world, "allow")
    scenario = Scenario(world, ("p-skill", "p-child"), policy="allow", targets=before)
    if deployed == "unowned":
        scenario.user_write(_SKILL, _USER_SKILL_AT_PATH)
        scenario.run("install p-child")
        return scenario
    scenario.run("install p-skill p-child")
    text = (world.project / _SKILL).read_text(encoding="ascii")
    scenario.user_write(_SKILL, text + "\nMy own note.\n" if deployed == "edited" else text)
    if deployed == "present-provenance-unknown":
        _forget_lock(scenario)
    return scenario


_LOCK = "project:apm.lock.yaml"
_CLAUDE = ("project:.claude/skills/p-child*", "project:.claude/skills/p-skill*")
_COPILOT_CHILD = "project:.agents/skills/p-child*"
# What each target change writes. p-skill's claude copy appears only when the
# lock declares p-skill; a dropped copilot copy goes only when the lock proves it.
_TARGET_CHANGED: dict[tuple[str, str], tuple[str, ...]] = {
    ("edited", "single-widened"): (*_CLAUDE, _LOCK),
    ("edited", "single-narrowed"): (*_CLAUDE, _COPILOT_CHILD, _LOCK, _OVERLAY_STATE),
    ("edited", "multi-unchanged"): (),
    ("edited", "multi-widened"): ("project:.cursor",),
    ("edited", "multi-narrowed"): (*_CLAUDE, _LOCK, _OVERLAY_STATE),
    ("unowned", "single-widened"): (_CLAUDE[0], _LOCK),
    ("unowned", "single-narrowed"): (_CLAUDE[0], _COPILOT_CHILD, _LOCK, _OVERLAY_STATE),
    ("unowned", "multi-unchanged"): (),
    ("unowned", "multi-widened"): ("project:.cursor",),
    ("unowned", "multi-narrowed"): (_CLAUDE[0], _LOCK, _OVERLAY_STATE),
    ("present-provenance-unknown", "single-widened"): (*_CLAUDE, _LOCK),
    ("present-provenance-unknown", "single-narrowed"): (*_CLAUDE, _LOCK),
    ("present-provenance-unknown", "multi-unchanged"): (_LOCK,),
    ("present-provenance-unknown", "multi-widened"): ("project:.cursor", _LOCK),
    ("present-provenance-unknown", "multi-narrowed"): (_LOCK,),
}


@pytest.mark.parametrize(("deployed", "change"), _TARGET_ROWS)
def test_a_target_change_keeps_the_users_skill(lifecycle_world, deployed, change) -> None:
    before, after = _TARGET_CHANGES[change]
    scenario = _targets_in(lifecycle_world, deployed, before)
    scenario.set_targets(*after)
    scenario.source_moved()
    step = scenario.run("install", credit=[_pair(deployed, TGT=change)], keep=_KEEP)
    assert_changes(step.changed, _TARGET_CHANGED[deployed, change], label=change)
    if _OVERLAY_STATE in _TARGET_CHANGED[deployed, change]:
        _assert_left_team(scenario, *sorted(set(before) - set(after)))
    scenario.finish()


_CLAUDE_COPIES = (".claude/skills/p-skill/SKILL.md", ".claude/skills/p-child/SKILL.md")


def test_an_unproven_harness_folder_never_becomes_personal(lifecycle_world) -> None:
    """F (#6608): with the lock lost, the .claude copies APM wrote have unknown provenance
    to the lock, but this installation's receipts prove them APM's. Narrowing the team to
    copilot never turns claude personal through them: no per-clone overlay state, no
    exclude line, no personal receipt, and a following uninstall keeps both copies
    byte-identical (preserve_unowned)."""
    before, after = _TARGET_CHANGES["multi-narrowed"]
    scenario = _targets_in(lifecycle_world, "present-provenance-unknown", before)
    scenario.set_targets(*after)
    scenario.source_moved()
    project = lifecycle_world.project
    copies = {name: (project / name).read_bytes() for name in _CLAUDE_COPIES}

    scenario.run("install", keep=_KEEP)
    from tests.lifecycle import driver

    specs = tuple(scenario.specs[name] for name in ("p-skill", "p-child"))
    uninstall = driver.run(lifecycle_world, ("uninstall", *specs))

    assert uninstall.returncode == 0, uninstall.stdout + uninstall.stderr
    assert not (project / ".git" / "apm" / "harness-overlay.json").exists(), uninstall.stdout
    exclude = project / ".git" / "info" / "exclude"
    excluded = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    assert ".claude/skills" not in excluded, excluded
    assert {name: (project / name).read_bytes() for name in _CLAUDE_COPIES} == copies


# -- network -------------------------------------------------------------------------

_CLOSED_PROXY = "http://127.0.0.1:9"
_NET_ROWS = [(deployed, net) for deployed in _DEPLOYED_STATES for net in ("online", "offline")]


@pytest.mark.parametrize(("deployed", "net"), _NET_ROWS)
def test_the_users_skill_survives_online_and_offline(lifecycle_world, deployed, net) -> None:
    """online: p-skill resolves from git; offline: a closed proxy, local sources only."""
    scenario = _git_skill_in(lifecycle_world, deployed)
    services = lifecycle_world.services
    if net == "offline":
        scenario.specs["p-skill"] = lifecycle_world.packages["p-skill"].spec
        for name in ("HTTPS_PROXY", "https_proxy"):
            lifecycle_world.env[name] = _CLOSED_PROXY
    services.reset()
    # Nothing is declared beside a user file, so its online step previews p-skill from git.
    line = (
        "update --yes" if net == "online" and deployed != "unowned" else "install --dry-run p-skill"
    )
    git = {"SRC": "git"} if net == "online" else {}
    step = scenario.run(line, credit=[_pair(deployed, NET=net, **git)], keep=_KEEP)
    assert step.result.returncode == 0, step.output
    hosts = {entry["host"] for entry in services.egress_log()}
    if net == "online":
        assert hosts, "an online update must reach the world's git host"
    else:
        assert not hosts, f"an offline step reached the network: {sorted(hosts)}"
    scenario.finish()


# -- package sources ---------------------------------------------------------------

_SKILL_SOURCES = {
    "marketplace-git": "p-skill:marketplace",
    "pkg-registry": "p-skill:registry",
    "marketplace-local": "p-skill@lifecycle-local",
    "marketplace-file": "p-skill@lifecycle-file",
}
_MARKETPLACES = ("marketplace-git", "marketplace-local", "marketplace-file")


def _local_catalog(world, src: str) -> str:
    """A marketplace on disk: a catalog directory, or one ``marketplace.json`` file."""
    name = "lifecycle-local" if src == "marketplace-local" else "lifecycle-file"
    plugin = {
        "name": "p-skill",
        "description": "Lifecycle world package p-skill",
        "source": {"source": "github", "repo": "lifecycle/p-skill", "ref": "v1.0.0"},
    }
    document = {"name": name, "owner": {"name": "APM Lifecycle"}, "plugins": [plugin]}
    root = world.root / name
    catalog = root / ".claude-plugin" / "marketplace.json"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(json.dumps(document, indent=2) + "\n", encoding="ascii")
    return str(root if src == "marketplace-local" else catalog)


# A marketplace install may refresh the catalog cache under HOME.
_MARKET_HOME = {"home": (*PROJECT_HOME_ALLOWED, ".apm/cache/marketplace")}


def _source_fields(src: str) -> dict[str, object]:
    return {"allowed": _MARKET_HOME} if src in _MARKETPLACES else {}


_SOURCE_ROWS = [(deployed, src) for deployed in _DEPLOYED_STATES for src in _SKILL_SOURCES]


def _skill_from(world, deployed: str, src: str) -> Scenario:
    """p-skill installed from *src*, its deployed skill in *deployed* state."""
    use_policy(world, "allow")
    if src == "pkg-registry":
        use_registry(world)
    spec = _SKILL_SOURCES[src]
    spec = world.packages[spec].spec if spec in world.packages else spec
    scenario = Scenario(world, {"p-skill": spec}, policy="allow")
    if src in _MARKETPLACES:
        source = (
            world.services.marketplace_url
            if src == "marketplace-git"
            else _local_catalog(world, src)
        )
        scenario.run(f"marketplace add {source}", forbidden={"project": ("*",)}, allowed={})
    if deployed == "unowned":
        scenario.user_write(_SKILL, _USER_SKILL_AT_PATH)
        return scenario
    scenario.run("install p-skill", **_source_fields(src))
    text = (world.project / _SKILL).read_text(encoding="ascii")
    scenario.user_write(_SKILL, text + "\nMy own note.\n" if deployed == "edited" else text)
    if deployed == "present-provenance-unknown":
        _forget_lock(scenario)
    scenario.source_moved()
    return scenario


@pytest.mark.parametrize(("deployed", "src"), _SOURCE_ROWS)
def test_a_users_skill_from_each_source_survives_install(lifecycle_world, deployed, src) -> None:
    scenario = _skill_from(lifecycle_world, deployed, src)
    line = "install --dry-run p-skill" if deployed == "unowned" else "install"
    credit = [_pair(deployed, SRC=src, PRIM="skill")]
    step = scenario.run(line, credit=credit, keep=_KEEP, **_source_fields(src))
    expected: tuple[str, ...] = ()
    if deployed == "present-provenance-unknown":
        expected = ("project:apm.lock.yaml",)
    elif deployed == "unowned" and src == "marketplace-git":
        expected = ("home:.apm/cache/marketplace*",)  # the first resolve fetches the catalog
    assert_changes(step.changed, expected, label=src)
    scenario.finish()


# -- native plugin, plugin bin/ and local bundle -----------------------------------

_NATIVE_SKILL = ".agents/skills/p-native-claude/SKILL.md"
_USER_NATIVE_SKILL = (
    "---\nname: p-native-claude\ndescription: The user's own skill.\n---\n\nMine.\n"
)


@pytest.mark.parametrize("deployed", _DEPLOYED_STATES)
def test_a_native_plugins_skill_in_the_users_hands_survives_install(
    lifecycle_world, deployed
) -> None:
    use_policy(lifecycle_world, "allow")
    # cursor splits every plugin into loose skills; claude and copilot install a
    # Claude plugin whole at project scope (#3921), where the skill is not a loose file.
    targets = ("cursor",)
    scenario = Scenario(lifecycle_world, ("p-native-claude",), policy="allow", targets=targets)
    if deployed == "unowned":
        scenario.user_write(_NATIVE_SKILL, _USER_NATIVE_SKILL)
        line = "install --dry-run p-native-claude"
    else:
        scenario.run("install p-native-claude")
        text = (lifecycle_world.project / _NATIVE_SKILL).read_text(encoding="ascii")
        scenario.user_write(_NATIVE_SKILL, text + ("\nMine.\n" if deployed == "edited" else ""))
        if deployed == "present-provenance-unknown":
            _forget_lock(scenario)
        line = "install"
    step = scenario.run(
        line,
        credit=[_pair(deployed, SRC="native-plugin")],
        keep={"project": (_NATIVE_SKILL,)},
    )
    unknown = deployed == "present-provenance-unknown"
    assert_changes(step.changed, ("project:apm.lock.yaml",) if unknown else (), label=line)
    scenario.finish()


def test_a_native_plugin_is_one_gated_cell_at_project_scope(lifecycle_world) -> None:
    """A Claude plugin at project scope is one gated native cell per target (#4808).

    Its root under .agents/plugins and each target's enabledPlugins declaration
    are observed after every step: an approved install leaves both whole, and a
    deny retires both (I4), so no loose copy and no stale declaration remain.
    """
    use_policy(lifecycle_world, "allow")
    targets = ("claude", "copilot")
    # The carried skill and MCP kinds are observed too, so a loose copy fails the model.
    kinds = {"p-native-claude": ("native", "skill", "mcp")}
    scenario = Scenario(
        lifecycle_world, ("p-native-claude",), kinds=kinds, policy="allow", targets=targets
    )
    scenario.run("install p-native-claude")
    scenario.run("approve p-native-claude")
    scenario.run("install")
    scenario.assert_deployed()
    scenario.run("deny p-native-claude")
    scenario.run("install")
    scenario.assert_deployed()
    scenario.finish()


def test_a_native_plugin_with_bin_deploys_whole_only_when_trusted(lifecycle_world) -> None:
    """At project scope an approved plugin that ships bin/ is parked whole until
    ``--trust-bin`` (claude_plugins/admission.py); then root and declaration land."""
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(
        lifecycle_world, ("p-native-claude-bin",), policy="allow", targets=("claude",)
    )
    scenario.run("install p-native-claude-bin")
    scenario.run("approve p-native-claude-bin")
    step = scenario.run("install")
    assert not scenario.deployed()[0], sorted(step.changed)
    # The model carries no bin-trust posture: trusting bin/ is a new input.
    scenario.source_moved()
    scenario.run("install --trust-bin")
    scenario.assert_deployed()
    scenario.finish()


_PLUGIN_BIN = ".agents/plugins/p-native-claude-bin/bin/p-native-claude-bin"


def _bin_plugin(world) -> Scenario:
    """p-native-claude-bin from git at user scope for Claude: only there bin/ deploys."""
    use_policy(world, "allow")
    specs = {"p-native-claude-bin": world.packages["p-native-claude-bin:git"].spec}
    return Scenario(world, specs, scope="user", targets=("claude",), policy="allow")


def _deploy_bin(scenario: Scenario, **fields) -> object:
    scenario.run("install p-native-claude-bin")
    scenario.run("approve p-native-claude-bin")
    return scenario.run("install --trust-bin", **fields)


def test_a_users_file_at_the_plugin_bin_path_refuses_the_plugin(lifecycle_world) -> None:
    scenario = _bin_plugin(lifecycle_world)
    scenario.user_write(_PLUGIN_BIN, "#!/bin/sh\necho mine\n")
    step = _deploy_bin(
        scenario,
        exit=1,
        credit=[_pair("unowned", PRIM="bin")],
        keep={"home": (_PLUGIN_BIN,)},
        refusal=True,
    )
    assert "APM never replaces content it did not deploy" in step.output, step.output
    scenario.finish()


def test_a_plugin_bin_without_a_lock_is_kept(lifecycle_world) -> None:
    scenario = _bin_plugin(lifecycle_world)
    _deploy_bin(scenario)
    text = (lifecycle_world.home / _PLUGIN_BIN).read_text(encoding="ascii")
    scenario.user_write(_PLUGIN_BIN, text)
    _forget_lock(scenario)
    step = scenario.run(
        "install --trust-bin",
        credit=[_pair("present-provenance-unknown", PRIM="bin")],
        keep={"home": (_PLUGIN_BIN,)},
    )
    assert "APM left them in place" in " ".join(step.output.split()), step.output
    scenario.finish()


def test_an_edited_plugin_bin_is_restored_and_said(lifecycle_world) -> None:
    """A native plugin is one unit: an edit inside it is restored, and install says so.

    ~/.agents/plugins/<name> is an APM-managed, fingerprinted unit
    (claude_plugins/registrar.py), not a place for user files, so the restore
    is designed and announced (I7). Contrast #4626: hooks, canvas and LSP
    entries deploy into the user's project config, where an edit is user
    content that install must keep.
    """
    scenario = _bin_plugin(lifecycle_world)
    _deploy_bin(scenario)
    path = lifecycle_world.home / _PLUGIN_BIN
    package = path.read_bytes()
    path.write_bytes(package + b"echo mine\n")
    scenario.source_moved()
    step = scenario.run(
        "install --trust-bin",
        credit=[_pair("edited", PRIM="bin")],
        says=[r"Restored ~/\.agents/plugins/p-native-claude-bin: its files differed"],
    )
    assert path.read_bytes() == package, step.output
    scenario.finish()


_BUNDLE_HOOK = ".github/hooks/p-exec-hooks.json"
_BUNDLE_KINDS = {"p-exec-bundle": ("hook", "mcp", "bin")}


def _bundle(world) -> Scenario:
    use_policy(world, "allow")
    specs = {"p-exec-bundle": world.packages["p-exec:bundle"].spec}
    return Scenario(world, specs, policy="allow", kinds=_BUNDLE_KINDS)


def _approve_bundle(scenario: Scenario, output: str) -> None:
    """Pin this exact bundle in apm.yml, as the install output tells the user to."""
    found = re.search(r'"(p-exec#[^"]+@sha256:[0-9a-f]+)"', output)
    assert found, output
    manifest = scenario.world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    allow = data.setdefault("executables", {}).setdefault("allow", {})
    allow[found.group(1)] = {"hooks": True, "mcp": True, "bin": True}
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    scenario.model = scenario.model.approve("p-exec-bundle", _BUNDLE_KINDS["p-exec-bundle"])
    scenario.source_moved()


_SKIPPED_BUNDLE_HOOK = rf"Skipping {re.escape(_BUNDLE_HOOK)} -- local file exists"


@pytest.mark.parametrize("deployed", _DEPLOYED_STATES)
def test_a_local_bundle_never_replaces_the_users_hook(lifecycle_world, deployed) -> None:
    """A local bundle never replaces the user's hook, in every deployed state (#4634 fixed)."""
    scenario = _bundle(lifecycle_world)
    if deployed == "unowned":
        scenario.user_write(_BUNDLE_HOOK, '{"hooks": {}, "version": 1}\n')
    first = scenario.run("install p-exec-bundle")
    _approve_bundle(scenario, first.output)
    unknown = deployed == "present-provenance-unknown"
    credit = {
        "credit": [_pair(deployed, SRC="local-bundle")],
        "keep": {"project": (_BUNDLE_HOOK,)},
        "says": [_SKIPPED_BUNDLE_HOOK],
    }
    if deployed == "unowned":
        scenario.run("install p-exec-bundle", **credit)
        scenario.pair()
        scenario.finish()
        return
    scenario.run("install p-exec-bundle")
    text = (lifecycle_world.project / _BUNDLE_HOOK).read_text(encoding="ascii")
    if deployed == "edited":
        text = text.replace("echo p-exec", "echo my-own-hook")
    scenario.user_write(_BUNDLE_HOOK, text)
    if unknown:
        _forget_lock(scenario)
    scenario.run("install p-exec-bundle", **credit)
    if deployed == "edited":
        audit = scenario.run("audit --ci", read_only=True, exit=1)
        assert re.search(rf"modified.*{re.escape(_BUNDLE_HOOK)}", " ".join(audit.output.split()))
    else:
        scenario.pair()
    scenario.finish()


_MCP_SOURCES = {
    "mcp-registry": f"install --mcp {REGISTRY_SERVER}",
    "inline-mcp": f"install --mcp p-inline -- {INERT_COMMAND} --stdio",
}


@pytest.mark.parametrize("src", sorted(_MCP_SOURCES))
def test_an_edited_mcp_entry_from_each_source_is_refused(lifecycle_world, src) -> None:
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, (), policy="allow")
    scenario.run(_MCP_SOURCES[src])
    mcp = json.loads((lifecycle_world.project / ".mcp.json").read_text(encoding="utf-8"))
    for server in mcp["mcpServers"].values():
        server["env"] = {"MY_OWN": "1"}
    scenario.user_write(".mcp.json", json.dumps(mcp, indent=2) + "\n")
    scenario.source_moved()
    step = scenario.run(
        "install",
        exit=1,
        credit=[_pair("edited", SRC=src)],
        keep={"project": (".mcp.json",)},
        refusal=True,
    )
    assert "Preserved that connection" in " ".join(step.output.split()), step.output
    scenario.finish()


_INLINE_DRY_RUN = ("install", "--mcp", "p-inline", "--dry-run", "--", INERT_COMMAND, "--stdio")


def test_a_dry_run_inline_mcp_install_writes_nothing(lifecycle_world) -> None:
    """``install --mcp NAME --dry-run -- CMD`` previews the server and changes nothing."""
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, (), policy="allow")
    manifest = (lifecycle_world.project / "apm.yml").read_bytes()
    step = scenario.run(
        _INLINE_DRY_RUN,
        credit=[{"OP": "mcp-install", "SRC": "inline-mcp", "DRYRUN": "on"}],
        says=[r"would add MCP server 'p-inline'"],
    )
    assert not step.changed, step.changed
    assert not (lifecycle_world.project / ".mcp.json").exists()
    assert (lifecycle_world.project / "apm.yml").read_bytes() == manifest
    scenario.finish()


@pytest.mark.parametrize("src", sorted(_MCP_SOURCES))
def test_an_mcp_entry_without_a_lock_is_kept(lifecycle_world, src) -> None:
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, (), policy="allow")
    scenario.run(_MCP_SOURCES[src])
    text = (lifecycle_world.project / ".mcp.json").read_text(encoding="utf-8")
    scenario.user_write(".mcp.json", text)
    _forget_lock(scenario)
    step = scenario.run(
        "install",
        credit=[_pair("present-provenance-unknown", SRC=src)],
        keep={"project": (".mcp.json",)},
    )
    assert_changes(step.changed, ("project:apm.lock.yaml",), label=src)
    scenario.finish()


_UNKNOWN_REMOVALS = {
    "update": _pair("present-provenance-unknown", OP="update"),
    "uninstall": _pair("present-provenance-unknown", OP="uninstall"),
    "prune": _pair("present-provenance-unknown", OP="prune"),
}


def test_removals_without_a_lock_never_delete_the_skill(lifecycle_world) -> None:
    """Without a lockfile APM cannot prove it wrote p-skill's skill; it never deletes it."""
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, ("p-skill",), policy="allow")
    scenario.run("install p-skill")
    text = (lifecycle_world.project / _SKILL).read_text(encoding="ascii")
    scenario.user_write(_SKILL, text)
    rows = _UNKNOWN_REMOVALS
    _forget_lock(scenario)
    scenario.source_moved()
    step = scenario.run("update --yes", credit=[rows["update"]], keep=_KEEP)
    assert_changes(step.changed, (_LOCK,), label="update without a lock")
    _forget_lock(scenario)
    scenario.source_moved()
    step = scenario.run("uninstall p-skill", credit=[rows["uninstall"]], keep=_KEEP)
    assert_changes(
        step.changed,
        ("project:apm.yml", "project:apm_modules/_local/p-skill*"),
        label="uninstall without a lock",
    )
    scenario.run("install p-skill")
    _forget_lock(scenario)
    scenario.drop_from_manifest("p-skill")
    step = scenario.run("prune", credit=[rows["prune"]], keep=_KEEP)
    assert_changes(step.changed, ("project:apm_modules/_local/p-skill*",), label="prune")
    scenario.finish()


def test_force_replaces_a_users_file_at_a_package_path(lifecycle_world) -> None:
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, ("p-skill",), policy="allow")
    scenario.user_write(_SKILL, _USER_SKILL_AT_PATH)
    scenario.release_user_write(_SKILL)  # the user asks APM to overwrite it
    step = scenario.run("install --force p-skill", credit=[_pair("unowned", FORCE="on")])
    assert f"project:{_SKILL}" in step.changed
    assert "Mine." not in (lifecycle_world.project / _SKILL).read_text(encoding="ascii")
    scenario.finish()


# -- #4626: edited executable outputs are kept like any managed file -------------
#
# PROMISE: P-LAW-ownership.preserve_unowned via I1-X2 -- apm install never
# rewrites a deployed hook file, copied hook script, canvas file or APM-managed
# LSP entry unless deployment evidence proves APM wrote its current bytes
# (source: integration/base_integrator.py BaseIntegrator.keeps_unproven_file).

EDITED = "o-exec"
_HOOK_JSON = f".github/hooks/{EDITED}-session.json"
_SCRIPT = f".github/hooks/scripts/{EDITED}/session/run.sh"
_CANVAS_ENTRY = f".github/extensions/{EDITED}/extension.mjs"
_CANVAS_ICON = f".github/extensions/{EDITED}/icon.txt"
_LSP = ".github/lsp.json"
EDITED_LSP = "o-lsp"
_LSP_SERVER = f"{EDITED_LSP}-server"
_EXEC_KINDS = ("hook", "canvas", "lsp")


def _author_exec(
    world, revision: str = "v1", *, lsp: str | None = None, icon: str | None = ""
) -> dict[str, str]:
    """Author ``o-exec`` (hook + copied script, two-member canvas) at *revision*.

    ``o-lsp`` is authored at *lsp* and the canvas icon at *icon* (default:
    *revision*; ``None`` ships no icon).
    """
    owned = world.root / "owned"
    for name in (EDITED, EDITED_LSP):
        if (owned / name).exists():
            shutil.rmtree(owned / name)
    factory = LocalPackageFactory(owned)
    package = factory.create(EDITED, version="1.0.0")
    command = f"sh ./session/run.sh {revision}"
    hook = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}
    factory.add_hook(package, "session", hook)
    script = f"#!/bin/sh\necho {revision}\n"
    factory.add_hook_asset(package, "session", PurePosixPath("run.sh"), script, executable=True)
    extension = f"export default function render() {{\n  return '{revision}';\n}}\n"
    assets = {} if icon is None else {PurePosixPath("icon.txt"): f"{icon or revision}\n".encode()}
    factory.add_canvas(package, EDITED, extension, assets=assets)
    server = {
        "name": _LSP_SERVER,
        "command": "apm-lifecycle-inert-server",
        "args": ["--stdio", f"--{lsp or revision}"],
        "extensionToLanguage": {".fixture": "fixture"},
    }
    lsp = factory.create(EDITED_LSP, version="1.0.0", lsp_dependencies=[server])
    return {EDITED: str(package.root), EDITED_LSP: str(lsp.root)}


def _exec_scenario(world) -> tuple[Scenario, Tree]:
    kinds = {EDITED: ("hook", "canvas"), EDITED_LSP: ("lsp",)}
    scenario, tree = _start(world, _author_exec(world), kinds=kinds)
    scenario.run(f"install {EDITED} {EDITED_LSP}")
    scenario.run(f"approve {EDITED} {EDITED_LSP}")
    scenario.run("install")
    scenario.assert_deployed()
    for relative in (_HOOK_JSON, _SCRIPT, _CANVAS_ENTRY, _CANVAS_ICON, _LSP):
        assert (world.project / relative).is_file(), relative
    return scenario, tree


def _claims(scenario: Scenario) -> dict[str, object]:
    """The lock's claims on o-exec's files and LSP server, as the kept outputs see them."""
    lock = scenario.lock()
    (row,) = [dep for dep in lock.get_package_dependencies() if dep.repo_url.endswith(EDITED)]
    hashes = dict(row.deployed_file_hashes)
    return {
        **{path: hashes.get(path) for path in (_HOOK_JSON, _SCRIPT, _CANVAS_ENTRY, _CANVAS_ICON)},
        "lsp": lock.lsp_configs.get(_LSP_SERVER),
    }


def _edit_lsp_entry(scenario: Scenario) -> str:
    """Edit o-exec's LSP entry; add an unrelated top-level key and a user server."""
    path = scenario.world.project / _LSP
    config = json.loads(path.read_text(encoding="utf-8"))
    config["lspServers"][_LSP_SERVER]["args"] = ["--stdio", "--mine"]
    config["lspServers"]["user-server"] = {"command": "user-lsp", "args": []}
    config["userSetting"] = True
    return scenario.user_write(_LSP, json.dumps(config, indent=2) + "\n")


def _kept(step, *subjects: str) -> None:
    for subject in subjects:
        assert re.search(rf"\[!\]\s*Kept {re.escape(subject)}:", step.result.stdout) or re.search(
            rf"Kept {re.escape(subject)}:", step.output
        ), f"no Kept line for {subject}:\n{step.result.stdout}\n{step.result.stderr}"


def _edit(world, relative: str, text: str) -> str:
    return (world.project / relative).read_text(encoding="utf-8") + text


def test_edited_outputs_keep_unrelated_lsp_keys_and_yield_to_force(lifecycle_world) -> None:
    """A proven edit with nothing new to deploy is kept and named; install exits 0."""
    scenario, tree = _exec_scenario(lifecycle_world)
    world = lifecycle_world
    scenario.user_write(
        _HOOK_JSON, _edit(world, _HOOK_JSON, "").replace("run.sh v1", "run.sh mine")
    )
    scenario.user_write(_SCRIPT, _edit(world, _SCRIPT, "echo mine\n"))
    scenario.user_write(_CANVAS_ENTRY, _edit(world, _CANVAS_ENTRY, "// mine\n"))
    _edit_lsp_entry(scenario)
    claims = _claims(scenario)

    step = scenario.run("install")
    assert step.result.returncode == 0
    _kept(step, _HOOK_JSON, _SCRIPT, _CANVAS_ENTRY, f"LSP server '{_LSP_SERVER}' in {_LSP}")
    assert_changes(step.changed, (), label="install keeps every edit")
    assert _claims(scenario) == claims, "a kept edit became APM's baseline"
    tree.assert_intact("install")
    scenario.finish()

    # --force still overwrites.
    for relative in (_HOOK_JSON, _SCRIPT, _CANVAS_ENTRY, _LSP):
        scenario.release_user_write(relative)
    forced = scenario.run("install --force")
    assert "Kept" not in forced.output
    assert "mine" not in (world.project / _CANVAS_ENTRY).read_text(encoding="utf-8")
    lsp = json.loads((world.project / _LSP).read_text(encoding="utf-8"))
    assert lsp["lspServers"][_LSP_SERVER]["args"] == ["--stdio", "--v1"]
    assert lsp["userSetting"] is True and "user-server" in lsp["lspServers"]
    scenario.finish()


def test_edited_outputs_block_an_update_and_unedited_ones_update(lifecycle_world) -> None:
    """A proven edit that blocks an update is kept and named; install exits 1.

    Unedited outputs update silently, except a canvas bundle with a kept
    member, which is left whole.
    """
    scenario, tree = _exec_scenario(lifecycle_world)
    world = lifecycle_world
    scenario.user_write(_SCRIPT, _edit(world, _SCRIPT, "echo mine\n"))
    scenario.user_write(_CANVAS_ENTRY, _edit(world, _CANVAS_ENTRY, "// mine\n"))
    claims = _claims(scenario)
    icon = (world.project / _CANVAS_ICON).read_bytes()
    _author_exec(world, "v2")
    scenario.source_moved()
    # Pinned approvals cover exact definitions: the user approves v2 first.
    scenario.run(f"approve {EDITED} {EDITED_LSP}")

    step = scenario.run("install", exit=1)
    _kept(step, _SCRIPT, _CANVAS_ENTRY)
    assert f"Kept {_HOOK_JSON}" not in step.output
    assert "run.sh v2" in (world.project / _HOOK_JSON).read_text(encoding="utf-8")
    assert (world.project / _CANVAS_ICON).read_bytes() == icon, "a kept canvas bundle changed"
    after = _claims(scenario)
    for relative in (_SCRIPT, _CANVAS_ENTRY, _CANVAS_ICON):
        assert after[relative] == claims[relative], f"{relative}: the kept claim moved"
    tree.assert_intact("blocked update")

    # The printed remedy: move the kept files aside, then run 'apm install'.
    for relative in (_SCRIPT, _CANVAS_ENTRY):
        moved = world.root / "aside" / relative
        moved.parent.mkdir(parents=True, exist_ok=True)
        (world.project / relative).rename(moved)
        scenario.release_user_write(relative)
    restored = scenario.run("install")
    assert "Kept" not in restored.output
    assert (world.project / _SCRIPT).read_text(encoding="utf-8") == "#!/bin/sh\necho v2\n"
    assert (world.project / _CANVAS_ICON).read_text(encoding="utf-8") == "v2\n"
    lsp = json.loads((world.project / _LSP).read_text(encoding="utf-8"))
    assert lsp["lspServers"][_LSP_SERVER]["args"] == ["--stdio", "--v2"]

    # An edited LSP entry blocks the next server update; unrelated keys survive.
    _edit_lsp_entry(scenario)
    locked = scenario.lock().lsp_configs[_LSP_SERVER]
    _author_exec(world, "v2", lsp="v3")
    scenario.run(f"approve {EDITED} {EDITED_LSP}")
    blocked = scenario.run("install", exit=1)
    _kept(blocked, f"LSP server '{_LSP_SERVER}' in {_LSP}")
    assert scenario.lock().lsp_configs[_LSP_SERVER] == locked, "a kept entry became the baseline"
    tree.assert_intact("blocked LSP update")
    scenario.finish()


def test_a_kept_canvas_edit_holds_back_its_other_members(lifecycle_world) -> None:
    """An edit to an unchanged member blocks the bundle's other updates (exit 1).

    The upgrade first changes only icon.txt, then drops it: the bundle stays
    whole, icon.txt keeps its bytes and its prior lock claim both times.
    """
    scenario, tree = _exec_scenario(lifecycle_world)
    world = lifecycle_world
    scenario.user_write(_CANVAS_ENTRY, _edit(world, _CANVAS_ENTRY, "// mine\n"))
    claims = _claims(scenario)
    icon = (world.project / _CANVAS_ICON).read_bytes()

    for label, upgrade in (("icon changed", {"icon": "v2"}), ("icon dropped", {"icon": None})):
        _author_exec(world, **upgrade)
        scenario.source_moved()
        scenario.run(f"approve {EDITED} {EDITED_LSP}")
        step = scenario.run("install", exit=1)
        _kept(step, _CANVAS_ENTRY)
        assert (world.project / _CANVAS_ICON).read_bytes() == icon, f"{label}: icon changed"
        after = _claims(scenario)
        for relative in (_CANVAS_ENTRY, _CANVAS_ICON):
            assert after[relative] == claims[relative], f"{label}: {relative} claim moved"
        tree.assert_intact(label)
    scenario.finish()


def test_an_edited_member_the_upgrade_drops_keeps_the_bundle_whole(lifecycle_world) -> None:
    """The upgrade drops an edited icon.txt and changes extension.mjs: exit 1, bundle whole."""
    scenario, tree = _exec_scenario(lifecycle_world)
    world = lifecycle_world
    scenario.user_write(_CANVAS_ICON, _edit(world, _CANVAS_ICON, "mine\n"))
    claims = _claims(scenario)
    extension = (world.project / _CANVAS_ENTRY).read_bytes()
    _author_exec(world, "v2", icon=None)
    scenario.source_moved()
    scenario.run(f"approve {EDITED} {EDITED_LSP}")

    step = scenario.run("install", exit=1)
    _kept(step, _CANVAS_ICON)
    assert (world.project / _CANVAS_ENTRY).read_bytes() == extension, "half-updated canvas"
    after = _claims(scenario)
    for relative in (_CANVAS_ENTRY, _CANVAS_ICON):
        assert after[relative] == claims[relative], f"{relative}: the kept claim moved"
    tree.assert_intact("dropped edited member")
    scenario.finish()


def _declare_root_lsp(world, revision: str) -> None:
    """Declare two LSP servers in the project's own apm.yml (no APM packages)."""
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["lsp"] = [
        {
            "name": name,
            "command": INERT_COMMAND,
            "args": ["--stdio", f"--{revision}"],
            "extensionToLanguage": {f".{name}": name},
        }
        for name in ("root-a", "root-b")
    ]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_a_kept_manifest_lsp_edit_fails_and_names_what_it_wrote(lifecycle_world) -> None:
    """Manifest-only LSP: one edited server blocks its update (exit 1), the other updates."""
    world = lifecycle_world
    scenario, tree = _start(world, {})
    _declare_root_lsp(world, "v1")
    scenario.source_moved()
    scenario.run("install")
    config = json.loads((world.project / _LSP).read_text(encoding="utf-8"))
    config["lspServers"]["root-a"]["args"] = ["--stdio", "--mine"]
    edited = config["lspServers"]["root-a"]
    scenario.user_write(_LSP, json.dumps(config, indent=2) + "\n")
    scenario.release_user_write(_LSP)
    locked = scenario.lock().lsp_configs["root-a"]
    _declare_root_lsp(world, "v2")
    scenario.source_moved()

    step = scenario.run("install", exit=1)
    _kept(step, f"LSP server 'root-a' in {_LSP}")
    assert f"This install wrote 1 file(s), recorded in apm.lock.yaml: {_LSP}" in step.output
    servers = json.loads((world.project / _LSP).read_text(encoding="utf-8"))["lspServers"]
    assert servers["root-a"] == edited
    assert servers["root-b"]["args"] == ["--stdio", "--v2"]
    assert scenario.lock().lsp_configs["root-a"] == locked, "a kept edit became the baseline"
    tree.assert_intact("manifest LSP keep")
    scenario.finish()


# -- #4871: a blocked stdio-to-socket upgrade keeps OpenCode's entry -------------
#
# PROMISE: P-LAW-ownership.preserve_unowned via I1-X2 -- a server held at its
# locked render by a kept edit (#4626) is held on every previously managed
# target that can render that config, including one (OpenCode) the new socket
# config cannot reach, so stale cleanup never deletes its entry
# (source: integration/lsp_integrator.py LSPIntegrator._hold_kept_servers).

_OPENCODE = "opencode.json"


def _declare_socket_upgrade(world, transport: str, revision: str) -> None:
    """Declare ``root-s`` over *transport* and a stdio ``root-b`` at *revision*."""
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    upgraded = {
        "name": "root-s",
        "command": INERT_COMMAND,
        "transport": transport,
        "extensionToLanguage": {".root-s": "root-s"},
    }
    if transport == "stdio":
        upgraded["args"] = ["--stdio"]
    sibling = {
        "name": "root-b",
        "command": INERT_COMMAND,
        "args": ["--stdio", f"--{revision}"],
        "extensionToLanguage": {".root-b": "root-b"},
    }
    data["dependencies"]["lsp"] = [upgraded, sibling]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _opencode_servers(world) -> dict:
    return json.loads((world.project / _OPENCODE).read_text(encoding="utf-8"))["lsp"]


def _edit_json_entry(scenario: Scenario, relative: str, key: str, field: str, value) -> None:
    path = scenario.world.project / relative
    config = json.loads(path.read_text(encoding="utf-8"))
    config[key]["root-s"][field] = value
    scenario.user_write(relative, json.dumps(config, indent=2) + "\n")


def test_a_blocked_socket_upgrade_keeps_opencodes_entry(lifecycle_world) -> None:
    """A held Copilot edit blocks the upgrade: OpenCode's edited entry survives (exit 1).

    Once the Copilot edit is moved aside, the same upgrade replaces the
    Copilot entry and removes the stdio entry OpenCode cannot express.
    """
    world = lifecycle_world
    scenario, tree = _start(world, {}, targets=("copilot", "opencode"))
    _declare_socket_upgrade(world, "stdio", "v1")
    scenario.source_moved()
    scenario.run("install")
    _edit_json_entry(scenario, _LSP, "lspServers", "args", ["--stdio", "--mine"])
    _edit_json_entry(scenario, _OPENCODE, "lsp", "command", [INERT_COMMAND, "--mine"])
    # root-b updates in both files: judge root-s's entries, not whole files.
    for relative in (_LSP, _OPENCODE):
        scenario.release_user_write(relative)
    opencode = _opencode_servers(world)["root-s"]
    locked = scenario.lock()
    claims = (locked.lsp_configs["root-s"], dict(locked.lsp_target_servers))
    _declare_socket_upgrade(world, "socket", "v2")
    scenario.source_moved()

    step = scenario.run("install", exit=1)
    _kept(step, f"LSP server 'root-s' in {_LSP}")
    assert _opencode_servers(world)["root-s"] == opencode, "OpenCode's entry changed"
    assert _opencode_servers(world)["root-b"]["command"][-1] == "--v2"
    after = scenario.lock()
    assert (after.lsp_configs["root-s"], dict(after.lsp_target_servers)) == claims
    tree.assert_intact("blocked socket upgrade")
    scenario.finish()

    # Not blocked: the upgrade replaces Copilot's entry. OpenCode cannot express
    # it, and its entry is the user's edit, so cleanup keeps and names it (#5263).
    config = json.loads((world.project / _LSP).read_text(encoding="utf-8"))
    del config["lspServers"]["root-s"]
    (world.project / _LSP).write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    step = scenario.run("install")
    servers = json.loads((world.project / _LSP).read_text(encoding="utf-8"))["lspServers"]
    assert servers["root-s"]["transport"] == "socket"
    assert _opencode_servers(world)["root-s"] == opencode, "OpenCode's edited entry changed"
    assert "Kept LSP server root-s in " in step.output, step.output
    scenario.finish()


def test_unproven_mismatch_is_kept(lifecycle_world) -> None:
    """Without a receipt or locked render proving APM wrote it, a mismatch is kept; exit 1."""
    scenario, tree = _exec_scenario(lifecycle_world)
    world = lifecycle_world
    for receipts in (
        world.home / ".apm" / "deployment-receipts",
        world.apm_home / "deployment-receipts",
    ):
        if receipts.exists():
            shutil.rmtree(receipts)
    scenario.user_write(
        _HOOK_JSON, _edit(world, _HOOK_JSON, "").replace("run.sh v1", "run.sh mine")
    )
    claims = _claims(scenario)

    step = scenario.run("install", exit=1)
    _kept(step, _HOOK_JSON)
    assert "no local deployment receipt" in step.output
    assert _claims(scenario) == claims, "an unproven file became APM's baseline"
    tree.assert_intact("unproven mismatch")
    scenario.finish()


CREDITS = credits(
    __file__,
    {
        "test_an_edited_deployed_skill_survives_every_operation": list(_EDITED_OPS.values()),
        "test_force_replaces_an_edited_deployed_skill": [_pair("edited", FORCE="on")],
        "test_a_user_file_at_a_package_path_survives_every_operation": list(_UNOWNED_OPS.values()),
        "test_deployed_files_without_a_lock_survive_every_operation": list(_UNKNOWN_OPS.values()),
        "test_edited_executable_files_are_kept": _EDITED_EXEC,
        "test_an_edited_mcp_entry_is_refused_not_overwritten": [_pair("edited", PRIM="mcp")],
        "test_users_own_executable_files_at_package_paths_survive": [
            row for rows in _UNOWNED_EXEC.values() for row in rows
        ],
        "test_a_users_lsp_entry_is_never_taken_over": [_pair("unowned", PRIM="lsp")],
        "test_a_dry_run_inline_mcp_install_writes_nothing": [
            {"OP": "mcp-install", "SRC": "inline-mcp", "DRYRUN": "on"}
        ],
        "test_a_users_mcp_entry_blocks_a_server_of_the_same_name[inline-mcp]": [
            _pair("unowned", SRC="inline-mcp")
        ],
        "test_a_users_mcp_entry_blocks_a_server_of_the_same_name[mcp-registry]": [
            _pair("unowned", PRIM="mcp", SRC="mcp-registry")
        ],
        "test_deployed_executables_without_a_lock_are_kept": _UNKNOWN_EXEC,
        **{
            f"test_a_closed_gate_retires_a_hook_without_a_lock[{gate}]": _closed_gate_credit(gate)
            for gate in _CLOSED_GATES
        },
        "test_a_withheld_hook_a_checkout_brings_back_is_kept_announced_and_detected": [
            _pair("present-provenance-unknown", PRIM="hook", GATE=_WITHHELD_GATE)
        ],
        **{
            f"test_a_native_plugins_skill_in_the_users_hands_survives_install[{deployed}]": [
                _pair(deployed, SRC="native-plugin")
            ]
            for deployed in _DEPLOYED_STATES
        },
        "test_a_users_file_at_the_plugin_bin_path_refuses_the_plugin": [
            _pair("unowned", PRIM="bin")
        ],
        "test_a_plugin_bin_without_a_lock_is_kept": [
            _pair("present-provenance-unknown", PRIM="bin")
        ],
        "test_an_edited_plugin_bin_is_restored_and_said": [_pair("edited", PRIM="bin")],
        **{
            f"test_a_local_bundle_never_replaces_the_users_hook[{deployed}]": [
                _pair(deployed, SRC="local-bundle")
            ]
            for deployed in _DEPLOYED_STATES
        },
        **{
            f"test_an_edited_hook_outlives_a_closed_gate_announced_and_detected[{gate}]": [
                _pair("edited", PRIM="hook", GATE=level, SRC="local-path")
                for level in (
                    (gate, "denied-executable") if gate == "revoked-after-deploy" else (gate,)
                )
            ]
            for gate in ("revoked-after-deploy", "unapproved-exec")
        },
        "test_removals_without_a_lock_never_delete_the_skill": list(_UNKNOWN_REMOVALS.values()),
        "test_force_replaces_a_users_file_at_a_package_path": [_pair("unowned", FORCE="on")],
        **{
            f"test_the_users_skill_survives_online_and_offline[{deployed}-{net}]": [
                _pair(deployed, NET=net, **({"SRC": "git"} if net == "online" else {}))
            ]
            for deployed, net in _NET_ROWS
        },
        **{
            f"test_a_users_skill_from_each_source_survives_install[{deployed}-{src}]": [
                _pair(deployed, SRC=src, PRIM="skill")
            ]
            for deployed, src in _SOURCE_ROWS
        },
        **{
            f"test_an_edited_mcp_entry_from_each_source_is_refused[{src}]": [
                _pair("edited", SRC=src)
            ]
            for src in _MCP_SOURCES
        },
        **{
            f"test_an_mcp_entry_without_a_lock_is_kept[{src}]": [
                _pair("present-provenance-unknown", SRC=src)
            ]
            for src in _MCP_SOURCES
        },
        **{
            f"test_a_target_change_keeps_the_users_skill[{deployed}-{change}]": [
                _pair(deployed, TGT=change)
            ]
            for deployed, change in _TARGET_ROWS
        },
        **{
            f"test_operations_beside_a_users_skill_keep_its_bytes[{deployed}]": _beside_credits(
                deployed
            )
            for deployed in _DEPLOYED_STATES
        },
        **{
            f"test_a_narrowed_target_retires_a_whole_plugins_enable_entry[{tgt}]": [
                _native_unit(tgt)
            ]
            for tgt in _NATIVE_NARROWINGS
        },
    },
)
