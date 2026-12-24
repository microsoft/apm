"""Owner cells for the MCP panel's closing line (#7433)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apm_cli.install.mcp.status_line import apm_written_servers

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-outcome.status_matches_state")]


def _dep(*, self_defined: bool) -> SimpleNamespace:
    return SimpleNamespace(
        name="srv", is_self_defined=self_defined, native_runtimes=frozenset({"claude"})
    )


@pytest.mark.parametrize(
    ("self_defined", "runtimes", "written"),
    [
        pytest.param(True, ["claude"], 0, id="a self-defined server loaded from its plugin"),
        pytest.param(False, ["claude"], 1, id="a registry server of a native-routed package"),
        pytest.param(True, ["claude", "cursor"], 1, id="a runtime that does not load the plugin"),
        pytest.param(True, [], 1, id="a scoped-out server counts as before"),
    ],
)
def test_the_panel_speaks_for_the_servers_the_writer_handles(
    self_defined: bool, runtimes: list[str], written: int
) -> None:
    dep = _dep(self_defined=self_defined)
    assert apm_written_servers([dep], {id(dep): runtimes}) == written
