"""Throwaway (#6256 mutant draft only): each env-switched mutant alone."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.e2e, pytest.mark.requires_apm_binary]

ROOT = Path(__file__).resolve().parents[2]
MODULES = (
    "tests/integration/test_hook_command_display_owner_e2e.py",
    "tests/unit/security/test_executables.py",
    "tests/unit/utils/test_hook_command_shape.py",
)


@pytest.mark.parametrize("mutant", ["none", "G1", "G2", "G3", "G4", "G5", "G6", "G7"])
def test_mutant_kills(mutant: str, apm_binary_path: Path) -> None:
    env = {**os.environ, "MUTANT_6256": "" if mutant == "none" else mutant}
    env["APM_BINARY_PATH"] = str(apm_binary_path)
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *MODULES, "-p", "no:cacheprovider", "-q", "-n", "2"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=900,
    )
    failed = sorted(set(re.findall(r"^FAILED (\S+)", result.stdout, re.M)))
    summary = (result.stdout.strip().splitlines() or [""])[-1]
    pytest.fail(f"MUTANT {mutant} -> rc={result.returncode} {summary} FAILED={failed}")
