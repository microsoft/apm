"""I5-X1: an ownership diagnostic never calls a path the lock records unmanaged.

Uninstall with a gated survivor printed "local file exists at <path> (not
managed by APM)" for the survivor's own deployed file, with a hint to move it
aside. These negative controls keep the oracle red on that claim and silent on
a genuinely unmanaged path.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle import oracles
from tests.utils.apm_lifecycle_runner import CommandResult

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

_RECORDED = ".github/extensions/p-kit/extension.mjs"


def _observation(*paths: str) -> SimpleNamespace:
    dependency = SimpleNamespace(deployed_files=list(paths))
    return SimpleNamespace(lock=SimpleNamespace(dependencies={"p-kit": dependency}))


def _claims(stdout: str, *recorded: str) -> list[str]:
    result = CommandResult(("apm", "uninstall", "p-exec"), 0, stdout, "", Path("."))
    found = oracles._i5_ownership_claims(_observation(*recorded), _observation(), result)
    return [violation.message for violation in found]


def test_a_lock_recorded_path_called_unmanaged_is_a_violation() -> None:
    line = (
        f"  [!] Skipping canvas 'p-kit' -- local file exists at {_RECORDED} "
        "(not managed by APM). Move the local file aside."
    )
    assert _claims(line, _RECORDED) == [
        f"calls lock-recorded [{_RECORDED!r}] unmanaged: {line.strip()!r}"
    ]


def test_an_unrecorded_path_called_unmanaged_is_not_a_violation() -> None:
    line = f"  [!] Skipping canvas 'p-kit' -- local file exists at {_RECORDED} (not managed by APM)"
    assert _claims(line) == []
