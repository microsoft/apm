"""Only APM's own special-file refusal is printed by name at the MCP config (#7338).

Every other failure while configuring a Claude Code MCP server keeps the redacted
"Error configuring MCP server" line, since registry URLs and other inputs may carry
credentials; the refusal of a FIFO at ``.mcp.json`` is built from the path and its
kind alone, so it is printed with its fix.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.adapters.client.claude import ClaudeClientAdapter

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-value-rendering")]

_TOKEN = "ghp_" + "F4KE" * 9


class _Stdio(ClaudeClientAdapter):
    """A Claude adapter whose server renders as a plain stdio entry."""

    def _format_server_config(self, server_info, env_overrides=None, runtime_vars=None):
        return {"command": "echo", "args": []}


class _Failing(_Stdio):
    def update_config(self, config_updates, enabled=True, *, managed_fields=None):
        raise OSError(f"upstream said https://x:{_TOKEN}@registry.invalid failed")


def _configure(client: ClaudeClientAdapter) -> bool:
    return client.configure_mcp_server("fetch", server_info_cache={"fetch": {"name": "fetch"}})


def test_another_failure_keeps_the_redacted_line(tmp_path: Path, capsys) -> None:
    (tmp_path / ".claude").mkdir()

    ok = _configure(_Failing(project_root=tmp_path))

    printed = capsys.readouterr()
    assert ok is False
    assert "Error configuring MCP server" in printed.out + printed.err
    assert _TOKEN not in printed.out + printed.err


@pytest.mark.skipif(sys.platform == "win32", reason="needs os.mkfifo")
def test_a_fifo_at_the_project_mcp_config_is_refused_by_name(tmp_path: Path, capsys) -> None:
    (tmp_path / ".claude").mkdir()
    os.mkfifo(tmp_path / ".mcp.json")

    ok = _configure(_Stdio(project_root=tmp_path))

    printed = " ".join((lambda c: c.out + c.err)(capsys.readouterr()).split())
    assert ok is False
    assert "is a named pipe (FIFO), not a regular file, so it was not read." in printed
    assert "Move it aside, then run 'apm install'" in printed
    assert (tmp_path / ".mcp.json").is_fifo()
