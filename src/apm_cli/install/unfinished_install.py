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


def unfinished_install_advice(
    scope: Any, workspace: Path | None = None, *, stops: bool = True, deploys: bool = True
) -> str | None:
    """The reason to stop and the command to run, or ``None`` when nothing is left.

    *workspace* is the metadata workspace (the lockfile directory) to check; by
    default the one *scope* resolves from the current directory. A record or
    deploy journal counts only once the process that wrote it is dead (its own
    owner lock): while it runs, readers wait or read as they always did.
    ``stops=False`` words the advice for ``apm audit``, which reports instead.
    ``deploys=False`` checks only the manifest record: the workspace is where the
    command reads ``apm.yml``, not where it deploys (``--root``).
    """
    from apm_cli.core.remediation import INTERRUPTED_ADD_ORPHANED
    from apm_cli.core.scope import get_apm_home, get_modules_dir
    from apm_cli.install.deploy_replay_state import unfinished_deploy
    from apm_cli.install.journal_modes import store_owner
    from apm_cli.install.locking import record_owner_alive
    from apm_cli.install.manifest_journal import manifest_record_path, unfinished_manifest_advice
    from apm_cli.install.transaction import _committed_lockfile, _deploy_root_of

    if workspace is None:
        modules = get_modules_dir(scope)
        workspace = Path(os.path.abspath(modules)).parent
    else:
        workspace = Path(os.path.abspath(workspace))
        modules = workspace / "apm_modules"
    stopped = ", so this command stopped without reading them" if stops else ""
    manifest = unfinished_manifest_advice(workspace, stops=stops)
    # Only a record whose own install is dead counts: a running one owns it (#6383).
    if manifest is not None and record_owner_alive(manifest_record_path(workspace)):
        manifest = None
    elif manifest is not None:
        # Its owner is dead: read the record once more, since its install may just have
        # finished and removed it between the first read and the owner check (#6502).
        manifest = unfinished_manifest_advice(workspace, stops=stops)
    if manifest is not None or not deploys:
        return manifest
    stores = unfinished_deploy(
        get_apm_home() / "install-snapshots",
        _deploy_root_of(modules),
        workspace,
        lambda: _committed_lockfile(workspace),
    )
    if any(not record_owner_alive(store_owner(store)) for store in stores):
        return (
            "An interrupted install left deployed files its lockfile does not "
            f"record{stopped}. {INTERRUPTED_ADD_ORPHANED.sentence()}"
        )
    return None


def candidate_workspaces(raw_args: list[str], cwd: Path) -> list[tuple[Any, Path | None, bool]]:
    """``(scope, workspace, deploys)`` for each workspace a command with *raw_args* reads
    (#6383), chosen by the command's own manifest selection. ``deploys`` is False where
    only ``apm.yml`` is read there.

    - ``--root DIR`` deploys into DIR; ``install`` and ``compile`` still read
      ``apm.yml`` from the current directory.
    - ``--all`` (``deps list``) reads both scopes, even with ``-g``.
    - ``-g`` reads the user workspace.
    - ``lock`` and ``update`` find the project in the closest ancestor holding an
      ``apm.yml``.
    - ``approve`` and ``deny --user`` outside a project read the user workspace.
    - Anything else reads the current directory's project; no ancestor is walked.
    """
    from apm_cli.core.scope import InstallScope, manifest_file

    args = list(raw_args)
    verbs = [arg for arg in args if not arg.startswith("-")]
    verb = verbs[0] if verbs else ""
    for i, arg in enumerate(args):
        root = args[i + 1] if arg == "--root" and i + 1 < len(args) else None
        if arg.startswith("--root="):
            root = arg.split("=", 1)[1]
        if root is not None:
            source = [(InstallScope.PROJECT, cwd, False)] if verb in ("install", "compile") else []
            return [(InstallScope.PROJECT, Path(root), True), *source]
    if verbs[:2] == ["deps", "list"] and "--all" in args:
        return [(InstallScope.PROJECT, None, True), (InstallScope.USER, None, True)]
    if {"-g", "--global"} & set(args):
        return [(InstallScope.USER, None, True)]
    if verb in ("lock", "update"):
        from apm_cli.commands._helpers import discover_project_manifest

        found, _ = discover_project_manifest(cwd)
        return [(InstallScope.PROJECT, None if found is None else found.parent, True)]
    if verb in ("approve", "deny") and "--user" in args and not manifest_file(cwd).is_file():
        return [(InstallScope.USER, None, True)]
    return [(InstallScope.PROJECT, None, True)]
