"""Reading a hook source never blocks on a special file (#5656, R138).

A FIFO in place of a hook JSON file is unreadable, not a wait: the parse
returns ``None`` at once, and a regular file still parses.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path

import pytest

from apm_cli.integration.hook_source_selection import _parse_hook_json

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I7")]

_LOGGER = logging.getLogger("test-hook-source-nonblocking")


@pytest.mark.skipif(sys.platform == "win32", reason="needs a FIFO")
def test_a_fifo_hook_source_is_unreadable_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "own.json"
    os.mkfifo(fifo)
    results: list[object] = []
    worker = threading.Thread(
        target=lambda: results.append(_parse_hook_json(fifo, logger=_LOGGER)), daemon=True
    )

    worker.start()
    worker.join(timeout=5)

    assert not worker.is_alive(), "parsing a FIFO hook source blocked"
    assert results == [None]


def test_a_regular_hook_source_still_parses(tmp_path: Path) -> None:
    document = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}
    source = tmp_path / "own.json"
    source.write_text(json.dumps(document), encoding="utf-8")

    assert _parse_hook_json(source, logger=_LOGGER) == document
