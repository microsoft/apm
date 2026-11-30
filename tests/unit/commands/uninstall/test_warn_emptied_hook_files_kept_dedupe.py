"""The kept-path warning names each emptied hook file exactly once (#5477).

PROMISE: P-LAW-ownership.preserve_unowned -- a kept file is named once with its
reason and the runnable next step; a path kept by two triggers is not warned
about twice.
CELL: OP=uninstall PRIM=hook TGT=claude ROOT=project
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.commands.uninstall.engine import _warn_emptied_hook_files_kept
from apm_cli.core.command_logger import CommandLogger

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]


def _emptied_hook_file(path: Path) -> Path:
    """Write a settings file that holds no hooks (an emptied hook file)."""
    path.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
    return path


def test_duplicate_kept_paths_warn_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A path that appears twice in kept_paths yields a single warning line (#5477)."""
    settings = _emptied_hook_file(tmp_path / "settings.json")
    logger = CommandLogger("uninstall")

    _warn_emptied_hook_files_kept(logger, [str(settings), str(settings)])

    warnings = [line for line in capsys.readouterr().out.splitlines() if "Kept" in line]
    assert len(warnings) == 1, warnings
    assert str(settings) in warnings[0]


def test_distinct_kept_paths_each_warn(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Two different emptied hook files each get their own warning line."""
    first = _emptied_hook_file(tmp_path / "a.json")
    second = _emptied_hook_file(tmp_path / "b.json")
    logger = CommandLogger("uninstall")

    _warn_emptied_hook_files_kept(logger, [str(first), str(second)])

    warnings = [line for line in capsys.readouterr().out.splitlines() if "Kept" in line]
    assert len(warnings) == 2, warnings