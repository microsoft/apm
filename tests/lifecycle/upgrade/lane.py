"""Upgrade lane: run the frozen command sequence on state a producer wrote (#5515 O17).

Design: ``docs/src/content/docs/contributing/release-proof-design.md``, "Lane 2:
upgrade from last tag". An :class:`Engine` is one APM build started through its
shipped ``apm`` command (a producer venv, or the candidate). A :class:`Cell`
pairs a world with a producer and a candidate and records the four runs of the
design: the producer baseline, the candidate on the producer's state, the fresh
control and the producer back on the candidate's state (N-1 -> N -> N-1).

Every command of a sequence starts from the same bytes: the state is saved once
and restored in place before each command, so absolute paths in user-scope
records stay valid.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from apm_cli.utils.file_ops import robust_rmtree
from tests.lifecycle.upgrade.worlds import World
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.lifecycle_evidence import OutputOracleError

SEQUENCE: tuple[tuple[str, ...], ...] = (
    ("install",),
    ("install", "--frozen"),
    ("update", "--yes"),
    ("audit", "--ci"),
    ("list", "--format", "json"),
)
# Caches and clones by exact location under a state root, never durable state; a
# deployed folder that merely shares a name (skills/cache/) is still compared.
_NOISE = (
    "project/.git/",
    "project/apm_modules/",
    "home/.git/",
    "home/apm_modules/",
    "home/.apm/apm_modules/",
    "home/.apm/cache/",
    "home/.apm/logs/",
)


@dataclass(frozen=True)
class Engine:
    """One APM build: a label (its version) and the argv that starts it."""

    label: str
    command: tuple[str, ...]
    env: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Step:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    after: Mapping[str, bytes]
    # The runner's own output oracle (#4113: I6 JSON, I9 traceback) refused it.
    oracle_error: str | None = None

    @property
    def output(self) -> str:
        return self.stdout + self.stderr


@dataclass
class Run:
    """One engine's sequence on one starting state."""

    engine: Engine
    before: Mapping[str, bytes]
    steps: dict[tuple[str, ...], Step] = field(default_factory=dict)

    def step(self, *args: str) -> Step:
        return self.steps[tuple(args)]


LINK = "@symlink"


def snapshot(roots: Mapping[str, Path]) -> dict[str, bytes]:
    """Durable entries under each named root, keyed ``<root>/<posix path>``.

    Files map to their bytes; a link is keyed ``<path>@symlink`` with its target
    (kind and target, as ArtifactSnapshot captures them), so an added, removed,
    repointed or dangling link is a difference.
    """
    files: dict[str, bytes] = {}
    for name, root in roots.items():
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            key = f"{name}/{path.relative_to(root).as_posix()}"
            if key.startswith(_NOISE):
                continue
            if path.is_symlink():
                files[key + LINK] = os.fsencode(os.readlink(path))
            elif path.is_file():
                files[key] = path.read_bytes()
    return files


@contextlib.contextmanager
def saved(roots: Sequence[Path]) -> Iterator[callable]:
    """Save *roots* now; yield a function that restores them byte for byte."""
    keep = Path(tempfile.mkdtemp(prefix="apm-upgrade-state-"))
    try:
        for index, root in enumerate(roots):
            shutil.copytree(root, keep / str(index), symlinks=True)

        def restore() -> None:
            for index, root in enumerate(roots):
                robust_rmtree(root)  # read-only git objects in the APM cache (Windows)
                shutil.copytree(keep / str(index), root, symlinks=True)

        yield restore
    finally:
        robust_rmtree(keep, ignore_errors=True)


def _runner(engine: Engine) -> ApmLifecycleRunner:
    return ApmLifecycleRunner(engine.command, timeout_seconds=180, scenario_timeout_seconds=900)


# Commands without a user-scope form run only in project worlds.
_PROJECT_ONLY = frozenset({"audit"})


def sequence_for(world: World) -> tuple[tuple[str, ...], ...]:
    if not world.scope_args:
        return SEQUENCE
    return tuple(args for args in SEQUENCE if args[0] not in _PROJECT_ONLY)


