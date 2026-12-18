"""Generated obligation space of the lifecycle security tables and journeys.

The security space comes from the reviewed model export
(``tests/quality/security_obligations.json``), never from the tables that
cover it; journey obligations are the step oracles of the journey index.
``oracles.check_obligation`` is the only way to credit one.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.lifecycle import obligation_space, oracles, receipts
from tests.lifecycle.machines._gate_matrix import (
    UMKT_LEVELS,
    mcp_install_problems,
    umkt_ready,
)
from tests.lifecycle.obligations import (
    GENERATED_PATH,
    Obligation,
    load_catalog,
    load_generated,
)
from tests.lifecycle.security import u_bin
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet

RATCHET_TEST_SCOPE = "repository"

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-executable-item-admission", "P-OWN-executable-trust-context"),
]


def test_security_space_matches_the_reviewed_counts() -> None:
    export = obligation_space.load_export()
    space = obligation_space.security_obligations(export)
    excluded = obligation_space.excluded_obligations(export)
    counts = {key: len(ids) for key, ids in space.items()}
    counts["G"] += sum(key.startswith("G|") for key in excluded)
    assert counts == obligation_space.EXPECTED_COUNTS == export["counts"]
    assert counts == {"G": 244, "P": 224, "I": 116, "E": 281, "M": 38, "C": 22}
    every = [key for ids in space.values() for key in ids]
    assert len(every) == len(set(every)) == 925 - len(excluded) == 889


def test_each_excluded_id_names_a_kept_witness_of_its_space() -> None:
    export = obligation_space.load_export()
    space = obligation_space.security_obligations(export)
    excluded = obligation_space.excluded_obligations(export)
    assert len(excluded) == 36
    for key, record in excluded.items():
        assert key in export["ids"]["G"]["e2e-evidence"], key
        assert record["rules"] == ["U-BIN"], key
        assert record["witness"] in space["G"], (key, record["witness"])


def test_u_bin_pin_matches_the_source_and_excludes_all_but_one_row_per_shape() -> None:
    assert u_bin.pin_digest() == u_bin.U_BIN_PIN
    excluded = obligation_space.load_export()["excluded"]
    witnesses = {u_bin.u_bin_witness(cell) for cell in u_bin.U_BIN_CELLS}
    assert witnesses == {
        f"G|{shape}|local-deny|bin"
        for shape in ("install", "install-g", "dry-run", "bundle-install", "unpack")
    }
    assert len(u_bin.U_BIN_CELLS) == 41
    assert excluded == {
        cell: {"rules": ["U-BIN"], "witness": u_bin.u_bin_witness(cell)}
        for cell in u_bin.U_BIN_CELLS
        if cell not in witnesses
    }


@dataclass(frozen=True)
class MutationCase:
    """A source edit that widens one pinned element of U-BIN."""

    name: str
    path: str
    old: str
    new: str


_BIN_MUTATIONS = (
    MutationCase(
        "plugin-bin-deployable-drops-the-scope-check",
        "install/exec_gate.py",
        "        or scope is not InstallScope.USER\n",
        "",
    ),
    MutationCase(
        "second-bin-writer",
        "install/deployment_plan.py",
        "\n\ndef ",
        "\n\ndef _second_bin_writer(integrator, *args):\n"
        "    return integrator._deploy_bin_files(*args)\n\n\ndef ",
    ),
    MutationCase(
        "unpack-accepts-a-bin-executable",
        "bundle/unpacker.py",
        '_EXECUTABLE_DIR_NAMES = frozenset({"hooks", "bin"})',
        '_EXECUTABLE_DIR_NAMES = frozenset({"hooks"})',
    ),
)


@pytest.mark.parametrize("case", _BIN_MUTATIONS, ids=lambda case: case.name)
def test_widening_bin_deploy_reinstates_the_u_bin_ids(tmp_path: Path, case) -> None:
    source = tmp_path / "apm_cli"
    shutil.copytree(u_bin.SRC_ROOT, source, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    export = obligation_space.load_export()
    assert obligation_space.excluded_obligations(export, source)  # control: unchanged copy
    path = source / case.path
    text = path.read_text(encoding="utf-8")
    assert case.old in text, case.name
    path.write_text(text.replace(case.old, case.new, 1), encoding="utf-8")
    assert u_bin.pin_digest(source) != u_bin.U_BIN_PIN, case.name
    assert obligation_space.excluded_obligations(export, source) == {}


def test_security_ids_are_ascii_and_carry_their_space() -> None:
    for space, ids in obligation_space.security_obligations().items():
        for key, strength in ids.items():
            assert key.isascii(), key
            assert key.split("|", 1)[0] in {space, "E1", "E2", "EP"}, key
            assert strength in {"unit", "e2e", "e2e-evidence"}, key


def test_policy_collapse_stays_off_until_the_routing_owner_lands() -> None:
    assert obligation_space.P_COLLAPSE_APPROVED_AFTER_H1 is False


def test_journey_space_is_one_row_per_index_step_oracle() -> None:
    rows = obligation_space.journey_obligations()
    if not obligation_space.JOURNEY_INDEX_PATH.is_file():
        assert rows == []
        return
    assert len(rows) == len(set(rows))
    assert all(re.fullmatch(r"J\|[JPE]\d\d\|\d+\|(O\d+[ab]?|I\d)", row) for row in rows), rows


def test_a_followed_remedy_is_witnessed_on_its_red_step() -> None:
    """#5510 close-out: a step that runs a red step's remedy (remediate_from) is no O8a cell.

    O8a runs the printed remedy in a copy of the red step's state and credits the red
    step (``J|<J>|<red>|O8a``, required). The step that follows the same advice in the
    journey earns nothing more, so the catalog does not list O8a on it.
    """
    from tests.lifecycle.journeys.test_journeys import journey_files, load_journey
    from tests.lifecycle.obligations import load_generated

    universe, required, _, _ = load_generated()
    followed: list[str] = []
    unwitnessed: list[str] = []
    for path in journey_files():
        journey = load_journey(path)
        for step in journey["steps"]:
            red = step.get("remediate_from")
            if red is None:
                continue
            if f"J|{journey['id']}|{step['n']}|O8a" in universe:
                followed.append(f"J|{journey['id']}|{step['n']}|O8a")
            if f"J|{journey['id']}|{red}|O8a" not in required:
                unwitnessed.append(f"J|{journey['id']}|{red}|O8a")
    assert followed == []
    assert unwitnessed == []


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ("J|J01|4|O5", "is credited now; drop its row"),  # a checked cell is never excused
        ("J|J99|1|O2", "name no catalogue cell"),  # a stale row fails closed
    ],
)
def test_an_unchecked_journey_row_must_name_a_cell_the_runner_cannot_credit(
    monkeypatch: pytest.MonkeyPatch, row: str, message: str
) -> None:
    """#5510 close-out: _UNCHECKED excuses only cells the runner cannot check yet."""
    from tests.lifecycle.journeys import test_journeys

    monkeypatch.setitem(test_journeys._UNCHECKED, row, "#6511")
    with pytest.raises(AssertionError, match=message):
        test_journeys.journey_witnesses()


