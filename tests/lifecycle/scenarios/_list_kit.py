"""Shared world of the apm list witnesses and laws (#5754).

A ``Scene`` is one hermetic world with one package installed for one target at
one scope. Expected values come from the lockfile row the install wrote; the
witness evidence always adds exit 0, ASCII output and a byte-identical durable
tree, because ``apm list`` writes nothing.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver, harness_contract
from tests.lifecycle.oracles import Evidence, check_obligation
from tests.lifecycle.world import World, use_policy
from tests.lifecycle.world.builder import _manifest as _world_manifest
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.local_package import LocalPackageFactory

PACKAGE = "hc-list-kit"
SKILL = "hc-list-skill"
COMMAND = "hc-list-review"
INSTRUCTION = "hc-list"


def _real(path: Path) -> str:
    return os.path.realpath(path)


def _tree(snapshot: ArtifactSnapshotSet) -> tuple:
    """The durable tree: every (root, path, fingerprint); list must leave it equal."""
    return tuple(
        (root_id, entry.relative_path, entry.fingerprint)
        for root_id, snap in snapshot.snapshots
        for entry in snap.entries
    )


# The declared world's team harnesses (builder: ``targets: [copilot]``). A project-scope
# install for any other harness is personal (#6608): it lands in the clone's overlay
# receipt, never in apm.lock.yaml.
TEAM = tuple(_world_manifest("team")["targets"])


def _overlay_state(world: World) -> dict:
    """The clone's overlay state (``<git-dir>/apm/harness-overlay.json``)."""
    git_dir = subprocess.run(
        ["git", "-C", str(world.project), "rev-parse", "--absolute-git-dir"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    path = Path(git_dir) / "apm" / "harness-overlay.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def receipt_files(world: World) -> dict:
    """``receipt.files`` of the clone's overlay state."""
    return (_overlay_state(world).get("receipt") or {}).get("files") or {}


_FOLDER_PRIMITIVES = ("skills", "canvas")


def listed_paths(recorded) -> list[str]:
    """What list shows for *recorded* paths: a folder primitive once, as its folder.

    The lock records a skill folder and its members; the overlay receipt records
    only the member files. Both collapse to the folder here, so a personal skill
    lists exactly like a team one, and every other path (an instruction, a
    command) stays the file it is.
    """
    # A target may name its skills folder otherwise (grok-bot: agent-data/workflows).
    skill_roots = {
        profile.skills_rel_root + "/"
        for profile in KNOWN_TARGETS.values()
        if "skills" in profile.primitives
    }
    paths = set()
    for rel in recorded:
        parts = rel.rstrip("/").split("/")
        root = next((root for root in skill_roots if rel.startswith(root)), None)
        if root is not None and len(parts) > root.count("/") + 1:
            parts = parts[: root.count("/") + 1]
        else:
            for index, part in enumerate(parts[:-1]):
                if part in _FOLDER_PRIMITIVES:
                    parts = parts[: index + 2]
                    break
        paths.add("/".join(parts))
    return sorted(rel for rel in paths if not any(rel.startswith(f"{other}/") for other in paths))


def as_git_checkout(world: World, target: str, scope: str) -> None:
    """A personal row needs the project to be a git checkout: the overlay receipt lives in
    its git dir (outside git there is no personal state, #5955 I5)."""
    if scope == harness_contract.PROJECT and target not in TEAM:
        subprocess.run(["git", "init", "-q", str(world.project)], check=True)


def drop_declared_targets(world: World) -> None:
    """The legacy world: the project's apm.yml declares no ``targets:`` key."""
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    data.pop("targets", None)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


@dataclass
class Scene:
    world: World
    target: str
    scope: str
    package: Path
    # The oracle's own record of who left the team, never product state: harnesses
    # an install deployed while declared (so the lock records them, T13) that a later
    # set_targets dropped.
    installed: set[str] = dataclasses.field(default_factory=set)
    left: set[str] = dataclasses.field(default_factory=set)

    @property
    def manifest_root(self) -> Path:
        return self.world.apm_home if self.scope == harness_contract.USER else self.world.project

    @property
    def deploy_root(self) -> Path:
        return self.world.home if self.scope == harness_contract.USER else self.world.project

    @property
    def spec(self) -> str:
        if self.scope == harness_contract.USER:
            return str(self.package)
        return "./" + self.package.relative_to(self.world.project).as_posix()

    def apm(self, *args: str, expect: int | None = 0) -> CommandResult:
        result = driver.run(self.world, args, scope=self.scope)
        if args and args[0] == "install" and result.returncode == 0:
            declared = set(self._declared())
            flag = args[args.index("--target") + 1] if "--target" in args else None
            # The team harnesses this run deployed (and the lock now records).
            self.installed |= declared & set(flag.split(",")) if flag else declared
        if expect is not None:
            assert result.returncode == expect, (
                f"[{self.target}/{self.scope}] apm {' '.join(args)} exited "
                f"{result.returncode}, expected {expect}\n{result.stdout}\n{result.stderr}"
            )
        return result

    def snapshot(self) -> ArtifactSnapshotSet:
        roots = {"project": self.world.project, "home": self.world.home}
        if not self.world.apm_home.resolve().is_relative_to(self.world.home.resolve()):
            roots["apm-home"] = self.world.apm_home
        return ArtifactSnapshotSet.capture(roots)

    def _declared(self) -> tuple[str, ...]:
        manifest = self.manifest_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        return tuple(data.get("targets") or ())

    def set_targets(self, *targets: str) -> None:
        manifest = self.manifest_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        dropped = set(data.get("targets") or ()) & self.installed
        self.left = (self.left | dropped) - set(targets)
        data["targets"] = list(targets)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    @property
    def personal(self) -> bool:
        """A project install for a harness outside the declared team (#6608), unless the
        team dropped it: a harness that left the team is never personal (T13)."""
        if self.scope != harness_contract.PROJECT:
            return False
        manifest = yaml.safe_load((self.world.project / "apm.yml").read_text(encoding="utf-8"))
        declared = (manifest or {}).get("targets")
        if declared is None or self.target in declared:
            return False
        return self.target not in self.left

    def product_left_team(self) -> set[str]:
        """The product's own left_team, checked against :attr:`left`, never used as it."""
        return set(_overlay_state(self.world).get("left_team") or ())

    def same_root_siblings(self, names: set[str]) -> set[str]:
        """Registry harnesses sharing a root folder with *names*: APM's outputs there are
        no personal signal for them either (harness_overlay._remember_left_team)."""
        roots = {KNOWN_TARGETS[name].root_dir for name in names}
        return {name for name, profile in KNOWN_TARGETS.items() if profile.root_dir in roots}

    def recorded(self, personal: bool | None = None) -> list[str]:
        """The deploy-root-relative paths the install recorded for the package: the lock
        row's, or for a personal harness the clone's overlay receipt (never the lock).
        *personal* overrides the reading (a harness that left the team is neither)."""
        if self.personal if personal is None else personal:
            files = receipt_files(self.world)
            mine = listed_paths(
                rel for rel, entry in files.items() if entry.get("harness") == self.target
            )
            assert mine, f"[{self.target}/{self.scope}] the overlay receipt records no path"
            return mine
        lock = LockFile.read(self.manifest_root / "apm.lock.yaml")
        rows = [] if lock is None else lock.get_package_dependencies()
        rows = [r for r in rows if PACKAGE in f"{r.repo_url} {r.local_path or ''}"]
        assert rows, f"[{self.target}/{self.scope}] no lock row for {PACKAGE}"
        recorded = listed_paths(rows[0].deployed_files or [])
        assert recorded, f"[{self.target}/{self.scope}] the lock row records no path"
        return recorded

    def expected_paths(
        self,
        state: str = "ok",
        changed: dict[str, str] | None = None,
        *,
        personal: bool | None = None,
    ) -> dict:
        changed = changed or {}
        return {
            _real(self.deploy_root / rel): changed.get(rel, state)
            for rel in self.recorded(personal)
        }

    def list_json(self, *extra: str) -> tuple[ArtifactSnapshotSet, CommandResult]:
        before = self.snapshot()
        return before, self.apm("list", "-f", "json", *extra)

    def check_witness(self, promise: str, before, result, evidence: Evidence) -> None:
        after = self.snapshot()
        check_obligation(
            harness_contract.cell_id(promise, self.target, self.scope),
            strength=harness_contract.STRENGTH,
            before=before,
            after=after,
            result=result,
            evidence=dataclasses.replace(
                evidence,
                exit=0,
                ascii_output=True,
                expected=_tree(before),
                observed=_tree(after),
            ),
            scope=self.scope,
        )


def _enable_flag(world: World, target: str) -> None:
    flag = KNOWN_TARGETS[target].capability.experimental_flag
    if flag:
        result = driver.run(world, ("experimental", "enable", flag.replace("_", "-")))
        assert result.returncode == 0, result.stdout + result.stderr


def _author(root: Path) -> Path:
    factory = LocalPackageFactory(root)
    package = factory.create(PACKAGE, version="1.0.0")
    factory.add_skill(package, SKILL, f"---\nname: {SKILL}\ndescription: hc\n---\n\nUse hc.\n")
    factory.add_command(package, COMMAND, "---\ndescription: hc\n---\n\nReview hc.\n")
    factory.add_instruction(package, INSTRUCTION, "---\ndescription: hc\n---\n\nhc list\n")
    return package.root


def _installed(world: World, target: str, scope: str) -> Scene:
    use_policy(world, "allow")
    _enable_flag(world, target)
    base = world.root / "hc-src" if scope == harness_contract.USER else world.project / "vendor"
    scene = Scene(world, target, scope, _author(base))
    # An experimental target is accepted on the command line once enabled.
    scene.apm("install", scene.spec, "--target", target)
    return scene
