"""Stand-ins that let a user-scope dry run plan hooks under a relocated harness root (#7267).

The hook preview runs the real integrators in a scratch project. A root an
absolute variable relocated outside HOME (``CODEX_HOME``, ``COPILOT_HOME``,
``CLAUDE_CONFIG_DIR``) cannot be joined to that scratch project, so each such
root is given a relative stand-in there: its existing hook files are seeded
into the stand-in, the preview writes under it, and every path it writes is
reported back under the relocated root, as the install writes it.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

_STAND_IN = ".apm-relocated-root-{index}"


def relocated_stand_ins(
    project_root: Path, hook_targets: Any, planned: Any = ()
) -> dict[str, tuple[str, Any]]:
    """``{stand-in root: (relocated root, stand-in target)}`` for each admitted relocated root.

    Only a root :func:`hook_containment_root` contains by itself is planned; a
    refused one (the filesystem root, an ancestor of HOME) is refused before
    the preview runs. Only a root the hook writer reaches (a config *planned*
    under it) gets a stand-in: one it skips, as it skips a missing Codex root,
    plans nothing.
    """
    reached = {str(config).rsplit("/", 1)[0] for config in planned or ()}
    from apm_cli.integration.hook_bundle import hook_containment_root, relocatable_hook_targets

    stand_ins: dict[str, tuple[str, Any]] = {}
    for target in hook_targets:
        root = Path(str(target.root_dir))
        if target.name not in relocatable_hook_targets() or not root.is_absolute():
            continue
        if hook_containment_root(target, project_root) != target.managed_deploy_root:
            continue
        if root.as_posix().rstrip("/") not in reached:
            continue
        key = _STAND_IN.format(index=len(stand_ins))
        stand_ins[key] = (root.as_posix(), replace(target, root_dir=key))
    return stand_ins


def seed_hook_file(src: str, dst: str) -> str:
    """Seed one deployed hooks file into the preview scratch.

    A file APM may not read is seeded empty: it still exists, so the scratch
    install finds a user file there and keeps it, as the install does.
    """
    try:
        return shutil.copy2(src, dst)  # sealed-source-exempt: deployed hook file
    except PermissionError:
        Path(dst).touch()
        return dst


def seed_stand_ins(scratch: Path, stand_ins: dict[str, tuple[str, Any]], seedable) -> None:
    """Copy into each stand-in only what the hook writers read: hooks/ and the named configs.

    The named configs are the merge targets' native config and ownership
    sidecar (``merge_hook_config_projection_specs``), as the in-HOME preview
    seeds them; no other file of the relocated root is read or copied.
    """
    from .manifest_reconcile import merge_hook_config_projection_specs

    targets = [target for _root, target in stand_ins.values()]
    specs = merge_hook_config_projection_specs(targets)
    named = {*specs, *(sidecar for sidecar, _key in specs.values())}
    for key, (root, _target) in stand_ins.items():
        source, destination = Path(root), scratch / key
        destination.mkdir(parents=True, exist_ok=True)
        hooks = source / "hooks"
        if seedable(hooks) and hooks.is_dir():
            shutil.copytree(  # sealed-source-exempt: deployed hook files
                hooks,
                destination / "hooks",
                ignore=lambda folder, names: [
                    name for name in names if not seedable(Path(folder) / name)
                ],
                copy_function=seed_hook_file,
            )
        for rel in named:
            path = PurePosixPath(rel)
            if not path.is_relative_to(key):
                continue
            config = source / path.relative_to(key)
            if seedable(config) and config.is_file():
                shutil.copy2(config, scratch / rel)  # sealed-source-exempt: deployed config


def relocated_record(record: str, stand_ins: dict[str, tuple[str, Any]]) -> str:
    """*record* (relative to the scratch project) as the install records it."""
    path = PurePosixPath(record)
    for key, (root, _target) in stand_ins.items():
        if path.is_relative_to(key):
            return (PurePosixPath(root) / path.relative_to(key)).as_posix()
    return record


def stand_in_claims(managed: set[str], stand_ins: dict[str, tuple[str, Any]]) -> set[str]:
    """*managed* plus each claim under a relocated root keyed as its stand-in path.

    The scratch run judges stand-in paths, so a file the bundle already owns
    there is its own on a reinstall, as the install judges the real path.
    """
    keyed = set(managed)
    for claim in managed:
        path = PurePosixPath(claim.replace("\\", "/"))
        for key, (root, _target) in stand_ins.items():
            if path.is_relative_to(root):
                keyed.add((PurePosixPath(key) / path.relative_to(root)).as_posix())
    return keyed
