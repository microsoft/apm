"""User scope (``-g``) across the lifecycle factors (#4097).

PROMISE: P-INV-I5 -- a user-scope command writes only under HOME and APM_HOME
and never touches the project (source: tests/lifecycle/scenarios/_kit.py
Scenario.operation, docs/src/content/docs/guides/user-scope.md).
PROMISE: P-INV-I1 -- the user lockfile (~/.apm/apm.lock.yaml) matches what is
deployed under HOME after every user-scope command.

T-3 crosses SCOPE=user with the source, primitive, target, deployed-state,
network and modifier factors. Every row installs at user scope and applies
I1-I9 through the scenario kit; its credit names the factors the step proves.
A first install proves DEPLOYED=absent (nothing of the package is deployed
before it, tests/lifecycle/generator/covering.py).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver, law_c
from tests.lifecycle.scenarios._kit import (
    Scenario,
    assert_changes,
    credits,
    mcp_server_problems,
)
from tests.lifecycle.scenarios._sources import SOURCES, from_source
from tests.lifecycle.scenarios.test_network_offline import go_offline
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.builder import seed_home_harnesses_once
from tests.lifecycle.world.packages import INERT_COMMAND
from tests.lifecycle.world.scopes import apm_home_outside_home
from tests.lifecycle.world.services import ORG, REGISTRY_SERVER, policy_documents

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.home_harnesses,  # user scope: the developer has the harnesses
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I5"),
]

_USER = {"SCOPE": "user"}
_FIRST = {**_USER, "DEPLOYED": "absent", "NET": "online", "TGT": "single-unchanged"}
_SKILL = ".agents/skills/p-skill/SKILL.md"
_NO_POLICY_SAYS = r"Policy enforcement disabled by --no-policy for this invocation"


def _user(world, *packages: str, targets=("copilot",)) -> Scenario:
    use_policy(world, "allow")
    return Scenario(world, packages, scope="user", targets=targets, policy="allow")


# -- each source -------------------------------------------------------------------

# Every source serves p-skill, except a native plugin: Claude registers it
# (~/.claude/settings.json); it deploys no primitive file.
_SOURCE_ROWS = {**{src: SOURCES[src] for src in SOURCES}, "local-path": ("p-skill", "p-skill")}


def _source_credit(src: str) -> dict[str, str]:
    prim = {} if src == "native-plugin" else {"PRIM": "skill"}
    return {**_FIRST, "OP": "install", "SRC": src, **prim}


@pytest.mark.parametrize("src", sorted(_SOURCE_ROWS))
def test_a_first_install_from_each_source_deploys_under_home(lifecycle_world, src) -> None:
    if src == "local-path":
        scenario, name = _user(lifecycle_world, "p-skill"), "p-skill"
    else:
        scenario, name = from_source(lifecycle_world, src, scope="user")
    if src == "native-plugin":
        # The plugin ships an MCP server, so the user-scope gate parks the whole
        # plugin until it is approved; the approved install is the source credit.
        scenario.run(f"install {name}")
        scenario.run(f"approve {name}")
        step = scenario.run("install", credit=[_source_credit(src)])
    else:
        step = scenario.run(f"install {name}", credit=[_source_credit(src)])
    scenario.assert_deployed()
    assert not any(item.startswith("project:") for item in step.changed), step.changed
    if src != "native-plugin":
        assert (lifecycle_world.home / _SKILL).is_file(), step.output
    if src == "native-plugin":
        assert scenario.lock_names(), "the user lock records the native plugin"
        # Claude loads the plugin from disk: an enable entry without files is empty.
        plugin = lifecycle_world.home / ".agents/plugins" / name
        for part in (".claude-plugin/plugin.json", f"skills/{name}/SKILL.md"):
            assert (plugin / part).is_file(), f"{name}/{part} is not deployed\n{step.output}"
        path = lifecycle_world.home / ".claude/settings.json"
        claude = sorted(
            entry.relative_to(lifecycle_world.home).as_posix()
            for entry in (lifecycle_world.home / ".claude").rglob("*")
        )
        assert path.is_file(), f"Claude settings not written; ~/.claude: {claude}\n{step.output}"
        settings = json.loads(path.read_text(encoding="utf-8"))
        enabled = {
            key.split("@")[0]
            for key, on in (settings.get("enabledPlugins") or {}).items()
            if on is True
        }
        assert name in enabled, f"{name} is not enabled for Claude: {settings}"
    if src == "pkg-registry":
        sources = {dep.source for dep in scenario.lock().get_package_dependencies()}
        assert sources == {"registry"}, f"SRC=pkg-registry resolved through {sources}"
    scenario.finish()


_MCP_LINES = {
    "mcp-registry": (f"install --mcp {REGISTRY_SERVER}", REGISTRY_SERVER.rsplit("/", 1)[-1]),
    "inline-mcp": (f"install --mcp p-inline -- {INERT_COMMAND} --stdio", "p-inline"),
}
_COPILOT_MCP = ".copilot/mcp-config.json"


@pytest.mark.parametrize("src", sorted(_MCP_LINES))
def test_install_mcp_configures_a_user_scope_server(lifecycle_world, src) -> None:
    scenario = _user(lifecycle_world)
    line, server = _MCP_LINES[src]
    credit = {**_FIRST, "OP": "mcp-install", "SRC": src, "PRIM": "mcp"}
    step = scenario.run(line, credit=[credit])
    assert step.result.returncode == 0, step.output
    config = json.loads((lifecycle_world.home / _COPILOT_MCP).read_text(encoding="utf-8"))
    assert server in (config.get("mcpServers") or {}), config
    names = {server, REGISTRY_SERVER} if src == "mcp-registry" else {server}
    problems = mcp_server_problems(scenario, names)
    assert not problems, f"{problems}\n{step.output}"
    assert not any(item.startswith("project:") for item in step.changed), step.changed
    scenario.finish()


# -- each executable primitive -----------------------------------------------------

_EXEC_PRIMS = ("hook", "lsp", "mcp")


def test_approved_executables_deploy_under_home(lifecycle_world) -> None:
    scenario = _user(lifecycle_world, "p-exec", "p-lsp")
    scenario.run("install p-exec p-lsp")
    scenario.run("approve p-exec p-lsp")
    credit = [{**_FIRST, "OP": "install", "PRIM": p, "GATE": "allowed"} for p in _EXEC_PRIMS]
    step = scenario.run("install", credit=credit)
    # The shared LSP/MCP JSON files hold no managed path, so pin both lock rows here.
    rows = {url.rstrip("/").rsplit("/", 1)[-1] for url in scenario.lock_names()}
    assert {"p-exec", "p-lsp"} <= rows, f"{sorted(rows)}\n{step.output}"
    scenario.assert_deployed()
    scenario.finish()


def test_an_approved_canvas_deploys_under_home(lifecycle_world) -> None:
    scenario = _user(lifecycle_world, "p-canvas")
    scenario.run("install p-canvas")
    scenario.run("approve p-canvas")
    credit = {**_FIRST, "OP": "install", "PRIM": "canvas", "GATE": "allowed"}
    step = scenario.run("install", credit=[credit])
    scenario.assert_deployed()
    assert (lifecycle_world.home / ".copilot/extensions/p-canvas/extension.mjs").is_file()
    assert "reload the Copilot session" in step.output, step.output
    scenario.finish()


_PLUGIN_BIN = ".agents/plugins/p-native-claude-bin/bin/p-native-claude-bin"


def test_a_plugin_bin_deploys_under_home_once_trusted(lifecycle_world) -> None:
    """U-BIN: bin/ deploys only for a Claude plugin at user scope (exec_gate.plugin_bin_deployable)."""
    use_policy(lifecycle_world, "allow")
    specs = {"p-native-claude-bin": lifecycle_world.packages["p-native-claude-bin:git"].spec}
    scenario = Scenario(lifecycle_world, specs, scope="user", targets=("claude",), policy="allow")
    scenario.run("install p-native-claude-bin")
    scenario.run("approve p-native-claude-bin")
    credit = {**_FIRST, "OP": "install", "PRIM": "bin", "GATE": "allowed", "SRC": "git"}
    scenario.run("install --trust-bin", credit=[credit])
    assert (lifecycle_world.home / _PLUGIN_BIN).is_file()
    scenario.finish()


_BIN_ONLINE = {**_USER, "OP": "install", "PRIM": "bin", "SRC": "git"}
_BIN_STATES = {
    "first": {**_FIRST, **_BIN_ONLINE, "GATE": "unapproved-exec", "LOCK": "absent"},
    "converged": {
        **_BIN_ONLINE,
        "GATE": "allowed",
        "LOCK": "consistent",
        "DEPLOYED": "clean",
        "NET": "online",
    },
    "no-policy": {
        **_BIN_ONLINE,
        "GATE": "allowed",
        "NOPOLICY": "on",
        "DEPLOYED": "clean",
        "NET": "online",
    },
    "offline": {**_BIN_ONLINE, "GATE": "allowed", "NET": "offline", "DEPLOYED": "clean"},
}


def test_a_trusted_plugin_bin_holds_across_lock_policy_and_network_states(lifecycle_world) -> None:
    """U-BIN pairs (#4097 T-3, #4104 T-6e, #4108 T-7b): with no lockfile the first
    install withholds the unapproved plugin's bin/; once approved it deploys under
    HOME, and a converged, a --no-policy and an offline install keep its bytes."""
    specs = {"p-native-claude-bin": lifecycle_world.packages["p-native-claude-bin:git"].spec}
    scenario = Scenario(lifecycle_world, specs, scope="user", targets=("claude",))
    binary = lifecycle_world.home / _PLUGIN_BIN
    scenario.run("install --trust-bin p-native-claude-bin", credit=[_BIN_STATES["first"]])
    assert not binary.exists(), "an unapproved plugin bin/ deployed"
    scenario.run("approve p-native-claude-bin")
    scenario.run("install --trust-bin")
    assert binary.is_file()
    deployed = binary.read_bytes()
    scenario.run("install --trust-bin", credit=[_BIN_STATES["converged"]])
    assert binary.read_bytes() == deployed
    step = scenario.run("install --trust-bin --no-policy", credit=[_BIN_STATES["no-policy"]])
    assert re.search(_NO_POLICY_SAYS, step.output), step.output
    assert binary.read_bytes() == deployed
    go_offline(lifecycle_world)
    scenario.run("install --trust-bin", credit=[_BIN_STATES["offline"]])
    assert binary.read_bytes() == deployed
    scenario.finish()


# -- target changes ------------------------------------------------------------------

_TARGETS = {
    "single-unchanged": (("copilot",), ("copilot",)),
    "single-narrowed": (("copilot",), ("claude",)),
    "single-widened": (("copilot",), ("copilot", "claude")),
    "multi-unchanged": (("copilot", "claude"), ("copilot", "claude")),
    "multi-narrowed": (("copilot", "claude"), ("copilot",)),
    "multi-widened": (("copilot", "claude"), ("copilot", "claude", "cursor")),
}


@pytest.mark.parametrize("change", sorted(_TARGETS))
def test_a_target_change_at_user_scope_redeploys_under_home(lifecycle_world, change) -> None:
    before, after = _TARGETS[change]
    scenario = _user(lifecycle_world, "p-skill", targets=before)
    scenario.run("install p-skill")
    scenario.set_targets(*after)
    step = scenario.run("install", credit=[{**_USER, "TGT": change, "PRIM": "skill"}])
    scenario.assert_deployed()
    assert not any(item.startswith("project:") for item in step.changed), step.changed
    scenario.finish()


_CHANGED = ("single-narrowed", "single-widened", "multi-narrowed", "multi-widened")


def _bin_credit(change: str) -> dict[str, str]:
    return {**_USER, "OP": "install", "PRIM": "bin", "GATE": "allowed", "SRC": "git", "TGT": change}


@pytest.mark.parametrize("change", _CHANGED)
def test_a_target_change_keeps_a_plugin_bin_only_while_claude_is_declared(
    lifecycle_world, change
) -> None:
    """U-BIN: plugin bin/ deploys only for a Claude target, so it follows claude in targets:."""
    before, after = _TARGETS[change]
    use_policy(lifecycle_world, "allow")
    specs = {"p-native-claude-bin": lifecycle_world.packages["p-native-claude-bin:git"].spec}
    scenario = Scenario(lifecycle_world, specs, scope="user", targets=before, policy="allow")
    scenario.run("install p-native-claude-bin")
    scenario.run("approve p-native-claude-bin")
    scenario.run("install --trust-bin")
    assert (lifecycle_world.home / _PLUGIN_BIN).is_file() == ("claude" in before)
    scenario.set_targets(*after)
    step = scenario.run("install --trust-bin", credit=[_bin_credit(change)])
    assert step.result.returncode == 0, step.output
    # Dropping claude retires the plugin bin (#4744, fixed by #4751).
    deployed = (lifecycle_world.home / _PLUGIN_BIN).is_file()
    assert deployed == ("claude" in after), step.output
    scenario.finish()


# -- modifiers and the network -------------------------------------------------------

_MODIFIER_LINES = {
    "force": ("install --force", {"FORCE": "on"}, ()),
    "update": ("install --update", {"UPDATE": "on"}, ()),
    "no-policy": ("install --no-policy", {"NOPOLICY": "on"}, (_NO_POLICY_SAYS,)),
}


@pytest.mark.parametrize("row", sorted(_MODIFIER_LINES))
def test_install_modifiers_at_user_scope(lifecycle_world, row) -> None:
    scenario = _user(lifecycle_world, "p-skill")
    scenario.run("install p-skill")
    line, factors, says = _MODIFIER_LINES[row]
    scenario.run(line, credit=[{**_USER, **factors}], says=says)
    scenario.assert_deployed()
    scenario.finish()


def test_a_dry_run_at_user_scope_writes_nothing(lifecycle_world) -> None:
    scenario = _user(lifecycle_world, "p-skill")
    step = scenario.run(
        "install --dry-run p-skill",
        credit=[{**_USER, "DRYRUN": "on"}],
    )
    assert_changes(step.changed, (), label="dry-run")
    scenario.finish()


def test_a_converged_user_scope_install_works_offline(lifecycle_world) -> None:
    scenario = _user(lifecycle_world, "p-skill")
    scenario.run("install p-skill")
    go_offline(lifecycle_world)
    scenario.run("install", credit=[{**_USER, "NET": "offline", "DEPLOYED": "clean"}])
    scenario.assert_deployed()
    scenario.finish()


# -- the home directory -----------------------------------------------------------------


@contextmanager
def _home(world, home: Path):
    """Run as a user whose HOME (and every path the world keeps under it) is *home*."""
    saved = dict(world.env)
    old = str(world.home)
    world.env.update(
        {
            key: str(home) + value[len(old) :]
            for key, value in saved.items()
            if value.startswith(old)
        }
    )
    try:
        yield
    finally:
        world.env.clear()
        world.env.update(saved)


def _said(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


_MOVED_REMEDY = re.compile(r"APM changed nothing\. (.*?then run '(apm [^']+)'[^.]*\.)")
_REMOVE_KEYS = re.compile(
    r"[Rr]emove extraKnownMarketplaces\.(\S+) and every enabledPlugins key ending in @\S+"
    r" from (.+?), "
)
_MOVE_ASIDE = re.compile(r"[Mm]ove (\S+) aside to ([^\s,]+)")


def _home_path(home: Path, shown: str) -> Path:
    return Path(shown.replace("~", str(home), 1))


def _run_remedy(home: Path, sentence: str) -> tuple[str, Path, Path]:
    """The remedy's steps before its command, as printed: drop the named settings keys
    from the named files, then move each named path aside where it says. Returns
    (old marketplace or "", the lock moved, where it went)."""
    named = _REMOVE_KEYS.search(sentence)
    old = named.group(1) if named else ""
    for shown in named.group(2).split(" and ") if named else ():
        settings = _home_path(home, shown)
        document = json.loads(settings.read_text(encoding="utf-8"))
        document.get("extraKnownMarketplaces", {}).pop(old, None)
        enabled = document.get("enabledPlugins", {})
        for key in [key for key in enabled if key.endswith(f"@{old}")]:
            del enabled[key]
        settings.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    moves = _MOVE_ASIDE.findall(sentence)
    for shown, aside in moves:
        _home_path(home, shown).rename(_home_path(home, aside))
    lock, kept = moves[-1]
    return old, _home_path(home, lock), _home_path(home, kept)


@pytest.mark.parametrize("settings", ("left-behind", "carried", "whole-home"))
def test_a_user_lock_with_a_claude_plugin_names_a_remedy_under_another_home(
    lifecycle_world, settings: str
) -> None:
    """#7408: a user-scope lock holding a Claude native plugin, carried to another HOME
    and APM_HOME (dotfiles), is refused by install and by --frozen alike: nothing is
    written, and both print one remedy that, run as printed, lets --frozen pass there.
    Old settings entries are named only when the carried settings still declare them;
    paths are moved aside, never deleted, so a user's edit there survives. On the
    machine that wrote it the same lock still verifies byte for byte."""
    world = lifecycle_world
    scenario, name = from_source(world, "native-plugin", scope="user")  # policy on (allow)
    scenario.run(f"install {name}")
    scenario.run(f"approve {name}")
    scenario.run("install")
    written = (world.apm_home / "apm.lock.yaml").read_bytes()
    other = world.root / "elsewhere" / "home"
    if settings == "whole-home":
        shutil.copytree(world.home, other, symlinks=True)
    else:
        (other / ".apm").mkdir(parents=True)
        seed_home_harnesses_once(other)
        for carried in world.apm_home.iterdir():
            if carried.is_file():
                shutil.copy2(carried, other / ".apm" / carried.name)
    if settings == "carried":
        shutil.copy2(world.home / ".claude/settings.json", other / ".claude/settings.json")
    there = {"home": other}
    before = law_c.capture(there)

    remedies = set()
    with _home(world, other):
        for argv in (("install",), ("install", "--frozen")):
            refused = driver.run(world, argv, scope="user")
            said = _said(refused)
            assert refused.returncode == 1, said
            assert "APM changed nothing." in said, said
            after = law_c.capture(there)
            writes = law_c.writes(before, after)
            assert not law_c.unexempt(before, after, result=refused), (writes, said)
            # No exemption for the plugin root: its catalog stays byte for byte (#7408 F).
            assert not [write for write in writes if write[1].startswith(".agents/")], said
            remedies.update(_MOVED_REMEDY.findall(said))
        assert len(remedies) == 1, remedies
        ((sentence, command),) = remedies
        assert "(its pins re-resolve)" in sentence, sentence
        assert "delete" not in sentence.lower(), sentence
        named = _REMOVE_KEYS.search(sentence)
        assert bool(named) == (settings != "left-behind"), sentence
        assert (len(_MOVE_ASIDE.findall(sentence)) > 1) == (settings == "whole-home"), sentence
        if settings == "whole-home":
            # A file of the user's own in the carried plugin root survives the remedy.
            mine_bytes = b"My notes on this plugin.\n"
            (other / ".agents/plugins" / name / "MY-NOTES.md").write_bytes(mine_bytes)
        named, lock, aside = _run_remedy(other, sentence)
        repaired = driver.run(world, tuple(command.split()[1:]), scope="user")
        assert repaired.returncode == 0, _said(repaired)
        rewritten = lock.read_bytes()
        converged = law_c.capture(there)
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
        assert frozen.returncode == 0, _said(frozen)
        settled = law_c.capture(there)
        assert not law_c.unexempt(converged, settled, result=frozen), (
            law_c.writes(converged, settled),
            _said(frozen),
        )
    assert lock.read_bytes() == rewritten != written
    assert aside.read_bytes() == written, "the moved lock is kept as it was"
    if settings == "whole-home":
        moved = other / ".agents/plugins" / f"{name}.moved" / "MY-NOTES.md"
        assert moved.read_bytes() == mine_bytes, "the user's file survives, moved aside"
    assert (other / ".agents/plugins" / name / ".claude-plugin/plugin.json").is_file()
    declared = json.loads((other / ".claude/settings.json").read_text(encoding="utf-8"))
    enabled = declared.get("enabledPlugins") or {}
    assert any(key.split("@")[0] == name for key in enabled), declared
    assert not any(key.endswith(f"@{named}") for key in enabled if named), declared

    roots = law_c.world_roots(world)
    mine = law_c.capture(roots)
    again = driver.run(world, ("install", "--frozen"), scope="user")
    assert again.returncode == 0, _said(again)
    assert (world.apm_home / "apm.lock.yaml").read_bytes() == written
    assert law_c.capture(roots) == mine, _said(again)


def _user_policy_on(world) -> None:
    """User scope runs policy-ON: a block-mode org policy through ``policy-source``."""
    policy = world.root / "user-org-policy.yml"
    policy.write_text(yaml.safe_dump(policy_documents()["allow"]), encoding="utf-8")
    configured = driver.run(
        world, ("config", "set", "policy-source", str(policy)), scope="apm-home"
    )
    assert configured.returncode == 0, _said(configured)
    status = driver.run(world, ("policy", "status", "--json", "-g"), scope="apm-home")
    assert status.returncode == 0, _said(status)
    assert json.loads(status.stdout)["enforcement"] == "block", status.stdout


_LINKED = "p-linked"
_LINKED_SKILL = f".agents/skills/{_LINKED}/SKILL.md"


def _publish_linked(
    world,
    *,
    query: str = "",
    agent: bool = False,
    command: bool = False,
    rule: bool = False,
    parenthesised: bool = False,
) -> str:
    """A package whose skill links to a document outside its skill folder (#7410); with
    *query* on the guide link; with *agent*, *command* or *rule*, also an agent, a
    command or an instruction linking the context file."""
    source = world.root / _LINKED
    skill = source / ".apm" / "skills" / _LINKED / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        f"---\nname: {_LINKED}\ndescription: Links out.\n---\n\n"
        f"Read [the guide](../../../docs/guide.md{query}) first.\n"
        "Keep [the notes](../../context/notes.context.md) in mind.\n"
        + ("Read [the manual](../../context/manual(v2).context.md).\n" if parenthesised else ""),
        encoding="ascii",
    )
    if agent:
        (source / ".apm" / "agents").mkdir()
        (source / ".apm" / "agents" / "p-agent.agent.md").write_text(
            "---\ndescription: An agent.\n---\n\n"
            "Keep [the notes](../context/notes.context.md) in mind.\n"
            + ("Read [the manual](../context/manual(v2).context.md).\n" if parenthesised else ""),
            encoding="ascii",
        )
    if parenthesised:
        nested = source / ".apm" / "skills" / _LINKED / "docs" / "guide.md"
        nested.parent.mkdir()
        nested.write_text(
            "Read [the manual](../../../context/manual(v2).context.md).\n",
            encoding="ascii",
        )
    if command:
        (source / ".apm" / "prompts").mkdir()
        (source / ".apm" / "prompts" / "p-command.prompt.md").write_text(
            "---\ndescription: A command.\n---\n\n"
            "Keep [the notes](../context/notes.context.md) in mind.\n",
            encoding="ascii",
        )
    if rule:
        (source / ".apm" / "instructions").mkdir()
        (source / ".apm" / "instructions" / "p-rule.instructions.md").write_text(
            '---\ndescription: A rule.\napplyTo: "**"\n---\n\n'
            "Keep [the notes](../context/notes.context.md) in mind.\n"
            + ("Read [the manual](../context/manual(v2).context.md).\n" if parenthesised else ""),
            encoding="ascii",
        )
    (source / "docs").mkdir()
    (source / "docs" / "guide.md").write_text("# Guide\n", encoding="ascii")
    (source / ".apm" / "context").mkdir()
    (source / ".apm" / "context" / "notes.context.md").write_text("# Notes\n", encoding="ascii")
    if parenthesised:
        (source / ".apm" / "context" / "manual(v2).context.md").write_text(
            "# Manual\n", encoding="ascii"
        )
    (source / "apm.yml").write_text(f"name: {_LINKED}\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/{_LINKED}", source)
    return f"{ORG}/{_LINKED}#v1.0.0"


def _user_state(world) -> dict[str, bytes]:
    return {
        "lock": (world.apm_home / "apm.lock.yaml").read_bytes(),
        "skill": (world.home / _LINKED_SKILL).read_bytes(),
    }


_LINKS = re.compile(r"\]\(([^)#]+\.md)\)")


def _assert_links_reach(world, spellings) -> None:
    """Every rewritten link in the deployed skill reaches a file: walked physically from
    each spelling of HOME, and lexically from the real one (an editor's normalization)."""
    text = (world.home / _LINKED_SKILL).read_text(encoding="ascii")
    links = _LINKS.findall(text)
    assert len(links) == 2, text
    for link in links:
        for home in spellings:
            folder = Path(home) / _LINKED_SKILL
            assert os.path.exists(os.path.join(folder.parent, link)), (str(home), link)
        real = (world.home / _LINKED_SKILL).resolve().parent
        assert os.path.exists(os.path.normpath(os.path.join(real, link))), link


_WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt", reason="a Windows spelling of HOME")


def _apm_home_is_home(world):
    """APM_HOME set to HOME itself: the user manifest and lock sit in HOME."""
    for entry in world.apm_home.iterdir():
        shutil.move(str(entry), world.home / entry.name)
    world.apm_home.rmdir()
    return replace(world, apm_home=world.home, env={**world.env, "APM_HOME": str(world.home)})


def _short_names(path: Path) -> Path | None:
    """*path* spelled with its Windows short (8.3) names, or None where it has none."""
    import ctypes

    buffer = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer)):
        return None
    return None if buffer.value == str(path) else Path(buffer.value)


def _spelling(world, form: str) -> Path:
    """HOME spelled through a symbolic link: HOME itself (A), an ancestor (B1), or a link
    the system already has above it, such as macOS /var -> /private/var (B2). On Windows
    also through a directory junction, or with the short (8.3) names a TEMP path carries."""
    if form == "junction-home":
        import _winapi

        alias = world.root / "home-junction"
        _winapi.CreateJunction(str(world.home), str(alias))
        return alias
    if form == "short-name-home":
        short = _short_names(world.home)
        if short is None:
            pytest.skip("this world's path has no Windows short names")
        return short
    if form == "home-link":
        alias = world.root / "home-link"
        alias.symlink_to(world.home, target_is_directory=True)
        return alias
    if form == "ancestor-link":
        alias = world.root.parent / f"{world.root.name}-alias"
        alias.symlink_to(world.root, target_is_directory=True)
        return alias / world.home.relative_to(world.root)
    home = world.home.absolute()
    if home.resolve() != home:
        return home.resolve()
    for real, alias in (("/private/var", "/var"), ("/private/tmp", "/tmp")):
        if home.is_relative_to(real) and Path(alias).resolve() == Path(real):
            return Path(alias) / home.relative_to(real)
    pytest.skip("no system symbolic link above this world (macOS /var holds one)")


@pytest.mark.parametrize("first", ("link-first", "real-first"))
@pytest.mark.parametrize(
    "form",
    (
        "home-link",
        "ancestor-link",
        "system-link",
        "home-link-apm-home-outside",
        "home-link-apm-home-is-home",
        pytest.param("junction-home", marks=_WINDOWS_ONLY),
        pytest.param("short-name-home", marks=_WINDOWS_ONLY),
    ),
)
def test_a_home_reached_through_a_link_writes_the_same_bytes(lifecycle_world, form, first) -> None:
    """#7410: the same user-scope install writes one canonical link, and so the same
    lockfile and deployed skill, whichever spelling of HOME it runs under (APM_HOME
    inside HOME or outside it); a rerun through the other spelling changes no byte,
    --frozen passes under both, and every link reaches its file from both."""
    world = lifecycle_world
    if form == "home-link-apm-home-outside":
        world = apm_home_outside_home(world)
    if form == "home-link-apm-home-is-home":
        world = _apm_home_is_home(world)
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world)
    linked = _spelling(world, form.partition("-apm-home-")[0])
    spellings = [linked, world.home] if first == "link-first" else [world.home, linked]

    with _home(world, spellings[0]):
        installed = driver.run(world, ("install", spec, "--target", "copilot"), scope="user")
    assert installed.returncode == 0, _said(installed)
    deployed = (world.home / _LINKED_SKILL).read_text(encoding="ascii")
    if "-apm-home-" not in form:
        assert "Read [the guide](../../../.apm/apm_modules/" in deployed, deployed
    before = _user_state(world)

    with _home(world, spellings[1]):
        rerun = driver.run(world, ("install",), scope="user")
    assert rerun.returncode == 0, _said(rerun)
    assert _user_state(world) == before, _said(rerun)
    for spelling in spellings:
        with _home(world, spelling):
            frozen = driver.run(world, ("install", "--frozen"), scope="user")
        assert frozen.returncode == 0, _said(frozen)
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert audited.returncode == 0, _said(audited)
    assert _user_state(world) == before
    _assert_links_reach(world, spellings)


