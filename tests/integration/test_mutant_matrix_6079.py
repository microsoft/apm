"""Throwaway (#6079 mutant draft only): each env-switched mutant alone, and M6+M7."""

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
    "tests/integration/test_install_dry_run_hook_retirement_lifecycle.py",
    "tests/unit/integration/test_write_seam_previewing.py",
)


@pytest.mark.parametrize(
    "mutant", ["none", "M1", "M2", "M3", "M4", "M5", "M6", "M7", "M6,M7", "M8", "M4,M8"]
)
def test_mutant_kills(mutant: str, apm_binary_path: Path) -> None:
    env = {**os.environ, "MUTANT_6079": "" if mutant == "none" else mutant}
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
