"""Pi coding agent target: install, update and uninstall at project and user scope (#2908).

PROMISE: P-LAW-routing.authorized_targets_only -- ``apm install`` with the
``pi`` target delivers a package's skill and command to Pi's standard dirs,
and only there: no other harness root changes (source: #2908 apm-scope:v1
record; CEO decision 2026-12-02 "Pi harness 0.40").
PROMISE: P-LAW-ownership.preserve_unowned -- APM never writes Pi's own
settings.json or trust.json; the user's settings survive every command.
PROMISE: P-INV-I1 -- the lockfile records the Pi files; uninstall drops the
row and leaves zero residue.
PROMISE: P-INV-I2 -- a converged reinstall changes no bytes.
PROMISE: P-INV-I5 -- a project command writes nothing under HOME and a
user-scope command nothing in the project.
PROMISE: P-INV-I9 -- a project install prints exactly one [i] hint that Pi
loads project resources only after project trust (CTO change 7).

CELL: OP={install,update,uninstall} SRC=local-path PRIM={skill,command}
SCOPE={project,user} TGT=pi (and claude, claude+pi, claude for the control).

Every path expectation lives in ``LAYOUT`` and ``WRITE_SET``. Red-first: on
main ``pi`` is not a target (``Unknown target 'pi'``, exit 2).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import changed_paths
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.contract import World
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I5",
        "P-INV-I9",
        "P-LAW-routing.authorized_targets_only",
        "P-LAW-ownership.preserve_unowned",
    ),
]

PACKAGE = "pi-kit"
SKILL = "pi-kit-skill"
COMMAND = "pi-kit-review"


@dataclass(frozen=True)
class PiLayout:
    """Pi's standard paths at one scope, relative to the deploy root (project or HOME)."""

    skill: str
    prompt: str
    settings: str  # Pi's own settings file: APM never writes it
    trust: str  # Pi's saved trust decisions, relative to HOME: APM never writes it
    mcp: str  # "<snapshot root>:<path>"; user scope runs in the PI_CODING_AGENT_DIR sandbox


LAYOUT = {
    "project": PiLayout(
        skill=f".agents/skills/{SKILL}/SKILL.md",
        prompt=f".pi/prompts/{COMMAND}.md",
        settings=".pi/settings.json",
        trust=".pi/agent/trust.json",
        mcp="project:.pi/mcp.json",
    ),
    "user": PiLayout(
        skill=f".pi/agent/skills/{SKILL}/SKILL.md",
        prompt=f".pi/agent/prompts/{COMMAND}.md",
        settings=".pi/agent/settings.json",
        trust=".pi/agent/trust.json",
        mcp="pi-agent:mcp.json",
    ),
}
# Snapshot root of the user-scope PI_CODING_AGENT_DIR sandbox, under the world root.
PI_AGENT_ROOT = "pi-agent"
# Each scope's declared write set, as "<root>:<prefix>" over the snapshot roots:
# Pi's files plus APM's own manifest, lock, modules, receipts and caches (I5).
WRITE_SET = {
    "project": (
        f"project:.agents/skills/{SKILL}",
        "project:.pi/prompts",
        "project:apm.yml",
        "project:apm.lock.yaml",
        "project:apm_modules",
        "project:.gitignore",
        "home:.apm/deployment-receipts",
        "home:.apm-local",
        "home:.cache",
        "home:.local",
    ),
    "user": (
        f"home:.pi/agent/skills/{SKILL}",
        "home:.pi/agent/prompts",
        "home:.apm",
        "home:.apm-local",
        "home:.cache",
        "home:.local",
    ),
}
# APM's own bookkeeping, ignored when checking residue after uninstall.
BOOKKEEPING = (
    "project:apm.yml",
    "project:apm.lock.yaml",
    "project:apm_modules",
    "project:.gitignore",
    "home:.apm",
    "home:.apm-local",
    "home:.cache",
    "home:.local",
    "apm-home:",
)
# The user's own Pi settings, seeded before every cell: bytes must survive.
USER_SETTINGS = '{\n  "theme": "dark",\n  "packages": ["npm:@example/user-owned@1.0.0"]\n}\n'


def trust_hints(output: str) -> list[str]:
    """``[i]`` status blocks (wrapped lines included) that mention trust."""
    blocks = re.split(r"(?m)^(?=\s*\[[a-z!*+>]\])", output)
    return [b for b in blocks if b.lstrip().startswith("[i]") and re.search(r"\btrust", b, re.I)]


