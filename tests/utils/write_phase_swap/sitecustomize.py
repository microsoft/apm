"""Swap one package file's bytes as an install write phase starts opening files.

Loaded only by tests that put this directory on a subprocess PYTHONPATH, and
inert without ``APM_TEST_SWAP_TARGET``. It sits at the I/O boundary
(``os.open`` and ``open``): on the first open of any file from inside the write
phase (``APM_TEST_SWAP_PHASE``, default ``integrate_hooks_for_target``, the hook
writer), the file at ``APM_TEST_SWAP_TARGET`` gets the bytes
``APM_TEST_SWAP_BYTES``. Every check before that phase saw the original.
"""

from __future__ import annotations

import os
import sys

_TARGET = os.environ.get("APM_TEST_SWAP_TARGET", "")
_BYTES = os.environ.get("APM_TEST_SWAP_BYTES", "").encode("ascii")
_PHASE = os.environ.get("APM_TEST_SWAP_PHASE", "integrate_hooks_for_target")
_real_open = os.open
_done = False


def _in_write_phase() -> bool:
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code.co_name == _PHASE:
            return True
        frame = frame.f_back
    return False


def _swap() -> None:
    global _done
    _done = True
    fd = _real_open(_TARGET, os.O_WRONLY | os.O_TRUNC)
    try:
        os.write(fd, _BYTES)
    finally:
        os.close(fd)


def _open(path, flags, *args, **kwargs):
    if not _done and _in_write_phase():
        _swap()
    return _real_open(path, flags, *args, **kwargs)


def _io_open(file, mode="r", *args, **kwargs):
    if not _done and _in_write_phase():
        _swap()
    return _real_io_open(file, mode, *args, **kwargs)


if _TARGET:
    import builtins
    import io

    _real_io_open = io.open
    os.open = _open
    io.open = builtins.open = _io_open
