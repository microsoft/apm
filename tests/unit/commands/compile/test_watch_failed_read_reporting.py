"""A failed watch rebuild reports each save once, and never a superseded read (#7520).

PROMISE: compile --watch prints at most one "Error during recompilation" line per save:
a truncate raises two modify events that read the same empty apm.yml (one line), a read
the next write supersedes prints nothing (its own event rebuilds), and a separate later
save that is still invalid prints its own line. Every failure frees the debounce slot.
OWNER: apm_cli.commands.compile.watcher.APMFileHandler._recompile
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.commands.compile.watcher import APMFileHandler

pytestmark = pytest.mark.component

_ERROR = "Error during recompilation: apm.yml must contain a YAML object"


def _handler(rebuild) -> tuple[APMFileHandler, MagicMock]:
    error = MagicMock()
    logger = SimpleNamespace(progress=MagicMock(), success=MagicMock(), error=error)
    handler = APMFileHandler("AGENTS.md", None, False, True, logger)
    handler.recheck = None
    handler._recompile_locked = rebuild  # the rebuild the owner wraps, not the owner
    return handler, error


def _invalid(_changed: str) -> None:
    raise ValueError("apm.yml must contain a YAML object")


def _save(path: Path, text: str, mtime_ns: int) -> None:
    path.write_text(text, encoding="ascii")
    os.utime(path, ns=(mtime_ns, mtime_ns))


def test_the_two_events_of_one_truncate_print_one_error(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    _save(manifest, "", 1_000_000_000)
    handler, error = _handler(_invalid)

    handler._recompile(str(manifest))
    handler._recompile(str(manifest))

    assert [c.args[0] for c in error.call_args_list] == [_ERROR]
    assert handler.last_compile == 0.0


def test_a_read_the_next_write_supersedes_prints_nothing(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    _save(manifest, "", 1_000_000_000)

    def superseded(_changed: str) -> None:
        _save(manifest, "name: p\nversion: 1.0.0\n", 2_000_000_000)  # lands mid-read
        raise ValueError("apm.yml must contain a YAML object")

    handler, error = _handler(superseded)

    handler._recompile(str(manifest))

    assert error.call_args_list == []
    assert handler.last_compile == 0.0
    assert manifest.read_text(encoding="ascii") == "name: p\nversion: 1.0.0\n"


def test_each_separate_invalid_save_prints_its_own_error(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    handler, error = _handler(_invalid)

    _save(manifest, "", 1_000_000_000)
    handler._recompile(str(manifest))
    _save(manifest, "", 2_000_000_000)
    handler._recompile(str(manifest))

    assert [c.args[0] for c in error.call_args_list] == [_ERROR, _ERROR]


def test_a_rebuild_after_a_success_reports_the_same_bytes_again(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    _save(manifest, "", 1_000_000_000)
    outcomes = [_invalid, lambda _changed: None, _invalid]
    handler, error = _handler(lambda changed: outcomes.pop(0)(changed))

    for _ in range(3):
        handler._recompile(str(manifest))

    assert [c.args[0] for c in error.call_args_list] == [_ERROR, _ERROR]
    assert outcomes == []