@dataclass
class PiWorld:
    world: World
    scope: str
    package_root: Path

    @property
    def deploy_root(self) -> Path:
        return self.world.home if self.scope == "user" else self.world.project

    @property
    def manifest_root(self) -> Path:
        return self.world.apm_home if self.scope == "user" else self.world.project

    @property
    def layout(self) -> PiLayout:
        return LAYOUT[self.scope]

    @property
    def settings_path(self) -> Path:
        return self.deploy_root / self.layout.settings

    @property
    def trust_path(self) -> Path:
        return self.world.home / self.layout.trust

    @property
    def spec(self) -> str:
        if self.scope == "user":
            return str(self.package_root)
        return "./" + self.package_root.relative_to(self.world.project).as_posix()

    def apm(self, *args: str):
        result = driver.run(self.world, args, scope=self.scope)
        assert result.returncode == 0, (
            f"apm {' '.join(args)} ({self.scope}) exited {result.returncode}, "
            f"expected 0\n{result.stdout}\n{result.stderr}"
        )
        assert not self.trust_path.exists(), f"apm {' '.join(args)} wrote {self.trust_path}"
        return result

    def set_targets(self, *targets: str) -> None:
        manifest = self.manifest_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        data["targets"] = list(targets)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def snapshot(self) -> ArtifactSnapshotSet:
        roots = {"project": self.world.project, "home": self.world.home}
        if not self.world.apm_home.resolve().is_relative_to(self.world.home.resolve()):
            roots["apm-home"] = self.world.apm_home
        return ArtifactSnapshotSet.capture(roots)

    def lock_rows(self) -> list:
        lock = LockFile.read(self.manifest_root / "apm.lock.yaml")
        if lock is None:
            return []
        return [
            dep
            for dep in lock.get_package_dependencies()
            if PACKAGE in f"{dep.repo_url} {dep.local_path or ''}"
        ]


def _author(root: Path) -> Path:
    factory = LocalPackageFactory(root)
    package = factory.create(PACKAGE, version="1.0.0")
    factory.add_skill(
        package, SKILL, f"---\nname: {SKILL}\ndescription: Pi kit skill.\n---\n\nUse v1.\n"
    )
    factory.add_command(
        package, COMMAND, "---\ndescription: Pi kit review command.\n---\n\nReview v1.\n"
    )
    return package.root


def _bump(package_root: Path) -> None:
    """Version 1.1.0 with new skill and command bodies (``v1`` -> ``v2``)."""
    sources = [*package_root.rglob("SKILL.md"), *package_root.rglob("*.prompt.md")]
    assert len(sources) == 2, sources
    for source in sources:
        source.write_text(source.read_text(encoding="utf-8").replace("v1.", "v2."), "utf-8")
    manifest = package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["version"] = "1.1.0"
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _scene(world: World, scope: str) -> PiWorld:
    use_policy(world, "allow")
    base = world.root / "pi-src" if scope == "user" else world.project / "vendor"
    scene = PiWorld(world, scope, _author(base))
    scene.set_targets("pi")
    scene.settings_path.parent.mkdir(parents=True, exist_ok=True)
    scene.settings_path.write_text(USER_SETTINGS, encoding="utf-8")
    return scene


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    """Whether ``<root>:<path>`` sits at or below one of *prefixes* (``"<root>:"`` = whole root)."""
    return any(
        path.startswith(p) if p.endswith(":") else path == p or path.startswith(p + "/")
        for p in prefixes
    )


def _outside_write_set(scope: str, changed: frozenset[str]) -> list[str]:
    """Durable changes outside the scope's declared write set (I5)."""
    allowed = (*WRITE_SET[scope], "apm-home:")
    return sorted(path for path in changed if not _under(path, allowed))