@pytest.mark.parametrize("first", ("link-first", "real-first"))
def test_a_user_local_skill_with_apm_home_outside_home_writes_the_same_bytes(
    lifecycle_world, first
) -> None:
    """#7410 with APM_HOME outside HOME: a user's own skill under ~/.apm (not under
    APM_HOME) is user scope by the install's scope, so its context link is the same
    under either spelling of a linked HOME and reaches the file from both."""
    world = apm_home_outside_home(lifecycle_world)
    use_policy(world, "allow")
    _user_policy_on(world)
    local = world.home / ".apm"
    skill = local / "skills" / "mine" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        "---\nname: mine\ndescription: Mine.\n---\n\n"
        "Keep [the notes](../../context/notes.context.md) in mind.\n",
        encoding="ascii",
    )
    (local / "context").mkdir()
    (local / "context" / "notes.context.md").write_text("# Notes\n", encoding="ascii")
    manifest = world.apm_home / "apm.yml"
    manifest.write_text("name: user\nversion: 1.0.0\ntargets: [copilot]\n", encoding="ascii")
    linked = _spelling(world, "home-link")
    spellings = [linked, world.home] if first == "link-first" else [world.home, linked]
    deployed = world.home / ".agents/skills/mine/SKILL.md"

    with _home(world, spellings[0]):
        installed = driver.run(world, ("install",), scope="user")
    assert installed.returncode == 0, _said(installed)
    written = deployed.read_bytes(), (world.apm_home / "apm.lock.yaml").read_bytes()
    with _home(world, spellings[1]):
        rerun = driver.run(world, ("install",), scope="user")
        assert rerun.returncode == 0, _said(rerun)
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
        assert frozen.returncode == 0, _said(frozen)
    assert (deployed.read_bytes(), (world.apm_home / "apm.lock.yaml").read_bytes()) == written
    (link,) = _LINKS.findall(deployed.read_text(encoding="ascii"))
    for home in spellings:
        folder = Path(home) / ".agents/skills/mine"
        assert os.path.isfile(os.path.join(folder, link)), (str(home), link)


