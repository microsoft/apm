"""Per-invocation memos: one command's repeated, identical lookups are answered once.

A memo exists only inside :func:`invocation_scope`, which the root CLI group opens
for each command, so nothing outlives one invocation and direct API callers (and
tests that call owners without the CLI) see no memo at all. The state is a
lock-guarded module global rather than a context variable, so worker threads of
the same invocation share it.
"""

from __future__ import annotations

import contextvars
import functools
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, TypeVar

from apm_cli.utils.realpath_win import release_held

_T = TypeVar("_T")

_lock = threading.Lock()
_memos: dict[str, dict[Any, Any]] | None = None
_depth = 0
_overlapped = False
_generation = 0  # bumped whenever memos are invalidated; a stale read never publishes
_forgotten = 0  # bumped only when user code ran mid-command (forget_invocation_memos)
_FILLS: Any = None  # the SingleFlight of memo fills, made on first use (#5838)
# True inside a scope this context opened: only it (and calls nested in it) may
# reuse that scope; another thread's install overlaps instead (#6940 review).
_in_scope: contextvars.ContextVar[bool] = contextvars.ContextVar("apm_in_scope", default=False)


@contextmanager
def invocation_scope() -> Iterator[None]:
    """Give the enclosed command a fresh set of memos and drop them on exit.

    One CLI process runs one command, so scopes never overlap in practice. If
    they do (threads or nested runners), memoization is off for everyone until
    the last scope exits, so no invocation reads another's memo and no state
    survives the scopes.
    """
    global _memos, _depth, _overlapped, _generation
    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()
    with _lock:
        _generation += 1
        _depth += 1
        if _depth == 1:
            _memos, _overlapped = {}, False
            if registry is not None:
                registry.reset()
        else:
            _memos, _overlapped = None, True
    if _overlapped:
        release_held()  # holds are per invocation: none while scopes overlap
    token = _in_scope.set(True)
    try:
        yield
    finally:
        _in_scope.reset(token)
        with _lock:
            _generation += 1
            _depth -= 1
            ended = _depth == 0
            if ended:
                _memos, _overlapped = None, False
                registry = loaded_sealed_files()  # install may have loaded it meanwhile
                if registry is not None:
                    registry.reset()
        journal = sys.modules.get("apm_cli.install.manifest_journal")
        if ended and journal is not None:  # what one command kept for apm.yml (#6467)
            journal.forget_invocation_state()
        catalog = sys.modules.get("apm_cli.marketplace.catalog_policy")
        if ended and catalog is not None:  # whose policy the catalog gate judged
            catalog.forget_declaration()
        origins = sys.modules.get("apm_cli.core.ssh_origins")
        if ended and origins is not None:  # the SSH sources one command named (#7482)
            origins.forget_ssh_sources()
        release_held()


def invocation_scoped(function: Callable[..., _T]) -> Callable[..., _T]:
    """Run *function* inside an invocation scope unless one is already open (#6825 review).

    A programmatic caller (``InstallService.run`` without the CLI) gets the same
    per-command seal and memos the root CLI group opens, so a write-time seal never
    silently binds nothing; under the CLI the open scope is reused, never nested.
    Only the context that opened the scope reuses it: an install on another thread
    opens an overlapping scope, so it never reads this one's memos (staged consent
    included) and its exit never clears them (#6940 review).
    """

    @functools.wraps(function)
    def scoped(*args: Any, **kwargs: Any) -> _T:
        if _in_scope.get():
            return function(*args, **kwargs)
        with invocation_scope():
            return function(*args, **kwargs)

    return scoped


def invocation_active() -> bool:
    """Whether exactly one invocation scope is open (per-invocation state is allowed)."""
    with _lock:
        return _memos is not None and not _overlapped


def invocation_overlapped() -> bool:
    """Whether invocation scopes overlap: no per-invocation state is read until they end."""
    with _lock:
        return _overlapped


def invocation_memo(name: str) -> dict[Any, Any] | None:
    """Return the named memo of the current invocation, or ``None`` outside one.

    *name* must be a non-empty string: memos are told apart only by name.
    """
    if not isinstance(name, str) or not name:
        raise ValueError(f"invocation memo name must be a non-empty string, got {name!r}")
    with _lock:
        if _memos is None or _overlapped:
            return None
        return _memos.setdefault(name, {})


