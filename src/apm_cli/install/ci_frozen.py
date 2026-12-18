"""Whether a truthy ``CI`` freezes the lockfile (req-lk-018), for every writer.

``apm install`` (``service.resolve_frozen``) and ``apm init --discover --apply``
(``deps/lockfile_pins.py``) both ask here, so the rule cannot drift between them.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path


def ci_selects_frozen(environ: Mapping[str, str] | None = None) -> bool:
    """req-lk-018: ``CI`` is truthy when present and not ``""``, ``"0"`` or ``"false"``."""
    value = (os.environ if environ is None else environ).get("CI")
    return value is not None and value.lower() not in {"", "0", "false"}


def ci_freezes_lockfile(lockfile_dir: Path, environ: Mapping[str, str] | None = None) -> bool:
    """req-lk-018: a truthy ``CI`` freezes the ``apm.lock.yaml`` in *lockfile_dir*.

    Without one there is nothing to freeze: install resolves and writes it, and
    ``init --discover --apply`` creates it.
    """
    return ci_selects_frozen(environ) and (lockfile_dir / "apm.lock.yaml").is_file()