# The link rule before #7410: the relative path between the ends as spelled.
_EARLIER_LINK_ROOT = (
    "import apm_cli.compilation.link_resolver as o\n"
    "o.canonical_link_relpath = lambda source, target, *_, **__: (\n"
    "    o.portable_link_relpath(source, target)\n"
    ")\n"
)


# The link-spelling proof switched off: an earlier lock is refused and drifts again.
_LINK_PROOF_OFF = (
    "import apm_cli.install.retired_renders as r\nr._earlier_links = lambda *args, **kwargs: None\n"
)
_KEPT = re.compile(r"^\[i\] (.*kept unchanged.*)$", re.M)


def _kept_lines(result) -> list[str]:
    return _KEPT.findall(result.stdout + result.stderr)


def _earlier_state(world, form: str) -> tuple[Path, dict[str, bytes]]:
    """A user lock and skill the link rule before #7410 wrote through HOME spelled *form*."""
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world)
    alias = _spelling(world, form)
    with _home(world, alias):
        earlier = driver.run(
            world,
            ("install", spec, "--target", "copilot"),
            scope="user",
            preload=_EARLIER_LINK_ROOT,
        )
    assert earlier.returncode == 0, _said(earlier)
    deployed = (world.home / _LINKED_SKILL).read_text(encoding="ascii")
    assert "Read [the guide](../../../.apm/apm_modules/" not in deployed, deployed
    return alias, _user_state(world)


@pytest.mark.parametrize("form", ("home-link", "ancestor-link", "system-link"))
def test_a_lock_a_linked_home_wrote_before_the_fix_still_verifies(lifecycle_world, form) -> None:
    """#7410 upgrade (I3, I8): a user lock an earlier release wrote through a linked HOME
    (Fedora Atomic's /home -> /var/home is the ancestor form) still passes --frozen,
    which writes nothing and names the kept file once, and apm audit --ci, which warns
    it is stale. The printed step, run as written, renders today's links once; then a
    rerun changes no byte. Without the link-spelling proof both refuse."""
    world = lifecycle_world
    alias, written = _earlier_state(world, form)
    roots = law_c.world_roots(world)

    with _home(world, alias):
        off = driver.run(world, ("install", "--frozen"), scope="user", preload=_LINK_PROOF_OFF)
        off_audit = driver.run(world, ("audit", "--ci"), scope="apm-home", preload=_LINK_PROOF_OFF)
        assert off.returncode == 1, _said(off)
        assert off_audit.returncode == 1, _said(off_audit)
        assert _user_state(world) == written, _said(off)
        before = law_c.capture(roots)
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
        audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    said = _said(frozen)
    assert frozen.returncode == 0, said
    assert _user_state(world) == written, said
    assert not law_c.unexempt(before, law_c.capture(roots), result=frozen), said
    (kept,) = _kept_lines(frozen)
    assert kept.startswith(f"{_LINKED_SKILL}: links written by an apm older than 1.0.1"), kept
    steps = re.findall(r"[Rr]un '(apm install -g --no-frozen)'", kept)
    assert len(steps) == 1, kept
    (step,) = steps
    reported = _said(audited)
    assert audited.returncode == 0, reported
    assert f"{_LINKED_SKILL}: rendered by an older apm" in reported, reported

    with _home(world, alias):
        adopted = driver.run(world, tuple(step.split()[1:]), scope="user")
        assert adopted.returncode == 0, _said(adopted)
        after = _user_state(world)
        assert after["skill"] != written["skill"]
        again = driver.run(world, ("install", "--frozen"), scope="user")
        assert again.returncode == 0, _said(again)
        assert not _kept_lines(again), _said(again)
        rerun = driver.run(world, ("install",), scope="user")
        assert rerun.returncode == 0, _said(rerun)
    assert _user_state(world) == after
    assert "Read [the guide](../../../.apm/apm_modules/" in (world.home / _LINKED_SKILL).read_text(
        encoding="ascii"
    )
    clean = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert clean.returncode == 0, _said(clean)
    assert "rendered by an older apm" not in _said(clean), _said(clean)
    _assert_links_reach(world, [alias, world.home])


# The link patterns before #7705: both stop at the first closing parenthesis.
_OLD_LINK_PATTERNS = (
    "import re\n"
    "import apm_cli.compilation.link_resolver as o\n"
    "o.LINK_PATH_TARGET = re.compile(r'\\]\\(([^)#?]+)')\n"
    "o.UnifiedLinkResolver.LINK_PATTERN = re.compile(r'\\[([^\\]]+)\\]\\(([^)]+)\\)')\n"
)


@pytest.mark.parametrize("scope", ("user", "project"))
@pytest.mark.parametrize(
    ("version", "preload"),
    (
        ("1.0.0", _EARLIER_LINK_ROOT + _OLD_LINK_PATTERNS),
        ("1.0.1", _OLD_LINK_PATTERNS),
    ),
    ids=("1.0.0", "1.0.1"),
)
def test_a_parenthesised_link_an_earlier_apm_left_still_verifies(
    lifecycle_world, scope, version, preload
) -> None:
    """#7705 upgrade: apm 1.0.0 and 1.0.1 both leave a ``manual(v2).context.md``
    skill link as written; on this branch ``apm audit --ci`` and
    ``apm install --frozen`` pass and keep the locked bytes."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world, parenthesised=True)
    earlier = driver.run(
        world, ("install", spec, "--target", "copilot"), scope=scope, preload=preload
    )
    assert earlier.returncode == 0, _said(earlier)
    root = world.home if scope == "user" else world.project
    deployed = (root / _LINKED_SKILL).read_text(encoding="ascii")
    assert "[the manual](../../context/manual(v2).context.md)" in deployed, deployed
    lock = (world.apm_home if scope == "user" else world.project) / "apm.lock.yaml"
    written = (lock.read_bytes(), (root / _LINKED_SKILL).read_bytes())

    frozen = driver.run(world, ("install", "--frozen"), scope=scope)
    audited = driver.run(
        world, ("audit", "--ci"), scope="apm-home" if scope == "user" else "project"
    )

    assert frozen.returncode == 0, f"apm {version} {scope}: {_said(frozen)}"
    assert audited.returncode == 0, f"apm {version} {scope}: {_said(audited)}"
    assert (lock.read_bytes(), (root / _LINKED_SKILL).read_bytes()) == written


def _install_linked_at_user_scope(world, preload: str | None = None) -> Path:
    """The parenthesised p-linked package installed with ``-g``; its deployed skill."""
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world, parenthesised=True)
    installed = driver.run(
        world, ("install", spec, "--target", "copilot"), scope="user", preload=preload
    )
    assert installed.returncode == 0, _said(installed)
    return world.home / _LINKED_SKILL


def test_a_user_respelled_link_is_kept_by_install(
    lifecycle_world,
) -> None:
    """#7928 review: the user changed the deployed skill's manual link to another
    spelling that still reaches the same file. Nothing proves APM wrote that spelling,
    so a plain ``apm install -g`` keeps the user's skill byte for byte."""
    world = lifecycle_world
    skill = _install_linked_at_user_scope(world)
    manual = world.apm_home / "apm_modules" / ORG / _LINKED / ".apm" / "context"
    (world.home / "context").symlink_to(manual, target_is_directory=True)
    text = skill.read_text(encoding="ascii")
    today = re.search(r"\[the manual\]\(([^\n]*manual\(v2\)\.context\.md)\)", text).group(1)
    mine = "../../../context/manual(v2).context.md"
    assert os.path.realpath(skill.parent / mine) == os.path.realpath(skill.parent / today)
    skill.write_text(text.replace(f"]({today})", f"]({mine})"), encoding="ascii")
    edited = skill.read_bytes()

    result = driver.run(world, ("install",), scope="user")

    assert skill.read_bytes() == edited, _said(result)


