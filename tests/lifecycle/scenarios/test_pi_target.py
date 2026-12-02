"""Pi coding agent target: install, update and uninstall at project and user scope (#2908).

PROMISE: P-LAW-routing.authorized_targets_only -- ``apm install`` with the
``pi`` target delivers a package's skill and command to Pi's standard dirs,
and only there: no other target root changes (source: #2908 apm-scope:v1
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
from types import SimpleNamespace

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.targets import KNOWN_TARGETS, USER_ROOT_VARIABLES
from tests.lifecycle import driver
from tests.lifecycle.oracles import Evidence, check_obligation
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
# The registry key this module exercises; every other path comes from its profile.
TARGET = "pi"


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
        "project:.apm-local",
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
    "project:.apm-local",
    # The local package source the cell edits for the update step.
    "project:vendor",
    "home:.apm",
    "home:.apm-local",
    "home:.cache",
    "home:.local",
    "apm-home:",
)
# The user's own Pi settings, seeded before every cell: bytes must survive.
USER_SETTINGS = '{\n  "theme": "dark",\n  "packages": ["npm:@example/user-owned@1.0.0"]\n}\n'


def status_blocks(output: str) -> list[str]:
    """Status blocks (``[i]``, ``[!]``, ...) with their wrapped lines, left-stripped."""
    return [b.lstrip() for b in re.split(r"(?m)^(?=\s*\[[a-z!*+>]\])", output)]


def trust_hints(output: str) -> list[str]:
    """``[i]`` status blocks (wrapped lines included) that mention trust."""
    return [
        b for b in status_blocks(output) if b.startswith("[i]") and re.search(r"\btrust", b, re.I)
    ]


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
    """Durable changes outside the scope's declared write set (I5).

    A created parent directory of a declared path (``.agents`` for
    ``.agents/skills/<n>``) is part of that write.
    """
    allowed = (*WRITE_SET[scope], "apm-home:")
    return sorted(
        path
        for path in changed
        if not _under(path, allowed) and not any(p.startswith(path + "/") for p in allowed)
    )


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


def _receipt(promise: str, scope: str, before, after, result, evidence: Evidence) -> None:
    """Credit harness contract cell ``<promise>|<TARGET>|<scope>`` once *evidence* holds."""
    check_obligation(
        f"{promise}|{TARGET}|{scope}",
        strength="e2e-evidence",
        before=before,
        after=after,
        result=result,
        evidence=evidence,
        scope=scope,
    )


def _deploy_root_id(scope: str) -> str:
    """Snapshot root id of the scope's deploy root (see ``PiWorld.snapshot``)."""
    return "home" if scope == "user" else "project"


def _foreign_roots(scope: str) -> tuple[str, ...]:
    """Every other registered target's root at *scope*, minus roots Pi deploys into."""
    own = (LAYOUT[scope].skill, LAYOUT[scope].prompt)
    roots = set()
    for name, profile in KNOWN_TARGETS.items():
        if name == TARGET:
            continue
        if scope == "project":
            root = profile.root_dir
        elif name in USER_ROOT_VARIABLES:
            root = USER_ROOT_VARIABLES[name].default_dir
        else:
            root = profile.user_root_dir or profile.root_dir
        root = (root or "").rstrip("/")
        if root and not any(path == root or path.startswith(root + "/") for path in own):
            roots.add(root)
    return tuple(sorted(roots))


FOREIGN_SENTINEL = "apm-foreign-sentinel.md"


def _seed_foreign_roots(scene: PiWorld) -> tuple[str, ...]:
    """Write one user file into every other target's root so an edit or delete shows."""
    roots = _foreign_roots(scene.scope)
    for root in roots:
        sentinel = scene.deploy_root / root / FOREIGN_SENTINEL
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text(f"user file in {root}\n", encoding="utf-8")
    return roots


def _files(snapshots: ArtifactSnapshotSet, root_id: str) -> set[str]:
    return {e.relative_path for e in snapshots.snapshot(root_id).entries if e.kind == "file"}


