"""Whether the install's source root carries local ``.apm/`` primitives (#714, #6448)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def source_root_has_primitives(source_root: Path, scope: Any, logger: Any) -> bool:
    """Scan *source_root* for local ``.apm/`` primitives (#714).

    Sources resolve from $PWD even when --root redirects writes, so the scan
    reads the source root rather than the deploy root.
    """
    from apm_cli.install.phases.local_content import scope_root_has_primitives

    return scope_root_has_primitives(source_root, scope, logger)


def recheck_after_held_pre_install(ctx: Any, source_root: Path, scope: Any, logger: Any) -> None:
    """A ``pre-install`` held until the root checks (#6448) ran after the first
    scan, so a skill it writes is found here, before deployment planning."""
    from apm_cli.core.lifecycle_scripts import deferred_pre_install

    gate = deferred_pre_install()
    if ctx.root_has_local_primitives or gate is None or not gate.fired:
        return
    ctx.root_has_local_primitives = source_root_has_primitives(source_root, scope, logger)
