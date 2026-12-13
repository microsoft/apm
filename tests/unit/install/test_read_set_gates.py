"""The read set's pure gates: where it captures, and which /proc files it may skip."""

from __future__ import annotations

import os

import pytest

from apm_cli.install import local_repass_record, read_set

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]


def test_windows_takes_the_full_path(monkeypatch) -> None:
    monkeypatch.setattr(os, "name", "nt")

    assert local_repass_record.parse(["install", "-g", "plugins"]) is None
    assert local_repass_record.replay(["install", "-g", "plugins"]) is False
    assert read_set.start() is None


def test_only_the_named_status_files_are_excluded_from_the_read_set() -> None:
    assert {
        "/proc/self/status": "umask",
        "/proc/thread-self/status": "umask",
        f"/proc/{os.getpid()}/status": "umask",
    } == read_set.PROCESS_FILES


def test_a_wrapped_call_keeps_its_platform_capabilities() -> None:
    supported = {name for name in ("open", "stat") if getattr(os, name) in os.supports_dir_fd}
    reads = read_set.start()
    try:
        during = {name for name in ("open", "stat") if getattr(os, name) in os.supports_dir_fd}
    finally:
        read_set.stop(reads)

    assert during == supported
    assert {name for name in ("open", "stat") if getattr(os, name) in os.supports_dir_fd} == (
        supported
    )
    assert all(fn.__name__ != "wrapper" for fn in os.supports_dir_fd)
