"""Pytest plugin for scripts/seed_replay.py: which check fired.

Loaded with ``-p seed_replay_probe`` inside a replay tree. Writes the JSON report
named by ``SEED_REPLAY_REPORT``: every failed report (node id, phase, the test's
markers, the crash location and its source line, the deepest traceback line in
the test module, the assertion message), every collection error, and the node
ids whose call passed. Standard library and pytest only: it runs in the replayed tree's
venv, whatever that tree pins.

It also blocks the session plugins named in ``SEED_REPLAY_BLOCK`` (comma
separated): the lifecycle receipts plugin reads the oracle tree's obligation
catalog, which an older ``src/`` cannot satisfy (a session-level KeyError before
any cell is judged). It only turns passes into failures for missing receipts,
never a failure into a pass, so blocking it leaves each cell's own verdict.
"""

from __future__ import annotations

import json
import linecache
import os

import pytest

_MARKERS: dict[str, list[str]] = {}
_REPORT: dict[str, list] = {"failures": [], "collect_errors": [], "passed": []}


def pytest_addoption(parser, pluginmanager) -> None:
    for name in filter(None, os.environ.get("SEED_REPLAY_BLOCK", "").split(",")):
        pluginmanager.set_blocked(name.strip())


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


def _relative(path: str) -> str:
    """*path* relative to the replay tree (the run's cwd), else unchanged."""
    root = os.getcwd() + os.sep
    return path[len(root) :].replace(os.sep, "/") if path.startswith(root) else path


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


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Which exception failed the phase: an assertion (a law's check raising, laws
    subclass AssertionError) or anything else (an error before the check ran)."""
    outcome = yield
    excinfo = call.excinfo
    if excinfo is not None:
        report = outcome.get_result()
        report.seed_replay_exc = excinfo.typename
        report.seed_replay_assertion = excinfo.errisinstance(AssertionError)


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
            "crash_rel": _relative(path),
            "crash_line": _line(path, lineno),
            "test_line": _test_line(report),
            "message": message[:20000],
            "exception": getattr(report, "seed_replay_exc", ""),
            "assertion": getattr(report, "seed_replay_assertion", False),
        }
    )


def pytest_sessionfinish(session) -> None:
    target = os.environ.get("SEED_REPLAY_REPORT")
    if target:
        with open(target, "w", encoding="utf-8") as handle:
            json.dump(_REPORT, handle, indent=1)