def run_command(world: World, engine: Engine, args: Sequence[str], env: Mapping[str, str]) -> Step:
    full = (*args, *world.scope_args)
    child = dict(env)
    for name, value in engine.env.items():
        if name == "PYTHONPATH" and child.get(name):
            value = os.pathsep.join([value, child[name]])
        child[name] = value
    try:
        result: CommandResult = _runner(engine).run(
            full, scenario_id=f"upgrade-{world.name}-{engine.label}", cwd=world.cwd, env=child
        )
    except OutputOracleError as error:
        text = str(error)
        code = re.search(r"returncode=(-?\d+)", text)
        return Step(
            tuple(args),
            int(code.group(1)) if code else -1,
            "",
            text,
            snapshot(world.state_roots),
            oracle_error=text.splitlines()[1] if "\n" in text else text,
        )
    _diag_receipt(world, engine, args, child, result)
    return Step(
        tuple(args), result.returncode, result.stdout, result.stderr, snapshot(world.state_roots)
    )


def _diag_receipt(world, engine, args, env, result) -> None:  # DIAGNOSTIC ONLY (do not merge)
    import hashlib
    import json as _json
    import sys as _sys

    text = result.stdout + result.stderr
    found = re.search(r"Invalid local materialization evidence at (.+?\.json)", text)
    if result.returncode == 0 or found is None:
        return
    out = ["", "=== DIAG receipt refusal", f"engine={engine.label} args={tuple(args)} cwd={world.cwd}"]
    out.append(f"PATH has git: {any((Path(p) / 'git.exe').exists() for p in env.get('PATH','').split(os.pathsep) if p)}")
    out.append(f"restore_roots={[str(r) for r in world.restore_roots]}")
    receipt = Path(found.group(1))
    raw = receipt.read_text(encoding="utf-8", errors="replace") if receipt.is_file() else "<missing>"
    out.append(f"receipt {receipt}:\n{raw[:20000]}")
    try:
        data = _json.loads(raw)
    except ValueError:
        data = None
    paths = set()

    def walk(node):
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str) and ("/" in node or "\\" in node):
            paths.add(node)

    walk(data)
    roots = [Path(r).resolve() for r in world.restore_roots]
    for value in sorted(paths):
        for base in (Path(value), Path(world.cwd) / value, receipt.parent.parent.parent / value):
            if base.is_file():
                data_bytes = base.read_bytes()
                inside = any(base.resolve().is_relative_to(r) for r in roots)
                out.append(
                    f"FILE {value} -> {base} sha256={hashlib.sha256(data_bytes).hexdigest()} "
                    f"crlf={b'\r\n' in data_bytes} len={len(data_bytes)} in_restore_roots={inside}"
                )
                break
        else:
            out.append(f"NOFILE {value}")
    print("\n".join(out), file=_sys.stderr)


def run_sequence(
    world: World,
    engine: Engine,
    env: Mapping[str, str],
    sequence: Sequence[tuple[str, ...]] | None = None,
) -> Run:
    """Run each command of *sequence* on its own copy of the current state."""
    sequence = sequence_for(world) if sequence is None else sequence
    run = Run(engine, snapshot(world.state_roots))
    with saved(world.restore_roots) as restore:
        for args in sequence:
            restore()
            run.steps[tuple(args)] = run_command(world, engine, args, env)
        restore()
    return run


def install_state(world: World, engine: Engine, env: Mapping[str, str]) -> Step:
    """*engine* runs ``apm install`` on the world and keeps the state it wrote."""
    step = run_command(world, engine, ("install",), env)
    assert step.returncode == 0, (
        f"{engine.label} could not build world {world.name}:\n{step.output[-6000:]}"
    )
    return step


def env_without_git(env: Mapping[str, str]) -> dict[str, str]:
    """*env* with every PATH entry that holds a ``git`` executable removed."""
    names = ("git.exe", "git.cmd") if os.name == "nt" else ("git",)
    kept = [
        entry
        for entry in env.get("PATH", "").split(os.pathsep)
        if entry and not any((Path(entry) / name).exists() for name in names)
    ]
    return {**env, "PATH": os.pathsep.join(kept)}


