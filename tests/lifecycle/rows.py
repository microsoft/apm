"""Replay one lifecycle row through the driver and the oracle (#4093).

A row is YAML::

    id: T0/core/gate/deny-retires-hook
    promises: [P-INV-I1, ...]
    cell: {OP: install, SRC: local-path, PRIM: hook, SCOPE: project, GATE: denied}
    world: {packages: [p-skill, p-exec], targets: [copilot], scope: project}
    given: [apm install p-skill p-exec, apm approve p-exec, apm install]
    when: [apm deny p-exec, apm install, {pair: [apm audit --ci, apm install --frozen]}]
    then: {exit: 0, deployed: expected, announce: denied}

Promise ids must resolve in ``tests/quality/promise-catalog.json``. Package
names in a command line are replaced by their ``PackageRef.spec``. A
step is a command line, ``{run: <line>, exit: <code>}`` to pin its exit code,
or ``{pair: [<audit line>, <install --frozen line>]}`` for the I3 probe, or
``{absent: [<project path>, ...]}``, a precondition that runs no command.
Every step runs ``check_cross_cutting``; every exit code must fall in the
model's ``expected_exit`` unless the step pins it; ``then`` compares the
final world with ``expected_deployed`` and ``announce`` must appear in the
output of the last step (I7: nothing is skipped silently).

``known_cells`` lists STRICT expected failures found on main: each names the
law, the tracking issue, the step line it fails on and a ``match`` regex for
the violation. It must fail on exactly that step; a fix flips it to an
unexpected pass that fails the row.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import yaml

from apm_cli.deps.lockfile import LockFile
from tests.lifecycle import driver
from tests.lifecycle.consent_law import ConsentRoots
from tests.lifecycle.model.expected import expected_deployed, expected_exit
from tests.lifecycle.model.state import ModelState
from tests.lifecycle.obligations import promise_ids
from tests.lifecycle.oracles import (
    ORACLE_LAWS,
    ExpectedCell,
    Observation,
    Operation,
    apm_home_snapshot,
    check_cross_cutting,
    operation_for,
)
from tests.lifecycle.snapshot import LifecycleSurfaceRoots
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.lifecycle_state import LifecycleStateSnapshot

# Where a fixture package's surface lands, per (kind, target) at project scope:
# a glob, or (glob, marker) when the file is shared and must name the package's
# entry. World convention (tests/lifecycle/world/packages.py): a package's skill
# and canvas are named after it, its MCP server is "<pkg>-mcp" and its LSP
# server "<pkg>-server". A (kind, target) with no entry has no surface there --
# a package-root bin deploys only for Claude at user scope (integration/
# skill_integrator.py _deploy_plugin_bin) -- so neither the model nor the
# observation counts it. A skill's own bin/ ("skill-bin") deploys with the skill at
# project scope under --trust-bin (model.expected TRUSTED_KINDS).
_SURFACE_GLOBS: Mapping[tuple[str, str], str | tuple[str, str]] = {
    ("skill", "copilot"): ".agents/skills/{pkg}/SKILL.md",
    ("skill-bin", "copilot"): ".agents/skills/{pkg}/bin/*",
    ("hook", "copilot"): ".github/hooks/{pkg}-*.json",
    ("mcp", "copilot"): (".mcp.json", '"{pkg}-mcp"'),
    ("lsp", "copilot"): (".github/lsp.json", '"{pkg}-server"'),
    ("canvas", "copilot"): ".github/extensions/{pkg}/extension.mjs",
}
# HOME paths a project command may write: receipts and bookkeeping only.
_PROJECT_HOME_ALLOWED = (
    ".apm/deployment-receipts",
    ".apm/logs",
    ".apm-local",
    ".local/state/gh",
    ".cache/apm",
    # Claude Code's marketplace registry and APM's record of its entry (#5176).
    ".claude/plugins/known_marketplaces.json",
    ".apm/claude-known-marketplaces.json",
)
_RECONCILING = frozenset({"install", "update"})


@dataclass(frozen=True)
class Row:
    id: str
    promises: tuple[str, ...]
    packages: tuple[str, ...]
    targets: tuple[str, ...]
    scope: str
    given: tuple[object, ...]
    when: tuple[object, ...]
    then: Mapping[str, object] = field(default_factory=dict)
    cell: Mapping[str, str] = field(default_factory=dict)
    known_cells: tuple[Mapping[str, str], ...] = ()


def load_row(path: Path) -> Row:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    world = data["world"]
    assert data.get("promises"), f"{path}: every row names its promise ids"
    unknown = set(data["promises"]) - promise_ids()
    assert not unknown, f"{path}: unknown promise ids {sorted(unknown)}"
    return Row(
        data["id"],
        tuple(data["promises"]),
        tuple(world["packages"]),
        tuple(world.get("targets", ("copilot",))),
        world.get("scope", "project"),
        tuple(data.get("given", ())),
        tuple(data.get("when", ())),
        data.get("then", {}),
        data.get("cell", {}),
        tuple(data.get("known_cells", ())),
    )


@dataclass
class _RowModel:
    """The OracleModel view of one step."""

    model: ModelState
    kinds: Mapping[str, frozenset[str]]
    converged: bool
    cells: Mapping[str, tuple[ExpectedCell, ...]]
    seen: set[str]

    def allowed_surfaces(self) -> frozenset[str]:
        return frozenset("/".join(cell) for cell in expected_deployed(self.model, self.kinds))

    def converged_before(self) -> bool:
        return self.converged

    def expected_cells(self, op, before, after, result) -> Mapping[str, tuple[ExpectedCell, ...]]:
        del op, before, after, result
        return self.cells

    def record_expected(self, cell_id: str) -> None:
        self.seen.add(cell_id)


class RowReplay:
    """Drive one row in one world, keeping the reference model in step."""

    def __init__(self, world, row: Row, *, entry_point: Sequence[str] | None = None) -> None:
        if row.scope != "project":
            raise NotImplementedError("row replay supports project scope so far")
        self.world = world
        self.row = row
        self.entry_point = entry_point
        self.kinds = {name: world.packages[name].kinds for name in row.packages}
        self.model = ModelState(targets=frozenset(row.targets))
        self.last: CommandResult | None = None
        # (audit, frozen) results of the latest I3 pair step.
        self.last_pair: tuple[CommandResult, CommandResult] | None = None
        self.expected_seen: set[str] = set()
        for cell in row.known_cells:
            assert re.fullmatch(r"#\d+", cell["tracking"]), cell
            assert cell["law"] in ORACLE_LAWS, cell

    def replay(self) -> None:
        self._set_targets()
        for step in (*self.row.given, *self.row.when):
            self.step(step)
        self.check_then()
        strict = {_label(cell) for cell in self.row.known_cells}
        assert self.expected_seen == strict, (
            f"strict expected failures that no longer fail: {sorted(strict - self.expected_seen)}"
        )

    def step(self, step: object) -> None:
        if isinstance(step, Mapping) and "pair" in step:
            audit_line, frozen_line = step["pair"]
            audit = self._run(audit_line, read_only=True)
            self.last_pair = (audit, self._run(frozen_line, paired={"audit": audit.returncode}))
        elif isinstance(step, Mapping) and "absent" in step:
            present = sorted(p for p in step["absent"] if (self.world.project / p).exists())
            assert not present, f"precondition: {present} exist before the next step"
        elif isinstance(step, Mapping):
            self._run(step["run"], pinned_exit=step.get("exit"))
        else:
            self._run(str(step))

    def check_then(self) -> None:
        then = self.row.then
        if "exit" in then:
            assert self.last is not None and self.last.returncode == then["exit"], self.last
        if then.get("deployed") == "expected":
            wanted = {
                "/".join(cell)
                for cell in expected_deployed(self.model, self.kinds)
                if (cell[1], cell[2]) in _SURFACE_GLOBS
            }
            observed = set(self.observe().deployed)
            assert observed == wanted, f"deployed {sorted(observed)}, model {sorted(wanted)}"
        if "announce" in then:
            assert self.last is not None
            output = " ".join(f"{self.last.stdout}\n{self.last.stderr}".split())
            assert str(then["announce"]) in output, f"I7: not announced: {then['announce']!r}"

    def observe(self) -> Observation:
        project = self.world.project
        deployed: set[str] = set()
        managed: set[str] = set()
        for package, kinds in self.kinds.items():
            for kind in kinds:
                for target in self.model.targets:
                    surface = _SURFACE_GLOBS.get((kind, target))
                    if surface is None:
                        continue
                    pattern, marker = surface if isinstance(surface, tuple) else (surface, "")
                    marker = marker.format(pkg=package)
                    hits = [
                        path
                        for path in project.glob(pattern.format(pkg=package))
                        if path.is_file() and marker in path.read_text(encoding="utf-8")
                    ]
                    if hits:
                        deployed.add(f"{package}/{kind}/{target}")
                        # A shared config file (MCP, LSP) is not owned by one package.
                        if not marker:
                            managed.update(path.relative_to(project).as_posix() for path in hits)
        cache_root = getattr(self.world, "cache_root", None) or self.world.root / "cache"
        state = LifecycleStateSnapshot.capture(
            project,
            surfaces=LifecycleSurfaceRoots(project, self.world.apm_home, cache_root, False),
        )
        return Observation(
            state=state,
            artifacts=ArtifactSnapshotSet.capture({"project": project, "home": self.world.home}),
            deployed=frozenset(deployed),
            deploy_root=project,
            lock=LockFile.read(project / "apm.lock.yaml"),
            managed_paths=frozenset(managed),
            apm_home=apm_home_snapshot(self.world.apm_home),
            consent=ConsentRoots(project, self.world.apm_home, cache_root),
        )

    def _run(
        self,
        line: str,
        *,
        read_only: bool = False,
        paired: Mapping[str, int] | None = None,
        pinned_exit: int | None = None,
    ) -> CommandResult:
        requested = self._requested(driver.command_args(line))
        args = self._args(line)
        fields: dict[str, object] = {
            "forbidden": {"home": ("*",)},
            "allowed": {"home": _PROJECT_HOME_ALLOWED},
            # A dry run is read-only (I5) wherever a row runs it.
            "read_only": read_only or "--dry-run" in args,
            "paired": paired or {},
        }
        if args[0] not in _RECONCILING:
            fields["mutating"] = False
        op = operation_for(args, scope=self.row.scope, **fields)
        frozen = "FROZEN" in op.modifiers
        allowed_exit = (
            frozenset({pinned_exit})
            if pinned_exit is not None
            else expected_exit(args[0], requested, frozen=frozen)
        )
        cells: dict[str, tuple[ExpectedCell, ...]] = {}
        for cell in self.row.known_cells:
            if cell["step"] == line:
                cells[cell["law"]] = (
                    *cells.get(cell["law"], ()),
                    ExpectedCell(_label(cell), cell["match"]),
                )
        converged = self.model.converged and requested == self.model
        model = _RowModel(requested, self.kinds, converged, cells, self.expected_seen)
        before = self.observe()
        result = driver.run(self.world, args, scope=self.row.scope, entry_point=self.entry_point)
        after = self.observe()
        assert result.returncode in allowed_exit, (
            f"R: {line!r} exited {result.returncode}, model expects {sorted(allowed_exit)}\n"
            f"{result.stdout}\n{result.stderr}"
        )
        check_cross_cutting(before, after, result, model, op)
        self._advance(op, requested, result)
        self.last = result
        return result

    def _advance(self, op: Operation, requested: ModelState, result: CommandResult) -> None:
        if result.returncode != 0 or "DRYRUN" in op.modifiers:
            return
        if op.command in _RECONCILING and "FROZEN" not in op.modifiers:
            self.model = requested.installed()
        elif op.command in _RECONCILING:
            self.model = replace(requested, converged=self.model.converged)
        else:
            self.model = requested

    def _requested(self, args: tuple[str, ...]) -> ModelState:
        """The model after the user's request, before the CLI reconciles it."""
        names = [name for name in args[1:] if name in self.kinds]
        command = args[0]
        model = self.model
        if command == "install" and "--trust-bin" in args:
            model = model.trusting_bin()
        if command == "install" and names:
            return model.declare(*names)
        if command == "install":
            return model
        if command == "uninstall":
            return self.model.undeclare(*names)
        if command == "approve":
            return _each(self.model, names, lambda m, n: m.approve(n, self.kinds[n]))
        if command == "deny":
            return _each(self.model, names, lambda m, n: m.deny(n, self.kinds[n]))
        return self.model

    def _args(self, line: str) -> tuple[str, ...]:
        args = driver.command_args(line)
        specs = {name: self.world.packages[name].spec for name in self.kinds}
        return tuple(specs.get(arg, arg) for arg in args)

    def _set_targets(self) -> None:
        manifest = self.world.project / "apm.yml"
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        data["targets"] = list(self.row.targets)
        manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _label(cell: Mapping[str, str]) -> str:
    return f"{cell['id']} (tracking {cell['tracking']})"


def _each(model: ModelState, names, change) -> ModelState:
    for name in names:
        model = change(model, name)
    return model
