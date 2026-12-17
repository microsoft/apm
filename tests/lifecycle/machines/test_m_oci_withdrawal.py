"""M-OCI-WITHDRAWAL: the status history of one pinned OCI digest (#6989 promises 6, 7).

PROMISE: P-OCI-06-withdrawn-blocks-and-is-remembered -- a withdrawn digest
blocks pinned and under --frozen, and a seen withdrawal survives an outage
and --offline (source: microsoft/apm#6989 promise 6).
PROMISE: P-OCI-07-bad-status-never-overridable -- a rolled-back record or a
publisher record that clears never allows (source: #6989 promise 7).
CELL: OP=install (then install --frozen) SRC=oci TGT=copilot+claude
GATE=status-history; NET in {reachable, outage, offline}.
OWNER: ``apm_cli.deps.oci.status.evaluate`` through ``install.fetch_verified``.

Rules publish one status record at a time (operator active, deprecated or
withdrawn; a publisher withdrawal; a publisher "clear"; a replay of an older
record), take the status source down or bring it back, and install online or
offline. After every install:

- the CLI reports the owner twin's verdict (``_oci_kit.assert_verdict``);
- a refused install writes nothing; an allowed one deploys to both agents and
  locks the digest (``assert_nothing_written`` / ``assert_deployed``);
- MODEL (from the spec, not the owner): once an install has seen an authentic
  withdrawal at sequence N, no install allows until an operator record with a
  sequence above N is served and seen.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from hypothesis import Phase, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, rule, run_state_machine_as_test

from tests.lifecycle.machines._kit import WorldPool, machine_settings
from tests.lifecycle.security import _oci_kit as kit
from tests.lifecycle.world import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-OCI-06-withdrawn-blocks-and-is-remembered",
        "P-OCI-07-bad-status-never-overridable",
        "P-INV-I7",
    ),
]


class OciWithdrawalMachine(RuleBasedStateMachine):
    def __init__(self, pool: WorldPool, scratch: Path, runs: list) -> None:
        super().__init__()
        self.runs = runs
        self.pool = pool
        self.scratch = scratch
        self.cell: kit.OciCell | None = None
        self.sequence = 0
        self.served: tuple[str, str, int] | None = None  # (authority, status, sequence)
        self.history: list[dict] = []
        self.withdrawn_at: int | None = None
        self.down = False

    @initialize()
    def world(self) -> None:
        world: World = self.pool.fresh()
        self.cell = kit.start(world, self.scratch / world.root.name)
        self.cell.configure(status=self.cell.origin)
        self.cell.trust()
        self.cell.declare()
        # Every example starts from a real first install (an operator says active).
        self.operator_record("active")
        self.install(offline=False)

    def _serve(self, signer, status: str, sequence: int, authority: str) -> None:
        entry = signer.status_entry(self.cell.artifact.digest, status, sequence)
        self.history.append(entry)
        self.cell.origin.serve_status(self.cell.artifact.digest, entry)
        self.served = (authority, status, sequence)

    @rule(status=st.sampled_from(["active", "deprecated", "withdrawn"]))
    def operator_record(self, status: str) -> None:
        self.sequence += 1
        self._serve(self.cell.operator, status, self.sequence, "operator")

    @rule()
    def publisher_withdraws(self) -> None:
        self.sequence += 1
        self._serve(self.cell.publisher, "withdrawn", self.sequence, "publisher")

    @rule()
    def publisher_tries_to_clear(self) -> None:
        self.sequence += 1
        self._serve(self.cell.publisher, "active", self.sequence, "publisher")

    @rule()
    def older_record_replayed(self) -> None:
        if len(self.history) > 1:
            self.cell.origin.serve_status(self.cell.artifact.digest, self.history[0])
            self.served = ("replay", "", 0)

    @rule(down=st.booleans())
    def status_source(self, down: bool) -> None:
        self.down = down
        self.cell.origin.set_status_down(down)

    @rule(offline=st.booleans())
    def install(self, offline: bool) -> None:
        cell = self.cell
        locked = (cell.world.project / "apm.lock.yaml").is_file()
        flags = (*((kit.FROZEN,) if locked else ()), *((kit.OFFLINE,) if offline else ()))
        if offline and not locked:
            return
        expected = cell.owner(offline=offline)
        before = cell.snapshot()

        run = cell.install(*flags)
        self.runs.append(run.result)

        if expected.allowed:
            kit.assert_deployed(cell, run, before, expected)
        else:
            kit.assert_nothing_written(cell, run, before, expected)
        reached = not offline and not self.down and self.served is not None
        authority, status, sequence = self.served or ("", "", 0)
        if reached and status == "withdrawn":
            self.withdrawn_at = max(self.withdrawn_at or 0, sequence)
        elif reached and authority == "operator" and sequence > (self.withdrawn_at or 0):
            self.withdrawn_at = None
        if self.withdrawn_at is not None:
            assert not expected.allowed, (self.withdrawn_at, self.served, expected)

    def teardown(self) -> None:
        if self.cell is not None:
            self.cell.close()


def test_withdrawal_history_never_allows_a_seen_uncleared_withdrawal(
    lifecycle_template: World, tmp_path: Path
) -> None:
    pool = WorldPool(lifecycle_template, tmp_path / "worlds")
    counter = itertools.count()
    runs: list = []

    def machine() -> OciWithdrawalMachine:
        return OciWithdrawalMachine(pool, tmp_path / f"scratch-{next(counter)}", runs)

    # Generate only: a red CLI fails at its first install, and shrinking would
    # re-clone a world per attempt for no smaller counterexample.
    run_state_machine_as_test(
        machine,
        settings=settings(
            machine_settings(pr_examples=2, nightly_examples=8, steps=8),
            phases=(Phase.generate,),
        ),
    )

    # Not vacuous: every example drove real installs, each allowed or blocked.
    assert runs and all(result.returncode in (0, 1) for result in runs), runs