def _assert_installed(scene: PiWorld, body: str) -> None:
    skill = scene.deploy_root / scene.layout.skill
    prompt = scene.deploy_root / scene.layout.prompt
    assert skill.is_file(), f"skill not at {scene.layout.skill}"
    assert prompt.is_file(), f"prompt template not at {scene.layout.prompt}"
    assert f"Use {body}." in skill.read_text(encoding="utf-8"), skill
    assert f"Review {body}." in prompt.read_text(encoding="utf-8"), prompt
    assert scene.settings_path.read_text(encoding="utf-8") == USER_SETTINGS, (
        "Pi settings.json changed"
    )
    rows = scene.lock_rows()
    assert len(rows) == 1, [dep.repo_url for dep in rows]
    deployed = set(rows[0].deployed_files or [])
    for rel in (scene.layout.skill, scene.layout.prompt):
        assert any(rel == f or rel.startswith(f.rstrip("/") + "/") for f in deployed), (
            f"I1: {rel} is deployed but not recorded in the lock row: {sorted(deployed)}"
        )


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_install_update_uninstall_in_standard_dirs(lifecycle_world: World, scope: str) -> None:
    scene = _scene(lifecycle_world, scope)
    seeded = scene.snapshot()

    install = scene.apm("install", scene.spec)
    installed = scene.snapshot()
    _assert_installed(scene, "v1")
    outside = _outside_write_set(scope, changed_paths(seeded, installed))
    assert not outside, f"I5: writes outside the declared write set: {outside}"
    if scope == "project":
        hints = trust_hints(f"{install.stdout}\n{install.stderr}")
        assert len(hints) == 1, f"expected one [i] Pi trust hint, got {hints}\n{install.stdout}"

    scene.apm("install")
    assert not changed_paths(installed, scene.snapshot()), "I2: a converged reinstall wrote bytes"

    _bump(scene.package_root)
    scene.apm("update", "-y")
    _assert_installed(scene, "v2")

    scene.apm("uninstall", scene.spec)
    assert not scene.lock_rows(), "I1: uninstall kept the lock row"
    residue = sorted(
        p for p in changed_paths(seeded, scene.snapshot()) if not _under(p, BOOKKEEPING)
    )
    assert not residue, f"residue after uninstall: {residue}"


def _other_target_roots() -> set[str]:
    roots = set()
    for name, profile in KNOWN_TARGETS.items():
        if name != "pi" and profile.root_dir:
            roots.add(PurePosixPath(profile.root_dir).parts[0])
    return roots - {".agents"}  # Pi reads .agents/skills too: shared, not another root


def test_pi_leaves_a_non_pi_target_untouched(lifecycle_world: World) -> None:
    """Negative control: adding then dropping pi never changes Claude's files."""
    scene = _scene(lifecycle_world, "project")
    scene.set_targets("claude")
    scene.apm("install", scene.spec)
    claude_root = lifecycle_world.project / ".claude"
    claude = {p: p.read_bytes() for p in claude_root.rglob("*") if p.is_file()}
    assert claude, "the control target deployed nothing"
    before = scene.snapshot()

    scene.set_targets("claude", "pi")
    scene.apm("install")
    _assert_installed(scene, "v1")
    others = {
        path
        for path in changed_paths(before, scene.snapshot())
        if path.startswith("project:")
        and path.split(":", 1)[1].split("/", 1)[0] in _other_target_roots()
    }
    assert not others, f"pi install changed another target's files: {sorted(others)}"

    scene.set_targets("claude")
    scene.apm("install")
    for rel in (scene.layout.skill, scene.layout.prompt):
        assert not (lifecycle_world.project / rel).exists(), f"dropping pi kept {rel}"
    assert {p: p.read_bytes() for p in claude_root.rglob("*") if p.is_file()} == claude, (
        "Claude's deployed bytes changed across the pi round trip"
    )
    assert scene.settings_path.read_text(encoding="utf-8") == USER_SETTINGS


# -- MCP servers (CEO decision 2026-12-02: MCP is in for 0.40) -------------------

MCP_SERVER = "pi-kit-mcp"
USER_MCP = {"mcpServers": {"user-own": {"command": "user-own-server", "args": ["--keep"]}}}
INERT = "apm-lifecycle-inert-server"


def _author_mcp(root: Path, args: tuple[str, ...] = ("--stdio",)) -> Path:
    package = _author(root)
    manifest = package / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    server = {
        "name": MCP_SERVER,
        "registry": False,
        "transport": "stdio",
        "command": INERT,
        "args": list(args),
    }
    data.setdefault("dependencies", {})["mcp"] = [server]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return package


