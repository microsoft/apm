"""The ledger credit of executed fault evidence: the ``apm list`` laws (#6315) and
``outcome.format_is_presentation_only`` (#7127).

A creditable law leaves ``forward`` only with a ``credit`` that names a real test
and the law's mutation (a row of ``MUTATIONS_PATHS``), backed by a record the
fault executor (``tests/lifecycle/fault_executor.py``) wrote after it ran that
test on a built wheel: green on the clean install, red on the mutant at the step
where the fault shows. ``credit_problems`` is the one judge; the ledger guard and
the executor's ``--check`` both call it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
FAULTS_PATH = ROOT / "tests/lifecycle/mutations/list_faults.yaml"
EVIDENCE_PATH = ROOT / "tests/lifecycle/mutations/list_fault_evidence.json"
MUTATIONS_PATH = ROOT / "tests/lifecycle/mutations/list.yaml"
# Each family of creditable laws keeps its own mutation and fault rows (#7127).
FAULTS_PATHS = (FAULTS_PATH, ROOT / "tests/lifecycle/mutations/outcome_faults.yaml")
MUTATIONS_PATHS = (MUTATIONS_PATH, ROOT / "tests/lifecycle/mutations/outcome.yaml")

# The only laws a fault credit may retire.
CREDITABLE = frozenset(
    {
        "list.audit_is_the_gate",
        "list.ci_isolation",
        "list.confinement",
        "list.copy_compare_raw_bytes",
        "list.exit_contract",
        "list.extra_files",
        "list.honesty_vocabulary",
        "list.hostile_input",
        "list.json_contract",
        "list.nondisclosure",
        "list.one_row_per_copy",
        "list.read_only",
        "list.reflects_lifecycle_state",
        "list.scripts_transition",
        "list.target_is_filter",
        "list.text_json_agree",
        "outcome.format_is_presentation_only",
    }
)
# Held forward until separate wording rulings (#6315 scope record 7713036305).
HELD = frozenset(
    {
        "list.extra_files",
        "list.scripts_transition",
        "list.confinement",
        "list.copy_compare_raw_bytes",
    }
)
_SHA256 = re.compile(r"[0-9a-f]{64}")


def load_faults(paths: tuple[Path, ...] = FAULTS_PATHS) -> dict[str, dict[str, Any]]:
    """``{law id: fault row}`` from every fault file; one fault per law across them."""
    rows = []
    for path in paths:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 1:
            raise ValueError(f"{path}: schema_version must be 1")
        rows += data["faults"]
    laws = [row["law"] for row in rows]
    if len(laws) != len(set(laws)):
        raise ValueError(f"{', '.join(p.name for p in paths)}: one fault per law")
    return {row["law"]: row for row in rows}


def load_mutations(paths: tuple[Path, ...] = MUTATIONS_PATHS) -> dict[str, dict[str, Any]]:
    """``{mutation id: row}`` from every mutation file; ids are unique across them."""
    rows = [
        row
        for path in paths
        for row in yaml.safe_load(path.read_text(encoding="utf-8"))["mutations"]
    ]
    ids = [row["id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{', '.join(p.name for p in paths)}: mutation ids repeat")
    return {row["id"]: row for row in rows}


def load_evidence(path: Path = EVIDENCE_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def function_of(nodeid: str) -> str:
    """``path::name`` of a node id, without its parametrization."""
    return nodeid.partition("[")[0]


def fault_problems(law: str, fault: Mapping[str, Any], mutations: Mapping[str, Any]) -> list[str]:
    """Why *fault* is not the named fault of *law*'s mutation row."""
    row = mutations.get(fault.get("mutation", ""))
    if row is None:
        return [f"{law}: fault names no mutation row"]
    problems = []
    if row["promise"] != f"P-LAW-{law}":
        problems.append(f"{law}: mutation {row['id']} belongs to {row['promise']}")
    if row["owner"] != f"src/{fault.get('file')}::{fault.get('symbol')}":
        problems.append(f"{law}: the fault site is not the owner {row['owner']}")
    if row["status"] != "live":
        problems.append(f"{law}: mutation {row['id']} is {row['status']}, not live")
    return problems


