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


def _unreadable_record(tmp_path, monkeypatch):
    from apm_cli.install.manifest_journal import manifest_record_path

    monkeypatch.setenv("APM_HOME", str(tmp_path / "home"))
    workspace = tmp_path / "project"
    workspace.mkdir()
    record = manifest_record_path(workspace)
    record.parent.mkdir(parents=True)
    record.write_text("{not json", encoding="utf-8")
    return workspace, record


def test_a_dead_owners_record_stops_the_reader(tmp_path, monkeypatch) -> None:
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    workspace, record = _unreadable_record(tmp_path, monkeypatch)

    advice = unfinished_install_advice(InstallScope.PROJECT, workspace, stops=True)

    assert advice is not None and str(record) in advice
    assert record.read_text(encoding="utf-8") == "{not json"


def test_a_record_gone_once_its_owner_is_dead_stops_no_reader(tmp_path, monkeypatch) -> None:
    """#6502: the install finishes between the advice and the owner check; one re-read."""
    import os

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.unfinished_install import unfinished_install_advice

    workspace, record = _unreadable_record(tmp_path, monkeypatch)
    real_open = os.open

    def finishing_open(path, *args, **kwargs):
        if str(path).endswith(".owner"):
            record.unlink(missing_ok=True)  # the install committed and removed its record
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", finishing_open)

    assert unfinished_install_advice(InstallScope.PROJECT, workspace, stops=True) is None
    assert not record.exists()


def test_a_probe_still_refused_after_its_retries_fails_closed(tmp_path, monkeypatch) -> None:
    """#6398 review (Windows): msvcrt has no shared lock, so a probe refused on every
    retry cannot tell an owner from a slow reader: the reader reports the unfinished
    install instead of reading the project as clean."""
    import errno
    import os
    import sys
    import types

    from apm_cli.core.scope import InstallScope
    from apm_cli.install.locking import _PROBE_TRIES
    from apm_cli.install.unfinished_install import unfinished_install_advice

    workspace, record = _unreadable_record(tmp_path, monkeypatch)
    record.with_name(record.name + ".owner").write_bytes(b"")
    real_name, real_open, tries = os.name, os.open, []

    def owner_open(path, *args, **kwargs):
        if str(path).endswith(".owner"):
            os.name = "nt"  # only the owner probe runs as on Windows
        return real_open(path, *args, **kwargs)

    def refused(fd, mode, nbytes):
        tries.append(mode)
        if len(tries) == _PROBE_TRIES:
            os.name = real_name
        raise OSError(errno.EACCES, "locked by another process")

    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(LK_NBLCK=2, locking=refused))
    monkeypatch.setattr(os, "open", owner_open)
    try:
        advice = unfinished_install_advice(InstallScope.PROJECT, workspace, stops=True)
    finally:
        os.name = real_name

    assert len(tries) == _PROBE_TRIES, "the probe was not retried"
    assert advice is not None and str(record) in advice
