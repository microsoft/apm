"""Where a declared server holds the #2796 verdict (#7570)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from apm_cli.install.context import InstallContext
from apm_cli.install.outcome import result_from_install_context

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-outcome")]


@pytest.mark.parametrize(
    ("reconciler", "frozen", "pending"),
    [(None, False, 0), ("pipeline", False, 1), ("after-pipeline", True, 1), (None, True, 0)],
    ids=["update-or-lock", "install", "install-frozen", "frozen-service-without-reconciler"],
)
def test_a_server_declaration_holds_the_verdict_only_where_services_settle_it(
    tmp_path: Path, reconciler: str | None, frozen: bool, pending: int
) -> None:
    """#7570: a declared server defers the #2796 verdict only for a caller that hands
    the pipeline its reconciler (apm install, which runs it after the pipeline under
    --frozen); apm update, deps update, lock and a frozen InstallService.run with no
    reconciler never settle it, so they judge without it (#7570 review)."""
    context = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    context.service_candidate_keys.add("./vendor/mcp-only")
    if reconciler is not None:
        context.reconcile_services = Mock(after_pipeline=reconciler == "after-pipeline")
    context.frozen = frozen
    assert result_from_install_context(context).service_pending_count == pending


def test_a_failed_settlement_is_never_cached_as_success(tmp_path: Path, monkeypatch) -> None:
    """#7570 review: when the owner lookup after reconciliation fails (an unreadable
    lockfile), settle() re-raises that failure on every call; it never returns the
    reconciliation result cached before the verdict was settled."""
    from apm_cli.install.service_integration import ServiceReconciliation

    reconciliation = ServiceReconciliation(Mock(), Mock(), lock_path=tmp_path / "apm.lock.yaml")
    monkeypatch.setattr(reconciliation, "_reconcile", Mock(return_value=Mock()))
    monkeypatch.setattr(
        "apm_cli.deps.lockfile.LockFile.read", Mock(side_effect=OSError("lockfile unreadable"))
    )

    # A run that skipped a target-excluded plugin and holds a server: the verdict waits.
    pending = Mock(service_pending_count=1, diagnostics=Mock(agent_plugin_target_excluded_count=1))
    for _ in range(2):
        with pytest.raises(OSError, match="lockfile unreadable"):
            reconciliation.settle(pending)
    assert reconciliation.result is None


@pytest.mark.parametrize(
    ("exclude", "runtime", "expected"),
    [
        ("claude", None, {"codex"}),
        (None, None, {"claude", "codex"}),
        ("claude", "codex", {"codex"}),
        ("codex", "codex", set()),
    ],
    ids=["exclude-claude", "no-exclude", "runtime-wins", "exclude-narrows-runtime"],
)
def test_an_excluded_runtime_never_vouches_for_the_verdict(
    exclude: str | None, runtime: str | None, expected: set[str]
) -> None:
    """#7635 review: an --exclude'd runtime is one the writers skipped, so an earlier
    run's rows for it never count toward the #2796 verdict."""
    from apm_cli.install.service_integration import ServiceIntegrationResult

    decision = Mock()
    decision.runtime_targets_for_scope.return_value = ("claude", "codex")
    decision.lsp_targets = ("claude",)
    result = ServiceIntegrationResult(0, 0, decision, runtime)

    mcp, lsp = result.reconciled_runtimes(user_scope=False, exclude=exclude)
    assert mcp | lsp == frozenset(expected)


def test_each_writer_vouches_only_for_its_own_runtimes() -> None:
    """#7570 review: MCP's set (its own decision) and LSP's (the team's) stay apart, so
    an LSP target never counts an earlier run's MCP row there, nor the reverse."""
    from apm_cli.install.service_integration import ServiceIntegrationResult

    team, personal = Mock(), Mock()
    team.lsp_targets = ("claude",)
    personal.runtime_targets_for_scope.return_value = ("codex",)
    result = ServiceIntegrationResult(0, 0, team, None, personal)

    assert result.reconciled_runtimes(user_scope=False) == (
        frozenset({"codex"}),
        frozenset({"claude"}),
    )


def test_an_interrupted_services_stage_keeps_the_held_journal(tmp_path: Path) -> None:
    """#7570 review: an interrupt inside the services stage never releases the deploy
    journal it holds, so the transaction's rollback still restores every write."""
    from apm_cli.install.phases import services

    held = Mock()
    context = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    context.journal_awaits_services = held
    context.reconcile_services = Mock(side_effect=KeyboardInterrupt)

    with pytest.raises(KeyboardInterrupt):
        services.run(context)

    context.reconcile_services.assert_called_once()  # the interrupt came from the stage
    held.release_deploy_targets.assert_not_called()
    assert context.journal_awaits_services is held


def test_unrestricted_decision_uses_configured_mcp_runtimes_only() -> None:
    """#7636: when the target decision names no runtime (value=None at user scope),
    reconciled_runtimes() reports only the runtimes where MCP actually wrote or verified
    a server, still narrowed by --exclude."""
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.service_integration import ServiceIntegrationResult

    unrestricted = EffectiveTargetDecision(None, "default")
    with_claude = ServiceIntegrationResult(
        1, 0, unrestricted, configured_mcp_runtimes=frozenset({"claude"})
    )
    assert with_claude.reconciled_runtimes(user_scope=True) == (
        frozenset({"claude"}),
        frozenset(),
    )
    assert with_claude.reconciled_runtimes(user_scope=True, exclude="claude") == (
        frozenset(),
        frozenset(),
    )
    empty = ServiceIntegrationResult(0, 0, unrestricted)
    assert empty.reconciled_runtimes(user_scope=True) == (frozenset(), frozenset())


def test_restricted_decision_ignores_configured_mcp_runtimes() -> None:
    """#7635/#7636: a narrowed target decision never widens to configured_mcp_runtimes."""
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.service_integration import ServiceIntegrationResult

    restricted = EffectiveTargetDecision(["codex"], "cli")
    result = ServiceIntegrationResult(
        1, 0, restricted, configured_mcp_runtimes=frozenset({"claude", "codex"})
    )
    assert result.reconciled_runtimes(user_scope=True) == (
        frozenset({"codex"}),
        frozenset({"codex"}),
    )


def test_empty_decision_ignores_configured_mcp_runtimes() -> None:
    """#7636: an empty team decision (value=[]) still vouches for no runtime even if
    configured_mcp_runtimes is populated, whether on target_decision or mcp_decision."""
    from apm_cli.core.target_detection import EffectiveTargetDecision
    from apm_cli.install.service_integration import ServiceIntegrationResult

    empty = EffectiveTargetDecision([], "team")
    unrestricted = EffectiveTargetDecision(None, "default")
    on_target = ServiceIntegrationResult(1, 0, empty, configured_mcp_runtimes=frozenset({"claude"}))
    on_mcp = ServiceIntegrationResult(
        1, 0, unrestricted, mcp_decision=empty, configured_mcp_runtimes=frozenset({"claude"})
    )
    assert on_target.reconciled_runtimes(user_scope=False) == (frozenset(), frozenset())
    assert on_mcp.reconciled_runtimes(user_scope=False) == (frozenset(), frozenset())


def test_capture_reconciled_mcp_runtimes_nests_and_resets() -> None:
    """#7636: capture_reconciled_mcp_runtimes() isolates nested captures and restores
    the previous context variable on exit (including exceptions)."""
    from apm_cli.install.mcp.adopted_entries import (
        capture_reconciled_mcp_runtimes,
        record_reconciled_mcp_runtimes,
    )

    record_reconciled_mcp_runtimes(("ignored",))
    with capture_reconciled_mcp_runtimes() as outer:
        record_reconciled_mcp_runtimes(("claude",))
        with pytest.raises(RuntimeError, match="boom"):
            with capture_reconciled_mcp_runtimes() as inner:
                record_reconciled_mcp_runtimes(("codex",))
                assert inner == {"codex"}
                raise RuntimeError("boom")
        record_reconciled_mcp_runtimes(("cursor",))
    assert outer == {"claude", "cursor"}
    record_reconciled_mcp_runtimes(("ignored-after",))
    assert outer == {"claude", "cursor"}
