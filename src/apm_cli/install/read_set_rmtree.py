"""The tree-removal references read_set routes through its rmtree wrapper.

shutil.rmtree is the public one. A tempfile that bound it at import (the
Debian/Ubuntu python3.12 minimal patch: ``_rmtree = _shutil.rmtree``) cleans a
TemporaryDirectory through that copy, so the copy is swapped too (#7193).
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable, MutableMapping
from typing import Any

NAMES = ("rmtree", "tempfile._rmtree")


def install(saved: MutableMapping[str, Any], wrapper: Callable[..., Any]) -> None:
    """Swap each reference for wrapper, keeping its original in saved."""
    if "rmtree" in saved:
        return
    saved["rmtree"] = shutil.rmtree
    shutil.rmtree = wrapper
    if getattr(tempfile, "_rmtree", None) is saved["rmtree"]:
        saved["tempfile._rmtree"] = tempfile._rmtree
        tempfile._rmtree = wrapper


def restore(name: str, original: Any) -> None:
    """Put back the original that install() saved under name."""
    if name == "rmtree":
        shutil.rmtree = original
    else:
        tempfile._rmtree = original