def test_generated_file_names_only_known_ids_and_real_witnesses() -> None:
    universe, required, baseline, known = load_generated()
    data = json.loads(GENERATED_PATH.read_text(encoding="ascii"))
    assert set(data) == {"schema_version", "description", "required", "known_failing"}
    assert list(required) == sorted(required) and list(known) == sorted(known)
    assert set(required) <= set(universe), sorted(set(required) - set(universe))
    assert set(known) <= set(universe), sorted(set(known) - set(universe))
    assert not set(required) & set(known)
    assert set(required) | set(known) | set(baseline) == set(universe)
    for key, tracking in known.items():
        assert re.fullmatch(r"#\d+", tracking), (key, tracking)
    root = Path(__file__).parents[2]
    for key, witness in required.items():
        path, _, name = witness.partition("::")
        assert (root / path).is_file(), (key, witness)
        assert re.search(rf"def {re.escape(name.split('[')[0])}\b", (root / path).read_text()), key


CEILING_PATH = Path(__file__).with_name("obligation_baseline_ceiling.json")


def test_each_lane_baseline_sits_exactly_at_its_reviewed_ceiling() -> None:
    """#5510: the baseline cannot grow past a reviewed ceiling, and a covered id lowers it."""
    _, _, baseline, _ = load_generated()
    counts: dict[str, int] = {}
    for lane in baseline.values():
        counts[lane] = counts.get(lane, 0) + 1
    lanes = json.loads(CEILING_PATH.read_text(encoding="ascii"))["lanes"]
    ceilings = {lane: row["ceiling"] for lane, row in lanes.items()}
    over = {
        lane: (n, ceilings.get(lane, 0)) for lane, n in counts.items() if n > ceilings.get(lane, 0)
    }
    assert not over, f"baseline over its ceiling (count, ceiling): {over}; add a reviewed bumps row"
    under = {
        lane: (counts.get(lane, 0), c) for lane, c in ceilings.items() if counts.get(lane, 0) < c
    }
    assert not under, f"baseline under its ceiling (count, ceiling): {under}; lower the ceiling"


