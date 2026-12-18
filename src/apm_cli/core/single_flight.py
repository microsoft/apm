"""One computation per key among concurrent workers: the fill owner of APM's caches (#5838).

Install workers (parallel resolve, the pre-download pool) can miss the same
cache key at the same time. :meth:`SingleFlight.fill` lets the first worker
compute it while the others wait and receive its answer, so a cacheable
result is computed once. Callers put their cache generation in the key, so
a worker that arrives after a clear never joins an older fill.

Cost on the no-contention path: one lock acquire, one dict insert and one
dict delete around the computation, plus one ``Event.set``; a cache hit
never reaches this module.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from typing import Any

_observers: tuple[Callable[[Hashable], None], ...] = ()
_observers_lock = threading.Lock()
_counts = {"fills": 0, "joins": 0, "refills": 0}


@contextmanager
def observe_joins(callback: Callable[[Hashable], None]) -> Iterator[None]:
    """Call *callback(key)* whenever a worker starts waiting on another's fill."""
    global _observers
    with _observers_lock:
        _observers = (*_observers, callback)
    try:
        yield
    finally:
        with _observers_lock:
            _observers = tuple(o for o in _observers if o is not callback)


def fill_counts() -> dict[str, int]:
    """Diagnostic counts for this process: fills led, joins, and refills.

    A refill is a waiter that computed again because the fill it joined was
    not shared (an error, or a result the cache rejects): the only duplicate
    fills the owner allows.
    """
    with _observers_lock:
        return dict(_counts)


def _count(name: str) -> None:
    with _observers_lock:
        _counts[name] += 1


class _Flight:
    __slots__ = ("answer", "done", "owner", "share")

    def __init__(self, owner: int) -> None:
        self.owner = owner
        self.done = threading.Event()
        self.share = False
        self.answer: Any = None


class Claim:
    """A caller's place in one key's fill: it leads it, runs nested in it, or got its answer."""

    __slots__ = ("_flight", "answer", "key", "role")

    def __init__(
        self, key: Hashable, role: str, flight: _Flight | None, answer: Any = None
    ) -> None:
        self.key = key
        self.role = role  # "lead", "nested" or "shared"
        self._flight = flight
        self.answer = answer

    @property
    def shared(self) -> bool:
        """Whether another worker's fill already answered this caller."""
        return self.role == "shared"


class SingleFlight:
    """Keyed fills where concurrent misses of one key compute it once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._flights: dict[Hashable, _Flight] = {}

    def claim(self, key: Hashable) -> Claim:
        """Lead *key*'s fill, or wait for the one in flight and take its shared answer.

        A caller that leads (or runs nested in its own fill of the same key)
        computes, then MUST call :meth:`release`, also when it raises. A fill
        released unshared (an error, or a result the cache rejects) sends each
        waiter back to claim again, as without this owner. Other keys never
        wait on this one.
        """
        me = threading.get_ident()
        while True:
            with self._lock:
                flight = self._flights.get(key)
                if flight is None:
                    flight = self._flights[key] = _Flight(me)
                    _counts["fills"] += 1
                    return Claim(key, "lead", flight)
                if flight.owner == me:
                    return Claim(key, "nested", None)
                _counts["joins"] += 1
            for observer in _observers:
                observer(key)
            flight.done.wait()
            if flight.share:
                return Claim(key, "shared", None, flight.answer)
            _count("refills")

    def release(self, claim: Claim, answer: Any = None, *, share: bool = False) -> None:
        """End a led fill: hand *answer* to its waiters when *share*, else let them retry."""
        flight = claim._flight
        if claim.role != "lead" or flight is None or flight.done.is_set():
            return  # nested and shared claims own no fill; a fill ends once
        flight.answer, flight.share = answer, share
        with self._lock:
            if self._flights.get(claim.key) is flight:
                del self._flights[claim.key]
        flight.done.set()

    def fill(
        self,
        key: Hashable,
        produce: Callable[[], tuple[Any, bool]],
        nested: Callable[[], Any] | None = None,
    ) -> Any:
        """Return ``produce()``'s answer for *key*, computing it once among concurrent callers.

        *produce* returns ``(answer, share)``: it checks the cache, computes on
        a miss and publishes what it may keep. A shared answer is handed to
        every worker that waited on this fill; see :meth:`claim`. A nested fill
        of the same key on the leading worker runs *nested* (compute without
        publishing): its intermediate answer stays local, and only the leader's
        answer is published.
        """
        claim = self.claim(key)
        if claim.shared:
            return claim.answer
        if claim.role == "nested" and nested is not None:
            return nested()
        answer, share = None, False
        try:
            answer, share = produce()
            return answer
        finally:
            self.release(claim, answer, share=share)
