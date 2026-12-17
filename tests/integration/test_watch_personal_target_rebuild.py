"""A watch rebuild judges ``--target`` against apm.yml under its own lock (#6672).

A ``targets remove`` mid-session can make the watched ``--target`` personal; the
next rebuild must skip it rather than write the team file for it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.commands.compile.watcher import APMFileHandler
from apm_cli.lens.ci_scope import CI_ENV_VARS

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]

_RULE = "Always write the failing test first."


def test_a_rebuild_skips_a_target_the_team_no_longer_compiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "apm.yml").write_text(
        "name: team\nversion: 1.0.0\ntargets: [cursor]\n", encoding="utf-8"
    )
    rules = tmp_path / ".apm" / "instructions"
    rules.mkdir(parents=True)
    (rules / "team.instructions.md").write_text(
        f'---\napplyTo: "**"\ndescription: Team rule\n---\n{_RULE}\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    logger = SimpleNamespace(
        progress=MagicMock(), success=MagicMock(), error=MagicMock(), warning=MagicMock()
    )
    handler = APMFileHandler(
        output="AGENTS.md",
        chatmode=None,
        no_links=False,
        dry_run=False,
        logger=logger,
        effective_target="claude",
        cli_target="claude",
    )

    handler._recompile(".apm/instructions/team.instructions.md")

    assert not (tmp_path / "CLAUDE.md").exists()
    assert logger.error.call_count == 0, logger.error.call_args_list
    warned = " ".join(str(call.args[0]) for call in logger.warning.call_args_list)
    assert "outside 'targets:'" in warned