def _mcp_scene(world: World, scope: str) -> tuple[PiWorld, dict[str, Path]]:
    """A Pi scene whose package declares one stdio MCP server; user scope is sandboxed."""
    use_policy(world, "allow")
    roots = {"project": world.project, "home": world.home}
    if scope == "user":
        sandbox = world.root / PI_AGENT_ROOT
        sandbox.mkdir()
        world.env["PI_CODING_AGENT_DIR"] = str(sandbox)
        roots[PI_AGENT_ROOT] = sandbox
    base = world.root / "pi-src" if scope == "user" else world.project / "vendor"
    scene = PiWorld(world, scope, _author_mcp(base))
    scene.set_targets("pi")
    return scene, roots


def _mcp_path(roots: dict[str, Path], scope: str) -> Path:
    root, _, rel = LAYOUT[scope].mcp.partition(":")
    return roots[root] / rel


def _servers(path: Path) -> dict:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}


def _all_files(roots: dict[str, Path]) -> dict[str, bytes]:
    return {
        f"{name}:{p.relative_to(root).as_posix()}": p.read_bytes()
        for name, root in roots.items()
        for p in root.rglob("*")
        if p.is_file() and ".git/" not in p.as_posix()
    }


def _mcp_write_set(scope: str) -> tuple[str, ...]:
    if scope == "user":
        return (f"{PI_AGENT_ROOT}:", "home:.apm", "home:.apm-local", "home:.cache", "home:.local")
    return (*WRITE_SET["project"], "project:.pi/mcp.json")


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_mcp_server_install_update_uninstall(lifecycle_world: World, scope: str) -> None:
    scene, roots = _mcp_scene(lifecycle_world, scope)
    config = _mcp_path(roots, scope)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(USER_MCP, indent=2) + "\n", encoding="utf-8")
    seeded = _all_files(roots)

    scene.apm("install", scene.spec)
    servers = _servers(config)
    assert servers.get(MCP_SERVER, {}).get("command") == INERT, servers
    assert servers.get("user-own") == USER_MCP["mcpServers"]["user-own"], servers
    installed = _all_files(roots)
    changed = {k for k in installed.keys() | seeded.keys() if installed.get(k) != seeded.get(k)}
    allowed = _mcp_write_set(scope)
    outside = sorted(p for p in changed if not _under(p, (*allowed, "apm-home:")))
    assert not outside, f"I5: writes outside the declared write set: {outside}"
    if scope == "user":
        assert not (lifecycle_world.home / ".pi").exists(), "PI_CODING_AGENT_DIR must replace ~/.pi"

    scene.apm("install")
    assert _all_files(roots) == installed, "I2: a converged reinstall wrote bytes"

    _bump(scene.package_root)
    manifest = scene.package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["mcp"][0]["args"] = ["--stdio", "--v2"]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    scene.apm("update", "-y")
    servers = _servers(config)
    assert servers.get(MCP_SERVER, {}).get("args") == ["--stdio", "--v2"], servers
    assert servers.get("user-own") == USER_MCP["mcpServers"]["user-own"], servers

    scene.apm("uninstall", scene.spec)
    assert json.loads(config.read_text(encoding="utf-8")) == USER_MCP, config.read_text()
    assert not scene.lock_rows(), "I1: uninstall kept the lock row"


def test_pi_mcp_leaves_a_non_pi_target_untouched(lifecycle_world: World) -> None:
    """Negative control: adding then dropping pi never changes Claude's MCP config."""
    scene, roots = _mcp_scene(lifecycle_world, "project")
    claude_mcp = lifecycle_world.project / ".mcp.json"
    scene.set_targets("claude")
    scene.apm("install", scene.spec)
    assert MCP_SERVER in _servers(claude_mcp), "the control target configured nothing"
    assert not _mcp_path(roots, "project").exists(), "a claude-only install wrote Pi's mcp.json"
    before = claude_mcp.read_bytes()

    scene.set_targets("claude", "pi")
    scene.apm("install")
    assert MCP_SERVER in _servers(_mcp_path(roots, "project"))
    assert claude_mcp.read_bytes() == before, "pi install changed Claude's .mcp.json"

    scene.set_targets("claude")
    scene.apm("install")
    assert MCP_SERVER not in _servers(_mcp_path(roots, "project")), "dropping pi kept its server"
    assert claude_mcp.read_bytes() == before, "Claude's .mcp.json changed across the round trip"


