"""Pytest plugin of the list law fault executor (#6315): one JSON line per test phase.

Loaded with ``-p tests.lifecycle._fault_report`` by ``fault_executor``; it writes
to the file named by ``APM_FAULT_REPORT`` and does nothing without it. A failed
phase carries its traceback frames, so the executor can tell the step that went
red from a crash somewhere else.
"""

from __future__ import annotations

import json
import os

REPORT_ENV = "APM_FAULT_REPORT"


def _frames(report) -> list[list]:
    entries = getattr(getattr(report.longrepr, "reprtraceback", None), "reprentries", None) or ()
    frames = []
    for entry in entries:
        where = getattr(entry, "reprfileloc", None)
        if where is not None:
            frames.append([str(where.path).replace("\\", "/"), int(where.lineno)])
    return frames


def pytest_runtest_logreport(report) -> None:
    path = os.environ.get(REPORT_ENV)
    if not path:
        return
    record = {"nodeid": report.nodeid, "when": report.when, "outcome": report.outcome}
    if report.failed:
        record["frames"] = _frames(report)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")
