"""apm list conformance witnesses, parametrized only from the contract (#5754).

PROMISE: HC-LIST-01 -- every APM-deployed item for the target at the scope is
listed once, as apm <package> with state ok, at the paths the ledger recorded
(source: docs/src/content/docs/reference/cli/list.md;
tests/lifecycle/harness_contract.py, HC-LIST block).

Targets come from ``harness_contract.applicable``, never from a literal list;
``tests/quality/test_list_conformance_guards.py`` proves a cloned registry
entry is parametrized here with no source edit (QL C6). Only cells the ratchet
lists as ``required`` run; ``HC_DISCOVER=1`` runs every applicable cell.

Oracles are parsed structures only (rule S137): ``Evidence(json_equal=...)``
over ``apm list -f json`` views from ``tests/lifecycle/list_oracle.py``, and
an unchanged durable tree, because ``apm list`` writes nothing. A witness never
matches a pattern over output. The expected values come from the lockfile row
the install wrote, so one assertion holds for every layout.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockFile
from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver, harness_contract
from tests.lifecycle.harness_ratchet import load_ratchet
from tests.lifecycle.oracles import Evidence, check_obligation
from tests.lifecycle.world import World, use_policy
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-list.read_only", "P-LAW-list.json_contract", "P-INV-I1"),
]

PACKAGE = "hc-list-kit"
SKILL = "hc-list-skill"
COMMAND = "hc-list-review"
INSTRUCTION = "hc-list"


def _hc(promise_id: str, scope: str | None = None) -> list:
    """(target, scope) params of *promise_id*: required cells, or every applicable one."""
    required = load_ratchet().required
    discover = os.environ.get("HC_DISCOVER") == "1"
    return [
        pytest.param(target, cell_scope, id=f"{target}-{cell_scope}")
        for target, cell_scope in harness_contract.applicable(promise_id, scope=scope)
        if discover or harness_contract.cell_id(promise_id, target, cell_scope) in required
    ]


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
        recorded = sorted(rel.rstrip("/") for rel in rows[0].deployed_files or [])
        assert recorded, f"[{self.target}/{self.scope}] the lock row records no path"
        return recorded

    def expected_paths(self, state: str = "ok", changed: dict[str, str] | None = None) -> dict:
        changed = changed or {}
        return {_real(self.deploy_root / rel): changed.get(rel, state) for rel in self.recorded()}

    def list_json(self, *extra: str) -> tuple[ArtifactSnapshotSet, CommandResult]:
        before = self.snapshot()
        return before, self.apm("list", "-f", "json", *extra)

    def witness(self, promise: str, before, result, evidence: Evidence) -> None:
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
    scene.set_targets(target)
    scene.apm("install", scene.spec)
    return scene


# -- HC-LIST-01 / HC-LIST-03.targets (read-only; one world per cell, QL C3) -----


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-01"))
def test_hc_list_01(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    before, result = scene.list_json()
    scene.witness(
        "HC-LIST-01",
        before,
        result,
        Evidence(json_equal={"@apm_paths": scene.expected_paths(), "schema_version": 1}),
    )


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-03.targets"))
def test_hc_list_03_targets(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    before, result = scene.list_json()
    expected = {path: (target,) for path in scene.expected_paths()}
    scene.witness(
        "HC-LIST-03.targets", before, result, Evidence(json_equal={"@apm_targets": expected})
    )


# -- HC-LIST-02 (mutating; its own world) --------------------------------------


def _first_file(scene: Scene) -> tuple[str, Path]:
    """The first recorded path and one regular file inside it (itself for a file)."""
    rel = scene.recorded()[0]
    path = scene.deploy_root / rel
    if path.is_dir():
        path = sorted(p for p in path.rglob("*") if p.is_file())[0]
    return rel, path


def _first_folder(scene: Scene) -> str | None:
    return next((rel for rel in scene.recorded() if (scene.deploy_root / rel).is_dir()), None)


@pytest.mark.parametrize(("target", "scope"), _hc("HC-LIST-02"))
def test_hc_list_02(lifecycle_world: World, target, scope) -> None:
    scene = _installed(lifecycle_world, target, scope)
    rel, file = _first_file(scene)
    original = file.read_bytes()

    file.write_bytes(original + b"\nlocal edit\n")
    before, result = scene.list_json()
    edited = scene.expected_paths(changed={rel: "modified"})
    scene.witness("HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": edited}))

    file.unlink()
    before, result = scene.list_json()
    gone = "missing" if not (scene.deploy_root / rel).exists() else "modified"
    deleted = scene.expected_paths(changed={rel: gone})
    scene.witness("HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": deleted}))
    file.write_bytes(original)

    folder = _first_folder(scene)
    if folder is not None:
        extra = scene.deploy_root / folder / "assets" / "extra.md"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text("extra\n", encoding="utf-8")
        before, result = scene.list_json()
        grown = scene.expected_paths(changed={folder: "modified"})
        scene.witness("HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": grown}))
        extra.unlink()
        extra.parent.rmdir()

    file.write_bytes(original + b"\nlocal edit\n")
    file.rename(file.with_name(file.name + ".aside"))
    scene.apm("install", scene.spec)
    file.with_name(file.name + ".aside").unlink()
    before, result = scene.list_json()
    scene.witness(
        "HC-LIST-02", before, result, Evidence(json_equal={"@apm_paths": scene.expected_paths()})
    )