def test_catalog_witness_index_includes_generated_rows() -> None:
    catalog = load_catalog()
    for key, witness in catalog.generated_required.items():
        assert catalog.generated[key] in catalog.witnessed_by(witness)


def _result(rc: int = 0, out: str = "") -> CommandResult:
    return CommandResult(
        command=("apm", "install"), returncode=rc, stdout=out, stderr="", cwd=Path()
    )


def _pair(tmp_path: Path, before_files: dict[str, str], after_files: dict[str, str]):
    root = tmp_path / "project"
    root.mkdir()
    for name, text in before_files.items():
        (root / name).write_text(text, encoding="ascii")
    before = ArtifactSnapshotSet.capture({"project": root})
    for name in before_files:
        (root / name).unlink()
    for name, text in after_files.items():
        (root / name).write_text(text, encoding="ascii")
    return before, ArtifactSnapshotSet.capture({"project": root})


def test_e2e_receipt_needs_an_assertion_fact() -> None:
    """Negative control (#4586): an e2e receipt that asserts nothing is refused."""
    start = len(receipts.earned())
    for empty in (
        oracles.Evidence(),
        oracles.Evidence(egress=()),
        oracles.Evidence(absent={"project": ()}, present={}, unchanged={"home": []}),
    ):
        for strength in ("e2e", "e2e-evidence"):
            with pytest.raises(AssertionError, match="needs at least one assertion fact"):
                oracles.check_obligation(
                    "G|install|local-deny|hook",
                    strength=strength,
                    result=_result(),
                    evidence=empty,
                )
    assert len(receipts.earned()) == start
    for facts in (
        oracles.Evidence(exit=0),
        oracles.Evidence(output_matches=(r"^$|.",)),
        oracles.Evidence(output_forbids=(r"Traceback",)),
        oracles.Evidence(ascii_output=True),
        oracles.Evidence(expected=1, observed=1),
    ):
        oracles.check_obligation(
            "G|install|local-deny|hook", strength="e2e", result=_result(), evidence=facts
        )
    assert len(receipts.earned()) == start + 5


def test_check_obligation_credits_only_verified_evidence(tmp_path: Path) -> None:
    before, after = _pair(tmp_path, {"hook.json": "x", "keep.md": "k"}, {"keep.md": "k"})
    evidence = oracles.Evidence(
        absent={"project": ["hook.json"]}, unchanged={"project": ["keep.md"]}
    )
    start = len(receipts.earned())
    oracles.check_obligation(
        "G|install|local-deny|hook",
        strength="e2e-evidence",
        before=before,
        after=after,
        result=_result(),
        evidence=evidence,
    )
    receipt = receipts.earned()[start]
    assert receipt.oracle_id == oracles.OBLIGATION_ORACLE
    assert Obligation("G|install|local-deny|hook", strength="e2e-evidence").covered_by(receipt)
    assert not Obligation("G|install|local-deny|mcp", strength="e2e-evidence").covered_by(receipt)


@pytest.mark.parametrize(
    ("strength", "evidence", "message"),
    [
        ("e2e-evidence", oracles.Evidence(exit=0), "needs a snapshot"),
        ("unit", oracles.Evidence(exit=0), "expected/observed"),
        ("e2e", oracles.Evidence(absent={"project": ["hook.json"]}), "must be absent"),
        ("unit", oracles.Evidence(expected="block", observed="warn"), "observed 'warn'"),
        ("e2e-evidence", oracles.Evidence(secrets_absent=("tok-123",)), "carries secret"),
    ],
)
def test_check_obligation_refuses_missing_or_false_evidence(
    tmp_path: Path, strength: str, evidence: oracles.Evidence, message: str
) -> None:
    before, after = _pair(tmp_path, {"hook.json": "x"}, {"hook.json": "tok-123"})
    start = len(receipts.earned())
    with pytest.raises(AssertionError, match=message):
        oracles.check_obligation(
            "G|install|local-deny|hook",
            strength=strength,
            before=before,
            after=after,
            result=_result(out="tok-123" if "secret" in message else ""),
            evidence=evidence,
        )
    assert len(receipts.earned()) == start


