"""Run the target's architecture rule + its mutation case for a named guard (does the mutant fire?)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
GUARDS = ["transport-platform-git-credential-origin"]


@pytest.mark.parametrize("guard", GUARDS)
def test_AR_mutation_fires(guard):
    k = guard.replace("-", "_")
    cp = subprocess.run([sys.executable, "-m", "pytest", "tests/integration/test_architecture_owner_rule_mutations.py",
                         "-k", f"{guard} or {k}", "-p", "no:xdist", "-q", "-p", "no:cacheprovider", "-rA"],
                        cwd=REPO, capture_output=True, text=True, timeout=1200)
    tail = cp.stdout[-2500:]
    print(tail)
    if "no tests ran" in tail or " deselected" in tail and " passed" not in tail:
        pytest.fail(f"NO mutation case selected for {guard}")
    assert cp.returncode == 0, tail + cp.stderr[-800:]


def test_AR_rule_clean_at_head():
    cp = subprocess.run([sys.executable, "scripts/lint_architecture_boundaries.py", "--root", "."], cwd=REPO,
                        capture_output=True, text=True, timeout=900)
    print((cp.stdout + cp.stderr)[-2000:])
    if cp.returncode == 2 and "No such file" in cp.stderr:
        pytest.skip("LIMITATION: no linter entry point at this ref")
    assert cp.returncode == 0
