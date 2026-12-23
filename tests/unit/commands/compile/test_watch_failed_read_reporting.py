"""A failed watch rebuild reports each save once, and never a superseded read (#7520).

PROMISE: compile --watch prints what main prints for a save that settles: an editor's
truncate (an empty apm.yml) neither rebuilds, prints nor takes the debounce slot, so the
completing write rebuilds once, while an apm.yml still empty when the debounce window
ends is judged once, as main judges it; a read the next write supersedes prints nothing;
two events of one invalid save print one line; a separate later invalid save prints its
own.
OWNER: apm_cli.commands.compile.watcher.APMFileHandler._recompile
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.commands.compile.watcher import APMFileHandler

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I9", "P-INV-I7")]

_ERROR = "Error during recompilation: apm.yml must contain a YAML object"


def _handler(rebuild) -> tuple[APMFileHandler, MagicMock]:
    error = MagicMock()
    logger = SimpleNamespace(
        progress=MagicMock(), success=MagicMock(), error=error, verbose_detail=MagicMock()
    )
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


def test_an_emptied_apm_yml_is_mid_save_and_neither_rebuilds_nor_takes_the_slot(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "apm.yml"
    _save(manifest, "", 1_000_000_000)
    rebuilt: list[str] = []
    handler, error = _handler(rebuilt.append)
    event = SimpleNamespace(is_directory=False, src_path=str(manifest))

    handler.debounce_delay = 0.05
    handler.on_modified(event)  # the editor's truncate
    assert rebuilt == [] and handler.last_compile == 0.0
    _save(manifest, "name: p\nversion: 1.0.0\n", 2_000_000_000)
    handler.on_modified(event)  # the write that completes the save
    handler.empty_recheck.join(timeout=5)  # the settled re-check sees the new save

    assert rebuilt == [str(manifest)]
    assert error.call_args_list == []
    assert handler.logger.progress.call_args_list == []


def test_an_apm_yml_still_empty_when_the_window_ends_is_judged_once(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    _save(manifest, "", 1_000_000_000)
    handler, error = _handler(_invalid)
    handler.debounce_delay = 0.05
    event = SimpleNamespace(is_directory=False, src_path=str(manifest))

    handler.on_modified(event)
    handler.on_modified(event)  # a truncate raises two events: one re-check, re-armed
    handler.empty_recheck.join(timeout=5)

    assert [c.args[0] for c in error.call_args_list] == [_ERROR]
    assert manifest.read_bytes() == b""
