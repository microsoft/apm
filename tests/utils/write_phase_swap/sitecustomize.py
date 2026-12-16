"""Swap one package file's bytes as the install's write phase first opens it.

Loaded only by tests that put this directory on a subprocess PYTHONPATH. It
sits at the I/O boundary (``os.open``): when the file whose path ends with
``APM_TEST_SWAP_SUFFIX`` is first opened from inside the write phase
(``APM_TEST_SWAP_PHASE``, default ``integrate_hooks_for_target``, the hook
writer), its bytes become ``APM_TEST_SWAP_BYTES`` before the open proceeds. Every check before the write saw the original.
"""

from __future__ import annotations

import os
import sys

_SUFFIX = os.environ.get("APM_TEST_SWAP_SUFFIX", "")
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


def _swap(path) -> None:
    global _done
    _done = True
    fd = _real_open(path, os.O_WRONLY | os.O_TRUNC)
    try:
        os.write(fd, _BYTES)
    finally:
        os.close(fd)


def _open(path, flags, *args, **kwargs):
    if not _done and _SUFFIX and str(path).endswith(_SUFFIX) and _in_write_phase():
        _swap(path)
    return _real_open(path, flags, *args, **kwargs)


def _io_open(file, mode="r", *args, **kwargs):
    if not _done and _SUFFIX and str(file).endswith(_SUFFIX) and _in_write_phase():
        _swap(file)
    return _real_io_open(file, mode, *args, **kwargs)


if _SUFFIX:
    import builtins
    import io

    _real_io_open = io.open
    os.open = _open
    io.open = builtins.open = _io_open
