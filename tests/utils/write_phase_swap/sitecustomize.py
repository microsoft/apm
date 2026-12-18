"""Swap one package file's bytes as an install write phase starts reading files.

Loaded only by tests that put this directory on a subprocess PYTHONPATH, and
inert without ``APM_TEST_SWAP_TARGET``. It sits at the I/O boundary
(``os.open`` and ``open``, or ``os.lstat``): on the first such call from inside
the write phase (``APM_TEST_SWAP_PHASE``, default ``integrate_hooks_for_target``,
the hook writer), the file at ``APM_TEST_SWAP_TARGET`` gets the bytes
``APM_TEST_SWAP_BYTES``. Every check before that phase saw the original.

Optional:
- ``APM_TEST_SWAP_TRIGGER``: ``open`` (default) or ``lstat``, the call that fires;
- ``APM_TEST_SWAP_MATCH``: fire only when the path that call names contains it
  (for example the staging prefix, so a phase that also runs on the source
  fires only on the staged copy);
- a target of ``@root/<relative>``: the file *relative* under the phase frame's
  ``root`` argument (the staged copy that frame is judging).
"""

from __future__ import annotations

import os
import sys

_TARGET = os.environ.get("APM_TEST_SWAP_TARGET", "")
_BYTES = os.environ.get("APM_TEST_SWAP_BYTES", "").encode("ascii")
_PHASE = os.environ.get("APM_TEST_SWAP_PHASE", "integrate_hooks_for_target")
_TRIGGER = os.environ.get("APM_TEST_SWAP_TRIGGER", "open")
_MATCH = os.environ.get("APM_TEST_SWAP_MATCH", "")
_ROOT_PREFIX = "@root/"
_real_open = os.open
_real_lstat = os.lstat
_done = False


def _phase_frame():
    frame = sys._getframe(3)
    while frame is not None:
        if frame.f_code.co_name == _PHASE:
            return frame
        frame = frame.f_back
    return None


def _swap(frame) -> None:
    global _done
    _done = True
    target = _TARGET
    if target.startswith(_ROOT_PREFIX):
        target = os.path.join(os.fspath(frame.f_locals["root"]), target[len(_ROOT_PREFIX) :])
    fd = _real_open(target, os.O_WRONLY | os.O_TRUNC)
    try:
        os.write(fd, _BYTES)
    finally:
        os.close(fd)


def _maybe_swap(path) -> None:
    if _done:
        return
    if _MATCH:
        try:
            named = os.fspath(path)
        except TypeError:
            return
        if _MATCH not in str(named):
            return
    frame = _phase_frame()
    if frame is not None:
        _swap(frame)


def _open(path, flags, *args, **kwargs):
    if _TRIGGER == "open":
        _maybe_swap(path)
    return _real_open(path, flags, *args, **kwargs)


def _io_open(file, mode="r", *args, **kwargs):
    if _TRIGGER == "open":
        _maybe_swap(file)
    return _real_io_open(file, mode, *args, **kwargs)


def _lstat(path, *args, **kwargs):
    if _TRIGGER == "lstat":
        _maybe_swap(path)
    return _real_lstat(path, *args, **kwargs)


if _TARGET:
    import builtins
    import io

    _real_io_open = io.open
    os.open = _open
    io.open = builtins.open = _io_open
    os.lstat = _lstat
