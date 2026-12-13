"""The replayable static notices are a closed list of pure functions (AUD Q1)."""

from __future__ import annotations

import os
import sys
import time

import pytest

from apm_cli.install import static_notices

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]

_SAMPLES = {"unsupported_user_scope": (("opencode", "claude", "windsurf"),)}
_EVENTS: list[str] = []
_WATCHING: list[bool] = []


def _audit(event: str, _args: tuple) -> None:
    if _WATCHING and event in ("open", "os.listdir", "os.scandir", "subprocess.Popen"):
        _EVENTS.append(event)


sys.addaudithook(_audit)


class _NoEnv(dict):
    def __getitem__(self, key):
        raise AssertionError(f"read the environment: {key}")

    get = __getitem__


def test_the_allowlist_is_closed_and_every_entry_has_a_sample() -> None:
    assert set(static_notices.ALLOWED) == set(_SAMPLES)


@pytest.mark.parametrize("name", sorted(_SAMPLES))
def test_every_allowlisted_notice_is_pure(monkeypatch, name) -> None:
    function = static_notices.ALLOWED[name]
    expected = function(*_SAMPLES[name])  # imports warm, outside the watch
    for clock in ("time", "time_ns", "monotonic", "perf_counter"):
        monkeypatch.setattr(time, clock, lambda: pytest.fail("read the clock"))
    monkeypatch.setattr(os, "environ", _NoEnv())
    _EVENTS.clear()
    _WATCHING.append(True)
    try:
        again = function(*_SAMPLES[name])
    finally:
        _WATCHING.clear()

    assert _EVENTS == []
    assert again == expected


def test_a_warning_line_replays_only_as_its_exact_recomputed_notice() -> None:
    static_notices.reset()
    text = static_notices.note("unsupported_user_scope", ("opencode",))

    assert static_notices.allowed_line(f"[!] {text}")
    assert not static_notices.allowed_line(f"[!] {text} (edited)")
    assert not static_notices.allowed_line(f"[x] {text}")
    static_notices.reset()
    assert not static_notices.allowed_line(f"[!] {text}")
