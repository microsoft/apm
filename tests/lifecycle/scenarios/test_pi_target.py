"""Pi coding agent target: install, update and uninstall through a Pi package (#2908).

PROMISE: P-LAW-routing.authorized_targets_only -- ``apm install`` with the
``pi`` target delivers a package's skill and command to Pi, and only to Pi:
no other harness root changes (source: #2908 apm-scope:v1 record; CEO
decision 2026-12-02 "Pi harness 0.40").
PROMISE: P-LAW-ownership.preserve_unowned -- the user's own keys and package
entries in Pi's settings.json survive install and uninstall.
PROMISE: P-INV-I1 -- the lockfile records the Pi delivery; uninstall drops the
row and leaves zero residue.
PROMISE: P-INV-I2 -- a converged reinstall changes no bytes.
PROMISE: P-INV-I5 -- a project command writes nothing under HOME and a
user-scope command nothing in the project.

CELL: OP={install,update,uninstall} SRC=local-path PRIM={skill,command}
SCOPE={project,user} TGT=pi (and claude+pi for the negative control).

Delivery is native-first (CEO constraint 2026-12-02): APM generates ONE local
Pi package holding the skill and the prompt template and registers it in the
``packages`` array of Pi's settings file (docs/packages.md of
@earendil-works/pi-coding-agent). Every path expectation lives in ``LAYOUT``
so a design change edits one table. Red-first: on main ``pi`` is not a target
(``Unknown target 'pi'``, exit 2).
"""

from __future__ import annotations

import json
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
        "P-LAW-routing.authorized_targets_only",
        "P-LAW-ownership.preserve_unowned",
    ),
]

PACKAGE = "pi-kit"
SKILL = "pi-kit-skill"
COMMAND = "pi-kit-review"


@dataclass(frozen=True)
class PiLayout:
    """Where Pi delivery lands at one scope, relative to the deploy root."""

    settings: str  # Pi's settings file; APM adds one entry to its "packages" array
    pi_root: str  # the only tree (besides APM's manifest/lock/modules) APM may write
    skill: str  # inside the generated package
    prompt: str  # inside the generated package


LAYOUT = {
    "project": PiLayout(
        settings=".pi/settings.json",
        pi_root=".pi",
        skill=f"skills/{SKILL}/SKILL.md",
        prompt=f"prompts/{COMMAND}.md",
    ),
    "user": PiLayout(
        settings=".pi/agent/settings.json",
        pi_root=".pi/agent",
        skill=f"skills/{SKILL}/SKILL.md",
        prompt=f"prompts/{COMMAND}.md",
    ),
}
# What the user already had in Pi's settings: must survive every APM command.
USER_SETTINGS = {
    "theme": "dark",
    "packages": ["npm:@example/user-owned-tools@1.0.0"],
}
# Each scope's declared write set, as "<root>:<prefix>" over the snapshot roots:
# Pi's tree plus APM's own manifest, lock, modules, receipts and caches (I5).
WRITE_SET = {
    "project": (
        "project:.pi",
        "project:apm.yml",
        "project:apm.lock.yaml",
        "project:apm_modules",
        "project:.gitignore",
        "home:.apm/deployment-receipts",
        "home:.apm-local",
        "home:.cache",
        "home:.local",
    ),
    "user": ("home:.pi/agent", "home:.apm", "home:.apm-local", "home:.cache", "home:.local"),
}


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
    def spec(self) -> str:
        if self.scope == "user":
            return str(self.package_root)
        return "./" + self.package_root.relative_to(self.world.project).as_posix()

    def apm(self, *args: str, expect: int = 0):
        result = driver.run(self.world, args, scope=self.scope)
        assert result.returncode == expect, (
            f"apm {' '.join(args)} ({self.scope}) exited {result.returncode}, "
            f"expected {expect}\n{result.stdout}\n{result.stderr}"
        )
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

    def settings(self) -> dict:
        if not self.settings_path.is_file():
            return {}
        return json.loads(self.settings_path.read_text(encoding="utf-8"))

    def apm_entries(self) -> list:
        """Package entries APM added: everything the user did not own."""
        return [
            e for e in self.settings().get("packages", []) if e not in USER_SETTINGS["packages"]
        ]

    def package_dir(self) -> Path:
        entries = self.apm_entries()
        assert len(entries) == 1, f"expected ONE apm Pi package entry, got {entries}"
        entry = entries[0]
        source = entry.get("source") if isinstance(entry, dict) else entry
        assert isinstance(source, str) and source, entry
        # Relative local sources resolve from the settings file's directory.
        path = Path(source).expanduser()
        return path if path.is_absolute() else (self.settings_path.parent / path).resolve()

    def lock_rows(self) -> list:
        lock = LockFile.read(self.manifest_root / "apm.lock.yaml")
        if lock is None:
            return []
        return [
            dep
            for dep in lock.get_package_dependencies()
            if PACKAGE in f"{dep.repo_url} {dep.local_path or ''}"
        ]

    def rel(self, path: Path) -> str:
        return path.resolve().relative_to(self.deploy_root.resolve()).as_posix()


