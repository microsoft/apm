"""#7833: a change event for an apm.yml that is no longer there never rebuilds.

Built with the handler signature main already has, so the cell judges only the
behaviour: some platforms (macOS FSEvents) report a move-away as a modify at the
old path, and the watcher must warn once and skip the rebuild, then rebuild when
the manifest returns.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.commands.compile.watcher import APMFileHandler

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7", "P-INV-I9")]


def _handler() -> tuple[APMFileHandler, list[str], MagicMock]:
    warning = MagicMock()
    logger = SimpleNamespace(
        progress=MagicMock(),
        warning=warning,
        verbose_detail=MagicMock(),
        error=MagicMock(),
        success=MagicMock(),
    )
    handler = APMFileHandler("AGENTS.md", None, False, True, logger)
    rebuilt: list[str] = []
    handler._recompile = rebuilt.append  # the rebuild the routing reaches
    handler.debounce_delay = 0.0
    return handler, rebuilt, warning


@pytest.mark.parametrize("kind", ["modified", "moved"])
def test_an_event_for_a_missing_apm_yml_warns_once_and_rebuilds_only_when_it_returns(
    tmp_path: Path, kind: str
) -> None:
    handler, rebuilt, warning = _handler()
    manifest = tmp_path / "apm.yml"
    backup = tmp_path / "apm.yml.bak"
    backup.write_text("name: demo\nversion: 1.0.0\n", encoding="ascii")
    gone = SimpleNamespace(is_directory=False, src_path=str(manifest), dest_path=str(backup))

    for _ in range(2):
        (handler.on_modified if kind == "modified" else handler.on_moved)(gone)

    assert rebuilt == []
    assert warning.call_count == 1, warning.call_args_list
    assert "apm.yml" in str(warning.call_args)
    assert not manifest.exists() and backup.is_file()  # the watcher moved nothing back
    backup.replace(manifest)
    handler.on_modified(SimpleNamespace(is_directory=False, src_path=str(manifest)))
    assert rebuilt == [str(manifest)]
    assert manifest.read_text(encoding="ascii") == "name: demo\nversion: 1.0.0\n"
