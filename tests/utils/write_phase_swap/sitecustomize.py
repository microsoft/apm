"""Swap one package file's bytes as the install's write phase first opens it.

Loaded only by tests that put this directory on a subprocess PYTHONPATH. It
sits at the I/O boundary (``os.open``): when the file whose path ends with
``APM_TEST_SWAP_SUFFIX`` is first opened from inside the write phase
(``integrate_hooks_for_target``, the hook writer), its bytes become ``APM_TEST_SWAP_BYTES``
before the open proceeds. Every check before the write saw the original.
"""

from __future__ import annotations

import os
import sys

_SUFFIX = os.environ.get("APM_TEST_SWAP_SUFFIX", "")
_BYTES = os.environ.get("APM_TEST_SWAP_BYTES", "").encode("ascii")
_PHASE = "integrate_hooks_for_target"
_real_open = os.open
_done = False


def _in_write_phase() -> bool:
    frame = sys._getframe(2)
    while frame is not None:
        if frame.f_code.co_name == _PHASE:
            return True
        frame = frame.f_back
    return False


def _open(path, flags, *args, **kwargs):
    global _done
    if not _done and _SUFFIX and str(path).endswith(_SUFFIX) and _in_write_phase():
        _done = True
        fd = _real_open(path, os.O_WRONLY | os.O_TRUNC)
        try:
            os.write(fd, _BYTES)
        finally:
            os.close(fd)
    return _real_open(path, flags, *args, **kwargs)


if _SUFFIX:
    os.open = _open
