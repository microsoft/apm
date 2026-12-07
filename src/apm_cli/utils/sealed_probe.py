"""Whether the seal registry is loaded, without importing it (#5838).

Only install imports ``utils.sealed_files``, so a command that never loaded it
holds no seals, and read-only commands must not pay its import. A copy another
thread is still importing (its ``__spec__._initializing`` is set) has sealed
nothing yet either: no seal exists before ``seal_image`` runs, and that needs
the finished module. Both answer ``None``.
"""

from __future__ import annotations

import sys
from types import ModuleType

_NAME = "apm_cli.utils.sealed_files"


def loaded_sealed_files() -> ModuleType | None:
    """The fully imported seal registry, or ``None``."""
    module = sys.modules.get(_NAME)
    if module is None or getattr(getattr(module, "__spec__", None), "_initializing", False):
        return None
    return module
