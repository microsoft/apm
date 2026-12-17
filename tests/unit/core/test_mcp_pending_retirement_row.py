"""A refused MCP deselection's pending-retirement row in the committed lock (#4864).

The refused runtime keeps its ``deployments`` row (the fingerprint APM recorded
writing there) outside ``mcp_target_servers``. Only an explicitly pending row is
carried through a rewrite; a claim a successful retirement removed never leaves
a stale row behind.
"""

from __future__ import annotations

import pytest

from apm_cli.core._deployment_legacy import mark_pending_mcp_retirements
from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.deps.lockfile import LockFile

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_CLAUDE = "sha256:" + "a" * 64
_CODEX = "sha256:" + "b" * 64


def _lock(claimed: tuple[str, ...], rows: tuple[str, ...]) -> LockFile:
    hashes = {"claude": _CLAUDE, "codex": _CODEX}
    deployments = "".join(
        f"- kind: uri\n  target: mcp\n  value: notes\n  runtime: {runtime}\n  scope: project\n"
        f"  owners:\n  - .\n  active_owner: .\n  content_hash: '{hashes[runtime]}'\n"
        for runtime in rows
    )
    targets = "".join(f"  {runtime}:\n  - notes\n" for runtime in claimed)
    return LockFile.from_yaml(
        "lockfile_version: '1'\ndependencies: []\n"
        f"deployments:\n{deployments}mcp_servers:\n- notes\nmcp_target_servers:\n{targets}"
    )


def _rows(lock: LockFile) -> dict[str, str | None]:
    return {
        record.locator.runtime: record.content_hash
        for record in lock.deployment_ledger.records.values()
        if record.locator.target == "mcp"
    }


def test_a_successful_retirement_leaves_no_stale_row() -> None:
    """Negative control: install's hash map still holds the retired claim's fingerprint,
    yet the claim it removed leaves no row once mcp_target_servers drops it."""
    lock = _lock(("claude", "codex"), ("claude", "codex"))

    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock,
        {"codex": ["notes"]},
        native_hashes={"claude": {"notes": _CLAUDE}, "codex": {"notes": _CODEX}},
    )

    assert _rows(lock) == {"codex": _CODEX}
    assert _rows(LockFile.from_yaml(lock.to_yaml())) == {"codex": _CODEX}


@pytest.mark.parametrize(
    "hashes", [None, {"claude": {"notes": _CLAUDE}, "codex": {"notes": _CODEX}}]
)
def test_a_pending_row_survives_a_rewrite(hashes) -> None:
    lock = _lock(("codex",), ("claude", "codex"))

    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock, {"codex": ["notes"]}, native_hashes=hashes
    )

    assert _rows(lock) == {"claude": _CLAUDE, "codex": _CODEX}
    reread = LockFile.from_yaml(lock.to_yaml())
    assert _rows(reread) == {"claude": _CLAUDE, "codex": _CODEX}
    assert reread.mcp_target_servers == {"codex": ["notes"]}


def test_a_pending_row_without_its_fingerprint_is_dropped() -> None:
    """Install retires the pending claim by leaving its fingerprint out of the map."""
    lock = _lock(("codex",), ("claude", "codex"))

    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock, {"codex": ["notes"]}, native_hashes={"codex": {"notes": _CODEX}}
    )

    assert _rows(lock) == {"codex": _CODEX}
    assert _rows(LockFile.from_yaml(lock.to_yaml())) == {"codex": _CODEX}


def test_a_refused_retirement_marks_the_row_pending() -> None:
    """The writer's mark carries a claimed row out of mcp_target_servers with its hash."""
    lock = _lock(("claude", "codex"), ("claude", "codex"))
    mark_pending_mcp_retirements(lock, {"claude": {"notes"}})

    DeploymentLedgerCodec.replace_mcp_target_servers(
        lock,
        {"codex": ["notes"]},
        native_hashes={"claude": {"notes": _CLAUDE}, "codex": {"notes": _CODEX}},
    )

    assert _rows(LockFile.from_yaml(lock.to_yaml())) == {"claude": _CLAUDE, "codex": _CODEX}
