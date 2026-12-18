"""Promise obligations and the receipt ratchet of the lifecycle family (#4093).

The universe of obligations is the invariant x operation APPLY table in
``tests/quality/promise_obligations.json`` plus the GATE cells in
``tests/quality/gate_cell_obligations.json``. Every obligation is either
``required`` (it names the witness test whose oracle receipts must cover it)
or in the ``baseline`` of still-uncovered obligations (it names the lane and
issue that will cover it). The 0.37 release needs an empty baseline.

``ReceiptWitnessPlugin`` fails a passing witness test whose receipts do not
cover its required obligations, so the ratchet holds inside the existing
lifecycle shards.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.lifecycle import receipts

if TYPE_CHECKING:
    from tests.lifecycle.harness_ratchet import Ratchet

QUALITY_DIR = Path(__file__).parents[1] / "quality"
OBLIGATIONS_PATH = QUALITY_DIR / "promise_obligations.json"
GATE_CELLS_PATH = QUALITY_DIR / "gate_cell_obligations.json"
# Required witnesses and known-failing cells of the generated obligation space
# (security tables and journey step oracles, ``tests/lifecycle/obligation_space.py``).
GENERATED_PATH = QUALITY_DIR / "generated_obligations.json"
# The generated lifecycle interaction obligations (tests/lifecycle/generator, #4099).
LIFECYCLE_PATH = QUALITY_DIR / "lifecycle_obligations.json"
# An e2e-evidence receipt also proves an e2e obligation; unit stands apart.
_STRENGTH_RANK = {"e2e": 1, "e2e-evidence": 2}
# The oracle id ``oracles.check_obligation`` writes; mirrors oracles.OBLIGATION_ORACLE.
OBLIGATION_ORACLE = "OBLIGATION"
# The single promise catalog; every promise id resolves here and nowhere else.
PROMISE_CATALOG_PATH = QUALITY_DIR / "promise-catalog.json"
PROMISE_PREFIX = "P-INV-"
# The I7 promise is about failed commands, so only a refusal witnesses it.
_REFUSAL_LAWS = frozenset({"I7", "C"})
# I3 is an agreement between two commands; the paired probe witnesses both.
_PAIRED_LAWS = frozenset({"I3"})


@dataclass(frozen=True)
class Obligation:
    """One promise cell a receipt must cover."""

    id: str
    law: str | None = None
    op: str | None = None
    cell: str | None = None
    # Required strength of a generated obligation; None for invariant and GATE rows.
    strength: str | None = None
    # Other obligation ids whose receipts discharge this one (a machine cell that
    # implies a generated lifecycle cell, tests/lifecycle/generator/witnesses.py).
    aliases: tuple[str, ...] = ()

    @property
    def promise(self) -> str | None:
        """The catalog promise id this obligation discharges (None for a GATE cell)."""
        return f"{PROMISE_PREFIX}{self.law}" if self.law else None

    @property
    def outcome(self) -> str:
        if self.law in _REFUSAL_LAWS:
            return "refusal"
        return "success" if self.law else "any"

    def covered_by(self, receipt: receipts.Receipt) -> bool:
        if self.strength is not None:
            return (
                receipt.oracle_id == OBLIGATION_ORACLE
                and receipt.params.get("obligation") in (self.id, *self.aliases)
                and _meets(receipt.params.get("strength"), self.strength)
                # A cell is credited only for the dimensions the step varied (#5511).
                and not receipts.unexercised_dimensions(self.id, receipt.params)
                and not receipts.unexercised_dimensions(
                    str(receipt.params["obligation"]), receipt.params
                )
            )
        if self.outcome not in ("any", receipt.outcome):
            return False
        params = receipt.params
        if self.cell is not None:
            return self.cell in params.get("cells", ())
        participants = {params.get("op")}
        if self.law in _PAIRED_LAWS:
            participants.update(params.get("paired", ()))
        return receipt.oracle_id == self.law and self.op in participants


@dataclass(frozen=True)
class Catalog:
    """The obligation universe and its required / baseline split."""

    obligations: Mapping[str, Obligation]
    required: Mapping[str, str]
    baseline: Mapping[str, str]
    lanes: Mapping[str, str]
    raw: Mapping[str, object]
    # The generated space: its own universe, required witnesses, baseline lanes
    # and known-failing cells. A known-failing cell earns no receipt; it is
    # tracked apart from the baseline so a release gate can count it separately.
    generated: Mapping[str, Obligation] = field(default_factory=dict)
    generated_required: Mapping[str, str] = field(default_factory=dict)
    generated_baseline: Mapping[str, str] = field(default_factory=dict)
    known_failing: Mapping[str, str] = field(default_factory=dict)

    @cached_property
    def _by_witness(self) -> Mapping[str, tuple[Obligation, ...]]:
        index: dict[str, list[Obligation]] = {}
        for key, witness in self.required.items():
            index.setdefault(witness, []).append(self.obligations[key])
        for key, witness in self.generated_required.items():
            index.setdefault(receipts.normalize_node(witness), []).append(self.generated[key])
        return {witness: tuple(items) for witness, items in index.items()}

    def witnessed_by(self, node: str) -> tuple[Obligation, ...]:
        return self._by_witness.get(receipts.normalize_node(node), ())


def promise_ids(path: Path = PROMISE_CATALOG_PATH) -> frozenset[str]:
    """Every promise id of the catalog."""
    return frozenset(json.loads(path.read_text(encoding="ascii"))["promises"])


def invariant_op_id(law: str, op: str) -> str:
    return f"{PROMISE_PREFIX}{law}|op:{op}"


def load_catalog(
    path: Path = OBLIGATIONS_PATH,
    gate_cells_path: Path = GATE_CELLS_PATH,
    generated_path: Path = GENERATED_PATH,
) -> Catalog:
    data = json.loads(path.read_text(encoding="ascii"))
    obligations: dict[str, Obligation] = {}
    for law, ops in data["invariant_ops"].items():
        for op in ops:
            key = invariant_op_id(law, op)
            obligations[key] = Obligation(key, law=law, op=op)
    for cell in json.loads(gate_cells_path.read_text(encoding="ascii"))["cells"]:
        obligations[cell] = Obligation(cell, cell=cell)
    generated, required, baseline, known = load_generated(generated_path)
    return Catalog(
        obligations,
        data["required"],
        data["baseline"],
        data["lanes"],
        data,
        generated=generated,
        generated_required=required,
        generated_baseline=baseline,
        known_failing=known,
    )


def _meets(earned: object, required: str) -> bool:
    if earned == required:
        return True
    return (
        required in _STRENGTH_RANK
        and _STRENGTH_RANK.get(str(earned), 0) >= _STRENGTH_RANK[required]
    )


def load_generated(
    path: Path = GENERATED_PATH,
    lifecycle_path: Path = LIFECYCLE_PATH,
    harness: Ratchet | None = None,
) -> tuple[dict[str, Obligation], dict[str, str], dict[str, str], dict[str, str]]:
    """The generated universe, its required witnesses, baseline lanes and known-failing cells.

    The security and journey space is derived from its model export plus the
    required / known_failing lists of *path*: its baseline is every id that is
    neither required nor known failing, mapped to the lane that owns it. The
    lifecycle interaction space (*lifecycle_path*, written by
    ``python -m tests.lifecycle.generator``) states each id's status itself.
    *harness* is the harness ratchet to merge (default: the committed one).
    """
    from tests.lifecycle.obligation_space import generated_obligations

    rows = generated_obligations()
    universe = {key: Obligation(key, strength=strength) for key, (strength, _) in rows.items()}
    data = json.loads(path.read_text(encoding="ascii")) if path.is_file() else {}
    required = dict(data.get("required", {}))
    if harness is None:
        from tests.lifecycle.harness_ratchet import load_ratchet

        harness = load_ratchet()
    required.update(harness.required)
    known = dict(data.get("known_failing", {}))
    known.update(harness.known_failing)
    baseline = {
        key: lane for key, (_, lane) in rows.items() if key not in required and key not in known
    }
    lifecycle = (
        json.loads(lifecycle_path.read_text(encoding="ascii"))["obligations"]
        if lifecycle_path.is_file()
        else {}
    )
    clash = sorted(set(lifecycle) & set(universe))
    assert not clash, f"lifecycle and security obligation ids collide: {clash[:5]}"
    for key, entry in lifecycle.items():
        universe[key] = Obligation(
            key, strength=entry["strength"], aliases=tuple(entry.get("credited_by", ()))
        )
        if entry["status"] == "required":
            required[key] = entry["witness"]
        elif entry["status"] == "known-failing":
            known[key] = entry["tracking"]
        else:
            baseline[key] = entry["lane"]
    return universe, dict(sorted(required.items())), baseline, dict(sorted(known.items()))


def uncovered(obligations: Iterable[Obligation], earned: Collection[receipts.Receipt]) -> list[str]:
    """Ids of *obligations* that no receipt in *earned* covers."""
    return [item.id for item in obligations if not any(item.covered_by(r) for r in earned)]


# The only witnesses allowed to skip a required cell, under the binary driver only and
# with exactly this reason: their probe is a sitecustomize that the engine entry loads
# and a frozen binary does not (#6389). The engine-driver lanes run them.
ENGINE_ONLY_PROBE = "open probe loads only via the engine entry (sitecustomize)"
BINARY_DRIVER_SKIPS: Mapping[str, str] = {
    "tests/lifecycle/scenarios/test_list_conformance.py::test_hc_list_12": ENGINE_ONLY_PROBE,
}


def binary_driver_skip(
    node: str, reason: str, allowed: Mapping[str, str] = BINARY_DRIVER_SKIPS
) -> bool:
    """*node* skipped for its allowlisted reason while the binary driver is selected."""
    from tests.lifecycle.driver import selected_driver

    expected = allowed.get(node.split("[", 1)[0])
    return (
        expected is not None
        and selected_driver() == "binary"
        and reason.removeprefix("Skipped: ") == expected
    )


def skipped_witness_failure(
    catalog: Catalog,
    node: str,
    reason: str,
    no_skip: Collection[str],
    allowed: Mapping[str, str] = BINARY_DRIVER_SKIPS,
) -> str | None:
    """Why a skipped *node* fails the ratchet: it witnesses cells that may never skip.

    A required harness conformance cell must earn a passing receipt; a cell that
    does not apply leaves through the contract (``applies()``), never through a
    run-time skip. The one exception is ``BINARY_DRIVER_SKIPS``: named witnesses,
    the binary driver, the exact reason.
    """
    cells = sorted(item.id for item in catalog.witnessed_by(node) if item.id in no_skip)
    if not cells or binary_driver_skip(node, reason, allowed):
        return None
    return (
        f"{node} is the witness of {len(cells)} required cell(s) and was skipped "
        f"({reason or 'no reason given'}); a required cell needs a passing receipt:\n  "
        + "\n  ".join(cells)
    )


def witness_failure(
    catalog: Catalog, node: str, earned: Collection[receipts.Receipt]
) -> str | None:
    """Why a passing *node* fails the ratchet: required obligations it did not earn."""
    missing = uncovered(catalog.witnessed_by(node), earned)
    if not missing:
        return None
    return (
        f"{node} is the witness of {len(missing)} required obligation(s) "
        "that no oracle receipt covered:\n  " + "\n  ".join(sorted(missing))
    )


class ReceiptWitnessPlugin:
    """Session wiring for receipts plus the per-witness ratchet check."""

    def __init__(
        self,
        catalog: Catalog,
        no_skip: Collection[str] | None = None,
        known_failing: Mapping[str, str] | None = None,
    ) -> None:
        self._catalog = catalog
        self._owns_default_directory = False
        if no_skip is None or known_failing is None:
            from tests.lifecycle.harness_ratchet import load_ratchet

            ratchet = load_ratchet()
            no_skip = ratchet.required if no_skip is None else no_skip
            known_failing = (
                ratchet.required_known_failing if known_failing is None else known_failing
            )
        self._no_skip = frozenset(no_skip)
        self._known_failing = dict(known_failing)

    def pytest_configure(self, config: pytest.Config) -> None:
        if not os.environ.get(receipts.DIRECTORY_ENV):
            os.environ[receipts.DIRECTORY_ENV] = str(_receipts_dir(config))
            # The default cache directory holds one session; an explicitly
            # configured directory may merge several (e.g. CI shards).
            self._owns_default_directory = not os.environ.get("PYTEST_XDIST_WORKER")
        if not os.environ.get("PYTEST_XDIST_WORKER"):
            os.environ.setdefault(receipts.SESSION_ENV, uuid.uuid4().hex[:12])

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item: pytest.Item, call: pytest.CallInfo):
        outcome = yield
        report = outcome.get_result()
        if (
            report.skipped
            and call.when in ("setup", "call")
            and not (_marked_outcome(call) and self._ledgered(item, report))
        ):
            failure = skipped_witness_failure(
                self._catalog, item.nodeid, _skip_reason(report), self._no_skip
            )
            if failure:
                report.outcome = "failed"
                report.longrepr = failure
            return
        if call.when != "call" or not report.passed:
            return
        failure = witness_failure(self._catalog, item.nodeid, receipts.earned(item.nodeid))
        if failure:
            report.outcome = "failed"
            report.longrepr = failure

    def _ledgered(self, item: pytest.Item, report: pytest.TestReport) -> bool:
        """A strict KnownFailure whose required cells all sit in the ledger with its issue."""
        tracking = _known_failure_tracking(item, report)
        if tracking is None:
            return False
        cells = [o.id for o in self._catalog.witnessed_by(item.nodeid) if o.id in self._no_skip]
        return all(self._known_failing.get(cell) == tracking for cell in cells)

    def pytest_sessionfinish(self, session: pytest.Session) -> None:
        if os.environ.get("PYTEST_XDIST_WORKER"):
            return
        directory = os.environ.get(receipts.DIRECTORY_ENV)
        session_id = os.environ.get(receipts.SESSION_ENV)
        if not (directory and session_id):
            return
        merged = receipts.merge_session(Path(directory), session_id)
        # Only a session that executed a witness replaces the earlier ones; a
        # collect-only run or a run without witnesses keeps them.
        if merged and self._owns_default_directory and self._ran_a_witness(merged):
            receipts.drop_completed_sessions(Path(directory), keep=merged)

    def _ran_a_witness(self, merged: Path) -> bool:
        return any(self._catalog.witnessed_by(r.node) for r in receipts.load_session(merged))


def _known_failure_tracking(item: pytest.Item, report: pytest.TestReport) -> str | None:
    """The tracking issue of a strict ``KnownFailure`` expected failure, else ``None``.

    Only such an outcome may stand in for the receipt of a required cell, and only
    when the ledger (``required_known_failing`` in
    tests/quality/harness_conformance.json) lists the cell with that issue. The
    strict mark fails an unexpected pass, the known-cell plugin fails a failure
    outside the signature, and tests/quality/test_known_cells_cite_open_issues.py
    keeps the issue open. A skip at any phase, a non-strict or untracked xfail and
    ``pytest.xfail()`` never stand in for a receipt.
    """
    if not hasattr(report, "wasxfail"):
        return None
    mark = item.get_closest_marker("xfail")
    if (
        mark is None
        or mark.kwargs.get("strict") is not True
        or not mark.kwargs.get("match")
        or "kind" not in mark.kwargs
    ):
        return None
    # KnownFailure.label is "<tracking> <reason>" (tests/lifecycle/known.py).
    return str(mark.kwargs.get("reason", "")).split(" ", 1)[0] or None


def _marked_outcome(call: pytest.CallInfo) -> bool:
    """False when the test body called ``pytest.xfail()`` or ``pytest.skip()`` itself.

    Only the strict mark's expected failure may stand in for a receipt; an
    imperative xfail with text matching the mark would otherwise pass unproven.
    """
    excinfo = call.excinfo
    return excinfo is None or not excinfo.errisinstance(
        (pytest.xfail.Exception, pytest.skip.Exception)
    )


def _skip_reason(report: pytest.TestReport) -> str:
    if hasattr(report, "wasxfail"):
        return f"xfail: {report.wasxfail}"
    longrepr = report.longrepr
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return str(longrepr[2])
    return str(longrepr or "")


def _receipts_dir(config: pytest.Config) -> Path:
    cache = getattr(config, "cache", None)
    if cache is not None:
        return Path(cache.mkdir("lifecycle-receipts"))
    # CI runs with -p no:cacheprovider; keep the same layout under the root.
    return config.rootpath / ".pytest_cache" / "d" / "lifecycle-receipts"
