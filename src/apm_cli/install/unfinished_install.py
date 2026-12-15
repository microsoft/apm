"""Whether a killed install left the project half-applied for this command (#6383).

Install and update entries replay what a killed install left (#4863, #5454)
before they read the project. Every other command that reads project state
asks :func:`unfinished_install_advice` first and stops on it: it changes
nothing and names the ``apm install`` whose one rerun converges.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def unfinished_install_advice(scope: Any, workspace: Path | None = None) -> str | None:
    """The reason to stop and the command to run, or ``None`` when nothing is left.

    *workspace* is the metadata workspace (the lockfile directory) to check; by
    default the one *scope* resolves from the current directory.
    """
    from apm_cli.core.remediation import INTERRUPTED_ADD_ORPHANED
    from apm_cli.core.scope import get_apm_home, get_modules_dir
    from apm_cli.install.deploy_replay_state import unfinished_deploy
    from apm_cli.install.manifest_journal import unfinished_manifest_advice
    from apm_cli.install.transaction import _committed_lockfile, _deploy_root_of, _ledger_hashes

    if workspace is None:
        modules = get_modules_dir(scope)
        workspace = Path(os.path.abspath(modules)).parent
    else:
        workspace = Path(os.path.abspath(workspace))
        modules = workspace / "apm_modules"
    advice = unfinished_manifest_advice(workspace)
    if advice is not None:
        return advice
    if unfinished_deploy(
        get_apm_home() / "install-snapshots",
        _deploy_root_of(modules),
        workspace,
        lambda: _ledger_hashes(workspace),
        lambda: _committed_lockfile(workspace),
    ):
        return (
            "An interrupted install left deployed files its lockfile does not record, so this "
            f"command stopped without reading them. {INTERRUPTED_ADD_ORPHANED.sentence()}"
        )
    return None


def candidate_workspaces(raw_args: list[str], cwd: Path) -> list[tuple[Any, Path | None]]:
    """Every ``(scope, workspace)`` a command with *raw_args* run in *cwd* may read (#6383).

    ``--root DIR`` names a workspace; a project command reads the current
    directory or the nearest ancestor holding an apm.yml; ``-g`` reads the user
    workspace; ``deps list --all`` reads both scopes.
    """
    from apm_cli.core.scope import InstallScope

    args = list(raw_args)
    found: list[tuple[Any, Path | None]] = []
    if {"-g", "--global"} & set(args) or "--all" in args:
        found.append((InstallScope.USER, None))
    if {"-g", "--global"} & set(args) and "--all" not in args:
        return found
    for i, arg in enumerate(args):
        if arg == "--root" and i + 1 < len(args):
            found.append((InstallScope.PROJECT, Path(args[i + 1])))
        elif arg.startswith("--root="):
            found.append((InstallScope.PROJECT, Path(arg.split("=", 1)[1])))
    found.append((InstallScope.PROJECT, None))
    for parent in Path(os.path.abspath(cwd)).parents:
        if (parent / "apm.yml").is_file() or (parent / "apm.yaml").is_file():
            found.append((InstallScope.PROJECT, parent))
    return found
