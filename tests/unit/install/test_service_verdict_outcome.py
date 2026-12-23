"""Where a declared server holds the #2796 verdict (#7570)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from apm_cli.install.context import InstallContext
from apm_cli.install.outcome import result_from_install_context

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
