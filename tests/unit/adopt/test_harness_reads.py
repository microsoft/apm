"""Discovery reads harness settings the way ``apm list`` does (#5478 review)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apm_cli.adopt.harness import harness_findings

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.init_asks_never_guesses")]

_ENTRY = {"command": "npx", "args": ["-y", "pkg"]}


def test_an_oversized_mcp_config_is_not_read(tmp_path: Path) -> None:
    """A config past the reader's byte cap yields no finding (the read is bounded)."""
    config = tmp_path / ".mcp.json"
    padding = " " * (1 << 20)
    config.write_text(json.dumps({"mcpServers": {"fs": _ENTRY}}) + padding, encoding="utf-8")

    findings = harness_findings(tmp_path, {}, user_scope=False)

    assert [f for f in findings if f["name"] == "fs"] == []
    assert config.stat().st_size > 1 << 20


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_project_scope_link_is_not_followed(tmp_path: Path) -> None:
    """Project-scope configs keep the lens reader's no-link policy: a symlinked
    .mcp.json pointing elsewhere is not read."""
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(json.dumps({"mcpServers": {"fs": _ENTRY}}), encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / ".mcp.json").symlink_to(elsewhere)

    findings = harness_findings(project, {}, user_scope=False)

    assert [f for f in findings if f["name"] == "fs"] == []
    assert (project / ".mcp.json").is_symlink()
