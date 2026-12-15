"""The retired-placeholder heal check is linear in a config value (#5881).

PROMISE: P-OWN-mcp-env-reference -- an install never hangs on a crafted MCP
config value: the placeholders the heal check reads come from a config file
(which a cloned repository can commit), so the check never backtracks on them
(source: src/apm_cli/mcp_env_reference.py retired_placeholders).
The check runs in a child process with a timeout, so a regression fails
instead of hanging the suite.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.component,
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

_PROBE = (
    "import json, sys, time\n"
    "from apm_cli.mcp_env_reference import retired_placeholders\n"
    "declared, old, new = json.load(sys.stdin)\n"
    "info = {'_raw_stdio': {'args': [declared]}}\n"
    "started = time.perf_counter()\n"
    "verdict = retired_placeholders({'args': [old]}, {'args': [new]}, info)\n"
    "print(json.dumps([verdict, time.perf_counter() - started]))\n"
)


def _placeholders(count: int, glue: str) -> str:
    return glue.join(f"{{P{index}}}" for index in range(count))


# 1000 declared names: 3000 reference spellings the split must not scan one by one.
_THOUSAND_NAMES = "".join(f"${{N{index}}}" for index in range(1000))


@pytest.mark.parametrize(
    ("old", "new", "heals", "declared"),
    [
        ("{P0}{P1}{P2}x", "y" * 50_000 + "z", False, None),
        ("{P0}-{P1}-{P2}!", "-" * 50_000, False, None),
        ("{P0}-" * 10 + "!", "-" * 50_000, False, None),
        (_placeholders(10, "-") + "!", "-" * 2_000, False, None),
        (_placeholders(50, "-") + "!", "-" * 20_000, False, None),
        (_placeholders(50, "-"), "-" * 20_000, True, None),
        ("$" * 20_000, "x", False, _THOUSAND_NAMES),
        ("<" * 20_000, "x", False, _THOUSAND_NAMES),
        ("${N1" * 5_000, "x", False, _THOUSAND_NAMES),
    ],
    ids=[
        "three-then-x",
        "dash-separated",
        "ten-dashes",
        "2k-x-10",
        "20k-x-50",
        "20k-x-50-heals",
        "20k-dollars-x-3000-spellings",
        "20k-angles-x-3000-spellings",
        "unclosed-near-misses-x-3000-spellings",
    ],
)
def test_the_heal_check_is_linear_in_the_value(
    old: str, new: str, heals: bool, declared: str | None
) -> None:
    try:
        done = subprocess.run(
            [sys.executable, "-c", _PROBE],
            input=json.dumps([old if declared is None else declared, old, new]),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("the heal check ran past 30 s on a crafted value")

    assert done.returncode == 0, done.stderr
    verdict, elapsed = json.loads(done.stdout)
    assert verdict is heals
    assert elapsed < 1.0, f"the heal check took {elapsed:.2f} s"
