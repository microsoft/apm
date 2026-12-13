"""Invocation memos are told apart only by name, so a memo needs a real one."""

from __future__ import annotations

import threading
from collections.abc import Callable

import pytest

from apm_cli.core.invocation_memo import (
    _KEY_LOCK,
    forget_invocation_memos,
    invocation_memo,
    invocation_scope,
    single_flight,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-install-run-memos")]


@pytest.mark.parametrize("name", [None, "", 0, b"memo"])
@pytest.mark.parametrize("in_scope", [False, True])
def test_a_memo_without_a_non_empty_string_name_is_refused(name: object, in_scope: bool) -> None:
    """Refused inside and outside a command, so a bad name never shares a memo."""
    if in_scope:
        with invocation_scope(), pytest.raises(ValueError, match="non-empty string"):
            invocation_memo(name)  # type: ignore[arg-type]
    else:
        with pytest.raises(ValueError, match="non-empty string"):
            invocation_memo(name)  # type: ignore[arg-type]


class _WitnessLock:
    """A key lock that signals when a second caller reaches it."""

    def __init__(self, arrived: threading.Event) -> None:
        self._lock = threading.RLock()
        self._arrived = arrived
        self._entries = 0

    def __enter__(self) -> _WitnessLock:
        self._entries += 1
        if self._entries == 2:
            self._arrived.set()
        self._lock.acquire()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._lock.release()


def _start(target: Callable[[], object], out: list[object]) -> threading.Thread:
    thread = threading.Thread(target=lambda: out.append(target()), daemon=True)
    thread.start()
    return thread


def test_workers_that_miss_one_key_together_compute_it_once() -> None:
    """#5838 v5: the first fill is held until the contender reaches the key; one
    computation, both get its result."""
    calls: list[int] = []
    filling, contender_arrived, release = threading.Event(), threading.Event(), threading.Event()
    out: list[object] = []

    def compute() -> str:
        calls.append(1)
        if len(calls) > 1:
            contender_arrived.set()  # no key lock: the contender computes too
        filling.set()
        release.wait(10)
        return "verdict"

    with invocation_scope():
        memo = invocation_memo("racing")
        memo[(_KEY_LOCK, "key")] = _WitnessLock(contender_arrived)
        first = _start(lambda: single_flight("racing", "key", compute), out)
        assert filling.wait(10)
        contender = _start(lambda: single_flight("racing", "key", compute), out)
        assert contender_arrived.wait(10)
        release.set()
        first.join(10)
        contender.join(10)

    assert out == ["verdict", "verdict"]
    assert len(calls) == 1


def test_a_result_keep_rejects_is_returned_but_not_stored() -> None:
    with invocation_scope():
        assert single_flight("kept", "key", lambda: 1, keep=lambda _r: False) == 1
        assert single_flight("kept", "key", lambda: 2) == 2
        assert single_flight("kept", "key", lambda: 3) == 2


def test_a_nested_fill_of_its_own_key_completes() -> None:
    out: list[object] = []
    with invocation_scope():
        thread = _start(
            lambda: single_flight(
                "nested", "key", lambda: single_flight("nested", "key", lambda: 7)
            ),
            out,
        )
        thread.join(10)

    assert not thread.is_alive()
    assert out == [7]


def test_other_keys_progress_while_one_key_fills() -> None:
    filling, release = threading.Event(), threading.Event()
    held: list[object] = []

    def slow() -> str:
        filling.set()
        release.wait(10)
        return "slow"

    with invocation_scope():
        first = _start(lambda: single_flight("keys", "held", slow), held)
        assert filling.wait(10)
        other: list[object] = []
        thread = _start(lambda: single_flight("keys", "free", lambda: "free"), other)
        thread.join(10)
        progressed = not thread.is_alive()
        release.set()
        first.join(10)

    assert progressed
    assert other == ["free"]
    assert held == ["slow"]


def test_a_caller_after_a_forget_never_joins_the_old_flight() -> None:
    """#5838 v5: user code ran mid-command (forget), so a later ask of the key does not
    wait for, or reuse, a fill that started before it."""
    filling, release = threading.Event(), threading.Event()
    old: list[object] = []

    def stale() -> str:
        filling.set()
        release.wait(10)
        return "stale"

    with invocation_scope():
        first = _start(lambda: single_flight("forget", "key", stale), old)
        assert filling.wait(10)
        forget_invocation_memos()
        fresh: list[object] = []
        thread = _start(lambda: single_flight("forget", "key", lambda: "fresh"), fresh)
        thread.join(10)
        joined_old = thread.is_alive()
        release.set()
        first.join(10)
        stored = single_flight("forget", "key", lambda: "recomputed")

    assert not joined_old
    assert fresh == ["fresh"]
    assert old == ["stale"]
    assert stored == "fresh"
