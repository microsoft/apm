"""Only a stale retirement may release a user-edited MCP entry (#4864 M1).

A still-declared (deselected) server's retirement runs outside the keep-edited
scope whatever order the runs take; a stale one runs inside it, and a release
is recorded, then refused once, naming the entry.
"""

from __future__ import annotations

import pytest

from apm_cli.install.mcp.retirement import retire_mcp_claims
from apm_cli.integration import mcp_integrator

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def _remover(scoped: dict, edited_on: str | None = None):
    def remove(names, runtime, _exclude):
        collector = mcp_integrator._KEEP_EDITED.get()
        scoped[runtime] = collector is not None
        if collector is not None and runtime == edited_on:
            collector.update((runtime, name, f"{runtime}.json") for name in names)

    return remove


def test_only_stale_runs_enter_the_release_scope() -> None:
    scoped: dict = {}
    refusals: list = []
    retire_mcp_claims(
        {"zz-deselected": {"declared"}, "aa-deselected": {"declared"}},
        ({"gone"}, {"mm-stale": {"gone"}, "ab-stale": {"gone"}}, None),
        _remover(scoped),
        lambda removed, planned: refusals.append(removed),
    )
    assert scoped == {
        "zz-deselected": False,
        "aa-deselected": False,
        "mm-stale": True,
        "ab-stale": True,
    }
    assert refusals == []


def test_a_released_stale_edit_is_returned_and_named_once_never_refused(capsys) -> None:
    """QL (1): the install converged, so a release is a warning, never a refusal."""
    from apm_cli.core.command_logger import CommandLogger
    from apm_cli.install.mcp.retirement import warn_released_edits

    scoped: dict = {}
    refusals: list = []
    released = retire_mcp_claims(
        {"deselected": {"declared"}},
        ({"gone"}, {"stale": {"gone"}}, None),
        _remover(scoped, edited_on="stale"),
        lambda removed, planned: refusals.append(removed),
    )
    warn_released_edits(CommandLogger("install"), released)

    assert released == {("stale", "gone", "stale.json")}
    assert refusals == []
    out = " ".join(capsys.readouterr().out.split())
    assert (
        out.count("Kept your edited MCP server 'gone' entry in the stale config (stale.json)") == 1
    )
