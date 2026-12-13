"""The closed lists of what a replayed no-op may contain (#5838 L3, AUD Q1 and C2).

Two lists, one module, both behind the install-deployment-replay-allowlists guard:
the static notices below, and the one socket a recording run may open
(:data:`LOOPBACK_PROBES`).


A verified-state record never replays a warning, except a line produced by a
function on this list: a PURE function (no I/O, environment or clock) of inputs
the record keys. The function's call is noted when the recorded run makes it;
at record time each warning line must equal ``[!] `` plus the function's result,
recomputed from the noted arguments: the exact string, never a pattern. An
error line (``[x]``) is never allowlistable.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

_NOTED: list[tuple[str, tuple, str]] = []


def _unsupported_user_scope(targets: tuple[str, ...]) -> str:
    from apm_cli.core.scope import warn_unsupported_user_scope

    return warn_unsupported_user_scope(targets)


# name -> pure function. CLOSED LIST: adding an entry needs its purity cell and its
# mutation cell (tests/unit/install/test_static_notices.py).
ALLOWED: dict[str, Callable[..., str]] = {
    "unsupported_user_scope": _unsupported_user_scope,
}


def note(name: str, *args: Any) -> str:
    """Compute and note one allowlisted notice for the running record; return its text."""
    text = ALLOWED[name](*args)
    _NOTED.append((name, args, text))
    return text


def reset() -> None:
    _NOTED.clear()


def allowed_line(line: str) -> bool:
    """Whether *line* is exactly ``[!] `` plus a noted notice, recomputed now."""
    stripped = line.strip()
    if not stripped.startswith("[!] "):
        return False
    for name, args, text in _NOTED:
        if stripped == f"[!] {text}" and ALLOWED[name](*args) == text:
            return True
    return False


# urllib3's import-time IPv6 capability probe: one AF_INET6 socket bound to
# ('::1', 0) and closed, never connected (AUD C2 exception, exact match only).
LOOPBACK_PROBES = frozenset({("::1", 0)})


def socket_probe(family: int, address: Any) -> bool:
    """Whether a bind is exactly the allowlisted IPv6 capability probe."""
    import socket

    return (
        family == socket.AF_INET6
        and isinstance(address, tuple)
        and tuple(address[:2]) in LOOPBACK_PROBES
    )