def _recorded_files(snapshots: ArtifactSnapshotSet, root_id: str, deployed: list[str]) -> set[str]:
    """Files under the lock row's ``deployed_files`` entries (an entry may be a directory)."""
    prefixes = [f.rstrip("/") for f in deployed]
    return {
        path
        for path in _files(snapshots, root_id)
        if any(path == p or path.startswith(p + "/") for p in prefixes)
    }


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_install_update_uninstall_in_standard_dirs(lifecycle_world: World, scope: str) -> None:
    scene = _scene(lifecycle_world, scope)
    foreign = _seed_foreign_roots(scene)
    rid = _deploy_root_id(scope)
    deployed = (scene.layout.skill, scene.layout.prompt)
    seeded = scene.snapshot()

    install = scene.apm("install", scene.spec)
    installed = scene.snapshot()
    _assert_installed(scene, "v1")
    outside = _outside_write_set(scope, changed_paths(seeded, installed))
    assert not outside, f"I5: writes outside the declared write set: {outside}"
    _receipt(
        "HC-DEPLOY-01.skills",
        scope,
        seeded,
        installed,
        install,
        Evidence(exit=0, present={rid: (scene.layout.skill,)}),
    )
    _receipt(
        "HC-ISOLATE-01",
        scope,
        seeded,
        installed,
        install,
        Evidence(exit=0, present={rid: deployed}, unchanged={rid: foreign}),
    )
    if scope == "project":
        hints = trust_hints(f"{install.stdout}\n{install.stderr}")
        assert len(hints) == 1, f"expected one [i] Pi trust hint, got {hints}\n{install.stdout}"
        _receipt(
            "HC-TRUST-01",
            scope,
            seeded,
            installed,
            install,
            Evidence(
                exit=0,
                present={rid: deployed},
                unchanged={rid: (scene.layout.settings,)},
                expected=1,
                observed=len(hints),
            ),
        )

    again = scene.apm("install")
    converged = scene.snapshot()
    assert not changed_paths(installed, converged), "I2: a converged reinstall wrote bytes"
    _receipt(
        "HC-DEPLOY-02",
        scope,
        installed,
        converged,
        again,
        Evidence(exit=0, unchanged={rid: tuple(sorted({p.split("/")[0] for p in deployed}))}),
    )

    _bump(scene.package_root)
    lock_path = scene.manifest_root / "apm.lock.yaml"
    lock_before = lock_path.read_bytes()
    bumped = scene.snapshot()
    update = scene.apm("update", "-y")
    updated = scene.snapshot()
    _assert_installed(scene, "v2")
    rewritten = {f"{rid}:{path}" for path in deployed}
    _receipt(
        "HC-UPDATE-01",
        scope,
        bumped,
        updated,
        update,
        Evidence(
            exit=0,
            present={rid: deployed},
            expected={"rewritten": rewritten, "lock_rewritten": True},
            observed={
                "rewritten": rewritten & changed_paths(bumped, updated),
                "lock_rewritten": lock_path.read_bytes() != lock_before,
            },
        ),
    )

    recorded = _recorded_files(updated, rid, scene.lock_rows()[0].deployed_files or [])
    assert set(deployed) <= recorded, f"I1: the lock row does not record {deployed}: {recorded}"
    uninstall = scene.apm("uninstall", scene.spec)
    removed_all = scene.snapshot()
    assert not scene.lock_rows(), "I1: uninstall kept the lock row"
    removed = {
        path
        for path in _files(updated, rid) - _files(removed_all, rid)
        if not _under(f"{rid}:{path}", BOOKKEEPING)
    }
    _receipt(
        "HC-UNINSTALL-01",
        scope,
        updated,
        removed_all,
        uninstall,
        Evidence(
            exit=0,
            absent={rid: tuple(sorted(recorded))},
            unchanged={rid: (*foreign, scene.layout.settings)},
            expected=sorted(recorded),
            observed=sorted(removed),
        ),
    )
    residue = sorted(p for p in changed_paths(seeded, removed_all) if not _under(p, BOOKKEEPING))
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
    widen = scene.apm("install")
    widened = scene.snapshot()
    _assert_installed(scene, "v1")
    others = {
        path
        for path in changed_paths(before, widened)
        if path.startswith("project:")
        and path.split(":", 1)[1].split("/", 1)[0] in _other_target_roots()
    }
    assert not others, f"pi install changed another target's files: {sorted(others)}"
    _receipt(
        "HC-ISOLATE-01",
        "project",
        before,
        widened,
        widen,
        Evidence(
            exit=0,
            present={"project": (scene.layout.skill, scene.layout.prompt)},
            unchanged={"project": tuple(sorted(_other_target_roots()))},
        ),
    )

    scene.set_targets("claude")
    scene.apm("install")
    for rel in (scene.layout.skill, scene.layout.prompt):
        assert not (lifecycle_world.project / rel).exists(), f"dropping pi kept {rel}"
    assert {p: p.read_bytes() for p in claude_root.rglob("*") if p.is_file()} == claude, (
        "Claude's deployed bytes changed across the pi round trip"
    )
    assert scene.settings_path.read_text(encoding="utf-8") == USER_SETTINGS


