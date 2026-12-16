#!/usr/bin/env python3
"""Keep the bug-ledger modelling baseline shrink-only against a base revision.

``tests/quality/ledger_modelling_baseline.json`` lists the bug-ledger rows that
named no modelling cell when the rule landed
(``tests/quality/test_lifecycle_bug_ledger.py``). Adding an id would grandfather
an unmodelled row, so every id absent from the base revision's copy fails,
including a pruned id coming back. A base revision that cannot be read fails
closed; only a base without the file (the rule's first landing) skips the check.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASELINE = Path("tests") / "quality" / "ledger_modelling_baseline.json"


def growth(current: set[int], base: set[int]) -> list[str]:
    """One failure per id in *current* that the base revision's baseline lacks."""
    return [
        f"{issue}: added to {BASELINE.as_posix()}; model the row instead, the baseline only shrinks"
        for issue in sorted(current - base)
    ]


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