def test_a_user_edit_back_to_the_earlier_broken_link_is_kept_by_install(lifecycle_world) -> None:
    """#7928 review: after a current install, the user changed the manual link to the
    spelling apm 1.0.1 left, which leads nowhere. The bytes are not the ones the lock
    records, so nothing proves APM wrote them: a plain ``apm install -g`` keeps the
    user's skill byte for byte and names it."""
    world = lifecycle_world
    skill = _install_linked_at_user_scope(world)
    text = skill.read_text(encoding="ascii")
    today = re.search(r"\[the manual\]\(([^\n]*manual\(v2\)\.context\.md)\)", text).group(1)
    broken = "../../context/manual(v2).context.md"
    assert today != broken
    skill.write_text(text.replace(f"]({today})", f"]({broken})"), encoding="ascii")
    edited = skill.read_bytes()

    result = driver.run(world, ("install",), scope="user")

    assert skill.read_bytes() == edited, _said(result)
    assert _LINKED_SKILL.rsplit("/", 1)[0] in result.stdout + result.stderr, _said(result)


def test_a_broken_link_an_earlier_apm_left_is_still_adopted_by_install(lifecycle_world) -> None:
    """#7928 control: apm 1.0.1 left the manual link as written (it leads nowhere) and
    no receipt says APM wrote it. A plain ``apm install -g`` still proves it is APM's
    earlier render and rewrites it with today's link, which reaches the file."""
    world = lifecycle_world
    skill = _install_linked_at_user_scope(world, preload=_OLD_LINK_PATTERNS)
    old = "[the manual](../../context/manual(v2).context.md)"
    assert old in skill.read_text(encoding="ascii")
    shutil.rmtree(world.apm_home / "deployment-receipts")

    result = driver.run(world, ("install",), scope="user")

    assert result.returncode == 0, _said(result)
    text = skill.read_text(encoding="ascii")
    assert old not in text, _said(result)
    _assert_links_reach(world, [world.home])


def test_an_earlier_broken_link_with_no_recorded_hash_is_kept_by_install(lifecycle_world) -> None:
    """#7928 review, fail safe: apm 1.0.1 left the manual link as written, no receipt
    says APM wrote it, and the lock records no hash for the skill. Nothing proves the
    bytes are APM's, so a plain ``apm install -g`` keeps the skill and names it."""
    world = lifecycle_world
    skill = _install_linked_at_user_scope(world, preload=_OLD_LINK_PATTERNS)
    shutil.rmtree(world.apm_home / "deployment-receipts")
    lock = world.apm_home / "apm.lock.yaml"
    text = lock.read_text(encoding="utf-8")
    line = re.search(rf"\n *{re.escape(_LINKED_SKILL)}: (sha256:[0-9a-f]+)", text)
    assert line, text
    text = text.replace(line.group(0), "").replace(line.group(1), "null")
    lock.write_text(text, encoding="utf-8")
    kept = skill.read_bytes()

    result = driver.run(world, ("install",), scope="user")

    assert skill.read_bytes() == kept, _said(result)
    assert _LINKED_SKILL in result.stdout + result.stderr, _said(result)


def _publish_root_linked(world) -> str:
    """A root ``SKILL.md`` package linking a parenthesised context file (#7707)."""
    source = world.root / "p-root"
    (source / ".apm" / "context").mkdir(parents=True)
    (source / "SKILL.md").write_text(
        "---\nname: p-root\ndescription: Links out.\n---\n\n"
        "Read [the manual](.apm/context/manual(v2).context.md).\n",
        encoding="ascii",
    )
    (source / ".apm" / "context" / "manual(v2).context.md").write_text(
        "# Manual\n", encoding="ascii"
    )
    (source / "apm.yml").write_text("name: p-root\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/p-root", source)
    return f"{ORG}/p-root#v1.0.0"


def _publish_agent_layout(world, layout: str) -> str:
    """An agent linking a parenthesised context file from the package root
    (``p-agent.agent.md``) or from a nested ``.apm/agents/team/`` folder (#7858)."""
    source = world.root / f"p-{layout}"
    (source / ".apm" / "context").mkdir(parents=True)
    (source / ".apm" / "context" / "manual(v2).context.md").write_text(
        "# Manual\n", encoding="ascii"
    )
    if layout == "root-agent":
        agent, link = source / "p-agent.agent.md", ".apm/context/manual(v2).context.md"
    else:
        agent = source / ".apm" / "agents" / "team" / "p-agent.agent.md"
        link = "../../context/manual(v2).context.md"
    agent.parent.mkdir(parents=True, exist_ok=True)
    agent.write_text(
        f"---\ndescription: An agent.\n---\n\nRead [the manual]({link}).\n", encoding="ascii"
    )
    (source / "apm.yml").write_text(f"name: p-{layout}\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/p-{layout}", source)
    return f"{ORG}/p-{layout}#v1.0.0"


def _earlier_layout(world, shape: str) -> tuple[str, str]:
    """Install *shape* with the link patterns before #7705; its deployed path and old link."""
    if shape == "root-skill":
        spec, target = _publish_root_linked(world), "copilot"
        deployed_rel, old = ".agents/skills/p-root/SKILL.md", ".apm/context/manual(v2).context.md"
    elif shape == "kiro-steering":
        # #7858: Kiro deploys instructions under .kiro/steering/, from .apm/instructions.
        (world.project / ".kiro").mkdir(exist_ok=True)
        spec, target = _publish_linked(world, rule=True, parenthesised=True), "kiro"
        deployed_rel, old = ".kiro/steering/p-rule.md", "../context/manual(v2).context.md"
    elif shape == "root-agent":
        spec, target = _publish_agent_layout(world, shape), "claude"
        deployed_rel, old = ".claude/agents/p-agent.md", ".apm/context/manual(v2).context.md"
    elif shape == "nested-agent":
        spec, target = _publish_agent_layout(world, shape), "claude"
        deployed_rel, old = ".claude/agents/p-agent.md", "../../context/manual(v2).context.md"
    elif shape == "agent":
        spec, target = _publish_linked(world, agent=True, parenthesised=True), "claude"
        deployed_rel, old = ".claude/agents/p-agent.md", "../context/manual(v2).context.md"
    else:
        spec, target = _publish_linked(world, parenthesised=True), "copilot"
        deployed_rel = f".agents/skills/{_LINKED}/docs/guide.md"
        old = "../../../context/manual(v2).context.md"
    # Pin the target in the manifest: detection in CI resolves copilot for
    # the agent row, whose lock records only the claude deploy, so the
    # frozen install would refuse on the lock instead of testing the proof.
    (world.project / "apm.yml").write_text(
        f"name: proj\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii"
    )
    earlier = driver.run(
        world,
        ("install", spec, "--target", target),
        scope="project",
        preload=_OLD_LINK_PATTERNS,
    )
    assert earlier.returncode == 0, _said(earlier)
    deployed = world.project / deployed_rel
    assert f"[the manual]({old})" in deployed.read_text(encoding="ascii"), deployed_rel
    return deployed_rel, old


@pytest.mark.parametrize(
    "shape",
    ("agent", "nested-skill", "root-skill", "kiro-steering", "root-agent", "nested-agent"),
)
def test_a_parenthesised_link_from_every_layout_still_verifies(lifecycle_world, shape) -> None:
    """#7707 final review: an agent, a nested skill member and a root
    ``SKILL.md`` deployed before #7705 keep their unrewritten parenthesised
    link through ``apm audit --ci`` and ``apm install --frozen``; so do a
    Kiro steering rule and a package-root or nested agent (#7858)."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    deployed_rel, _old = _earlier_layout(world, shape)
    deployed = world.project / deployed_rel
    written = ((world.project / "apm.lock.yaml").read_bytes(), deployed.read_bytes())

    frozen = driver.run(world, ("install", "--frozen"), scope="project")
    audited = driver.run(world, ("audit", "--ci"), scope="project")

    assert frozen.returncode == 0, f"{shape}: {_said(frozen)}"
    assert audited.returncode == 0, f"{shape}: {_said(audited)}"
    assert ((world.project / "apm.lock.yaml").read_bytes(), deployed.read_bytes()) == written


@pytest.mark.parametrize("shape", ("kiro-steering", "root-agent", "nested-agent"))
def test_an_edited_earlier_render_from_a_found_source_is_drift(lifecycle_world, shape) -> None:
    """#7858 control: once the lookup finds a Kiro rule's or an agent's source, a
    text edit next to the old link is still drift, even with the lock's hash
    edited to match; ``apm install --frozen`` and ``apm audit --ci`` both refuse."""
    from apm_cli.utils.content_hash import compute_file_hash

    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    deployed_rel, old = _earlier_layout(world, shape)
    deployed = world.project / deployed_rel
    text = deployed.read_text(encoding="ascii")
    deployed.write_text(text.replace(f"]({old}).", f"]({old}) first."), encoding="ascii")
    assert deployed.read_text(encoding="ascii") != text
    lock = world.project / "apm.lock.yaml"
    locked = lock.read_text(encoding="utf-8")
    hashed = re.search(rf"{re.escape(deployed_rel)}: (sha256:[0-9a-f]+)", locked)
    assert hashed, locked
    lock.write_text(locked.replace(hashed.group(1), compute_file_hash(deployed)), encoding="utf-8")

    frozen = driver.run(world, ("install", "--frozen"), scope="project")
    audited = driver.run(world, ("audit", "--ci"), scope="project")

    assert frozen.returncode == 1, f"{shape}: {_said(frozen)}"
    assert not _kept_lines(frozen), _said(frozen)
    assert audited.returncode == 1, f"{shape}: {_said(audited)}"
    assert deployed_rel in _said(audited), _said(audited)


@pytest.mark.parametrize("shape", ("agent", "query", "command"))
def test_an_earlier_agent_or_query_link_still_verifies(lifecycle_world, shape) -> None:
    """#7410 through the one owner beyond skills: a Claude agent or command linking a
    context file, and a skill link carrying ``?download=1``, all written by the earlier
    rule through a linked HOME. --frozen keeps them with one line, audit --ci passes, and
    the printed step, run as written, converges; then --frozen shows no line and a rerun
    is a no-op."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(
        world,
        query="?download=1" if shape == "query" else "",
        agent=shape != "command",
        command=shape == "command",
    )
    manifest = world.apm_home / "apm.yml"
    manifest.write_text("name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii")
    driver.seed_world_homes(world)
    alias = _spelling(world, "home-link")
    with _home(world, alias):
        earlier = driver.run(world, ("install", spec), scope="user", preload=_EARLIER_LINK_ROOT)
        assert earlier.returncode == 0, _said(earlier)
        rel = ".claude/commands/p-command.md" if shape == "command" else ".claude/agents/p-agent.md"
        deployed = world.home / rel
        assert "](../../../home/.apm/" in deployed.read_text(encoding="ascii")
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
        audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
        said = _said(frozen)
        assert frozen.returncode == 0, said
        assert audited.returncode == 0, _said(audited)
        (kept,) = _kept_lines(frozen)
        expected = _CLAUDE_SKILL if shape == "query" else rel
        assert expected in kept.split(": links written")[0], kept
        (step,) = re.findall(r"[Rr]un '(apm install -g --no-frozen)'", kept)
        stepped = driver.run(world, tuple(step.split()[1:]), scope="user")
        assert stepped.returncode == 0, _said(stepped)
        settled = driver.run(world, ("install", "--frozen"), scope="user")
        assert settled.returncode == 0, _said(settled)
        assert not _kept_lines(settled), _said(settled)
        before = deployed.read_bytes()
        rerun = driver.run(world, ("install",), scope="user")
        assert rerun.returncode == 0, _said(rerun)
    assert deployed.read_bytes() == before
    clean = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert clean.returncode == 0, _said(clean)
    assert "rendered by an older apm" not in _said(clean), _said(clean)


_HELPER = "---\nname: helper\ndescription: A helper.\n---\n\n"
_DOTS_ONLY = {
    "agents": (".apm/agents/helper.agent.md", _HELPER, "../../docs/guide.md"),
    "commands": (
        ".apm/prompts/do-it.prompt.md",
        "---\ndescription: Do it.\n---\n\n",
        "../../docs/guide.md",
    ),
    "skills": (".apm/skills/helper/SKILL.md", _HELPER, "../../../docs/guide.md"),
}
_DOTS_ROWS = {
    "agents": ".claude/agents/helper.md",
    "commands": ".claude/commands/do-it.md",
    "skills": ".claude/skills/helper/SKILL.md",
}


def _publish_dots_only(world, shape: str) -> str:
    """An agents-only, commands-only or mixed package linking its own guide (#7410 R2)."""
    source = world.root / "p-dots"
    for kind in ("agents", "commands") if shape == "mixed" else (shape,):
        rel, front, link = _DOTS_ONLY[kind]
        primitive = source / rel
        primitive.parent.mkdir(parents=True)
        primitive.write_text(f"{front}Read [the guide]({link}) first.\n", encoding="ascii")
    (source / "docs").mkdir()
    (source / "docs" / "guide.md").write_text("# Guide\n", encoding="ascii")
    (source / "apm.yml").write_text("name: p-dots\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/p-dots", source)
    return f"{ORG}/p-dots#v1.0.0"


