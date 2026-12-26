"""``apm approve --pending`` with an ``apm_modules/_local`` it cannot read (#7912).

Without apm.lock.yaml, an unreadable ``_local`` is not the folder of path dependencies:
``--pending`` names it with the lockfile remedy and exits 0 instead of failing with a
PermissionError. Each cell runs the command in-process and observes what it prints.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.commands.approve import approve_cmd

pytestmark = [pytest.mark.component, pytest.mark.promise("P-LAW-outcome.printed_remedy_converges")]

_HOOKY = (
    "---\nname: hooky\ndescription: d\nhooks:\n  PreToolUse:\n    - matcher: Bash\n"
    "      hooks:\n        - type: command\n          command: echo hi\n---\nbody\n"
)
_UNREAD_LOCAL = "_local: cannot be checked without apm.lock.yaml"


def _project(root: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with no lockfile whose ``_local`` holds one path package with a hook."""
    (root / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    local = root / "apm_modules" / "_local"
    (local / "hooky").mkdir(parents=True)
    (local / "hooky" / "SKILL.md").write_text(_HOOKY, encoding="ascii")
    monkeypatch.chdir(root)
    return local


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes a non-root user obeys"
)
@pytest.mark.parametrize(
    "mode", [0o000, 0o111, 0o444], ids=["no-access", "search-only", "read-only"]
)
def test_pending_names_an_unreadable_local_folder_with_the_lockfile_remedy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: int
) -> None:
    """Red on beed596d as a non-root user: exit 1 with Errno 13 (no-access, read-only)
    or a listing failure (search-only), and no ``_local`` line."""
    local = _project(tmp_path, monkeypatch)
    local.chmod(mode)
    try:
        result = CliRunner().invoke(approve_cmd, ["--pending"])
    finally:
        local.chmod(0o755)

    assert result.exit_code == 0, result.output
    assert f"  {_UNREAD_LOCAL}" in result.output.splitlines(), result.output
    assert "hooky" not in result.output, result.output


def test_pending_still_lists_a_readable_local_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a readable ``_local`` expands, so its package is listed as pending."""
    _project(tmp_path, monkeypatch)

    result = CliRunner().invoke(approve_cmd, ["--pending"])

    assert result.exit_code == 0, result.output
    assert "  hooky: 1 hook(s)" in result.output.splitlines(), result.output
    assert _UNREAD_LOCAL not in result.output, result.output
