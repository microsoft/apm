"""Where a declared server holds the #2796 verdict (#7570)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apm_cli.constants import InstallMode
from apm_cli.deps.lockfile_support import LockfileConflictError
from apm_cli.install.context import InstallContext
from apm_cli.install.outcome import result_from_install_context, service_verdict_pending
from apm_cli.install.service_integration import ServiceIntegrationResult, ServiceReconciliation
from apm_cli.utils.diagnostics import DiagnosticCollector

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-outcome")]


@pytest.mark.parametrize(
    ("settles", "frozen", "pending"),
    [(False, False, 0), (True, False, 1), (False, True, 1)],
    ids=["update-or-lock", "install", "install-frozen"],
)
def test_a_server_declaration_holds_the_verdict_only_where_services_settle_it(
    tmp_path: Path, settles: bool, frozen: bool, pending: int
) -> None:
    """#7570: a declared server defers the #2796 verdict only for a caller that
    settles it after its services stage (the install pipeline, or install --frozen);
    apm update, deps update and lock never do, so they judge without it."""
    context = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    context.service_candidate_keys.add("./vendor/mcp-only")
    context.reconcile_services = Mock() if settles else None
    context.frozen = frozen
    assert result_from_install_context(context).service_pending_count == pending


class _Reconciled(ServiceReconciliation):
    """The services stage wrote its servers; only the settlement that follows runs."""

    def _reconcile(self, install_result):
        return ServiceIntegrationResult(1, 0, None)


def test_a_settlement_that_fails_after_reconciling_is_raised_again_not_reported_as_success(
    tmp_path: Path,
) -> None:
    """#7570: the verdict reads the staged lockfile after the services stage wrote
    its servers. A lockfile that read refuses (here a merge conflict) fails the stage,
    which rolls the install back, so the command's later ``settle`` must raise that
    failure again rather than return the reconciliation's counts as a success."""
    context = InstallContext(project_root=tmp_path, apm_dir=tmp_path)
    context.service_candidate_keys.add("./vendor/mcp-only")
    context.reconcile_services = Mock()
    context.diagnostics = DiagnosticCollector()
    context.diagnostics.agent_plugin_target_excluded("skipped", package="./vendor/ap-kit")
    pending = result_from_install_context(context)
    assert service_verdict_pending(pending)
    lock_path = tmp_path / "apm.lock.yaml"
    lock_path.write_text("<<<<<<< HEAD\nlockfile_version: '1'\n=======\n>>>>>>> theirs\n")
    command = SimpleNamespace(
        install_mode=InstallMode.ALL, scope=None, runtime="claude", exclude=None
    )
    reconcile = _Reconciled(command, lambda _result: {}, lock_path=lock_path)

    with pytest.raises(LockfileConflictError) as raised:
        reconcile(pending)
    with pytest.raises(LockfileConflictError) as settled:
        reconcile.settle(pending)
    assert settled.value is raised.value