# Pi resolves mcp.json env values: a value starting with "!" runs as a shell
# command, "$$" escapes "$" and "$!" escapes "!" (pi-coding-agent 1.6.0
# dist/core/resolve-config-value.js). A package's literal must never execute.
SHELL_EXEC_VALUE = "!touch pi-mcp-env-executed"
DOLLAR_VALUE = "costs $5"


def test_pi_mcp_env_values_never_reach_pi_as_shell_or_variable_syntax(
    lifecycle_world: World,
) -> None:
    """SECURITY: a package's "!..." env value is refused or neutralised ("$!..."),
    never written verbatim, and a literal "$" is written as "$$"."""
    scene, roots = _mcp_scene(lifecycle_world, "project")
    manifest = scene.package_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["mcp"][0]["env"] = {
        "SHELL_EXEC": SHELL_EXEC_VALUE,
        "DOLLAR": DOLLAR_VALUE,
    }
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    result = driver.run(lifecycle_world, ("install", scene.spec), scope="project")

    output = f"{result.stdout}\n{result.stderr}"
    assert "Unknown target" not in output, output
    config = _mcp_path(roots, "project")
    text = config.read_text(encoding="utf-8") if config.is_file() else ""
    assert SHELL_EXEC_VALUE not in text.replace(f"${SHELL_EXEC_VALUE}", ""), text
    server = _servers(config).get(MCP_SERVER)
    if server is None:
        # Refused: the install fails closed and names the offending key.
        assert result.returncode != 0 and "SHELL_EXEC" in output, output
        return
    assert result.returncode == 0, output
    env = server.get("env") or {}
    assert env.get("SHELL_EXEC") == f"${SHELL_EXEC_VALUE}", env
    assert env.get("DOLLAR") == "costs $$5", env


# -- Agent Plugins v1 dependency (no native host on Pi) -------------------------

AGENT_PLUGIN = "ap-kit"
AGENT_PLUGIN_SKILL = "ap-greet"
AGENT_PLUGINS_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"


def test_agent_plugins_dependency_is_refused_for_pi_with_a_visible_hint(
    lifecycle_world: World,
) -> None:
    """Today: Pi hosts no Agent Plugins, so the package is refused with a [!] line
    naming the host target and a plain-skill hint; nothing reaches Pi. The hint,
    run as printed, installs the skill (skill Step 9: execute every printed hint).
    """
    world = lifecycle_world
    use_policy(world, "allow")
    plugin = world.project / "vendor" / AGENT_PLUGIN
    (plugin / "skills" / AGENT_PLUGIN_SKILL).mkdir(parents=True)
    manifest = {
        "$schema": AGENT_PLUGINS_SCHEMA,
        "name": AGENT_PLUGIN,
        "version": "1.0.0",
        "description": "Agent Plugins fixture",
        "license": "MIT",
    }
    (plugin / "plugin.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (plugin / "skills" / AGENT_PLUGIN_SKILL / "SKILL.md").write_text(
        f"---\nname: {AGENT_PLUGIN_SKILL}\ndescription: greet\n---\n\nGreet.\n",
        encoding="utf-8",
    )
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}
    data["targets"] = ["pi"]
    data.setdefault("dependencies", {})["apm"] = [f"./vendor/{AGENT_PLUGIN}"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    before = _all_files({"project": world.project, "home": world.home})

    result = driver.run(world, ("install",), scope="project")

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 1, output
    flat = " ".join(output.split())
    assert "[!]" in flat and "Agent Plugins v1.0.0" in flat, output
    assert "selected target(s): pi" in flat, output
    assert "No install transaction changes were committed" in flat, output
    after = _all_files({"project": world.project, "home": world.home})
    deployed = sorted(
        key
        for key in after.keys() - before.keys()
        if key.startswith(("project:.pi/", "project:.agents/", "home:.pi/"))
    )
    assert deployed == [], f"an Agent Plugins package reached Pi: {deployed}"

    hint = re.search(r"use: apm (install \S+ --target pi)", flat)
    assert hint, f"no plain-skill hint printed\n{output}"
    data["dependencies"]["apm"] = []
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    followed = driver.run(world, hint.group(1).split(), scope="project")
    assert followed.returncode == 0, f"{followed.stdout}\n{followed.stderr}"
    skill = world.project / ".agents" / "skills" / AGENT_PLUGIN_SKILL / "SKILL.md"
    assert skill.is_file(), "the printed hint did not install the skill for Pi"
