"""Every replayable static notice is a pure function (AUD Q1).

Purity is checked in a child interpreter: swapping the environment and the clock
process-wide inside a test worker would break the worker itself.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-PERF-count-budgets")]

_SAMPLES = {"unsupported_user_scope": (("opencode", "claude", "windsurf"),)}
_PROBE = """
import json, os, sys, time
from apm_cli.install import static_notices

function = static_notices.ALLOWED[sys.argv[1]]
args = tuple(tuple(a) if isinstance(a, list) else a for a in json.loads(sys.argv[2]))
expected = function(*args)  # imports warm, outside the watch
events = []
watching = []
sys.addaudithook(
    lambda e, _a: watching and e in ("open", "os.listdir", "os.scandir", "subprocess.Popen")
    and events.append(e)
)


class NoEnv(dict):
    def __getitem__(self, key):
        events.append("environ:" + key)
        raise KeyError(key)

    def get(self, key, default=None):
        events.append("environ:" + key)
        return default


def clock(*_args):
    events.append("clock")
    return 0.0


os.environ = NoEnv()
for name in ("time", "time_ns", "monotonic", "perf_counter"):
    setattr(time, name, clock)
watching.append(True)
again = function(*args)
watching.clear()
print(json.dumps({"events": events, "same": again == expected}))
"""


@pytest.mark.parametrize("name", sorted(_SAMPLES))
def test_every_allowlisted_notice_is_pure(name) -> None:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, name, json.dumps(_SAMPLES[name])],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {"events": [], "same": True}
