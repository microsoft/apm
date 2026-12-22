#!/usr/bin/env python3
"""Keep the bug-ledger modelling baseline shrink-only against a base revision.

``tests/quality/ledger_modelling_baseline.json`` lists the bug-ledger rows that
named no modelling cell when the rule landed
(``tests/quality/test_lifecycle_bug_ledger.py``). Adding an id would grandfather
an unmodelled row, so every id absent from the base revision's copy fails,
including a pruned id coming back. A base revision that cannot be read fails
closed; only a base without the file and without the gate (the rule's first
landing) skips the check. A base that has the gate but no baseline fails closed,
so deleting the file at the base cannot reopen it.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

BASELINE = Path("tests") / "quality" / "ledger_modelling_baseline.json"
GATE = Path("tests") / "quality" / "test_lifecycle_bug_ledger.py"
GATE_TEST = "def test_every_bug_row_names_a_modelling_cell("


def growth(current: set[int], base: set[int]) -> list[str]:
    """One failure per id in *current* that the base revision's baseline lacks."""
    return [
        f"{issue}: added to {BASELINE.as_posix()}; model the row instead, the baseline only shrinks"
        for issue in sorted(current - base)
    ]


def bootstrap_problem(base_gate_source: str | None) -> str | None:
    """Why a base without the baseline file is not the rule's first landing, else None."""
    if base_gate_source is not None and GATE_TEST in base_gate_source:
        return (
            f"the base revision runs the modelling gate but has no {BASELINE.as_posix()}; "
            "restore the baseline instead of deleting it"
        )
    return None


def _base_gate_source(root: Path, ref: str) -> str | None:
    """The base revision's ledger gate module, or None when the base has none."""
    git = shutil.which("git")
    if git is None:
        raise ValueError("git executable not found")
    path = GATE.as_posix()
    listed = subprocess.run(  # noqa: S603 - fixed git operation, no shell
        [git, "-C", str(root), "ls-tree", "--name-only", ref, "--", path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if listed.returncode != 0:
        raise ValueError(f"cannot list {path} at {ref}: {listed.stderr.strip()}")
    if path not in listed.stdout.splitlines():
        return None
    shown = subprocess.run(  # noqa: S603 - fixed git operation, no shell
        [git, "-C", str(root), "show", f"{ref}:{path}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if shown.returncode != 0:
        raise ValueError(f"cannot read {path} at {ref}: {shown.stderr.strip()}")
    return shown.stdout


def _issues(payload: dict[str, object]) -> set[int]:
    issues = payload.get("unmodelled")
    if not isinstance(issues, list) or not all(type(issue) is int for issue in issues):
        raise ValueError(f"{BASELINE.as_posix()}: 'unmodelled' must be a list of issue numbers")
    return set(issues)


def main(argv: list[str] | None = None) -> int:
    from ratchet_baseline import BaselineError, load_baseline, load_baseline_at_ref

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base-ref", required=True)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    path = root / BASELINE
    try:
        current = _issues(load_baseline(path, label="ledger modelling"))
        base = load_baseline_at_ref(root, path, args.base_ref, label="ledger modelling")
        failures = [] if base is None else growth(current, _issues(base))
        if base is None and (problem := bootstrap_problem(_base_gate_source(root, args.base_ref))):
            raise ValueError(problem)
    except (OSError, ValueError, BaselineError) as error:
        print(f"[x] ledger modelling baseline check failed: {error}", file=sys.stderr)
        return 2
    if base is None:
        print("[i] ledger modelling baseline absent at base ref; nothing to compare")
        return 0
    for failure in failures:
        print(f"[x] {failure}", file=sys.stderr)
    if failures:
        return 1
    print("[+] ledger modelling baseline did not grow")
    return 0


if __name__ == "__main__":
    sys.exit(main())
