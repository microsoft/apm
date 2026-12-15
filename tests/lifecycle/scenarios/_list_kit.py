"""Shared world of the apm list witnesses and laws (#5754).

A ``Scene`` is one hermetic world with one package installed for one target at
one scope. Expected values come from the lockfile row the install wrote; the
witness evidence always adds exit 0, ASCII output and a byte-identical durable
tree, because ``apm list`` writes nothing.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver, harness_contract
from tests.lifecycle.oracles import Evidence, check_obligation
from tests.lifecycle.world import World, use_policy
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


@dataclass
class Scene:
    world: World
    target: str
    scope: str
    package: Path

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

    def set_targets(self, *targets: str) -> None:
        manifest = self.manifest_root / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
        data["targets"] = list(targets)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")

    def recorded(self) -> list[str]:
        """The deploy-root-relative paths the lock row records for the package."""
        lock = LockFile.read(self.manifest_root / "apm.lock.yaml")
        rows = [] if lock is None else lock.get_package_dependencies()
        rows = [r for r in rows if PACKAGE in f"{r.repo_url} {r.local_path or ''}"]
        assert rows, f"[{self.target}/{self.scope}] no lock row for {PACKAGE}"
        paths = {rel.rstrip("/") for rel in rows[0].deployed_files or []}
        # The lock records a folder and its members; list shows the folder once.
        recorded = sorted(
            rel for rel in paths if not any(rel.startswith(f"{other}/") for other in paths)
        )
        assert recorded, f"[{self.target}/{self.scope}] the lock row records no path"
        return recorded

    def expected_paths(self, state: str = "ok", changed: dict[str, str] | None = None) -> dict:
        changed = changed or {}
        return {_real(self.deploy_root / rel): changed.get(rel, state) for rel in self.recorded()}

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
