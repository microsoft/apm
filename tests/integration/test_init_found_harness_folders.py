"""T11 harness-folder hints: every sighting shown with git's tracking state (#5755).

``apm init`` names the harness folders it found and whether git tracks them.
The probe runs a real ``git ls-files``, isolated from ambient repository
selection (``GIT_DIR``) and decoded as UTF-8 whatever the locale. When git
cannot answer (a failed listing), the folder is named with no tracking claim.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from tests.utils.terminal_cli_runner import TerminalCliRunner

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.init_asks_never_guesses")]

_ADVICE = "No team targets recorded; declare them under 'targets:' in apm.yml"
# Name, version, description and author keep their defaults; Enter at the
# picker selects nothing; then continue without pinning, then confirm.
_PICK_NOTHING = "\n\n\n\n\ny\ny\n"


def _git(cwd: Path, *args: str) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=env)


def _repo(root: Path, *, tracked: tuple[str, ...] = (), untracked: tuple[str, ...] = ()) -> Path:
    _git(root, "init", "-q")
    for name in (*tracked, *untracked):
        if name.endswith("/"):
            (root / name).mkdir()
            (root / name / "r\u00e9sum\u00e9.md").write_text("x\n", encoding="utf-8")
        else:
            (root / name).write_text("# notes\n", encoding="utf-8")
    if tracked:
        _git(root, "add", *tracked)
    return root


def _flat(output: str) -> str:
    return " ".join(output.split())


def test_hints_accumulate_every_sighting_of_one_harness(tmp_path, monkeypatch):
    project = _repo(tmp_path, tracked=(".claude/",), untracked=("CLAUDE.md",))
    monkeypatch.chdir(project)

    result = TerminalCliRunner().invoke(cli, ["init"], input=_PICK_NOTHING)

    assert result.exit_code == 0, result.output
    assert "[ ] claude  (found .claude/, tracked; CLAUDE.md, not tracked)" in result.output


def test_the_probe_ignores_ambient_git_dir_and_reads_utf8_names(tmp_path, monkeypatch):
    (tmp_path / "web").mkdir()
    project = _repo(tmp_path / "web", tracked=(".claude/",), untracked=(".cursor/",))
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.chdir(project)

    result = CliRunner().invoke(cli, ["init", "--yes"])

    assert result.exit_code == 0, result.output
    assert f"[i] Found harness folders: .claude/ (tracked), .cursor/ (not tracked). {_ADVICE}" in (
        _flat(result.output)
    )


def test_a_failed_git_listing_names_the_folder_with_no_tracking_claim(tmp_path, monkeypatch):
    project = _repo(tmp_path, tracked=(".claude/",))
    (project / ".git" / "index").write_bytes(b"not an index")
    monkeypatch.chdir(project)

    result = CliRunner().invoke(cli, ["init", "--yes"])

    assert result.exit_code == 0, result.output
    assert f"[i] Found harness folders: .claude/. {_ADVICE}" in _flat(result.output)
    assert "tracked" not in result.output