def _all_files(roots: dict[str, Path]) -> dict[str, bytes]:
    return {
        f"{name}:{p.relative_to(root).as_posix()}": p.read_bytes()
        for name, root in roots.items()
        for p in root.rglob("*")
        if p.is_file() and ".git/" not in p.as_posix()
    }


# -- Agent Plugins v1 dependency (no native host on Pi) -------------------------

AGENT_PLUGIN = "ap-kit"
AGENT_PLUGIN_SKILL = "ap-greet"
AGENT_PLUGINS_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"


def _write_agent_plugin(plugin: Path) -> None:
    """A schema-bearing Agent Plugins v1 package with one skill."""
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


def test_agent_plugins_dependency_is_refused_for_pi_with_a_visible_hint(
    lifecycle_world: World,
) -> None:
    """Today: Pi hosts no Agent Plugins, so the package is refused with a [!] line
    naming the host target and a plain-skill hint; nothing reaches Pi. The hint,
    run as printed, installs the skill (skill Step 9: execute every printed hint).
    """
    world = lifecycle_world
    use_policy(world, "allow")
    _write_agent_plugin(world.project / "vendor" / AGENT_PLUGIN)
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}
    data["targets"] = ["pi"]
    data.setdefault("dependencies", {})["apm"] = [f"./vendor/{AGENT_PLUGIN}"]
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    before = _all_files({"project": world.project, "home": world.home})
    pre = ArtifactSnapshotSet.capture({"project": world.project, "home": world.home})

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
    diagnostics = [
        b
        for b in status_blocks(output)
        if b.startswith("[!]") and "Agent Plugins" in " ".join(b.split())
    ]
    profile = KNOWN_TARGETS[TARGET]
    _receipt(
        "HC-PLUGIN-01.refuse",
        "project",
        pre,
        ArtifactSnapshotSet.capture({"project": world.project, "home": world.home}),
        result,
        Evidence(
            exit=1,
            absent={"project": (f".agents/skills/{AGENT_PLUGIN_SKILL}/SKILL.md",)},
            unchanged={"project": (profile.root_dir, ".agents"), "home": (profile.root_dir,)},
            expected=1,
            observed=len(diagnostics),
        ),
    )

    hint = re.search(r"use: apm (install \S+ --target pi)", flat)
    assert hint, f"no plain-skill hint printed\n{output}"
    data["dependencies"]["apm"] = []
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    followed = driver.run(world, hint.group(1).split(), scope="project")
    assert followed.returncode == 0, f"{followed.stdout}\n{followed.stderr}"
    skill = world.project / ".agents" / "skills" / AGENT_PLUGIN_SKILL / "SKILL.md"
    assert skill.is_file(), "the printed hint did not install the skill for Pi"