def _link_claude(world, dots: Path) -> None:
    """~/.claude becomes a link to *dots*, keeping whatever ~/.claude already held."""
    claude = world.home / ".claude"
    dots.parent.mkdir(exist_ok=True)
    if claude.exists():
        shutil.move(str(claude), dots)
    else:
        dots.mkdir()
    claude.symlink_to(dots, target_is_directory=True)


@pytest.mark.parametrize(
    ("shape", "step_from", "dotfiles", "order"),
    (
        ("agents", "kept", "in-home", "linked-first"),
        ("commands", "kept", "in-home", "linked-first"),
        ("agents", "plain", "in-home", "linked-first"),
        ("commands", "kept", "outside-home", "linked-first"),
        ("agents", "kept", "outside-home", "moved-after"),
        ("commands", "kept", "outside-home", "moved-after"),
        ("mixed", "kept", "outside-home", "moved-after"),
        ("skills", "kept", "outside-home", "moved-after"),
    ),
)
def test_an_earlier_agent_or_command_under_a_linked_claude_is_rewritten_in_place(
    lifecycle_world, monkeypatch, shape, step_from, dotfiles, order
) -> None:
    """#7410 R2, #7597: ~/.claude links to ~/dots/claude or to a dotfiles folder outside
    HOME, linked before the install or moved there after it, and an agents-only,
    commands-only or mixed package was written by the earlier link rule. --frozen keeps
    the files with one line and audit --ci agrees; the printed step (or a plain
    install -g) then rewrites them in place in ONE run: never cleaned as stale, never
    skipped as the user's, their lock rows kept, the user's own file untouched, and
    --frozen, audit --ci and a rerun settle."""
    world = lifecycle_world
    # The user's own setup: ~/.claude is found by name, not named in CLAUDE_CONFIG_DIR.
    monkeypatch.delitem(world.env, "CLAUDE_CONFIG_DIR", raising=False)
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_dots_only(world, shape)
    manifest = world.apm_home / "apm.yml"
    manifest.write_text("name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii")
    driver.seed_world_homes(world)
    dots = (world.home / "dots" if dotfiles == "in-home" else world.root / "dotfiles") / "claude"
    if order == "linked-first":
        _link_claude(world, dots)
    mixed = [_DOTS_ROWS["agents"], _DOTS_ROWS["commands"]]
    rels = mixed if shape == "mixed" else [_DOTS_ROWS[shape]]
    earlier = driver.run(world, ("install", spec), scope="user", preload=_EARLIER_LINK_ROOT)
    assert earlier.returncode == 0, _said(earlier)
    mine = world.home / ".claude" / "mine.md"
    mine.write_bytes(b"# mine\n")
    if order == "moved-after":
        _link_claude(world, dots)
    for rel in rels:
        assert "/.apm/apm_modules/" in (world.home / rel).read_text(encoding="ascii")
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert frozen.returncode == 0, _said(frozen)
    assert audited.returncode == 0, _said(audited)
    kept_lines = _kept_lines(frozen)
    assert len(kept_lines) == 1, f"frozen kept no earlier spelling: {_said(frozen)}"
    (kept,) = kept_lines
    assert kept.startswith(f"{', '.join(rels)}: links written by an apm older than 1.0.1"), kept
    assert "skipped" not in _said(frozen), _said(frozen)
    # I3: audit names the same files as stale, with the user-scope refresh remedy.
    reported = _said(audited)
    assert reported.count("rendered by an older apm;") == len(rels), reported
    for rel in rels:
        assert f"{rel}: rendered by an older apm; " in reported, reported
    assert "apm install -g" in reported, reported
    (step,) = re.findall(r"[Rr]un '(apm install -g --no-frozen)'", kept)
    argv = tuple(step.split()[1:]) if step_from == "kept" else ("install",)
    stepped = driver.run(world, argv, scope="user")
    said = _said(stepped)
    assert stepped.returncode == 0, said
    assert "Cleaned" not in said and "skipped" not in said, said
    lock = world.apm_home / "apm.lock.yaml"
    for rel in rels:
        deployed = world.home / rel
        real_parent = dots / Path(rel).parent.relative_to(".claude")
        modules = os.path.relpath(world.apm_home / "apm_modules", real_parent)
        assert f"]({modules}/" in deployed.read_text(encoding="ascii")
        assert os.path.isdir(os.path.join(deployed.parent, modules)), modules
        assert f"{rel}: sha256:" in lock.read_text(encoding="utf-8")
    settled = driver.run(world, ("install", "--frozen"), scope="user")
    assert settled.returncode == 0, _said(settled)
    assert not _kept_lines(settled), _said(settled)
    before = ([(world.home / rel).read_bytes() for rel in rels], lock.read_bytes())
    rerun = driver.run(world, ("install",), scope="user")
    assert rerun.returncode == 0, _said(rerun)
    assert ([(world.home / rel).read_bytes() for rel in rels], lock.read_bytes()) == before
    assert mine.read_bytes() == b"# mine\n"
    clean = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert clean.returncode == 0, _said(clean)
    assert "rendered by an older apm" not in _said(clean), _said(clean)


@pytest.mark.parametrize("shape", ("agents", "commands"))
def test_a_users_own_file_under_a_claude_linked_outside_home_is_never_overwritten(
    lifecycle_world, monkeypatch, shape
) -> None:
    """#7597 D2: with ~/.claude linked outside HOME, a file the user wrote where a
    package deploys, before any install and with no lock row, is skipped as the user's
    and named once; install, a rerun and --frozen leave its bytes alone and never lock it."""
    world = lifecycle_world
    monkeypatch.delitem(world.env, "CLAUDE_CONFIG_DIR", raising=False)
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_dots_only(world, shape)
    manifest = world.apm_home / "apm.yml"
    manifest.write_text("name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii")
    driver.seed_world_homes(world)
    _link_claude(world, world.root / "dotfiles" / "claude")
    rel = _DOTS_ROWS[shape]
    users = world.home / rel
    users.parent.mkdir(parents=True, exist_ok=True)
    users.write_bytes(b"# my own, not APM's\n")
    lock = world.apm_home / "apm.lock.yaml"

    installed = driver.run(world, ("install", spec), scope="user")
    said = _said(installed)
    assert installed.returncode == 0, said
    assert said.count("not managed by APM") == 1, said
    assert users.read_bytes() == b"# my own, not APM's\n", said
    assert f"{rel}:" not in lock.read_text(encoding="utf-8"), said
    for argv in (("install",), ("install", "--frozen")):
        again = driver.run(world, argv, scope="user")
        assert again.returncode == 0, _said(again)
        assert users.read_bytes() == b"# my own, not APM's\n", _said(again)
        assert f"{rel}:" not in lock.read_text(encoding="utf-8"), _said(again)


_EARLIER_AGENTS = {
    "codex-toml": ("codex", ".codex/agents/p-agent.toml"),
    "claude-md": ("claude", ".claude/agents/p-agent.md"),
    "claude-command": ("claude", ".claude/commands/p-command.md"),
    "cursor-mdc": ("cursor", ".cursor/rules/p-rule.mdc"),
    "edited-toml": ("codex", ".codex/agents/p-agent.toml"),
    "edited-md": ("claude", ".claude/agents/p-agent.md"),
    "edited-mdc": ("cursor", ".cursor/rules/p-rule.mdc"),
}


