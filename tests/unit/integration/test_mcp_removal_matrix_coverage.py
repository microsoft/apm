"""The MCP removal lifecycle matrices cover every runtime that writes MCP config (#4792).

The matrices list config paths by hand; these checks fail when a new
MCP-writing runtime joins the client catalog without a cell.
"""

from __future__ import annotations

import pytest

from apm_cli.factory import ClientFactory
from tests.integration.test_mcp_legacy_unrecorded_claim_lifecycle import KEPT, REFUSING
from tests.integration.test_mcp_stale_removal_ownership_lifecycle import CONFIGS, TARGETS

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

# ``--target vscode`` folds into copilot (#3866); its branch has unit cells.
_ALIASES = {"vscode"}


def test_the_stale_removal_matrix_covers_every_mcp_writing_runtime() -> None:
    expected = set(ClientFactory.supported_clients()) - _ALIASES
    assert set(TARGETS) == expected
    assert set(CONFIGS) == expected, sorted(set(CONFIGS) ^ expected)


def test_every_mcp_writing_runtime_is_kept_or_refused_for_a_legacy_claim() -> None:
    covered = {(target, user) for target, user in KEPT + REFUSING}
    assert covered == {(t, u) for t in TARGETS for u in (False, True)}
    assert not set(KEPT) & set(REFUSING)


def test_native_comparison_covers_every_mcp_writer(tmp_path) -> None:
    """#3681/#4792: every MCP writer compares an existing entry with APM's last write
    before writing; only an unknown runtime is skipped. Derived from the client
    catalog, so a new writer (another IDE) cannot slip out of the comparison."""
    from apm_cli.install.mcp.ownership import native_comparison_clients

    writers = sorted(ClientFactory.supported_clients())
    clients = native_comparison_clients(
        [*writers, "not-a-runtime"], project_root=tmp_path, user_scope=False
    )

    assert "intellij" in writers
    assert set(clients) == set(writers)
