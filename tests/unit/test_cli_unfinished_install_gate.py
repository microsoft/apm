"""Audit and an interrupted install: a half-applied project never passes (#6383).

``apm audit`` keeps its own findings and exit code; the reader gate adds one
line of advice as audit's context closes, and turns a clean exit into 1.
"""

from __future__ import annotations

import sys

import click
import pytest
from click.testing import CliRunner

from apm_cli.cli import _audit_reports_unfinished

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
]


def _audit_exiting(code: int | None) -> click.Group:
    @click.group()
    @click.pass_context
    def root(ctx: click.Context) -> None:
        ctx.call_on_close(lambda: _audit_reports_unfinished("ADVICE", _info))

    @root.command()
    def audit() -> None:
        click.echo("REPORT")
        if code is not None:
            sys.exit(code)

    return root


def _info(message: str, symbol: str) -> None:
    click.echo(f"[{symbol}] {message}")


@pytest.mark.parametrize(
    ("audit_exit", "expected"),
    [(None, 1), (0, 1), (1, 1), (2, 2), (3, 3)],
    ids=["returns", "exits-0", "exits-1", "exits-2", "exits-3"],
)
def test_audit_keeps_its_exit_code_but_never_passes_an_unfinished_install(
    audit_exit: int | None, expected: int
) -> None:
    result = CliRunner().invoke(_audit_exiting(audit_exit), ["audit"])
    assert result.exit_code == expected, result.output
    assert result.output.splitlines() == ["REPORT", "[info] ADVICE"]
