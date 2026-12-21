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
from pathlib import Path

import pytest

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
from tests.lifecycle.world.services import ORG, REGISTRY_SERVER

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


_MOVED_REMEDY = re.compile(
    r"(?:(?:Remove|remove) extraKnownMarketplaces\.(\S+) and every enabledPlugins key ending in"
    r" @\S+ from (.+?), )?(?:(?:Delete|delete) (.+?), )?[Mm]ove (\S+) aside to (\S+)"
    r" \(its pins re-resolve\), then run '(apm [^']+)'"
)


def _home_path(home: Path, shown: str) -> Path:
    return Path(shown.replace("~", str(home), 1))


def _run_cleanup(home: Path, old: str, files: str, paths: str) -> None:
    """The remedy's printed first steps, as written: drop the named settings keys from
    the named files, then delete the named paths."""
    for shown in filter(None, files.split(" and ")):
        settings = _home_path(home, shown)
        document = json.loads(settings.read_text(encoding="utf-8"))
        document.get("extraKnownMarketplaces", {}).pop(old, None)
        enabled = document.get("enabledPlugins", {})
        for key in [key for key in enabled if key.endswith(f"@{old}")]:
            del enabled[key]
        settings.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    for shown in filter(None, paths.split(" and ")):
        path = _home_path(home, shown)
        shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()


@pytest.mark.parametrize("settings", ("left-behind", "carried", "whole-home"))
def test_a_user_lock_with_a_claude_plugin_names_a_remedy_under_another_home(
    lifecycle_world, settings: str
) -> None:
    """#7408: a user-scope lock holding a Claude native plugin, carried to another HOME
    and APM_HOME (dotfiles), is refused by install and by --frozen alike: nothing is
    written, and both print one remedy that, run as printed, lets --frozen pass there.
    Old settings entries are named only when the carried settings still declare them.
    On the machine that wrote it the same lock still verifies byte for byte."""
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
        ((named, files, paths, lockfile, kept, command),) = remedies
        assert bool(named) == (settings != "left-behind"), remedies
        assert bool(paths) == (settings == "whole-home"), remedies
        _run_cleanup(other, named, files, paths)
        lock = _home_path(other, lockfile)
        aside = _home_path(other, kept)
        lock.rename(aside)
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


_LINKED = "p-linked"
_LINKED_SKILL = f".agents/skills/{_LINKED}/SKILL.md"


def _publish_linked(world) -> str:
    """A package whose skill links to a document outside its skill folder (#7410)."""
    source = world.root / _LINKED
    skill = source / ".apm" / "skills" / _LINKED / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        f"---\nname: {_LINKED}\ndescription: Links out.\n---\n\n"
        "Read [the guide](../../../docs/guide.md) first.\n",
        encoding="ascii",
    )
    (source / "docs").mkdir()
    (source / "docs" / "guide.md").write_text("# Guide\n", encoding="ascii")
    (source / "apm.yml").write_text(f"name: {_LINKED}\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/{_LINKED}", source)
    return f"{ORG}/{_LINKED}#v1.0.0"


def _user_state(world) -> dict[str, bytes]:
    return {rel: (world.home / rel).read_bytes() for rel in (".apm/apm.lock.yaml", _LINKED_SKILL)}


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
    if form in ("junction-home", "short-name-home") and os.name != "nt":
        pytest.skip("a Windows spelling of HOME")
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
    "form", ("home-link", "ancestor-link", "system-link", "junction-home", "short-name-home")
)
def test_a_home_reached_through_a_link_writes_the_same_bytes(lifecycle_world, form, first) -> None:
    """#7410: the same user-scope install writes one canonical link, and so the same
    lockfile and deployed skill, whichever spelling of HOME it runs under; a rerun
    through the other spelling changes no byte, and --frozen passes under both."""
    world = lifecycle_world
    use_policy(world, "allow")
    spec = _publish_linked(world)
    linked = _spelling(world, form)
    spellings = [linked, world.home] if first == "link-first" else [world.home, linked]

    with _home(world, spellings[0]):
        installed = driver.run(world, ("install", spec, "--target", "copilot"), scope="user")
    assert installed.returncode == 0, _said(installed)
    deployed = (world.home / _LINKED_SKILL).read_text(encoding="ascii")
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


# The link root rule before #7410: the resolved install root also projected link text.
_EARLIER_LINK_ROOT = (
    "import copy, apm_cli.integration.base_integrator as o\n"
    "def _earlier(info):\n"
    "    info = copy.copy(info)\n"
    "    info.install_path = info.install_path.resolve()\n"
    "    return info\n"
    "o.BaseIntegrator.canonical_root_copy = staticmethod(_earlier)\n"
)


def test_a_lock_a_linked_home_wrote_before_the_fix_names_one_step_to_rewrite_it(
    lifecycle_world,
) -> None:
    """#7410: a user lock written through a linked HOME by the earlier rule records the
    detour link. --frozen refuses it and writes nothing, apm audit --ci fails with the
    same remediation, and the one printed step, run as written, rewrites it once."""
    world = lifecycle_world
    use_policy(world, "allow")
    spec = _publish_linked(world)
    alias = _spelling(world, "home-link")
    with _home(world, alias):
        earlier = driver.run(
            world,
            ("install", spec, "--target", "copilot"),
            scope="user",
            preload=_EARLIER_LINK_ROOT,
        )
    assert earlier.returncode == 0, _said(earlier)
    assert "](../../../../home/.apm/" in (world.home / _LINKED_SKILL).read_text(encoding="ascii")

    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    with _home(world, alias):
        frozen = driver.run(world, ("install", "--frozen"), scope="user")
        audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    said = _said(frozen)
    assert frozen.returncode == 1, said
    assert not law_c.unexempt(before, law_c.capture(roots), result=frozen), said
    listed = re.findall(r"^  - (\S+): expected sha256:", frozen.stdout + frozen.stderr, re.M)
    assert listed == [_LINKED_SKILL], said
    (tip,) = re.findall(r"move the listed files aside, then run '(apm [^']+)'", said)
    # audit --ci fails the same state, naming the same file and the same step (I3).
    reported = _said(audited)
    assert audited.returncode == 1, reported
    assert f"- {_LINKED_SKILL} [lifecycle/{_LINKED}]" in reported, reported
    assert re.search(r"Move the edited files aside, then run 'apm install( -g)?'", reported), (
        reported
    )

    for rel in listed:
        (world.home / rel).rename(world.home / f"{rel}.aside")
    with _home(world, alias):
        rewritten = driver.run(world, tuple(tip.split()[1:]), scope="user")
        assert rewritten.returncode == 0, _said(rewritten)
        settled = driver.run(world, ("install", "--frozen"), scope="user")
        assert settled.returncode == 0, _said(settled)
        after = law_c.capture(roots)
        again = driver.run(world, ("install", "--frozen"), scope="user")
        assert again.returncode == 0, _said(again)
        assert not law_c.unexempt(after, law_c.capture(roots), result=again), _said(again)
    assert "Read [the guide](../../../.apm/apm_modules/" in (world.home / _LINKED_SKILL).read_text(
        encoding="ascii"
    )
    assert driver.run(world, ("install", "--frozen"), scope="user").returncode == 0
    assert driver.run(world, ("audit", "--ci"), scope="apm-home").returncode == 0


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