def _artifact_problems(law: str, artifact: Mapping[str, Any]) -> list[str]:
    name = str(artifact.get("name", ""))
    if artifact.get("kind") != "wheel" or not name.endswith(".whl"):
        return [f"{law}: evidence is not from a built wheel (source-only)"]
    if not _SHA256.fullmatch(str(artifact.get("sha256", ""))):
        return [f"{law}: the artifact has no sha256"]
    return []


def _control_problems(law: str, control: Mapping[str, Any]) -> list[str]:
    tests = control.get("tests") or {}
    if control.get("outcome") != "passed" or not tests:
        return [f"{law}: the clean control did not pass"]
    bad = sorted(node for node, outcome in tests.items() if outcome != "passed")
    return [f"{law}: control test {node} was {tests[node]}" for node in bad]


def _result_problems(law: str, test: str, step: str, result: Mapping[str, Any]) -> list[str]:
    if result.get("outcome") != "failed":
        return [f"{law}: the mutant run was {result.get('outcome')!r}, not red"]
    tests = result.get("tests") or {}
    if not tests:
        return [f"{law}: the mutant run recorded no test"]
    # Every case ran: one red parameter next to skipped ones is not evidence.
    unran = sorted(node for node, outcome in tests.items() if outcome not in ("passed", "failed"))
    if unran:
        return [f"{law}: mutant test {node} was {tests[node]}" for node in unran]
    red = result.get("red") or []
    problems = [f"{law}: unrelated red test {node}" for node in red if function_of(node) != test]
    if not red:
        problems.append(f"{law}: no test went red")
    red_at = result.get("red_at") or {}
    if (red_at.get("file"), red_at.get("line")) != (test.partition("::")[0], step):
        problems.append(f"{law}: red at {red_at!r}, not at the step {step!r}")
    return problems


def credit_problems(
    law: str,
    credit: Mapping[str, Any],
    fault: Mapping[str, Any] | None,
    record: Mapping[str, Any] | None,
    mutations: Mapping[str, Any],
) -> list[str]:
    """Every reason *credit* may not replace *law*'s forward; empty when it may."""
    if law not in CREDITABLE or law in HELD:
        return [f"{law}: a fault credit cannot retire this law"]
    if fault is None:
        return [f"{law}: no fault in {', '.join(p.name for p in FAULTS_PATHS)}"]
    problems = fault_problems(law, fault, mutations)
    if (credit.get("test"), credit.get("fault")) != (fault["test"], fault["mutation"]):
        problems.append(f"{law}: the credit does not name the fault's test and mutation")
    if record is None:
        return [*problems, f"{law}: no executed fault evidence (planned)"]
    if (record.get("mutation"), record.get("test")) != (fault["mutation"], fault["test"]):
        problems.append(f"{law}: the evidence ran another fault or test")
    if not (record.get("fault") or {}).get("applied"):
        problems.append(f"{law}: the fault was never applied to the artifact")
    problems += _artifact_problems(law, record.get("artifact") or {})
    control, result = record.get("control") or {}, record.get("result") or {}
    problems += _control_problems(law, control)
    problems += _result_problems(law, fault["test"], fault["step"], result)
    problems += _case_set_problems(law, control.get("tests") or {}, result.get("tests") or {})
    return problems


def _case_set_problems(
    law: str, control: Mapping[str, Any], mutant: Mapping[str, Any]
) -> list[str]:
    """The mutant ran exactly the control's cases: a run that stopped early earns nothing."""
    missing = sorted(set(control) - set(mutant))
    extra = sorted(set(mutant) - set(control))
    return [f"{law}: the mutant never ran control case {node}" for node in missing] + [
        f"{law}: the mutant ran {node}, which the control did not" for node in extra
    ]
