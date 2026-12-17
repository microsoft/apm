"""CONSENT-COVERS-DEPLOY when consent changes while the install question is open (R4).

PROMISE: P-INV-I11 -- every executable an install leaves on disk is disclosed and
approved, and the stores never keep an approval the user's latest consent
withdrew (source: tests/lifecycle/consent_law.py; CHANGELOG #6940 "commit-time
consent compares per package identity").

The CONSENT_IDENTITY axis (``generator/axes.consent_identity_cells``) names how
the consent that already exists spells the package (plain, versioned alias,
content-bound) and the actor that changes it while ``apm install`` asks
"Trust ...? [y/N]" on a terminal. The user answers yes; the actor saves its
change before the answer lands. A ``ConsentLedger`` records both in order: the
yes covers what that one install deploys, the concurrent change wins for what
the stores keep. Then a plain ``apm install`` reconciles, and I11 judges both
steps (``check_cross_cutting``).

Seed 11 (#6940 review, executables:1793): a revoke of, or a deny under, the
versioned alias ``lifecycle/p-exec#1.0.0`` while the question was open let the
commit save the ``lifecycle/p-exec`` replacement anyway, so the next install kept
executables whose consent was withdrawn.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import consent_law, driver, oracles
from tests.lifecycle.generator.axes import (
    CONSENT_ACTOR_CHANGES,
    CONSENT_EXCLUDED,
    CONSENT_IDENTITY,
    consent_identity_cells,
)
from tests.lifecycle.world import World
from tests.lifecycle.world.builder import WORLD_COLUMNS
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pty = pytest.importorskip("pty")  # no pseudo-terminals on Windows

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.platform_sensitive,
    pytest.mark.promise("P-INV-I11"),
]

_IDENTITY = "lifecycle/p-exec"
_QUESTION = b"[y/N]"
_HOLD_S = 1.0
# What the yes grants: every type p-exec declares (hook, MCP server, bin).
_ANSWERED = ("hooks", "mcp", "bin")
# The spelling of the consent that exists before the question, per identity value.
_STORED_KEY = {
    "plain": _IDENTITY,
    "versioned-alias": f"{_IDENTITY}#1.0.0",
}


class _Model:
    """The oracle model of a step whose surfaces I11 judges from disk."""

    def allowed_surfaces(self) -> frozenset[str]:
        return frozenset()

    def converged_before(self) -> bool:
        return False

    def expected_cells(self, op, before, after, result):
        return {}

    def record_expected(self, cell_id: str) -> None:
        raise AssertionError(cell_id)


def _observe(world: World, roots: consent_law.ConsentRoots) -> oracles.Observation:
    from apm_cli.deps.lockfile import LockFile

    project = world.project
    return oracles.Observation(
        state=LifecycleStateSnapshot.capture(project),
        artifacts=ArtifactSnapshotSet.capture({"project": project, "home": world.home}),
        deployed=frozenset(),
        deploy_root=project,
        lock=LockFile.read(project / "apm.lock.yaml"),
        consent=roots,
    )


def _on_terminal(world: World, args: tuple[str, ...], before_answer: Callable[[], None]):
    """``apm <args>`` on a pseudo-terminal, through the driver's entry point; answer
    the first trust question yes after *before_answer* ran."""
    env = driver.driver_env(world.env)
    for name in ("CI", "APM_NON_INTERACTIVE", "APM_PROGRESS", "GITHUB_ACTIONS"):
        env.pop(name, None)
    env.update({"TERM": "xterm-256color", "COLUMNS": str(WORLD_COLUMNS), "LINES": "40"})
    controller, worker = pty.openpty()
    try:
        proc = subprocess.Popen(
            (*driver.driver_command(), *args),
            cwd=world.project,
            env=env,
            stdin=worker,
            stdout=worker,
            stderr=worker,
            close_fds=True,
        )
    finally:
        os.close(worker)
    output, asked_at, answered = bytearray(), None, False
    deadline = time.monotonic() + driver.TIMEOUT_SECONDS
    try:
        while time.monotonic() < deadline:
            ready, _, _ = select.select([controller], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(controller, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
            if not answered and asked_at is None and _QUESTION in output:
                asked_at = time.monotonic()
            if not answered and asked_at is not None and time.monotonic() - asked_at >= _HOLD_S:
                before_answer()
                os.write(controller, b"y\n")
                answered = True
            if not ready and proc.poll() is not None:
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        os.close(controller)
        code = proc.wait(timeout=30)
    text = output.decode("utf-8", "replace").replace("\r\n", "\n")
    assert answered, f"the install never asked the trust question:\n{text}"
    return CommandResult(("apm", *args), code, text, "", world.project)


def _config(world: World) -> Path:
    return world.apm_home / "config.json"


def _write_store(world: World, allow: dict, deny: dict) -> None:
    path = _config(world)
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data["executables"] = {"allow": allow, "deny": deny}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _declare(world: World) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["apm"] = [f"{_IDENTITY}#v1.0.0"]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


def _actor(world: World, ledger: consent_law.ConsentLedger, stored: str, change: str):
    """The actor that saves *change* of the *stored* consent while the question is open."""

    def act() -> None:
        if change == "revoke":
            _write_store(world, {}, {})
            ledger.concurrent(_IDENTITY, ("hooks",), granted=False)
        elif change == "deny":
            _write_store(world, {stored: {"hooks": True}}, {stored: {"hooks": True}})
            ledger.concurrent(_IDENTITY, ("hooks",), granted=False)

    return act


def _judge(world: World, roots, argv: tuple[str, ...], run) -> CommandResult:
    before = _observe(world, roots)
    result = run()
    after = _observe(world, roots)
    op = oracles.operation_for(argv)
    oracles.check_cross_cutting(before, after, result, _Model(), op)
    return result


@pytest.mark.parametrize(
    ("identity", "change"),
    consent_identity_cells(),
    ids=lambda value: value,
)
def test_consent_changed_while_the_question_is_open_is_what_the_stores_keep(
    lifecycle_world: World, identity: str, change: str
) -> None:
    """Seed 11 cells: [versioned-alias-revoke] and [versioned-alias-deny] (#6940
    review); [*-none] are the controls where nobody changes consent meanwhile."""
    assert change in CONSENT_ACTOR_CHANGES
    world = lifecycle_world
    stored = _STORED_KEY[identity]
    _write_store(world, {stored: {"hooks": True}}, {})
    _declare(world)
    ledger = consent_law.ConsentLedger()
    ledger.change(_IDENTITY, ("hooks",), granted=True)
    roots = consent_law.ConsentRoots(
        world.project, world.apm_home, world.root / "cache", ledger=ledger
    )

    def ask() -> CommandResult:
        ledger.answer(_IDENTITY, _ANSWERED)
        return _on_terminal(world, ("install",), _actor(world, ledger, stored, change))

    asked = _judge(world, roots, ("install",), ask)
    assert asked.returncode == 0, asked.stdout
    ledger.end_step()

    settled = _judge(world, roots, ("install",), lambda: driver.run(world, ("install",)))
    assert settled.returncode == 0, settled.stdout + settled.stderr


def test_every_consent_identity_is_a_cell_or_a_proven_exclusion(lifecycle_world: World) -> None:
    """CIC1: content-bound consent belongs only to a local bundle, whose install on a
    terminal asks no trust question; if it ever asks, this fails and the content-bound
    cells join the axis."""
    assert {cell[0] for cell in consent_identity_cells()} | set(CONSENT_EXCLUDED) == set(
        CONSENT_IDENTITY
    )
    assert set(_STORED_KEY) == {cell[0] for cell in consent_identity_cells()}
    world = lifecycle_world
    bundle = world.packages["p-exec:bundle"].spec

    def never_asked() -> None:
        raise AssertionError("a local bundle install asked a trust question")

    with pytest.raises(AssertionError, match="never asked the trust question") as refused:
        _on_terminal(world, ("install", bundle), never_asked)
    assert "To approve this exact local bundle's hooks, run:" in str(refused.value)
    assert "@sha256:" in str(refused.value)  # the content-bound key it names