def test_receipts_for_generated_ids_cannot_be_forged() -> None:
    forged = receipts.Receipt(
        node="x",
        params={"obligation": "C|lock|github-PAT", "strength": "e2e-evidence"},
        pre_digest="",
        argv=(),
        scope="project",
        post_digest="",
        oracle_id="OBLIGATION",
        outcome="success",
    )
    with pytest.raises(receipts.ReceiptForgeryError):
        receipts.emit(forged)


# -- real negative control: remove the oracle call path from a real witness ----

_DROP_CALL_PLUGIN = """\
import tests.lifecycle.oracles as oracles


def pytest_configure(config):
    oracles.check_obligation = lambda *args, **kwargs: None
"""


def _run_witness(node: str, tmp_path: Path, *plugins: str) -> subprocess.CompletedProcess[str]:
    root = Path(__file__).parents[2]
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([str(tmp_path), str(root)]),
        receipts.DIRECTORY_ENV: str(tmp_path / "receipts"),
    }
    env.pop("PYTEST_XDIST_WORKER", None)
    env.pop(receipts.SESSION_ENV, None)
    extra = [item for plugin in plugins for item in ("-p", plugin)]
    return subprocess.run(
        [sys.executable, "-m", "pytest", node, "-q", "-n", "0", "-p", "no:cacheprovider", *extra],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def test_a_real_witness_without_its_oracle_call_fails_the_ratchet(tmp_path: Path) -> None:
    """Negative control: the same witness passes with the call and fails without it."""
    catalog = load_catalog()
    owner_rows = sorted(key for key in catalog.generated_required if key.startswith("P|owner|"))
    assert owner_rows, "no P|owner witness is registered"
    witness = catalog.generated_required[owner_rows[0]]
    kept = _run_witness(witness, tmp_path)
    assert kept.returncode == 0, kept.stdout + kept.stderr
    (tmp_path / "drop_obligation_call.py").write_text(_DROP_CALL_PLUGIN, encoding="ascii")
    dropped = _run_witness(witness, tmp_path, "drop_obligation_call")
    assert dropped.returncode != 0, dropped.stdout
    assert "no oracle receipt covered" in dropped.stdout, dropped.stdout
    assert owner_rows[0] in dropped.stdout, dropped.stdout


# -- negative control of the M-GATE matrix U7 oracle (tests/lifecycle/machines) ----


@pytest.mark.parametrize(
    ("after", "declared", "locked", "message"),
    [
        # A successful no-op: nothing declared, locked or configured.
        (frozenset({"p-exec-mcp"}), [], [], r"p-registry is not declared"),
        # Collateral removal of a server the gate still allows.
        (frozenset({"p-registry"}), ["io.github.lifecycle/p-registry"], ["p-registry"], "removed"),
        # A server nobody requested.
        (
            frozenset({"p-exec-mcp", "p-registry", "rogue"}),
            ["io.github.lifecycle/p-registry"],
            ["p-registry"],
            "configured other servers",
        ),
    ],
)
def test_mcp_install_oracle_rejects_no_ops_and_collateral(
    after: frozenset[str], declared: list[str], locked: list[str], message: str
) -> None:
    """Negative control of the U7 oracle: each defect fails; the faithful outcome passes."""
    from apm_cli.deps.lockfile import LockFile

    before = frozenset({"p-exec-mcp"})
    lock = LockFile(mcp_servers=list(locked))
    manifest = {"dependencies": {"mcp": declared}}
    problems = mcp_install_problems(before, after, manifest, lock, before)
    assert any(re.search(message, problem) for problem in problems), problems
    faithful = mcp_install_problems(
        before,
        before | {"p-registry"},
        {"dependencies": {"mcp": ["io.github.lifecycle/p-registry"]}},
        LockFile(mcp_servers=["io.github.lifecycle/p-registry"]),
        before,
    )
    assert faithful == []


@pytest.mark.parametrize("dropped", sorted(UMKT_LEVELS))
def test_u_mkt_is_uncovered_when_either_gate_level_probe_is_dropped(dropped: str) -> None:
    """Negative control: the U-MKT rule cell needs both witness levels, not one."""
    assert umkt_ready(UMKT_LEVELS)
    assert not umkt_ready(UMKT_LEVELS - {dropped})
    assert not umkt_ready(UMKT_LEVELS - {dropped} | {"unapproved-exec", "none"})
