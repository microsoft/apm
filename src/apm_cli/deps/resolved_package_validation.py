"""Validate a resolved dependency package in the skill layout its lock hashes (#5838).

The one owner of the resolver's normalizing validation: a local dependency is
raw-hashed, so its plugin skills map to their source with no ``.apm/skills``
copy; a remote one keeps the mirror its lock hashes, byte-identical to before.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def validate_resolved_package(
    install_path: Path,
    dep_ref: Any,
    *,
    source_path: Path | None,
    read_only: bool,
    create_config: bool,
    detected: Any,
) -> Any:
    """``validate_apm_package`` for a resolved dependency, in its lock's skill layout."""
    from apm_cli.deps.plugin_parser import one_copy_skill_layout
    from apm_cli.models.validation import validate_apm_package

    # A local dependency is raw-hashed: its plugin skills map to their source
    # with no .apm/skills copy (#5838); a remote one keeps the mirror it hashes.
    with one_copy_skill_layout(bool(dep_ref.is_local)):
        return validate_apm_package(
            install_path,
            source_path=source_path,
            read_only=read_only,
            create_config=create_config,
            detected=detected,  # nothing is written to install_path in between (#5838)
        )