def _contained(env: Mapping[str, str], root: Path) -> dict[str, str]:
    """Drop ``*_HOME``, ``*_CONFIG_DIR`` and ``*_AGENT_DIR`` roots outside the world.

    A harness profile root inherited from the runner (``COPILOT_HOME``,
    ``CLAUDE_CONFIG_DIR``, ``CODEX_HOME``, ``PI_CODING_AGENT_DIR``) would send
    user-scope writes to the real machine instead of the world's ``HOME`` (#6371).
    """
    kept = {}
    for name, value in env.items():
        upper = name.upper()
        if upper.endswith(("_HOME", "_CONFIG_DIR", "_AGENT_DIR")) and upper != "HOME":
            if not value or not Path(value).resolve().is_relative_to(root.resolve()):
                continue
        kept[name] = value
    return kept


@contextlib.contextmanager
def serve(world: World) -> Iterator[dict[str, str]]:
    """The child environment for *world*: its served remotes, minus git when it says so."""

    def finish(env: Mapping[str, str]) -> dict[str, str]:
        env = _contained(env, world.sel.isolated.root)
        return env_without_git(env) if world.no_git else env

    if world.sel.published:
        with world.sel.serve() as env:
            yield finish(env)
        return
    yield finish({**world.sel.isolated.subprocess_env(), "APM_E2E_TESTS": "1"})


@dataclass
class Cell:
    """One world x producer x candidate, with the four runs of the design."""

    world: str
    producer: Engine
    candidate: Engine
    baseline: Run | None = None
    upgraded: Run | None = None
    control: Run | None = None
    roots: tuple[str, str] = ("", "")
    producer_state: Mapping[str, bytes] = field(default_factory=dict)
    back: dict[tuple[str, ...], Step] = field(default_factory=dict)
    candidate_state: Mapping[str, bytes] = field(default_factory=dict)
    prep: Step | None = None
    lock_version_advanced: bool = False


def _lock_version(state: Mapping[str, bytes]) -> str | None:
    import yaml

    for key, raw in state.items():
        if key.rsplit("/", 1)[-1] == "apm.lock.yaml":
            return str((yaml.safe_load(raw) or {}).get("lockfile_version"))
    return None


def run_upgrade_cell(root: Path, world_name: str, producer: Engine, candidate: Engine) -> Cell:
    """Steps 1 to 4 of lane 2 for one world (see the module doc)."""
    from tests.lifecycle.upgrade.worlds import build_world, shared_targets
    from tests.utils.skill_selection_world import SkillSelectionWorld

    cell = Cell(world_name, producer, candidate)
    # The same target set for the producer's world and the candidate's control.
    targets = shared_targets(producer_target_names(producer)) if world_name == "targets" else None
    sel = SkillSelectionWorld.create(root / "upgraded", producer.command)
    world = build_world(world_name, sel, targets)
    with serve(world) as env:
        install_state(world, producer, env)
        cell.producer_state = snapshot(world.state_roots)
        cell.baseline = run_sequence(world, producer, env)
        cell.upgraded = run_sequence(world, candidate, env)
        # Step 4 needs the candidate's state: without it the cell probes nothing,
        # so a failed preparation is a finding, never a skipped U4.
        cell.prep = run_command(world, candidate, ("install",), env)
        if cell.prep.returncode == 0:
            cell.candidate_state = snapshot(world.state_roots)
            cell.lock_version_advanced = _lock_version(cell.producer_state) != _lock_version(
                cell.candidate_state
            )
            back = [("install", "--frozen")]
            if not world.scope_args:
                back.append(("audit", "--ci"))
            cell.back = run_sequence(world, producer, env, back).steps
    control_sel = SkillSelectionWorld.create(root / "control", candidate.command)
    control = build_world(world_name, control_sel, targets)
    with serve(control) as env:
        cell.control = run_sequence(control, candidate, env, [("install",)])
    cell.roots = (str(sel.isolated.root), str(control_sel.isolated.root))
    return cell


