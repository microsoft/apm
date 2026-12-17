"""Pytest plugin for scripts/seed_replay.py: which check fired.

Loaded with ``-p seed_replay_probe`` inside a replay tree. Writes the JSON report
named by ``SEED_REPLAY_REPORT``: every failed report (node id, phase, the test's
markers, the crash location and its source line, the deepest traceback line in
the test module, the assertion message), every collection error, and the node
ids whose call passed. Standard library only: it runs in the replayed tree's
venv, whatever that tree pins.
"""

from __future__ import annotations

import json
import linecache
import os

_MARKERS: dict[str, list[str]] = {}
_REPORT: dict[str, list] = {"failures": [], "collect_errors": [], "passed": []}


def _marker(mark) -> str:
    args = ", ".join(repr(arg) for arg in mark.args)
    return f"{mark.name}({args})" if args else mark.name


def pytest_collection_modifyitems(items) -> None:
    for item in items:
        _MARKERS[item.nodeid] = [
            _marker(mark) for mark in item.iter_markers() if mark.name != "parametrize"
        ]


def pytest_collectreport(report) -> None:
    if report.failed:
        _REPORT["collect_errors"].append(
            {"nodeid": report.nodeid, "message": str(report.longrepr)[-2000:]}
        )


def _line(path: str, lineno: int) -> str:
    return linecache.getline(path, lineno).strip() if path and lineno > 0 else ""


def _test_line(report) -> str:
    """The last traceback line inside the test's own module: the cell's assertion."""
    module = report.nodeid.split("::", 1)[0]
    entries = getattr(getattr(report.longrepr, "reprtraceback", None), "reprentries", ())
    found = ""
    for entry in entries:
        location = getattr(entry, "reprfileloc", None)
        if location is not None and location.path.replace(os.sep, "/").endswith(module):
            found = f"{module}:{location.lineno}: {_line(location.path, location.lineno)}"
    return found


def pytest_runtest_logreport(report) -> None:
    if report.passed and report.when == "call":
        _REPORT["passed"].append(report.nodeid)
    if not report.failed:
        return
    crash = getattr(report.longrepr, "reprcrash", None)
    path = getattr(crash, "path", "") or ""
    lineno = getattr(crash, "lineno", 0) or 0
    message = getattr(crash, "message", None) or str(report.longrepr)
    _REPORT["failures"].append(
        {
            "nodeid": report.nodeid,
            "when": report.when,
            "markers": _MARKERS.get(report.nodeid, []),
            "crash": f"{path}:{lineno}",
            "crash_line": _line(path, lineno),
            "test_line": _test_line(report),
            "message": message[:20000],
        }
    )


def pytest_sessionfinish(session) -> None:
    target = os.environ.get("SEED_REPLAY_REPORT")
    if target:
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(_REPORT, handle, indent=1)
