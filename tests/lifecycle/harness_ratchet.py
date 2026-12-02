"""The harness conformance ratchet: ``tests/quality/harness_conformance.json``.

Every APPLIES cell of a live contract promise (``harness_contract.harness_obligations``)
is either ``required`` (it names the lifecycle witness whose OBLIGATION receipt
covers it; ``ReceiptWitnessPlugin`` enforces the receipt) or ``baseline`` (it
names the issue that owns the gap). The baseline only shrinks; a cell exempt
from a harness zero baseline must satisfy ``harness_contract.exemption_allowed``.
Only lifecycle witnesses count: a unit test or a static scan is not a witness.

``python -m tests.lifecycle.harness_ratchet --base <sha>`` regenerates the file:
existing required rows are kept, new cells enter the baseline under
``--owner`` and stale cells are dropped.
"""

from __future__ import annotations

import ast
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from tests.lifecycle import harness_contract

ROOT = Path(__file__).resolve().parents[2]
RATCHET_PATH = ROOT / "tests" / "quality" / "harness_conformance.json"
WITNESS_ROOT = "tests/lifecycle/"
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Ratchet:
    base_sha: str = ""
    required: Mapping[str, str] = field(default_factory=dict)
    baseline: Mapping[str, str] = field(default_factory=dict)
    exemptions: Mapping[str, str] = field(default_factory=dict)


def load_ratchet(path: Path = RATCHET_PATH) -> Ratchet:
    if not path.is_file():
        return Ratchet()
    data = json.loads(path.read_text(encoding="ascii"))
    return Ratchet(
        base_sha=data.get("base_sha", ""),
        required=dict(data.get("required", {})),
        baseline=dict(data.get("baseline", {})),
        exemptions=dict(data.get("exemptions", {})),
    )


def cell_problems(ratchet: Ratchet, cells: Mapping[str, object]) -> list[str]:
    """Cells the ratchet does not account for exactly once, and ids it names that are not cells."""
    problems = []
    recorded = set(ratchet.required) | set(ratchet.baseline)
    both = sorted(set(ratchet.required) & set(ratchet.baseline))
    problems += [f"{key}: both required and baseline" for key in both]
    problems += [
        f"{key}: no required witness and no baseline owner" for key in sorted(set(cells) - recorded)
    ]
    problems += [
        f"{key}: not an APPLIES cell of a live promise" for key in sorted(recorded - set(cells))
    ]
    return problems


def exemption_problems(ratchet: Ratchet, cells: Mapping[str, object]) -> list[str]:
    problems = []
    for promise_id, issue in sorted(ratchet.exemptions.items()):
        item = harness_contract.promise(promise_id)
        if item.feature_issue != issue:
            problems.append(
                f"{promise_id}: exemption issue {issue} is not the promise's feature issue"
            )
        elif not harness_contract.exemption_allowed(promise_id, ratchet.baseline, cells):
            problems.append(f"{promise_id}: exempt only when every applicable cell is baseline")
    return problems


def _test_names(path: Path) -> frozenset[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return frozenset(
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    )


def witness_problems(ratchet: Ratchet, root: Path = ROOT) -> list[str]:
    """Required rows whose witness is not a lifecycle test that exists."""
    problems = []
    names: dict[str, frozenset[str]] = {}
    for key, node in sorted(ratchet.required.items()):
        path, _, test = node.partition("::")
        function = test.split("[", 1)[0]
        if not path.startswith(WITNESS_ROOT):
            problems.append(f"{key}: witness {node} is not a lifecycle test")
            continue
        if path not in names:
            file = root / path
            names[path] = _test_names(file) if file.is_file() else frozenset()
        if function not in names[path]:
            problems.append(f"{key}: witness {node} does not exist")
    return problems


def pending_witness_leaks(texts: Mapping[str, str]) -> list[str]:
    """Committed artifacts that carry a cell of a pending-witness promise."""
    prefixes = [
        f"{item.id}|" for item in harness_contract.promises(status=harness_contract.PENDING_WITNESS)
    ]
    return sorted(name for name, text in texts.items() if any(p in text for p in prefixes))


def regenerate(ratchet: Ratchet, cells: Mapping[str, object], owner: str, base_sha: str) -> dict:
    required = {key: node for key, node in ratchet.required.items() if key in cells}
    baseline = {
        key: ratchet.baseline.get(key, owner) for key in sorted(cells) if key not in required
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "description": (
            "Harness conformance ratchet (tests/lifecycle/harness_contract.py). required: "
            "cell -> lifecycle witness node whose OBLIGATION receipt covers it. baseline: "
            "cell -> owning issue; it only shrinks. exemptions: promise -> feature issue."
        ),
        "base_sha": base_sha,
        "exemptions": dict(sorted(ratchet.exemptions.items())),
        "required": dict(sorted(required.items())),
        "baseline": baseline,
    }


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="python -m tests.lifecycle.harness_ratchet")
    parser.add_argument("--owner", default="#3616", help="issue owning new baseline cells")
    parser.add_argument("--base", default="", help="base commit the baseline is generated at")
    args = parser.parse_args(argv)
    cells = harness_contract.harness_obligations()
    data = regenerate(load_ratchet(), cells, args.owner, args.base or load_ratchet().base_sha)
    RATCHET_PATH.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="ascii")
    print(
        f"[+] wrote {RATCHET_PATH.relative_to(ROOT)}: {len(data['required'])} required, "
        f"{len(data['baseline'])} baseline"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
