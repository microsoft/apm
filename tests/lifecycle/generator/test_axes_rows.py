"""Run the AX covering rows through the real CLI, one shard per CI job.

Selection comes from the environment, so ordinary test runs collect no row:
``AX_SHARD=i/N`` (0-based) picks a contiguous slice of ``axes.rows()``,
``AX_KEYS`` (whitespace-separated row keys) replaces the array with exactly
those rows (re-running an old row id after the array moved), ``AX_FILTER``
(a regex over the row key or id) narrows it, ``AX_MAX_ROWS`` caps it
(sample shards). Each row composes the network world (``network``) and the
file world (``worlds_file``). A tree that does not ship a world module reports
the row N/A with that reason; any other import or world error fails the row.
A world that cannot build a row returns ``na``: the row is
reported N/A (skipped with an ``N/A:`` reason), never PASS. Outcomes go to
``$AX_RESULTS`` as JSON lines for ``axes_summary``.
"""

from __future__ import annotations

import importlib
import json
import os
import re
from pathlib import Path

import pytest

from tests.lifecycle.generator import axes
from tests.lifecycle.generator.axes_exec import AxContext, RowOutcome, execute, write_result
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-INV-I2",
        "P-INV-I7",
        "P-LAW-transaction.failed_command_preserves_state",
    ),
]


def _selected() -> tuple[axes.AxRow, ...]:
    spec = os.environ.get("AX_SHARD")
    if not spec:
        return ()
    index, count = (int(part) for part in spec.split("/", 1))
    keys = os.environ.get("AX_KEYS", "").split()
    pool = tuple(axes.row_from_key(key) for key in keys) if keys else None
    chosen = axes.shard(index, count, pool)
    pattern = os.environ.get("AX_FILTER")
    if pattern:
        chosen = tuple(
            row for row in chosen if re.search(pattern, row.key) or re.search(pattern, row.id)
        )
    limit = os.environ.get("AX_MAX_ROWS")
    return chosen[: int(limit)] if limit else chosen


def _record_selection(rows: tuple[axes.AxRow, ...]) -> None:
    """Write the ids this shard selected next to ``$AX_RESULTS`` for ``axes_summary``."""
    spec, results = os.environ.get("AX_SHARD"), os.environ.get("AX_RESULTS")
    if not (spec and results):
        return
    narrowed = any(os.environ.get(name) for name in ("AX_KEYS", "AX_FILTER", "AX_MAX_ROWS"))
    path = Path(results).parent / f"selected-{spec.replace('/', '-of-')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"shard": spec, "narrowed": narrowed, "ids": [row.id for row in rows]}),
        encoding="utf-8",
    )


ROWS = _selected()
_record_selection(ROWS)
# A row command takes ~2 s; a hang (e.g. a read blocked on a FIFO) is a red, so
# fail it fast instead of burning the shard on the runner's 120 s default.
COMMAND_TIMEOUT = float(os.environ.get("AX_COMMAND_TIMEOUT", "45"))


WORLD_MODULES = ("network", "worlds_file")


def _world(module: str):
    return importlib.import_module(f"tests.lifecycle.generator.{module}")


def _absent_worlds() -> list[str]:
    """World modules this tree does not ship (an import error inside one is not absence)."""
    absent = []
    for module in WORLD_MODULES:
        name = f"tests.lifecycle.generator.{module}"
        try:
            loaded = importlib.import_module(name)
        except ModuleNotFoundError as error:
            if error.name != name:
                raise
            absent.append(module)
            continue
        if getattr(loaded, "__file__", None) is None:
            # A directory left without its sources (e.g. only __pycache__).
            absent.append(module)
    return absent


@pytest.fixture(scope="session")
def net_worlds(tmp_path_factory: pytest.TempPathFactory):
    """One shared network world per HOST (rows are sorted by HOST)."""
    worlds: dict[str, object] = {}

    def get(host: str) -> object:
        if host not in worlds:
            worlds[host] = _world("network").net_world(host, tmp_path_factory.mktemp(f"net-{host}"))
        return worlds[host]

    yield get
    for world in worlds.values():
        close = getattr(world, "close", None)
        if close:
            close()


@pytest.mark.parametrize("row", ROWS, ids=[row.id for row in ROWS])
def test_ax_row(row: axes.AxRow, tmp_path: Path, net_worlds, lifecycle_entry_point) -> None:
    absent = _absent_worlds()
    if absent:
        write_result(
            RowOutcome(
                row.id, row.cell, status="N/A", reason=f"world modules not in this tree: {absent}"
            )
        )
        pytest.skip(f"N/A: world modules not in this tree: {absent}")
    try:
        outcome = _run(row, tmp_path, net_worlds, lifecycle_entry_point)
    except Exception as error:
        # A world that raises is a FAIL with evidence, never a silent gap in the summary.
        write_result(RowOutcome(row.id, row.cell, status="FAIL", problems=[repr(error)[:600]]))
        raise
    write_result(outcome)
    detail = f"{row.key}\ncommand: {' '.join(outcome.command)}\nexpected: {outcome.expected}"
    if outcome.status == "N/A":
        pytest.skip(f"N/A: {outcome.reason}")
    assert outcome.exit_code is not None, f"the measured command never ran\n{detail}"
    assert outcome.asserted, f"no oracle asserted\n{detail}"
    assert outcome.status == "PASS", "\n".join([detail, *outcome.problems])


def _run(row: axes.AxRow, tmp_path: Path, net_worlds, entry_point) -> RowOutcome:
    network, files = _world("network"), _world("worlds_file")
    roots = {name: tmp_path / name for name in ("project", "home", "cache")}
    for path in roots.values():
        path.mkdir()
    ctx = AxContext(
        row=row,
        tmp=tmp_path,
        runner=ApmLifecycleRunner(
            entry_point,
            timeout_seconds=COMMAND_TIMEOUT,
            scenario_timeout_seconds=COMMAND_TIMEOUT * 4,
        ),
        net_world=net_worlds(row.cell["HOST"]),
        **roots,
    )
    return execute(
        ctx,
        (
            ("net", network.net_prepare(row, ctx), network.net_check),
            ("file", files.file_prepare(row, ctx), files.file_check),
        ),
    )