def findings(cell: Cell) -> list[str]:
    """Every U1 to U4 finding for *cell*; empty means the law holds."""
    from tests.lifecycle.upgrade import oracles

    upgraded = cell.upgraded.step("install").after
    out = oracles.u1_no_churn(cell.producer_state, upgraded)
    control = cell.control.step("install")
    if control.returncode != 0:
        # No reference without a successful fresh install: an error, never a pass.
        out.append(
            f"U2 control 'install' by {cell.candidate.label} exit {control.returncode}: "
            f"{control.output[-800:]}"
        )
    out += oracles.u2_control_equality(upgraded, control.after, roots=cell.roots)
    out += oracles.u3_exit_parity(cell.baseline, cell.upgraded)
    # Every other command's post-state against the producer's own run of it: a
    # command that damages state with matching output is still caught.
    for args, step in cell.upgraded.steps.items():
        base = cell.baseline.steps.get(args)
        if args == ("install",) or base is None:
            continue
        out += oracles.u1_command_state(args, base.after, step.after)
    probes = [
        ("control", cell.candidate.label, control),
        *(("back", cell.producer.label, step) for step in cell.back.values()),
    ]
    out += [
        f"U3 '{' '.join(step.args)}' output oracle ({where}, {label}): {step.oracle_error}"
        for where, label, step in probes
        if step.oracle_error
    ]
    if cell.prep is None or cell.prep.returncode != 0:
        exit_code = "not run" if cell.prep is None else f"exit {cell.prep.returncode}"
        out.append(
            f"U4 not probed: the candidate's 'install' preparing the downgrade probes {exit_code}"
        )
    elif cell.prep.oracle_error:
        out.append(
            f"U3 'install' output oracle (prep, {cell.candidate.label}): {cell.prep.oracle_error}"
        )
    if ("install", "--frozen") in cell.back:
        frozen = cell.back[("install", "--frozen")]
        known = [
            row
            for row in oracles.INCOMPATIBILITIES
            if row.step == "install --frozen" and row.applies(cell.producer.label, cell.world)
        ]
        if known:
            out += oracles.documented_refusal(frozen, known[0])
        else:
            out += oracles.u4a_frozen_tolerance(
                frozen,
                lock_version_advanced=cell.lock_version_advanced,
                before=cell.candidate_state,
            )
    if ("audit", "--ci") in cell.back:
        out += oracles.u4b_audit_certification(
            cell.back[("audit", "--ci")],
            lock_version_advanced=cell.lock_version_advanced,
            before=cell.candidate_state,
        )
    return out


def _launcher():
    try:
        from tests.utils import apm_launcher
    except ImportError:  # #6346 (the shipped-entry launcher) not merged yet
        return None
    return apm_launcher


def candidate_engine(*, instrumented: bool = False) -> Engine:
    """The candidate through the shipped ``apm`` command (#6295 launcher).

    *instrumented* selects a Python console script, never a packaged binary:
    a seeded fault loads through ``sitecustomize``, which a frozen binary never
    imports.
    """
    launcher = _launcher()
    if launcher is not None:
        return Engine("candidate", launcher.apm_command(instrumented=instrumented))
    binary = os.environ.get("APM_BINARY_PATH")
    if binary and not instrumented:
        # Resolved here: the runner starts it from the world's working directory.
        return Engine("candidate", (str(Path(binary).resolve()),))
    import sysconfig

    script = Path(sysconfig.get_path("scripts")) / ("apm.exe" if os.name == "nt" else "apm")
    assert script.is_file(), f"no apm console script at {script}; run 'uv sync'"
    return Engine("candidate", (str(script),))


def producer_target_names(producer: Engine) -> frozenset[str]:
    """The target names *producer* (a pinned release, by its label) accepts."""
    from tests.lifecycle.upgrade.producers import producer_targets

    return producer_targets(producer.label)


def producer_engine(version: str) -> Engine:
    """A pinned previous release, from its clean venv's shipped ``apm`` command."""
    from tests.lifecycle.upgrade.producers import producer_venv

    venv = producer_venv(version)
    launcher = _launcher()
    if launcher is not None:
        return Engine(version, launcher.apm_command(venv=venv))
    script = (
        venv / ("Scripts" if os.name == "nt" else "bin") / ("apm.exe" if os.name == "nt" else "apm")
    )
    return Engine(version, (str(script),))