def _seed_user_settings(scene: PiWorld) -> None:
    scene.settings_path.parent.mkdir(parents=True, exist_ok=True)
    scene.settings_path.write_text(json.dumps(USER_SETTINGS, indent=2) + "\n", encoding="utf-8")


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
    return scene


def _outside_write_set(scene: PiWorld, changed: frozenset[str]) -> list[str]:
    """Durable changes outside the scope's declared write set (I5)."""
    allowed = WRITE_SET[scene.scope]
    return sorted(
        path
        for path in changed
        if not path.startswith("apm-home:")
        and not any(path == item or path.startswith(item + "/") for item in allowed)
    )


def _assert_installed(scene: PiWorld, body: str) -> Path:
    package_dir = scene.package_dir()
    skill = package_dir / scene.layout.skill
    prompt = package_dir / scene.layout.prompt
    assert skill.is_file() and f"Use {body}." in skill.read_text(encoding="utf-8"), skill
    assert prompt.is_file() and f"Review {body}." in prompt.read_text(encoding="utf-8"), prompt
    settings = scene.settings()
    assert settings.get("theme") == USER_SETTINGS["theme"], settings
    for entry in USER_SETTINGS["packages"]:
        assert entry in settings.get("packages", []), settings
    rows = scene.lock_rows()
    assert len(rows) == 1, [dep.repo_url for dep in rows]
    deployed = set(rows[0].deployed_files or [])
    for path in (skill, prompt):
        rel = scene.rel(path)
        assert any(rel == f or rel.startswith(f.rstrip("/") + "/") for f in deployed), (
            f"I1: {rel} is deployed but not recorded in the lock row: {sorted(deployed)}"
        )
    return package_dir


@pytest.mark.parametrize("scope", sorted(LAYOUT))
def test_pi_install_update_uninstall_through_one_pi_package(
    lifecycle_world: World, scope: str
) -> None:
    scene = _scene(lifecycle_world, scope)
    _seed_user_settings(scene)
    seeded = scene.snapshot()

    install = scene.apm("install", scene.spec)
    installed = scene.snapshot()
    package_dir = _assert_installed(scene, "v1")
    changed = changed_paths(seeded, installed)
    assert not _outside_write_set(scene, changed), (
        f"I5: writes outside Pi and APM bookkeeping: {_outside_write_set(scene, changed)}\n"
        f"{install.stdout}"
    )

    scene.apm("install")
    assert not changed_paths(installed, scene.snapshot()), "I2: a converged reinstall wrote bytes"

    _bump(scene.package_root)
    scene.apm("update", "-y")
    assert scene.package_dir() == package_dir, "update moved the generated Pi package"
    _assert_installed(scene, "v2")

    scene.apm("uninstall", scene.spec)
    assert scene.settings() == USER_SETTINGS, f"user settings not restored: {scene.settings()}"
    assert not package_dir.exists(), f"residue: generated Pi package {package_dir} kept"
    assert not scene.lock_rows(), "I1: uninstall kept the lock row"
    residue = sorted(
        path
        for path in changed_paths(seeded, scene.snapshot())
        if path.startswith(("project:.pi", "home:.pi"))
    )
    assert not residue, f"residue under Pi's tree after uninstall: {residue}"


def _other_target_roots() -> set[str]:
    roots = set()
    for name, profile in KNOWN_TARGETS.items():
        if name == "pi" or not profile.root_dir:
            continue
        roots.add(PurePosixPath(profile.root_dir).parts[0])
    return roots


def test_pi_leaves_a_non_pi_target_untouched(lifecycle_world: World) -> None:
    """Negative control: adding then dropping pi never changes Claude's files."""
    scene = _scene(lifecycle_world, "project")
    scene.set_targets("claude")
    scene.apm("install", scene.spec)
    claude = {
        path: path.read_bytes()
        for path in (lifecycle_world.project / ".claude").rglob("*")
        if path.is_file()
    }
    assert claude, "the control target deployed nothing"
    before = scene.snapshot()

    scene.set_targets("claude", "pi")
    scene.apm("install")
    _assert_installed(scene, "v1")
    package_dir = scene.package_dir()
    others = {
        path
        for path in changed_paths(before, scene.snapshot())
        if path.startswith("project:")
        and path.split(":", 1)[1].split("/", 1)[0] in _other_target_roots()
    }
    assert not others, f"pi install changed another target's files: {sorted(others)}"

    scene.set_targets("claude")
    scene.apm("install")
    assert not package_dir.exists(), "narrowing to claude kept the Pi package"
    assert scene.apm_entries() == [], scene.settings()
    after = {
        path: path.read_bytes()
        for path in (lifecycle_world.project / ".claude").rglob("*")
        if path.is_file()
    }
    assert after == claude, "Claude's deployed bytes changed across the pi round trip"