def forget_invocation_memos() -> None:
    """Drop every memo of the current invocation, keeping its scope open.

    Called after user code (a lifecycle command script) runs mid-command: it
    may have refreshed credentials or changed the git remote, so nothing
    learned before it may answer a later lookup. Held directories are released
    too: user code may rename or delete what APM held.
    """
    global _generation, _forgotten
    with _lock:
        _generation += 1
        _forgotten += 1
        if _memos is not None:
            for memo in _memos.values():
                memo.clear()  # a reference captured before the script sees nothing
            _memos.clear()
    release_held()


def forget_epoch() -> int:
    """How many times user code invalidated what this process learned.

    A reader that keeps an answer past its invocation (policy/_remote.py's
    record-render reuse) stamps it with this and drops it when it changes.
    """
    with _lock:
        return _forgotten


def _keep_all(_result: Any) -> bool:
    return True


def fill_per_invocation(
    name: str,
    key: Any,
    compute: Callable[[], _T],
    *,
    keep: Callable[[Any], bool] = _keep_all,
    confirm: Callable[[Any], tuple[bool, Any]] | None = None,
) -> _T:
    """*compute()* for *key* once per invocation, shared with workers that miss it together.

    The one fill owner of the named per-command memos (#5838): concurrent
    misses of one key compute it once (:class:`SingleFlight`), other keys
    proceed in parallel, and a fill in flight when the memos are forgotten
    neither publishes nor serves a later caller. Results ``keep`` rejects
    (errors a retry may clear) are recomputed on every call. *confirm(result)*
    returns ``(confirmed, refusal)``: an unconfirmed result is not stored and
    every waiter receives *refusal*. Outside a command, every call computes.
    """
    with _lock:
        generation = _generation
        memo = None if _memos is None or _overlapped else _memos.setdefault(name, {})
        if memo is not None and key in memo:
            return memo[key]
    if memo is None:
        return _confirmed(compute(), confirm)[0]

    def produce() -> tuple[Any, bool]:
        with _lock:
            if generation == _generation and key in memo:
                return memo[key], True
        result, stored = _confirmed(compute(), confirm)
        if not stored:
            return result, True  # the refusal answers every waiter; nothing is kept
        with _lock:
            # Publish only if nothing invalidated the memo meanwhile.
            if generation == _generation and keep(result):
                memo[key] = result
                return result, True
        return result, False

    def nested() -> Any:
        # A same-key fill inside its own fill: computed, never published.
        return _confirmed(compute(), confirm)[0]

    return _memo_fills().fill((name, generation, key), produce, nested)


def _memo_fills() -> Any:
    """The one SingleFlight of memo fills; imported on first fill, not at CLI startup."""
    global _FILLS
    if _FILLS is None:
        from apm_cli.core.single_flight import SingleFlight

        with _lock:
            if _FILLS is None:
                _FILLS = SingleFlight()
    return _FILLS


def _confirmed(result: Any, confirm: Callable[[Any], tuple[bool, Any]] | None) -> tuple[Any, bool]:
    """(the answer, whether it may be stored) for a computed *result*."""
    if confirm is None:
        return result, True
    confirmed, refusal = confirm(result)
    return (result, True) if confirmed else (refusal, False)


def memoized_per_invocation(
    name: str, *, keep: Callable[[Any], bool]
) -> Callable[[Callable[..., _T]], Callable[..., _T]]:
    """Reuse a result of *fn* within one invocation when ``keep(result)`` is true.

    Concurrent workers that miss one key together compute it once
    (:func:`fill_per_invocation`); other keys proceed in parallel. Results
    ``keep`` rejects (for example errors that a retry may clear) are
    recomputed on every call, exactly as without the memo.
    """

    def decorate(fn: Callable[..., _T]) -> Callable[..., _T]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> _T:
            key = (args, tuple(sorted(kwargs.items())))
            return fill_per_invocation(name, key, lambda: fn(*args, **kwargs), keep=keep)

        return wrapper

    return decorate
