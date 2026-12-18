"""#4864 mixed version: the released 0.41.0 reading a lock that holds a pending row.

A refused deselection now keeps the deselected runtime's fingerprint as a
``deployments`` row outside ``mcp_target_servers``. The previous release may
fail closed or ignore that row, never delete or rewrite an entry it cannot
prove: with this machine's write receipt it removes only the entry the receipt
proves (#6043) and keeps every other with a warning; without one it ignores the
row. Twelve runs: project and user scope, an entry restored to APM's render,
edited by the user, or a copy of codex's new render, each with and without the
write receipt; each run is ``audit --ci`` (at the scope's root: audit has no ``--global``),
``install --frozen`` and ``install``.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable

import pytest

from tests.integration.test_native_mcp_collision_lifecycle import (
    _UPDATED,
    _refuse_deselection,
    _Scenario,
    scenario_factory,  # noqa: F401 -- the shared fixture
)
from tests.lifecycle.upgrade.lane import candidate_engine, producer_engine
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

PREVIOUS = "0.41.0"
_PERSONAL = "http://127.0.0.1:9/personal"


def _checks(result: CommandResult) -> list[dict]:
    return json.loads(result.stdout)["checks"]


@pytest.mark.parametrize("receipt", [True, False], ids=["receipt", "no-receipt"])
@pytest.mark.parametrize("state", ["restored", "edited", "copy-of-the-codex-render"])
def test_the_previous_release_never_rewrites_an_entry_a_pending_row_keeps(
    scenario_factory: Callable[[ApmLifecycleRunner], _Scenario],  # noqa: F811
    state: str,
    receipt: bool,
) -> None:
    scenario = scenario_factory(ApmLifecycleRunner(candidate_engine().command))
    previous = scenario_factory(ApmLifecycleRunner(producer_engine(PREVIOUS).command))
    original = _refuse_deselection(scenario, {"url": _PERSONAL})
    lock = scenario.lock()
    assert lock.mcp_target_servers == {"codex": ["notes"]}
    assert "notes" in lock._pending_mcp_retirements.get("claude", set())
    entry = {
        "restored": original,
        "edited": {**original, "url": _PERSONAL},
        "copy-of-the-codex-render": {**original, "url": _UPDATED},
    }[state]
    scenario.edit("claude", "notes", entry)
    if not receipt:
        for receipts in scenario.isolated.config_root.glob("deployment-receipts*"):
            shutil.rmtree(receipts)
    before = scenario.path("claude").read_bytes()
    codex_before = scenario.path("codex").read_bytes()

    outputs = []
    steps = (
        ("audit", lambda: previous.audit("--no-fail-fast", "-f", "json")),
        ("install --frozen", lambda: previous.run("install", "--frozen")),
        ("install", lambda: previous.run("install")),
    )
    for step, command in steps:
        result = command()
        outputs.append(" ".join((result.stdout + result.stderr).split()))
        # Every step reaches this scope's lockfile: never a usage error (audit has
        # no --global; #6655 Copilot test_mcp_pending_retirement_mixed_version:67).
        assert result.returncode != 2, outputs[-1]
        assert "No such option" not in outputs[-1], outputs[-1]
        assert scenario.path("codex").read_bytes() == codex_before, outputs[-1]
        if step == "audit":
            # 0.41.0 reads no pending row: its receipt alone reports the kept entry.
            failed = [check["name"] for check in _checks(result) if not check["passed"]]
            assert (result.returncode, failed) == (
                (1, ["kept-mcp-entries"]) if receipt else (0, [])
            ), outputs[-1]
        if step != "install":
            # Neither replay nor audit ever writes the entry.
            assert scenario.path("claude").read_bytes() == before, outputs[-1]

    servers = scenario.servers("claude")
    if state == "restored" and receipt:
        # The receipt proves APM's render: the previous release retires it (#6043).
        assert "notes" not in servers, outputs
    elif receipt:
        assert servers.get("notes") == entry, outputs
        assert "Kept MCP server 'notes'" in outputs[-1], outputs
    else:
        # No receipt: the previous release ignores the pending row.
        assert scenario.path("claude").read_bytes() == before, outputs
