"""A skipped local bundle file is named once per command, by the pass that reports it."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install.local_bundle_paths import report_bundle_skip

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-local-bundle-hook-trust")]


class _Logger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def warning(self, message: str) -> None:
        self.lines.append(message)


def test_a_silent_pass_leaves_the_file_to_be_named_by_the_reporting_pass() -> None:
    source, logger = Path("/b/skills/hs/run.sh"), _Logger()
    with invocation_scope():
        silent = [report_bundle_skip("skipped", source, None, None, "pkg") for _ in range(2)]
        reported = [report_bundle_skip("skipped", source, None, logger, "pkg") for _ in range(2)]

    assert silent == [1, 1]
    assert reported == [1, 0]
    assert logger.lines == ["skipped"]


def test_a_different_reason_for_the_same_file_is_named_too() -> None:
    source, logger = Path("/b/skills/hs/run.sh"), _Logger()
    with invocation_scope():
        counts = [report_bundle_skip(reason, source, None, logger, "pkg") for reason in "ab"]

    assert counts == [1, 1]
    assert logger.lines == ["a", "b"]
