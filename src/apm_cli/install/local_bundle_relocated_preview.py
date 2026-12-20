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


def relocated_stand_ins(project_root: Path, hook_targets: Any) -> dict[str, tuple[str, Any]]:
    """``{stand-in root: (relocated root, stand-in target)}`` for each admitted relocated root.

    Only a root :func:`hook_containment_root` contains by itself is planned; a
    refused one (the filesystem root, an ancestor of HOME) is refused before
    the preview runs.
    """
    from apm_cli.integration.hook_bundle import hook_containment_root, relocatable_hook_targets

    stand_ins: dict[str, tuple[str, Any]] = {}
    for target in hook_targets:
        root = Path(str(target.root_dir))
        if target.name not in relocatable_hook_targets() or not root.is_absolute():
            continue
        if hook_containment_root(target, project_root) != target.managed_deploy_root:
            continue
        key = _STAND_IN.format(index=len(stand_ins))
        stand_ins[key] = (root.as_posix(), replace(target, root_dir=key))
    return stand_ins


def seed_stand_ins(scratch: Path, stand_ins: dict[str, tuple[str, Any]], seedable) -> None:
    """Copy each relocated root's hook folder and top-level config files into its stand-in."""
    for key, (root, _target) in stand_ins.items():
        source, destination = Path(root), scratch / key
        destination.mkdir(parents=True, exist_ok=True)
        if not source.is_dir():
            continue
        for entry in source.iterdir():
            if entry.name == "hooks" and entry.is_dir():
                shutil.copytree(
                    entry,
                    destination / "hooks",
                    ignore=lambda folder, names: [
                        name for name in names if not seedable(Path(folder) / name)
                    ],
                )
            elif entry.suffix == ".json" and seedable(entry) and entry.is_file():
                shutil.copy2(entry, destination / entry.name)


def relocated_record(record: str, stand_ins: dict[str, tuple[str, Any]]) -> str:
    """*record* (relative to the scratch project) as the install records it."""
    path = PurePosixPath(record)
    for key, (root, _target) in stand_ins.items():
        if path.is_relative_to(key):
            return (PurePosixPath(root) / path.relative_to(key)).as_posix()
    return record
