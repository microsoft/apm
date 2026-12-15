"""T11 harness-folder hints: every sighting shown with git's tracking state (#5755).

``apm init`` names the harness folders it found and whether git tracks them.
The probe runs a real ``git ls-files``, isolated from ambient repository
selection (``GIT_DIR``) and decoded as UTF-8 whatever the locale.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.init_asks_never_guesses")]


def _git(cwd: Path, *args: str) -> None:
    import subprocess

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=env)


class TestFoundHarnessFolders:
    """T11 hints: every sighting of a harness is shown with git's tracking state."""

    def test_hints_accumulate_every_sighting_of_one_harness(self, tmp_path):
        from apm_cli.commands.init import _resolve_init_targets

        _git(tmp_path, "init", "-q")
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text("{}\n", encoding="utf-8")
        (tmp_path / "CLAUDE.md").write_text("# notes\n", encoding="utf-8")
        _git(tmp_path, "add", ".claude")

        with (
            patch("apm_cli.commands.init._stdin_is_tty", return_value=True),
            patch("apm_cli.commands.init._prompt_target_selection", return_value=None) as picker,
        ):
            _resolve_init_targets(
                tmp_path, target_flag=None, yes=False, apm_yml_exists=False, logger=MagicMock()
            )

        prechecked, hints = picker.call_args.args
        assert prechecked == set()
        assert hints["claude"] == "(found .claude/, tracked; CLAUDE.md, not tracked)"

    def test_the_probe_ignores_ambient_git_dir_and_reads_utf8_names(self, tmp_path, monkeypatch):
        from apm_cli.commands.init import _found_harness_folders

        project, other = tmp_path / "web", tmp_path / "other"
        project.mkdir()
        other.mkdir()
        _git(project, "init", "-q")
        _git(other, "init", "-q")
        (project / ".claude").mkdir()
        (project / ".claude" / "r\u00e9sum\u00e9.md").write_text("x\n", encoding="utf-8")
        _git(project, "add", ".claude")
        monkeypatch.setenv("GIT_DIR", str(other / ".git"))

        assert _found_harness_folders(project) == [("claude", ".claude/", True)]