# -- req-tg-011: the Agent Plugins skip is dependency-scoped ---------------------

ORDINARY = "pi-ordinary"
ORDINARY_SKILL = "pi-ordinary-skill"


def _mixed_batch(world: World) -> dict:
    """apm.yml declaring an Agent Plugins v1 dep and an ordinary skill dep for Pi."""
    use_policy(world, "allow")
    _write_agent_plugin(world.project / "vendor" / AGENT_PLUGIN)
    factory = LocalPackageFactory(world.project / "vendor")
    ordinary = factory.create(ORDINARY, version="1.0.0")
    factory.add_skill(
        ordinary, ORDINARY_SKILL, f"---\nname: {ORDINARY_SKILL}\ndescription: o\n---\n\nUse o.\n"
    )
    data = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8")) or {}
    data["targets"] = [TARGET]
    data.setdefault("dependencies", {})["apm"] = [
        f"./vendor/{AGENT_PLUGIN}",
        f"./vendor/{ORDINARY}",
    ]
    (world.project / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return data


def _plugin_writes(before: dict, after: dict) -> list[str]:
    """New files carrying the Agent Plugins package under any Pi or skills root."""
    return sorted(
        key
        for key in after.keys() - before.keys()
        if key.startswith(("project:.pi/", "project:.agents/", "home:.pi/"))
        and AGENT_PLUGIN_SKILL in key
    )


def test_hc_plugin_01_refuse_mixed_batch_skips_only_the_plugin(lifecycle_world: World) -> None:
    """HC-PLUGIN-01.refuse (req-tg-011, dependency-scoped skip): in one install with an
    Agent Plugins v1 dep and an ordinary skill dep, Pi skips only the plugin with one
    [!] line naming it, and the ordinary skill still deploys. Exit 0, as for any other
    non-host target."""
    world = lifecycle_world
    _mixed_batch(world)
    roots = {"project": world.project, "home": world.home}
    before, pre = _all_files(roots), ArtifactSnapshotSet.capture(roots)

    result = driver.run(world, ("install",), scope="project")

    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, output
    warnings = [
        b
        for b in status_blocks(output)
        if b.startswith("[!]") and "Agent Plugins" in " ".join(b.split())
    ]
    assert len(warnings) == 1, f"expected one Agent Plugins [!] line, got {warnings}"
    assert f"vendor/{AGENT_PLUGIN}" in warnings[0], warnings[0]
    ordinary = f".agents/skills/{ORDINARY_SKILL}/SKILL.md"
    assert (world.project / ordinary).is_file(), f"the ordinary dep did not deploy\n{output}"
    leaked = _plugin_writes(before, _all_files(roots))
    assert leaked == [], f"the Agent Plugins package reached Pi: {leaked}"
    _receipt(
        "HC-PLUGIN-01.refuse",
        "project",
        pre,
        ArtifactSnapshotSet.capture(roots),
        result,
        Evidence(
            exit=0,
            present={"project": (ordinary,)},
            absent={
                "project": (f".agents/skills/{AGENT_PLUGIN_SKILL}/SKILL.md",),
                "home": (f".pi/agent/skills/{AGENT_PLUGIN_SKILL}/SKILL.md",),
            },
            output_matches=[rf"\[!\][^\n]*vendor/{re.escape(AGENT_PLUGIN)}"],
            expected=1,
            observed=len(warnings),
        ),
    )


# -- Harness contract cells with no other Pi witness ----------------------------


def test_pi_is_listed_by_targets_with_its_deploy_dir(lifecycle_world: World) -> None:
    """HC-TARGETS-01: ``apm targets --json`` lists Pi as active with its profile's root."""
    scene = _scene(lifecycle_world, "project")
    before = scene.snapshot()

    result = scene.apm("targets", "--json")

    rows = {row["target"]: row for row in json.loads(result.stdout)}
    assert TARGET in rows, f"apm targets does not list {TARGET}: {sorted(rows)}"
    expected = {"status": "active", "deploy_dir": f"{KNOWN_TARGETS[TARGET].root_dir}/"}
    _receipt(
        "HC-TARGETS-01",
        "project",
        before,
        scene.snapshot(),
        result,
        Evidence(
            exit=0,
            unchanged={"project": ("*",)},
            expected=expected,
            observed={key: rows[TARGET].get(key) for key in expected},
        ),
    )


def test_pi_pack_bundle_installs_back_for_pi(lifecycle_world: World) -> None:
    """HC-PACK-01: a packed bundle carries the skill and command, and installing it,
    as the printed hint says, deploys both to Pi's dirs (skill Step 9)."""
    world = lifecycle_world
    use_policy(world, "allow")
    producer_root = _author(world.root / "producer")
    manifest = producer_root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {}
    data["targets"] = [TARGET]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    producer = SimpleNamespace(project=producer_root, env=world.env)

    packed = driver.run(producer, ("pack", "-o", "build"))

    pack_output = " ".join(f"{packed.stdout}\n{packed.stderr}".split())
    assert packed.returncode == 0, pack_output
    bundles = sorted((producer_root / "build").iterdir())
    assert len(bundles) == 1, bundles
    members = {p.relative_to(bundles[0]).as_posix() for p in bundles[0].rglob("*") if p.is_file()}
    hint = re.search(r"apm (install \S+)", pack_output)
    assert hint, f"pack printed no install hint: {pack_output}"
    argv = hint.group(1).split()
    # The hint is relative to the producer; the consumer runs it from its own project.
    argv[1] = str((producer_root / argv[1]).resolve())

    consumer = PiWorld(world, "project", producer_root)
    consumer.set_targets(TARGET)
    before = consumer.snapshot()
    installed = consumer.apm(*argv)
    after = consumer.snapshot()

    layout = LAYOUT["project"]
    wanted = {f"skills/{SKILL}/SKILL.md", f"commands/{COMMAND}.md"}
    _receipt(
        "HC-PACK-01",
        "project",
        before,
        after,
        installed,
        Evidence(
            exit=0,
            present={"project": (layout.skill, layout.prompt)},
            expected=wanted,
            observed=wanted & members,
        ),
    )
    assert "Use v1." in (world.project / layout.skill).read_text(encoding="utf-8")


def test_pi_user_scope_honours_its_root_variable(lifecycle_world: World) -> None:
    """HC-USER-01: with Pi's user-root variable set, install -g deploys under it, not
    under the default user root, and never touches the project; uninstall -g clears it."""
    scene = _scene(lifecycle_world, "user")
    variable = USER_ROOT_VARIABLES[TARGET]
    sandbox = lifecycle_world.root / PI_AGENT_ROOT
    sandbox.mkdir()
    lifecycle_world.env[variable.env_var] = str(sandbox)
    roots = {"project": lifecycle_world.project, "home": lifecycle_world.home}
    roots[PI_AGENT_ROOT] = sandbox
    default = (LAYOUT["user"].skill, LAYOUT["user"].prompt)
    under_variable = tuple(
        PurePosixPath(path).relative_to(variable.default_dir).as_posix() for path in default
    )
    before = ArtifactSnapshotSet.capture(roots)

    result = scene.apm("install", scene.spec)

    after = ArtifactSnapshotSet.capture(roots)
    _receipt(
        "HC-USER-01",
        "user",
        before,
        after,
        result,
        Evidence(
            exit=0,
            present={PI_AGENT_ROOT: under_variable},
            absent={"home": default},
            unchanged={"project": ("*",)},
        ),
    )
    scene.apm("uninstall", scene.spec)
    left = sorted(path for path in under_variable if (sandbox / path).exists())
    assert not left, f"uninstall -g kept {left} under {variable.env_var}"
