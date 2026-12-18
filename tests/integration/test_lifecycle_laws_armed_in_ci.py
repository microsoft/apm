"""A lifecycle law switched off in CI fails the run (QL #6999 item 8).

tests/conftest.py drops CI at import, so the guard reads every
``APM_LIFECYCLE_LAW_*`` switch first and refuses the session: a law that does not
run credits nothing. This drives a real pytest session to prove it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.lifecycle import law_c

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_COLLECT = ("--collect-only", "tests/lifecycle/test_partial_progress.py")


@pytest.mark.parametrize("switch", ["0", None], ids=["law-off", "control"])
def test_ci_with_a_lifecycle_law_switched_off_fails_the_run(switch: str | None) -> None:
    """A silent law-off in CI is false credit: the lifecycle session refuses to start."""
    repo = Path(__file__).resolve().parents[2]
    env = {k: v for k, v in os.environ.items() if not k.startswith(law_c.LAW_ENV_PREFIX)}
    env["CI"] = "true"
    if switch is not None:
        env[law_c.ENV] = switch
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:xdist",
            *_COLLECT,
        ],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    output = run.stdout + run.stderr
    assert (run.returncode != 0) is (switch is not None), output
    assert (f"lifecycle laws switched off in CI: {law_c.ENV}" in output) is (switch is not None)
