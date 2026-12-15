"""The recorded run's environment-read log (install/verdict_record.py, #4977, #6339).

Moved out of ``verdict_record.py`` unchanged to keep it within the install
module budget; ``verdict_record`` re-exports these names.
"""

from __future__ import annotations

import os
import threading
from collections.abc import ItemsView, Iterator, KeysView
from contextlib import contextmanager
from typing import Any

# Shell bookkeeping (#6339): the shell rewrites these on every nesting level,
# command or `cd`. A whole-environment copy (a child process env) does not depend
# on them, so _env_log does not key a copy's read of them; a read by name (an MCP
# ${OLDPWD} placeholder) still keys them.
SHELL_BOOKKEEPING_ENV = ("_", "OLDPWD", "PS1", "SHLVL", "TERM_SESSION_ID")

_ENV_READS: set[str] = set()


class _CopyReads:
    """Shell bookkeeping reads made by a whole-environment copy (#6339).

    Two shapes copy every value: ``dict(env)``, ``{**env}`` and ``env.copy()``
    list ``env.keys()`` and then read each listed key in order; ``env.items()``
    (a filtered copy, a subprocess ``env=``) reads each key as it walks. A
    SHELL_BOOKKEEPING_ENV read inside such a copy is held and dropped only when
    the copy completes. A read by name, a bare key walk, or a copy cut short
    keys it.
    """

    def __init__(self, note: Any) -> None:
        self.note = note
        self.bookkeeping = frozenset(SHELL_BOOKKEEPING_ENV)
        # Per thread: [listed names, next index, held]; the resolver reads from threads.
        self.listed: dict[int, list[Any]] = {}
        self.open: dict[int, set[str]] = {}

    def hold(self) -> set[str]:
        held: set[str] = set()
        self.open[id(held)] = held
        return held

    def release(self, held: set[str]) -> None:
        self.open.pop(id(held), None)

    def keys_listed(self, names: list[Any]) -> None:
        if names:
            self.listed[threading.get_ident()] = [names, 0, self.hold()]

    def read(self, name: Any) -> bool:
        """True when this read is the next one a listed copy makes (and is accounted)."""
        ident = threading.get_ident()
        state = self.listed.get(ident)
        if state is None:
            return False
        names, index, held = state
        if names[index] != name:
            del self.listed[ident]  # not a copy: what it held stays open, so keyed
            return False
        if name in self.bookkeeping:
            held.add(name)
        else:
            self.note(name)
        state[1] = index + 1
        if state[1] == len(names):
            del self.listed[ident]
            self.release(held)
        return True

    def kept(self) -> set[str]:
        """Bookkeeping reads of copies that never completed: inputs after all."""
        return set().union(*self.open.values())


@contextmanager
def _env_log() -> Iterator[None]:
    """Log each variable the recorded run reads by name (``get``, ``[]``, ``in``).

    The static allowlist cannot see names built at run time (an MCP server's
    ``${VAR}`` placeholders, an adapter's XDG root); the record keys every such
    name too, so a change in any value the run consulted misses. Shell
    bookkeeping read only by a whole-environment copy is not keyed (_CopyReads).
    """
    original = os.environ
    base = type(original)
    read, walk = base.__getitem__, base.__iter__
    note = _ENV_READS.add
    copies = _CopyReads(note)
    listed = copies.listed
    upper = os.name == "nt"

    def _name(key: Any) -> Any:
        return key.upper() if upper and isinstance(key, str) else key

    class _ListedKeys(KeysView):  # type: ignore[type-arg]
        def __iter__(self) -> Iterator[str]:
            keys = list(walk(self._mapping))
            yield from keys
            copies.keys_listed([_name(key) for key in keys])  # a completed listing only

    class _CopiedItems(ItemsView):  # type: ignore[type-arg]
        def __iter__(self) -> Iterator[tuple[str, str]]:
            held = copies.hold()
            for key in walk(self._mapping):
                name = _name(key)
                (held.add if name in copies.bookkeeping else note)(name)
                yield key, read(self._mapping, key)
            copies.release(held)  # a completed walk only

    # A run reads the environment tens of thousands of times: one call, no super().
    class _Logged(base):  # type: ignore[misc,valid-type]
        def __getitem__(self, key: Any) -> Any:
            name = key.upper() if upper and isinstance(key, str) else key
            if not (listed and copies.read(name)):
                note(name)
            return read(self, key)

        def keys(self) -> KeysView[str]:
            return _ListedKeys(self)

        def items(self) -> ItemsView[str, str]:
            return _CopiedItems(self)

    logged = _Logged(
        original._data,  # type: ignore[attr-defined]
        original.encodekey,  # type: ignore[attr-defined]
        original.decodekey,  # type: ignore[attr-defined]
        original.encodevalue,  # type: ignore[attr-defined]
        original.decodevalue,  # type: ignore[attr-defined]
    )
    # A logging view over the same mapping, never a different environment.
    os.environ = logged  # type: ignore[assignment]  # noqa: B003
    try:
        yield
    finally:
        if os.environ is logged:
            os.environ = original  # type: ignore[assignment]  # noqa: B003
        _ENV_READS.update(copies.kept())