@pytest.mark.parametrize(
    ("shape", "command"),
    [
        *(
            (shape, command)
            for shape in sorted(_EARLIER_AGENTS)
            for command in ("frozen", "install", "uninstall")
        ),
    ],
)
def test_an_earlier_agent_with_no_receipt_is_apms_whatever_its_suffix(
    lifecycle_world, shape, command
) -> None:
    """#7703 review: an agent, command or rule the link rule before #7410 wrote through
    a linked HOME, whose deployment receipt is gone, is APM's own by the locked hash
    and the link-spelling proof, a Codex ``.toml`` and a Cursor ``.mdc`` as a Claude
    ``.md``. Under the same linked
    HOME, install -g passes twice and audit --ci agrees, install -g --frozen
    passes and keeps it, and uninstall -g removes it. An agent edited after the
    install (its hash no longer the locked one) is the user's: install, --frozen
    and uninstall -g each refuse, keep its bytes and name it."""
    world = lifecycle_world
    target, rel = _EARLIER_AGENTS[shape]
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world, agent=True, command=True, rule=True)
    manifest = world.apm_home / "apm.yml"
    manifest.write_text(f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii")
    driver.seed_world_homes(world)
    alias = _spelling(world, "home-link")
    with _home(world, alias):
        earlier = driver.run(world, ("install", spec), scope="user", preload=_EARLIER_LINK_ROOT)
    assert earlier.returncode == 0, _said(earlier)
    deployed = world.home / rel
    assert "](../../../home/.apm/" in deployed.read_text(encoding="ascii")
    receipts = list((world.apm_home / "deployment-receipts").glob("*.json"))
    assert receipts, sorted(p.name for p in world.apm_home.iterdir())
    for receipt in receipts:
        receipt.unlink()
    if shape.startswith("edited"):
        deployed.write_text(
            deployed.read_text(encoding="ascii").replace("in mind.", "in mind, always."),
            encoding="ascii",
        )
    before = deployed.read_bytes()
    argv = {
        "install": ("install",),
        "frozen": ("install", "--frozen"),
        "uninstall": ("uninstall", f"{ORG}/{_LINKED}"),
    }[command]

    with _home(world, alias):
        result = driver.run(world, argv, scope="user")
        said = _said(result)
        if shape.startswith("edited"):
            assert result.returncode == 1, said
            assert deployed.read_bytes() == before, said
            assert rel in said, said
        elif command == "uninstall":
            assert result.returncode == 0, said
            assert not deployed.exists(), said
        else:
            assert result.returncode == 0, said
            after = deployed.read_bytes()
            if command == "frozen":
                assert after == before, said
            again = driver.run(world, argv, scope="user")
            assert again.returncode == 0, _said(again)
            assert deployed.read_bytes() == after, _said(again)
            audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
            assert audited.returncode == 0, _said(audited)


@pytest.mark.parametrize("edited", (False, True), ids=("unedited", "edited"))
def test_a_project_agent_with_no_receipt_uninstalls_as_before(lifecycle_world, edited) -> None:
    """#7703 review control: at project scope the link-spelling proof is never asked.
    A project agent the link rule before #7410 wrote, its receipt gone, is removed by
    uninstall; edited after the install, it is kept with its bytes and named."""
    world = lifecycle_world
    use_policy(world, "allow")
    spec = _publish_linked(world, agent=True)
    (world.project / "apm.yml").write_text(
        "name: proj\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii"
    )
    (world.project / ".claude").mkdir(exist_ok=True)
    earlier = driver.run(world, ("install", spec), scope="project", preload=_EARLIER_LINK_ROOT)
    assert earlier.returncode == 0, _said(earlier)
    rel = ".claude/agents/p-agent.md"
    deployed = world.project / rel
    for receipt in (world.apm_home / "deployment-receipts").glob("*.json"):
        receipt.unlink()
    if edited:
        deployed.write_text(
            deployed.read_text(encoding="ascii").replace("in mind.", "in mind, always."),
            encoding="ascii",
        )
    before = deployed.read_bytes()

    result = driver.run(world, ("uninstall", f"{ORG}/{_LINKED}"), scope="project")
    said = _said(result)
    if edited:
        assert result.returncode == 1, said
        assert deployed.read_bytes() == before, said
        assert rel in said, said
    else:
        assert result.returncode == 0, said
        assert not deployed.exists(), said


def _publish_twin(world, name: str = "p-twin") -> str:
    """A second package built from p-linked's own source, its skill and agent renamed."""
    source = world.root / name
    shutil.copytree(world.root / _LINKED, source)
    skills = source / ".apm" / "skills"
    (skills / _LINKED).rename(skills / name)
    skill = skills / name / "SKILL.md"
    skill.write_text(skill.read_text(encoding="ascii").replace(_LINKED, name), encoding="ascii")
    agents = source / ".apm" / "agents"
    (agents / "p-agent.agent.md").rename(agents / "q-agent.agent.md")
    (source / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/{name}", source)
    return f"{ORG}/{name}#v1.0.0"


def test_uninstalling_an_earlier_agent_keeps_a_twin_package_from_the_same_source(
    lifecycle_world,
) -> None:
    """#7703 review: two packages built from one source, both installed by the link
    rule before #7410 through a linked HOME, receipts gone. uninstall -g of one
    removes only its Codex agent; the twin's agent keeps its bytes, and install -g
    and audit --ci still pass on it."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world, agent=True)
    twin = _publish_twin(world)
    manifest = world.apm_home / "apm.yml"
    manifest.write_text("name: user\nversion: 1.0.0\ntargets: [codex]\n", encoding="ascii")
    driver.seed_world_homes(world)
    alias = _spelling(world, "home-link")
    with _home(world, alias):
        for package in (spec, twin):
            earlier = driver.run(
                world, ("install", package), scope="user", preload=_EARLIER_LINK_ROOT
            )
            assert earlier.returncode == 0, _said(earlier)
    gone = world.home / ".codex/agents/p-agent.toml"
    kept = world.home / ".codex/agents/q-agent.toml"
    assert "](../../../home/.apm/" in kept.read_text(encoding="ascii")
    for receipt in (world.apm_home / "deployment-receipts").glob("*.json"):
        receipt.unlink()
    before = kept.read_bytes()

    with _home(world, alias):
        removed = driver.run(world, ("uninstall", f"{ORG}/{_LINKED}"), scope="user")
        assert removed.returncode == 0, _said(removed)
        assert not gone.exists(), _said(removed)
        assert kept.read_bytes() == before, _said(removed)
        again = driver.run(world, ("install",), scope="user")
        assert again.returncode == 0, _said(again)
        assert kept.exists(), _said(again)
        audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
        assert audited.returncode == 0, _said(audited)


def _relock(world, rel: str) -> None:
    """Record *rel*'s current bytes as its locked hash, as one commit editing both would."""
    from apm_cli.utils.content_hash import compute_file_hash

    lock = world.apm_home / "apm.lock.yaml"
    text = lock.read_text(encoding="utf-8")
    old = re.search(rf"{re.escape(rel)}: (sha256:[0-9a-f]+)", text)
    assert old, text
    fresh = compute_file_hash(world.home / rel)
    lock.write_text(text.replace(old.group(1), fresh), encoding="utf-8")


@pytest.mark.parametrize(
    "change", ("text-edit", "re-pointed-link", "unrelated-symlink", "dot-segment", "dir-dotdot")
)
def test_an_earlier_lock_edited_with_its_hash_is_drift(lifecycle_world, change) -> None:
    """#7410 negative controls: the link-spelling proof needs the locked hash, every
    non-link byte equal, and each old link a HOME or APM_HOME re-spelling of the new
    one, exactly as the earlier rule wrote it. A text edit next to a link, a link
    re-pointed at another real file, one reaching the same file through an unrelated
    symbolic link, or one only path normalization makes equal (a ``./`` or ``dir/..``
    the earlier rule never wrote) is drift, even when the lock's hash was edited to
    match."""
    world = lifecycle_world
    alias, _written = _earlier_state(world, "home-link")
    skill = world.home / _LINKED_SKILL
    text = skill.read_text(encoding="ascii")
    if change == "text-edit":
        edited = text.replace(") first.", ") first, always.")
    elif change == "re-pointed-link":
        edited = text.replace("p-linked/docs/guide.md", "p-linked/.apm/context/notes.context.md")
    elif change == "dot-segment":
        edited = text.replace("p-linked/docs/guide.md", "p-linked/./docs/guide.md")
    elif change == "dir-dotdot":
        edited = text.replace("p-linked/docs/guide.md", "p-linked/gone/../docs/guide.md")
    else:
        detour = world.root / "unrelated-link"
        detour.symlink_to(world.apm_home, target_is_directory=True)
        guide = detour / "apm_modules" / ORG / _LINKED / "docs" / "guide.md"
        assert guide.resolve().is_file(), guide
        via = os.path.relpath(guide, skill.resolve().parent)
        (old,) = re.findall(r"Read \[the guide\]\(([^)]+)\)", text)
        edited = text.replace(f"]({old})", f"]({via})")
    assert edited != text
    skill.write_text(edited, encoding="ascii")
    _relock(world, _LINKED_SKILL)

    with _home(world, alias):
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
        audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert frozen.returncode == 1, _said(frozen)
    assert not _kept_lines(frozen), _said(frozen)
    assert audited.returncode == 1, _said(audited)
    assert _LINKED_SKILL in _said(audited), _said(audited)


def test_a_linked_apm_home_installs_audits_and_verifies_alike(lifecycle_world) -> None:
    """#7410 dotfiles layout (a plain HOME whose ~/.apm is a symbolic link): install and
    the audit replay render the same logical ``.apm/...`` links, so a second install
    changes no byte, --frozen and apm audit --ci pass, and re-pointing ~/.apm at a moved
    copy keeps them passing; every link reaches its file."""
    world = lifecycle_world
    use_policy(world, "allow")
    spec = _publish_linked(world)
    dotfiles = world.root / "dotfiles" / "apm"
    dotfiles.parent.mkdir()
    shutil.move(str(world.apm_home), dotfiles)
    world.apm_home.symlink_to(dotfiles, target_is_directory=True)
    _user_policy_on(world)

    installed = driver.run(world, ("install", spec, "--target", "copilot"), scope="user")
    assert installed.returncode == 0, _said(installed)
    deployed = (world.home / _LINKED_SKILL).read_text(encoding="ascii")
    assert "Read [the guide](../../../.apm/apm_modules/" in deployed, deployed
    before = _user_state(world)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert _user_state(world) == before, _said(again)
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    assert frozen.returncode == 0, _said(frozen)
    assert not _kept_lines(frozen), _said(frozen)
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert audited.returncode == 0, _said(audited)
    assert "rendered by an older apm" not in _said(audited), _said(audited)
    assert _user_state(world) == before, _said(audited)
    _assert_links_reach(world, [world.home])
    # One link rule feeds install and the audit replay (#7481): a replay that computes
    # links its own (the earlier) way reports this very state as drift (the proof that
    # keeps an earlier spelling, which would call it stale instead, switched off).
    split = driver.run(
        world,
        ("audit", "--ci"),
        scope="apm-home",
        preload=_EARLIER_LINK_ROOT + _LINK_PROOF_OFF,
    )
    assert split.returncode == 1, _said(split)
    assert f"{_LINKED_SKILL}" in _said(split), _said(split)

    moved = world.root / "dotfiles-moved" / "apm"
    moved.parent.mkdir()
    shutil.move(str(dotfiles), moved)
    world.apm_home.unlink()
    world.apm_home.symlink_to(moved, target_is_directory=True)
    repointed = driver.run(world, ("install", "--frozen"), scope="user")
    assert repointed.returncode == 0, _said(repointed)
    assert driver.run(world, ("audit", "--ci"), scope="apm-home").returncode == 0
    assert _user_state(world) == before, _said(repointed)
    _assert_links_reach(world, [world.home])
    skill = world.home / _LINKED_SKILL
    skill.write_text(skill.read_text(encoding="ascii") + "My own note.\n", encoding="ascii")
    edited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert edited.returncode == 1, _said(edited)
    assert _LINKED_SKILL in _said(edited), _said(edited)


def test_linked_agents_and_apm_homes_install_and_audit_alike(lifecycle_world) -> None:
    """#7410 dotfiles layout with ~/.agents and ~/.apm both symbolic links: a fresh
    install audits clean with no stale file, a second install and --frozen change no
    byte, and every link reaches its file."""
    world = lifecycle_world
    use_policy(world, "allow")
    spec = _publish_linked(world)
    driver.seed_world_homes(world)
    for name in (".apm", ".agents"):
        _link_away(world.home / name, world.root / "dotfiles" / name.lstrip("."))
    _user_policy_on(world)

    installed = driver.run(world, ("install", spec, "--target", "copilot"), scope="user")
    assert installed.returncode == 0, _said(installed)
    before = _user_state(world)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    assert frozen.returncode == 0, _said(frozen)
    assert not _kept_lines(frozen), _said(frozen)
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    reported = _said(audited)
    assert audited.returncode == 0, reported
    assert "rendered by an older apm" not in reported, reported
    assert _user_state(world) == before, reported
    _assert_links_reach(world, [world.home])


def _homes_linked_after_install(world, *, link: bool = True) -> None:
    """#7523: a user scope installed with plain ~/.agents and ~/.apm, both then moved
    into a dotfiles folder and linked back (left regular without *link*)."""
    use_policy(world, "allow")
    spec = _publish_linked(world)
    driver.seed_world_homes(world)
    _user_policy_on(world)
    installed = driver.run(world, ("install", spec, "--target", "copilot"), scope="user")
    assert installed.returncode == 0, _said(installed)
    for name in (".apm", ".agents") if link else ():
        _link_away(world.home / name, world.root / "dotfiles" / name.lstrip("."))


def test_linked_homes_moved_after_install_agree_and_the_step_converges(
    lifecycle_world,
) -> None:
    """#7523 (I3): ~/.agents and ~/.apm moved into dotfiles after this apm installed.
    install -g --frozen keeps the skill with one line and apm audit --ci calls it stale:
    the same verdict from the one earlier-spelling owner. The printed step, run as
    written, converges install, --frozen and audit, and a repeat changes no byte."""
    world = lifecycle_world
    _homes_linked_after_install(world)
    written = _user_state(world)

    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    # main: --frozen refuses ("no trustworthy local deployment baseline") while audit
    # passes with a stale warning; after its tip, audit reports drift.
    assert frozen.returncode == 0, _said(frozen)
    assert audited.returncode == 0, _said(audited)
    assert _user_state(world) == written, _said(frozen)
    kept = _kept_lines(frozen)
    assert len(kept) == 1 and "rendered by an older apm" in _said(audited), (
        _said(frozen),
        _said(audited),
    )
    (step,) = _KEPT_STEP.findall(kept[0])
    stepped = driver.run(world, tuple(step.split()[1:]), scope="user")
    assert stepped.returncode == 0, _said(stepped)
    settled = driver.run(world, ("install", "--frozen"), scope="user")
    assert settled.returncode == 0 and not _kept_lines(settled), _said(settled)
    clean = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert clean.returncode == 0, _said(clean)
    assert "rendered by an older apm" not in _said(clean), _said(clean)
    before = _user_state(world)
    again = driver.run(world, ("install", "--frozen"), scope="user")
    assert again.returncode == 0, _said(again)
    assert _user_state(world) == before, _said(again)
    _assert_links_reach(world, [world.home])

    # One link rule feeds install and the audit replay: a replay with its own (earlier)
    # rule reports the converged state as drift.
    split = driver.run(
        world, ("audit", "--ci"), scope="apm-home", preload=_EARLIER_LINK_ROOT + _LINK_PROOF_OFF
    )
    assert split.returncode == 1, _said(split)
    assert _LINKED_SKILL in _said(split), _said(split)
    skill = world.home / _LINKED_SKILL
    skill.write_text(skill.read_text(encoding="ascii") + "My own note.\n", encoding="ascii")
    edited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert edited.returncode == 1, _said(edited)
    assert _LINKED_SKILL in _said(edited), _said(edited)


_BASELINE_REFUSAL = re.compile(
    rf"(Skipped {re.escape(_LINKED_SKILL)}: no trustworthy local deployment baseline\. "
    r".*?keeps edited files elsewhere\.)"
)
_SKILL_ASIDE = re.compile(
    r"move (\S+/) aside \(or delete it if it holds no edits\), then run '([^']+)'"
)


@pytest.mark.parametrize("tamper", ("K0", "T2a", "T2b"))
def test_an_earlier_home_moved_into_dots_gets_one_verdict_and_its_tip_converges(
    lifecycle_world, tamper: str
) -> None:
    """#7523 (I3, A3's world): an earlier apm installs into a plain HOME; ~/.agents and
    ~/.apm then move into ~/dots inside HOME behind links (T2a: ~/.agents re-pointed to
    a byte-identical copy in ~/dots-b; T2b: to a copy outside HOME). install -g --frozen,
    install -g and audit --ci reach ONE verdict on the skill whose links name its own
    context file and a package document, and the tip printed for it converges all
    three; a repeat --frozen changes no byte."""
    world = lifecycle_world
    use_policy(world, "allow")
    spec = _publish_linked(world)
    driver.seed_world_homes(world)
    _user_policy_on(world)
    earlier = driver.run(
        world, ("install", spec, "--target", "copilot"), scope="user", preload=_EARLIER_LINK_ROOT
    )
    assert earlier.returncode == 0, _said(earlier)
    for name in (".agents", ".apm"):
        _link_away(world.home / name, world.home / "dots" / name.lstrip("."))
    if tamper != "K0":
        copy = (world.home / "dots-b" if tamper == "T2a" else world.root / "elsewhere") / "agents"
        copy.parent.mkdir(parents=True)
        shutil.copytree((world.home / ".agents").resolve(), copy, symlinks=True)
        (world.home / ".agents").unlink()
        (world.home / ".agents").symlink_to(copy, target_is_directory=True)

    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    installed = driver.run(world, ("install",), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    verdicts = (frozen.returncode, installed.returncode, audited.returncode)
    # 2220455b: 1/1/0 (frozen and install refuse, audit passes it as stale).
    assert len(set(verdicts)) == 1, (verdicts, _said(frozen), _said(installed), _said(audited))

    if verdicts[0] == 1:
        refusal = _BASELINE_REFUSAL.search(_said(frozen))
        assert refusal is not None, _said(frozen)
        assert refusal.group(1) in _said(audited), _said(audited)
        aside, command = _SKILL_ASIDE.search(refusal.group(1)).groups()
        assert command == "apm install -g", refusal.group(1)
        shutil.move(aside, world.root / "aside")
        stepped = driver.run(world, ("install",), scope="user")
    else:
        kept = _kept_lines(frozen)
        assert len(kept) == 1, _said(frozen)
        (step,) = _KEPT_STEP.findall(kept[0])
        stepped = driver.run(world, tuple(step.split()[1:]), scope="user")
    assert stepped.returncode == 0, _said(stepped)
    settled = driver.run(world, ("install", "--frozen"), scope="user")
    assert settled.returncode == 0 and not _kept_lines(settled), _said(settled)
    clean = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert clean.returncode == 0, _said(clean)
    assert "rendered by an older apm" not in _said(clean), _said(clean)
    before = _user_state(world)
    again = driver.run(world, ("install", "--frozen"), scope="user")
    assert again.returncode == 0, _said(again)
    assert _user_state(world) == before, _said(again)
    _assert_links_reach(world, [world.home])


def test_regular_homes_keep_their_bytes_and_audit_clean(lifecycle_world) -> None:
    """#7523 control: a regular ~/.apm and ~/.agents install, --frozen and audit --ci
    exactly as before: no baseline refusal, the logical link text, no byte changed."""
    world = lifecycle_world
    _homes_linked_after_install(world, link=False)
    before = _user_state(world)
    assert b"](../../../.apm/apm_modules/" in before["skill"], before["skill"]
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    assert frozen.returncode == 0, _said(frozen)
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert audited.returncode == 0, _said(audited)
    assert "deployment-baseline" not in _said(audited), _said(audited)
    assert _user_state(world) == before, _said(audited)


_CLAUDE_SKILL = f".claude/skills/{_LINKED}/SKILL.md"


def test_a_linked_harness_root_gets_links_that_reach_their_files(lifecycle_world) -> None:
    """#7410: a dotfiles-linked ~/.claude is a physical target: the skill deployed through
    it links to files that exist from where it really lives, a second install changes
    no byte, and --frozen passes. (apm audit --ci replays an external harness root in
    scratch coordinates, a separate drift tracked on its own.)"""
    world = lifecycle_world
    use_policy(world, "allow")
    spec = _publish_linked(world)
    driver.seed_world_homes(world)
    claude = world.root / "dotfiles" / "claude"
    claude.parent.mkdir()
    shutil.move(str(world.home / ".claude"), claude)
    (world.home / ".claude").symlink_to(claude, target_is_directory=True)

    manifest = world.apm_home / "apm.yml"
    manifest.write_text("name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii")
    _user_policy_on(world)
    installed = driver.run(world, ("install", spec), scope="user")
    assert installed.returncode == 0, _said(installed)
    skill = world.home / _CLAUDE_SKILL
    before = skill.read_bytes(), (world.apm_home / "apm.lock.yaml").read_bytes()
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    assert frozen.returncode == 0, _said(frozen)
    assert (skill.read_bytes(), (world.apm_home / "apm.lock.yaml").read_bytes()) == before
    links = _LINKS.findall(skill.read_text(encoding="ascii"))
    assert len(links) == 2, links
    for link in links:
        assert os.path.exists(os.path.join(skill.resolve().parent, link)), link
        assert os.path.exists(os.path.join(skill.parent, link)), link


def _project_state(world) -> dict[str, bytes]:
    files = [world.project / "apm.lock.yaml"]
    for root in (".github", ".claude", ".agents"):
        files += sorted((world.project / root).rglob("*.md"))
    return {path.relative_to(world.project).as_posix(): path.read_bytes() for path in files}


def _link_away(path: Path, real: Path) -> None:
    real.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.move(str(path), real)
    else:
        real.mkdir()
    path.symlink_to(real, target_is_directory=True)


def _project_through(world, roots, into: Path | None = None) -> str:
    """A project deploying to copilot and claude whose *roots* are symbolic links
    (to folders under *into*, or under a dotfiles folder)."""
    use_policy(world, "allow")
    spec = _publish_linked(world)
    manifest = world.project / "apm.yml"
    declared = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    declared["targets"] = ["copilot", "claude"]
    manifest.write_text(yaml.safe_dump(declared), encoding="utf-8")
    for root in roots:
        real = (into or world.root / "dotfiles") / f"project-{root}"
        _link_away(world.project / root, real)
    return spec


@pytest.mark.parametrize("linked", ("harness-folders", "apm-modules", "apm-modules-in-apm-home"))
def test_a_project_through_linked_folders_keeps_the_bytes_it_had(lifecycle_world, linked) -> None:
    """#7410 stays at user scope (#7498 tracks project scope): the install's scope picks
    the link rule, never where a source lies. A project whose .github and .claude are
    symbolic links is refused before any write, as before. A project whose apm_modules
    is a link, even into a dotfiles-linked APM_HOME, keeps the bytes the earlier rule
    wrote: install changes no byte and --frozen passes."""
    world = lifecycle_world
    if linked == "harness-folders":
        spec = _project_through(world, (".github", ".claude"))
        state = law_c.world_roots(world)
        before = law_c.capture(state)
        refused = driver.run(world, ("install", spec), scope="project")
        assert refused.returncode == 1, _said(refused)
        assert "Refusing deployment through a symlinked path component" in _said(refused)
        assert not law_c.unexempt(before, law_c.capture(state), result=refused), _said(refused)
        return

    into = None
    if linked == "apm-modules-in-apm-home":
        into = world.root / "dotfiles" / "apm"
        into.parent.mkdir()
        shutil.move(str(world.apm_home), into)
        world.apm_home.symlink_to(into, target_is_directory=True)
    spec = _project_through(world, ("apm_modules",), into)
    earlier = driver.run(world, ("install", spec), scope="project", preload=_EARLIER_LINK_ROOT)
    assert earlier.returncode == 0, _said(earlier)
    before = _project_state(world)
    skills = [rel for rel in before if rel.endswith(f"{_LINKED}/SKILL.md")]
    assert len(skills) == 2, sorted(before)
    guide = os.path.realpath(world.project / "apm_modules" / ORG / _LINKED / "docs" / "guide.md")
    for rel in skills:
        text = before[rel].decode("ascii")
        links = _LINKS.findall(text)
        assert len(links) == 2, links
        for link in links:
            assert os.path.exists(os.path.join((world.project / rel).parent, link)), link
        # The project rule, as before: the real source from the target as spelled.
        main_link = os.path.relpath(guide, (world.project / rel).parent)
        assert f"Read [the guide]({main_link})" in text, text

    # This release renders the same bytes afresh: deleted skills come back byte-equal,
    # with no rendered copy cached by the earlier run to reuse.
    for rel in skills:
        (world.project / rel).unlink()
    shutil.rmtree(Path(world.env["APM_CACHE_DIR"]) / "deploy_v1", ignore_errors=True)
    again = driver.run(world, ("install",), scope="project")
    assert again.returncode == 0, _said(again)
    assert _project_state(world) == before, _said(again)
    frozen = driver.run(world, ("install", "--frozen"), scope="project")
    assert frozen.returncode == 0, _said(frozen)
    assert _project_state(world) == before, _said(frozen)


def test_audit_agrees_with_an_install_through_a_linked_project_apm_modules(
    lifecycle_world,
) -> None:
    """I3 (#7506): right after a clean project install whose apm_modules is a symbolic
    link, apm audit --ci's drift check finds no drift in the skills whose links leave
    their folder. (Its AGENTS.md check refuses an apm_modules linked outside the
    project: #7508, closed as not planned.)"""
    world = lifecycle_world
    spec = _project_through(world, ("apm_modules",))
    installed = driver.run(world, ("install", spec), scope="project")
    assert installed.returncode == 0, _said(installed)

    audited = driver.run(world, ("audit", "--ci", "-f", "json", "--no-fail-fast"), scope="project")

    (drift,) = [c for c in json.loads(audited.stdout)["checks"] if c["name"] == "drift"]
    assert drift["passed"], f"audit --ci reported drift after a clean install: {drift}"


def _dotfiles_state_by_the_earlier_rule(world) -> tuple[str, Path]:
    """A dotfiles layout (~/.apm a symbolic link) installed by the link rule before #7410."""
    use_policy(world, "allow")
    spec = _publish_linked(world)
    dotfiles = world.root / "dotfiles" / "apm"
    dotfiles.parent.mkdir()
    shutil.move(str(world.apm_home), dotfiles)
    world.apm_home.symlink_to(dotfiles, target_is_directory=True)
    _user_policy_on(world)
    earlier = driver.run(
        world, ("install", spec, "--target", "copilot"), scope="user", preload=_EARLIER_LINK_ROOT
    )
    assert earlier.returncode == 0, _said(earlier)
    deployed = (world.home / _LINKED_SKILL).read_text(encoding="ascii")
    assert "dotfiles/apm/apm_modules/" in deployed, deployed
    return spec, dotfiles


def test_an_earlier_dotfiles_lock_is_kept_until_its_one_step(lifecycle_world) -> None:
    """#7410 dotfiles layout: a lock the earlier rule wrote records the physical
    ``dotfiles/...`` link; --frozen keeps it unchanged with one line naming one step,
    and that step run as printed rewrites the skill once to the logical ``.apm/...``
    link, after which --frozen, apm audit --ci and a second run all pass byte for byte."""
    world = lifecycle_world
    _dotfiles_state_by_the_earlier_rule(world)
    written = _user_state(world)

    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    said = _said(frozen)
    assert frozen.returncode == 0, said
    assert _user_state(world) == written, said
    (kept,) = _kept_lines(frozen)
    assert kept.startswith(f"{_LINKED_SKILL}: links written by an apm older than"), kept
    steps = re.findall(r"[Rr]un '(apm install -g --no-frozen)'", kept)
    assert len(steps) == 1, kept
    (step,) = steps
    rewritten = driver.run(world, tuple(step.split()[1:]), scope="user")
    assert rewritten.returncode == 0, _said(rewritten)
    deployed = (world.home / _LINKED_SKILL).read_text(encoding="ascii")
    assert "Read [the guide](../../../.apm/apm_modules/" in deployed, deployed
    settled = driver.run(world, ("install", "--frozen"), scope="user")
    assert settled.returncode == 0, _said(settled)
    assert not _kept_lines(settled), _said(settled)
    assert driver.run(world, ("audit", "--ci"), scope="apm-home").returncode == 0
    before = _user_state(world)
    again = driver.run(world, ("install", "--frozen"), scope="user")
    assert again.returncode == 0, _said(again)
    assert _user_state(world) == before, _said(again)
    _assert_links_reach(world, [world.home])


_KEPT_STEP = re.compile(r"[Rr]un '(apm install -g --no-frozen)'")


@pytest.mark.parametrize(
    "relinked",
    (
        "none",
        "agents-to-a-copy",
        "agents-and-apm-moved",
        "agents-and-apm-moved-inside-home",
        "agents-and-apm-moved-inside-home-then-agents-to-a-copy",
    ),
)
def test_a_relinked_home_agrees_on_an_earlier_lock_and_its_step_converges(
    lifecycle_world, relinked
) -> None:
    """#7410 single owner (A3 shape B, #7523): an older release installs into a plain
    HOME; then ~/.agents is replaced by a link to a byte-identical copy, or ~/.agents and
    ~/.apm both move into dotfiles behind links. --frozen, install and audit --ci agree
    on the file (one owner proves the earlier link spelling): --frozen keeps it with one
    line, audit passes, and the printed step, run as written, renders today's links even
    though the move left no trustworthy baseline. Then --frozen, audit and a rerun change
    nothing. A home nobody moved behaves as before: no line, no stale file. With the
    dotfiles inside HOME (A3's K0/T2a), Law A judges what the links reach by their HOME
    spelling."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world)
    earlier = driver.run(
        world, ("install", spec, "--target", "copilot"), scope="user", preload=_EARLIER_LINK_ROOT
    )
    assert earlier.returncode == 0, _said(earlier)
    if relinked == "agents-to-a-copy":
        copy = world.root / "dots-b" / "agents"
        shutil.copytree(world.home / ".agents", copy, symlinks=True)
        shutil.rmtree(world.home / ".agents")
        (world.home / ".agents").symlink_to(copy, target_is_directory=True)
    elif relinked.startswith("agents-and-apm-moved"):
        dots = world.home / "dots" if "inside-home" in relinked else world.root / "dotfiles"
        for name in (".agents", ".apm"):
            _link_away(world.home / name, dots / name.lstrip("."))
        if relinked.endswith("then-agents-to-a-copy"):
            copy = world.home / "dots-b" / "agents"
            shutil.copytree((world.home / ".agents").resolve(), copy, symlinks=True)
            (world.home / ".agents").unlink()
            (world.home / ".agents").symlink_to(copy, target_is_directory=True)
    written = _user_state(world)

    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert frozen.returncode == 0, _said(frozen)
    assert audited.returncode == 0, _said(audited)
    assert _user_state(world) == written, _said(frozen)
    kept = _kept_lines(frozen)
    stale = "rendered by an older apm" in _said(audited)
    if relinked == "none":
        assert not kept and not stale, (_said(frozen), _said(audited))
    else:
        assert len(kept) == 1 and stale, (_said(frozen), _said(audited))
        (step,) = _KEPT_STEP.findall(kept[0])
        stepped = driver.run(world, tuple(step.split()[1:]), scope="user")
        assert stepped.returncode == 0, _said(stepped)
        settled = driver.run(world, ("install", "--frozen"), scope="user")
        assert settled.returncode == 0, _said(settled)
        assert not _kept_lines(settled), _said(settled)
        clean = driver.run(world, ("audit", "--ci"), scope="apm-home")
        assert clean.returncode == 0, _said(clean)
        assert "rendered by an older apm" not in _said(clean), _said(clean)
    after = _user_state(world)
    rerun = driver.run(world, ("install",), scope="user")
    assert rerun.returncode == 0, _said(rerun)
    assert _user_state(world) == after, _said(rerun)
    _assert_links_reach(world, [world.home])


def test_a_refused_frozen_install_under_a_linked_apm_home_writes_nothing(lifecycle_world) -> None:
    """I7 (#7473): a refused --frozen under a linked ~/.apm changes no byte under HOME or
    the linked APM_HOME and prints no restore advice (refused here: an earlier dotfiles
    lock, the proof that keeps it switched off, a genuine post-deployment mismatch)."""
    world = lifecycle_world
    _, dotfiles = _dotfiles_state_by_the_earlier_rule(world)
    roots = {"home": world.home, "apm_home": dotfiles}
    before = law_c.capture(roots)

    frozen = driver.run(world, ("install", "--frozen"), scope="user", preload=_LINK_PROOF_OFF)

    said = _said(frozen)
    assert frozen.returncode == 1, said
    writes = law_c.writes(before, law_c.capture(roots))
    assert not law_c.unexempt(before, law_c.capture(roots), result=frozen), (
        f"the refusal changed {writes}"
    )
    assert "could not be restored" not in said and "Close programs" not in said, said
    assert "Deploy restore path" not in said, said


_AGENT = "---\nname: x\ndescription: A linked agent.\n---\n\nAct.\n"


@pytest.mark.parametrize("agents", ("absent", "linked", "skills-root-linked", "regular"))
def test_a_linked_apm_home_warns_about_no_agent_source(lifecycle_world, agents) -> None:
    """I9 (#7490): with ~/.apm a dotfiles link, installing a package with no agents
    prints no symlinked-agent-source warning; the link at ~/.apm is the user's APM home.
    A real link at ~/.apm/agents still warns once, truthfully, and deploys nothing."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world)
    dotfiles = world.root / "dotfiles" / "apm"
    dotfiles.parent.mkdir()
    shutil.move(str(world.apm_home), dotfiles)
    world.apm_home.symlink_to(dotfiles, target_is_directory=True)
    if agents == "skills-root-linked":  # #7523: ~/.agents in dotfiles too
        driver.seed_world_homes(world)
        skills_root = world.root / "dotfiles" / "agents"
        if (world.home / ".agents").exists():
            shutil.move(str(world.home / ".agents"), skills_root)
        else:
            skills_root.mkdir()
        (world.home / ".agents").symlink_to(skills_root, target_is_directory=True)
    if agents == "regular":  # a real agents folder below the linked ~/.apm is named (I7)
        (dotfiles / "agents").mkdir()
        (dotfiles / "agents" / "x.agent.md").write_text(_AGENT, encoding="ascii")
    if agents == "linked":
        elsewhere = world.root / "agents-elsewhere"
        elsewhere.mkdir()
        (elsewhere / "x.agent.md").write_text(_AGENT, encoding="ascii")
        (dotfiles / "agents").symlink_to(elsewhere, target_is_directory=True)

    installed = driver.run(world, ("install", spec, "--target", "copilot"), scope="user")

    said = _said(installed)
    assert installed.returncode == 0, said
    warned = said.count("Skipped symlinked agent source: .apm/agents.")
    assert warned == (1 if agents in ("linked", "regular") else 0), (
        f"install -g warned about a symlinked agent source {warned} time(s): {said}"
    )
    assert "Skipped symlinked agent source" not in said.replace(
        "Skipped symlinked agent source: .apm/agents.", ""
    ), said
    assert (world.apm_home / "agents").is_symlink() is (agents == "linked")
    deployed = [p for p in world.home.rglob("x.agent.md") if dotfiles not in p.parents]
    outside = [p for p in deployed if ".apm" not in p.relative_to(world.home).parts]
    assert not outside, deployed  # a source behind the alias is named above, never dropped silently


def test_linked_homes_moved_after_install_warn_about_no_agent_source(lifecycle_world) -> None:
    """I9 (#7523, #7490): the user's own linked ~/.apm is no symlinked agent source."""
    world = lifecycle_world
    _homes_linked_after_install(world)
    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    output = frozen.stdout + frozen.stderr
    assert "Skipped symlinked agent source" not in output, (
        f"install -g warned about a symlinked agent source: {_said(frozen)}"
    )


def _external_harness_root(world, root: str) -> Path:
    """Move a harness root into dotfiles outside HOME; return the skill file deployed there.

    ``claude-linked``: ~/.claude a dotfiles link with CLAUDE_CONFIG_DIR explicitly set to
    ~/.claude, as the world sets it (builder.py); the set variable makes the target an
    external root, so its replay needs the frame (#7481);
    ``claude-linked-in-home``: the same link into ~/dotfiles, inside HOME;
    ``claude-config-dir``: CLAUDE_CONFIG_DIR names the dotfiles folder itself;
    ``agents-linked``: ~/.agents a link, a root inside the user deploy root (control)."""
    driver.seed_world_homes(world)
    name, target = (".agents", "copilot") if root == "agents-linked" else (".claude", "claude")
    dotfiles = world.home if root == "claude-linked-in-home" else world.root
    real = dotfiles / "dotfiles" / name.lstrip(".")
    real.parent.mkdir(exist_ok=True)
    if (world.home / name).exists():
        shutil.move(str(world.home / name), real)
    else:
        real.mkdir()
    if root == "claude-config-dir":
        world.env["CLAUDE_CONFIG_DIR"] = str(real)
    else:
        (world.home / name).symlink_to(real, target_is_directory=True)
    manifest = world.apm_home / "apm.yml"
    manifest.write_text(f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii")
    return real / "skills" / _LINKED / "SKILL.md"


def _with_harness(world, skill: Path) -> dict[str, Path]:
    """Law C's world roots plus the real harness folder behind the link (or the
    CLAUDE_CONFIG_DIR folder): a snapshot of HOME does not follow a linked root."""
    roots = law_c.world_roots(world)
    roots["harness"] = skill.parents[2]
    return roots


_EXTERNAL_ROOTS = ("claude-linked", "claude-linked-in-home", "claude-config-dir", "agents-linked")


@pytest.mark.parametrize("root", _EXTERNAL_ROOTS)
def test_audit_agrees_with_an_install_through_a_linked_harness_root(lifecycle_world, root) -> None:
    """I3 (#7481): right after a clean install through a harness root in dotfiles
    (a linked ~/.claude, CLAUDE_CONFIG_DIR naming the folder, a linked ~/.agents),
    apm audit --ci finds no drift in the skill whose links leave its folder and writes
    nothing; a real edit to that skill is still reported."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world)
    skill = _external_harness_root(world, root)
    installed = driver.run(world, ("install", spec), scope="user")
    assert installed.returncode == 0, _said(installed)
    assert skill.is_file(), _said(installed)
    roots = _with_harness(world, skill)
    before = law_c.capture(roots)

    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")

    assert audited.returncode == 0, (
        f"audit --ci reported drift after a clean install: {_said(audited)}"
    )
    assert law_c.capture(roots) == before, _said(audited)
    skill.write_text(skill.read_text(encoding="ascii") + "My own note.\n", encoding="ascii")
    edited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert edited.returncode == 1, _said(edited)
    assert f"skills/{_LINKED}/SKILL.md" in _said(edited), _said(edited)


@pytest.mark.parametrize("root", ("claude-linked", "claude-config-dir"))
def test_an_earlier_lock_in_an_external_harness_root_converges(lifecycle_world, root) -> None:
    """Upgrade (#7481): a user lock the earlier link rule wrote into a dotfiles harness
    root. --frozen and apm audit --ci agree on it (I3) and write nothing; a plain
    install converges it, after which --frozen and audit pass and a rerun is a byte
    no-op."""
    world = lifecycle_world
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_linked(world)
    skill = _external_harness_root(world, root)
    earlier = driver.run(world, ("install", spec), scope="user", preload=_EARLIER_LINK_ROOT)
    assert earlier.returncode == 0, _said(earlier)
    assert skill.is_file(), _said(earlier)
    roots = _with_harness(world, skill)
    before = law_c.capture(roots)

    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")

    assert frozen.returncode in (0, 1) and frozen.returncode == audited.returncode, (
        _said(frozen),
        _said(audited),
    )
    assert not law_c.unexempt(before, law_c.capture(roots), result=frozen), _said(frozen)
    plain = driver.run(world, ("install",), scope="user")
    assert plain.returncode == 0, _said(plain)
    assert driver.run(world, ("install", "--frozen"), scope="user").returncode == 0
    assert driver.run(world, ("audit", "--ci"), scope="apm-home").returncode == 0
    converged = law_c.capture(roots)
    again = driver.run(world, ("install",), scope="user")
    assert again.returncode == 0, _said(again)
    assert not law_c.unexempt(converged, law_c.capture(roots), result=again), _said(again)


# -- deployed states -------------------------------------------------------------------

_USER_SKILL = "---\nname: p-skill\ndescription: The user's own p-skill.\n---\n\nMine.\n"


@pytest.mark.parametrize("deployed", ("edited", "present-provenance-unknown", "unowned"))
def test_install_keeps_the_users_skill_under_home(lifecycle_world, deployed) -> None:
    scenario = _user(lifecycle_world, "p-skill")
    text = _USER_SKILL
    if deployed == "unowned":
        scenario.user_write(_SKILL, text)
        line = "install --dry-run p-skill"
    else:
        scenario.run("install p-skill")
        text = (lifecycle_world.home / _SKILL).read_text(encoding="ascii")
        if deployed == "edited":
            text += "\nMy own note.\n"
        scenario.user_write(_SKILL, text)
        if deployed == "present-provenance-unknown":
            scenario.lock_path.unlink()
            scenario.model = scenario.model.with_lock("absent")
        line = "install"
    step = scenario.run(line, credit=[{**_USER, "DEPLOYED": deployed}], keep={"home": (_SKILL,)})
    assert step.result.returncode == 0, step.output
    assert (lifecycle_world.home / _SKILL).read_text(encoding="ascii") == text
    scenario.finish()


CREDITS = credits(
    __file__,
    {
        **{
            f"test_a_first_install_from_each_source_deploys_under_home[{src}]": [
                _source_credit(src)
            ]
            for src in _SOURCE_ROWS
        },
        **{
            f"test_install_mcp_configures_a_user_scope_server[{src}]": [
                {**_FIRST, "OP": "mcp-install", "SRC": src, "PRIM": "mcp"}
            ]
            for src in _MCP_LINES
        },
        "test_approved_executables_deploy_under_home": [
            {**_FIRST, "OP": "install", "PRIM": p, "GATE": "allowed"} for p in _EXEC_PRIMS
        ],
        "test_an_approved_canvas_deploys_under_home": [
            {**_FIRST, "OP": "install", "PRIM": "canvas", "GATE": "allowed"}
        ],
        "test_a_plugin_bin_deploys_under_home_once_trusted": [
            {**_FIRST, "OP": "install", "PRIM": "bin", "GATE": "allowed", "SRC": "git"}
        ],
        "test_a_trusted_plugin_bin_holds_across_lock_policy_and_network_states": list(
            _BIN_STATES.values()
        ),
        **{
            f"test_a_target_change_at_user_scope_redeploys_under_home[{change}]": [
                {**_USER, "TGT": change, "PRIM": "skill"}
            ]
            for change in _TARGETS
        },
        **{
            f"test_a_target_change_keeps_a_plugin_bin_only_while_claude_is_declared[{change}]": [
                _bin_credit(change)
            ]
            for change in _CHANGED
        },
        **{
            f"test_install_modifiers_at_user_scope[{row}]": [{**_USER, **factors}]
            for row, (_line, factors, _says) in _MODIFIER_LINES.items()
        },
        "test_a_dry_run_at_user_scope_writes_nothing": [{**_USER, "DRYRUN": "on"}],
        "test_a_converged_user_scope_install_works_offline": [
            {**_USER, "NET": "offline", "DEPLOYED": "clean"}
        ],
        **{
            f"test_install_keeps_the_users_skill_under_home[{deployed}]": [
                {**_USER, "DEPLOYED": deployed}
            ]
            for deployed in ("edited", "present-provenance-unknown", "unowned")
        },
    },
)
