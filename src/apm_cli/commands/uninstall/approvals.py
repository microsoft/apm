"""apm uninstall retires each removed package's own executables.allow approval (#5694).

The keys come from the approval owner (``security.trust``); this module applies
them to the manifest uninstall writes once, and previews them for ``--dry-run``.
"""

from __future__ import annotations

from pathlib import Path


def retire_dropped_approvals(data, dropped, removed, surviving, logger, lockfile=None) -> None:
    """Remove each uninstalled package's own ``executables.allow`` keys, named once (#5694).

    Only *removed* packages retire their keys; a dropped declaration whose
    package stays installed (still needed) keeps them, as does every key a
    remaining lock row owns. The caller writes *data* to apm.yml once, with the
    dependency removal.
    """
    from ...security.trust import retire_approvals

    keys = _approval_keys(data, dropped, removed, surviving, lockfile)
    retire_approvals(data, keys)
    for key in keys:
        logger.progress(f"Removed approval for {key} from executables.allow")


def _approval_keys(data, dropped, removed, surviving, lockfile) -> list[str]:
    from ...models.dependency.selection import manifest_declarations_of
    from ...security.executables import locked_dependency_approval_keys
    from ...security.trust import approval_keys_to_retire
    from .engine import _removed_lock_key

    gone = list(manifest_declarations_of(dropped, removed))
    owned = {spec for spec in gone if isinstance(spec, str)}
    kept = {spec for spec in [*surviving, *dropped] if isinstance(spec, str) and spec not in gone}
    removed_keys = (
        {_removed_lock_key(package, lockfile) for package in removed} if lockfile else set()
    )
    for row in lockfile.get_all_dependencies() if lockfile else ():
        target = owned if row.get_unique_key() in removed_keys else kept
        target.update(locked_dependency_approval_keys(row))
    return approval_keys_to_retire(data, owned, kept)


def write_manifest_atomically(data, apm_yml_path) -> None:
    """Write the round-trip manifest in one atomic replace (a linked apm.yml: its referent)."""
    import os

    from ...utils.atomic_io import atomic_write_text
    from ...utils.yaml_io import yaml_roundtrip_to_str

    target = (
        Path(os.path.realpath(apm_yml_path)) if Path(apm_yml_path).is_symlink() else apm_yml_path
    )
    atomic_write_text(Path(target), yaml_roundtrip_to_str(data))


def preview_retired_approvals(apm_yml_path, packages_to_remove, logger, lockfile) -> None:
    """Name each approval the real uninstall would remove (#5694); write nothing."""
    from ...models.dependency.selection import manifest_declarations_of
    from ...utils.yaml_io import load_yaml

    try:
        data = (load_yaml(apm_yml_path) if apm_yml_path else None) or {}
    except Exception:
        return
    declared = [
        *((data.get("dependencies") or {}).get("apm") or []),
        *((data.get("devDependencies") or {}).get("apm") or []),
    ]
    dropped = list(manifest_declarations_of(declared, packages_to_remove))
    surviving = [declaration for declaration in declared if declaration not in dropped]
    for key in _approval_keys(data, dropped, packages_to_remove, surviving, lockfile):
        logger.progress(f"  - approval for {key} from executables.allow")
