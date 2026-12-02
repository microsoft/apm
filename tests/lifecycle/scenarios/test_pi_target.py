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


LAYOUT = {
    "project": PiLayout(
        skill=f".agents/skills/{SKILL}/SKILL.md",
        prompt=f".pi/prompts/{COMMAND}.md",
        settings=".pi/settings.json",
        trust=".pi/agent/trust.json",
    ),
    "user": PiLayout(
        skill=f".pi/agent/skills/{SKILL}/SKILL.md",
        prompt=f".pi/agent/prompts/{COMMAND}.md",
        settings=".pi/agent/settings.json",
        trust=".pi/agent/trust.json",
    ),
}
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
