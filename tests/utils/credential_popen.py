"""A ``subprocess.Popen`` stand-in for the ``git credential`` child (#5490).

``token_manager.run_credential_command`` owns the credential child: it starts
``git credential <action>`` with ``Popen`` and stops its whole process tree on
a timeout. Tests keep that runner real and replace only the process, at the
I/O boundary, with :func:`credential_popen`. The fake hands each credential
command to *handler*, a ``subprocess.run``-shaped callable
(``handler(args, input=..., timeout=..., env=...)`` returning an object with
``returncode``/``stdout``/``stderr``, or raising), so a ``MagicMock`` handler
keeps ``call_args`` exactly as a ``subprocess.run`` fake had them. Every other
``Popen`` (and the actions not listed in *actions*) starts the real process.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock, patch

# No such process group: a kill of the fake's tree fails with ESRCH.
_ABSENT_PID = 2**31 - 1


class _CredentialProcess:
    """One fake ``git credential`` child; answers through *handler* on communicate."""

    def __init__(self, handler: Callable[..., Any], args: Any, env: Any) -> None:
        self._handler = handler
        self.args = args
        self._env = env
        self.pid = _ABSENT_PID
        self.returncode: int | None = None
        self.stdin = self.stdout = self.stderr = None

    def communicate(self, input: str | None = None, timeout: float | None = None):
        # The runner reads in short slices (#6949): the handler answers once, and a
        # TimeoutExpired answer is a child that never replies, each slice blocking.
        if not hasattr(self, "_answer"):
            try:
                self._answer: Any = self._handler(
                    self.args, input=input, timeout=timeout, env=self._env
                )
            except subprocess.TimeoutExpired as exc:
                self._answer = exc
        if isinstance(self._answer, subprocess.TimeoutExpired):
            time.sleep(timeout or 0)
            raise subprocess.TimeoutExpired(self.args, timeout or 0)
        result = self._answer
        self.returncode = result.returncode
        return result.stdout, getattr(result, "stderr", "")

    def kill(self) -> None:
        if self.returncode is None:
            self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode if self.returncode is not None else -9

    def poll(self) -> int | None:
        return self.returncode

    def __enter__(self) -> _CredentialProcess:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None


def credential_popen(
    handler: Callable[..., Any],
    *,
    actions: Iterable[str] = ("fill", "approve", "reject"),
) -> Callable[..., Any]:
    """A ``Popen`` replacement routing ``git credential <action>`` to *handler*."""
    real_popen = subprocess.Popen
    routed = frozenset(actions)

    def _popen(args: Any, *pargs: Any, **kwargs: Any) -> Any:
        command = list(args) if isinstance(args, (list, tuple)) else []
        if len(command) >= 3 and command[-2] == "credential" and command[-1] in routed:
            return _CredentialProcess(handler, args, kwargs.get("env"))
        return real_popen(args, *pargs, **kwargs)

    return _popen


@contextmanager
def patched_credential_run(
    *, actions: Iterable[str] = ("fill", "approve", "reject"), **mock_kwargs: Any
) -> Iterator[MagicMock]:
    """Patch ``subprocess.Popen`` for credential children; yield the recording handler.

    *mock_kwargs* (``return_value``, ``side_effect``) configure the handler as
    they configured a ``subprocess.run`` mock.
    """
    handler = MagicMock(**mock_kwargs)
    with patch("subprocess.Popen", credential_popen(handler, actions=actions)):
        yield handler
