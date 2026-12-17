"""Whether a killed install left the project half-applied for this command (#6383).

Install and update entries replay what a killed install left (#4863, #5454)
before they read the project. Every other command that reads project state
asks :func:`unfinished_install_advice` first and stops on it: it changes
nothing and names the ``apm install`` whose one rerun converges.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def unfinished_install_advice(
    scope: Any,
    workspace: Path | None = None,
    *,
    stops: bool = True,
    deploys: bool = True,
    cwd: Path | None = None,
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
    from apm_cli.core.scope import (
        InstallScope,
        apm_modules_linked,
        get_apm_home,
        get_modules_dir,
        manifest_file,
    )
    from apm_cli.install.deploy_replay_state import unfinished_deploy
    from apm_cli.install.journal_modes import store_owner
    from apm_cli.install.locking import record_owner_alive
    from apm_cli.install.manifest_journal import (
        continue_remedy,
        manifest_record_path,
        unfinished_manifest_advice,
        workspaces_naming,
    )
    from apm_cli.install.transaction_journal import _deploy_root_of
    from apm_cli.install.unfinished_marker import TORN, listed_records, refused_record

    if workspace is None:
        modules = get_modules_dir(scope)
        workspace = Path(os.path.abspath(modules)).parent
    else:
        workspace = Path(os.path.abspath(workspace))
        modules = workspace / "apm_modules"
    stopped = ", so this command stopped without reading them" if stops else ""
    user = scope == InstallScope.USER  # its remedy is ``apm install -g`` (#6649)
    # A record keyed elsewhere that this folder's marker lists, torn so nothing in it
    # names this apm.yml any more (#6649); install sets it aside.
    listed_intact: list[Path] = []
    for listed, exc in listed_records(workspace):
        if isinstance(exc, TORN):
            return torn_advice(listed, user)
        if exc is not None:  # a record no command may inspect: replay refuses it too
            return refused_record(listed, exc)
        listed_intact.append(listed)
    # This workspace's own record, then any record keyed elsewhere (--root) that names
    # the apm.yml this workspace reads, then any its marker lists: a linked apm.yml that
    # is not named apm.yml marks the folder it lives in, and only the marker says so.
    unreadable: list[Path] = []
    try:  # an unlistable record store may hide a --root record naming this apm.yml (#6649)
        named = workspaces_naming(manifest_file(workspace), unreadable=unreadable)
    except OSError as exc:
        return (
            f"An interrupted install's records cannot be listed ({exc}){stopped}. "
            f"{continue_remedy(user).sentence()}"
        )
    for owner in dict.fromkeys([workspace, *named, *_record_workspaces(listed_intact)]):
        manifest = unfinished_manifest_advice(owner, stops=stops, user_scope=user, cwd=cwd)
        # Only a record whose own install is dead counts: a running one owns it (#6383).
        if manifest is not None and record_owner_alive(manifest_record_path(owner)):
            manifest = None
        elif manifest is not None:
            # Its owner is dead: read the record once more, since its install may just have
            # finished and removed it between the first read and the owner check (#6502).
            manifest = unfinished_manifest_advice(owner, stops=stops, user_scope=user, cwd=cwd)
        if manifest is not None:
            return manifest
    if unreadable and apm_modules_linked(workspace):
        # A linked apm_modules holds no marker listing, so nothing ties a --root record
        # to this apm.yml once it cannot be read: fail closed on a dead one (#6649).
        for path in unreadable:
            if not record_owner_alive(path):
                return refused_record(path, ValueError("it cannot be read"))
    if not deploys:
        return None

    snapshots, deploy_root = get_apm_home() / "install-snapshots", _deploy_root_of(modules)
    stores = unfinished_deploy(snapshots, deploy_root, workspace)
    if any(not record_owner_alive(store_owner(store)) for store in stores):
        # Its owner is dead: read the evidence once more, since an install that just
        # committed removes its store (#6502's re-read, deploy side).
        stores = unfinished_deploy(snapshots, deploy_root, workspace)
    if any(not record_owner_alive(store_owner(store)) for store in stores):
        return (
            f"An interrupted install left its deploy journal{stopped}; nothing was lost. "
            f"{continue_remedy(user).sentence()}"
        )
    return None


def _record_workspaces(records: list[Path]) -> list[Path]:
    """The workspace each listed record is keyed by, so its own check reads it (#6649).
    Cost: one read per record a marker lists, only once that folder is marked."""
    import json

    from apm_cli.utils.path_security import read_regular_file

    owners = []
    for path in records:
        try:
            data = read_regular_file(path)  # sealed-source-exempt: an install record
            owners.append(Path(json.loads(data.decode("utf-8"))["workspace"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue  # gone since it was listed: its install settled it
    return owners


def torn_advice(path: Path, user_scope: bool) -> str:
    """What a reader says of a record no command can parse: install sets it aside (#6649)."""
    from apm_cli.install.manifest_journal import continue_remedy

    return f"An interrupted install left a record APM cannot read: {path}. " + (
        continue_remedy(user_scope).sentence()
    )


def workspace_marked(scope: Any, workspace: Path | None) -> bool:
    """Whether an install left its marker in *workspace* (else *scope*'s): one stat."""
    from apm_cli.core.scope import get_modules_dir, workspace_marked

    if workspace is None:
        workspace = Path(os.path.abspath(get_modules_dir(scope))).parent
    return workspace_marked(workspace)


def scope_and_root(params: Mapping[str, Any]) -> tuple[bool, str | None]:
    """``(-g/--global set, --root value)`` from a command's parameters, as Click parsed them."""
    from apm_cli.core.scope import USER_SCOPE_FLAGS

    root = params.get("root")
    scope = any(params.get(flag) for flag in USER_SCOPE_FLAGS)
    return scope, root if isinstance(root, str) and root else None


def candidate_workspaces(
    command: tuple[str, ...],
    params: Mapping[str, Any],
    cwd: Path,
    discovered: Path | None = None,
) -> list[tuple[Any, Path | None, bool]]:
    """:func:`_selected_workspaces`, plus the folder each candidate's linked apm.yml
    names (the user manifest's too): an install run there marked it, and this command
    reads its apm.yml (#6649). Only that apm.yml is read there, not its deploy journals.
    ``compile`` also reads the user apm.yml: its pre-compile scripts load it."""
    from apm_cli.core.scope import InstallScope, get_apm_home, manifest_referent_workspace

    selected = _selected_workspaces(command, params, cwd, discovered)
    if command[:1] == ("compile",) and all(scope != InstallScope.USER for scope, *_ in selected):
        selected.append((InstallScope.USER, None, False))
    referents = [
        manifest_referent_workspace(
            workspace
            if workspace is not None
            else (get_apm_home() if scope == InstallScope.USER else cwd)
        )
        for scope, workspace, _deploys in selected
    ]
    named = {workspace for _scope, workspace, _deploys in selected}
    extra = [(InstallScope.PROJECT, r, False) for r in dict.fromkeys(referents) if r]
    return [*selected, *(entry for entry in extra if entry[1] not in named)]


def _named_destination(
    verb: str, params: Mapping[str, Any], cwd: Path, root: str | None
) -> list[tuple[Any, Path | None, bool]] | None:
    """The workspaces of a command that names its destination, else ``None``:
    ``unpack``'s ``--output`` (default: the current one), or ``--root DIR``."""
    from apm_cli.core.scope import InstallScope

    if verb == "unpack":  # it reads and writes its --output destination, not cwd (#6649)
        # The folder the writes land in: a link resolved before its "..", as --root is.
        output = Path(str(params.get("output") or "."))
        return [(InstallScope.PROJECT, Path(os.path.realpath(cwd / output)), True)]
    if not root:
        return None
    # install reads only its source apm.yml there; compile also its installed packages.
    source = (
        [(InstallScope.PROJECT, cwd, verb == "compile")] if verb in ("install", "compile") else []
    )
    deploy = Path(os.path.realpath(cwd / root))  # as Click resolves it (resolve_path)
    return [(InstallScope.PROJECT, deploy, True), *source]


def _selected_workspaces(
    command: tuple[str, ...],
    params: Mapping[str, Any],
    cwd: Path,
    discovered: Path | None = None,
) -> list[tuple[Any, Path | None, bool]]:
    """``(scope, workspace, deploys)`` for each workspace *command* reads with *params*,
    as Click parsed them (#6383), chosen by the command's own manifest selection.
    ``deploys`` is False where only ``apm.yml`` is read there.

    - ``--root DIR`` (relative to *cwd*) deploys into DIR; ``install`` and
      ``compile`` still read ``apm.yml`` from *cwd*.
    - ``--all`` (``deps list``) reads both scopes, even with ``-g``.
    - ``-g``/``--global`` reads the user workspace.
    - Outside CI, ``list`` reads both scopes (``list_cmd._scopes``).
    - ``lock`` and ``update`` find the project in the closest ancestor holding an
      ``apm.yml``: *discovered*, from the one discovery owner the CLI asks.
    - ``approve`` and ``deny --user`` outside a project read the user workspace.
    - ``unpack`` reads and writes its ``--output`` destination (default: the current one).
    - Anything else reads the current directory's project; no ancestor is walked.
    """
    from apm_cli.core.scope import InstallScope, manifest_file

    verb = command[0] if command else ""
    global_scope, root = scope_and_root(params)
    if (named := _named_destination(verb, params, cwd, root)) is not None:
        return named
    if command[:2] == ("deps", "list") and params.get("show_all"):
        return [(InstallScope.PROJECT, None, True), (InstallScope.USER, None, True)]
    if global_scope:
        return [(InstallScope.USER, None, True)]
    if command[:1] == ("lifecycle",) and command[1:2] in ((), ("validate",), ("test",)):
        # These read the user manifest's lifecycle block too (core/lifecycle_scripts.py).
        return [(InstallScope.PROJECT, None, True), (InstallScope.USER, None, True)]
    if verb == "list":
        from apm_cli.lens.ci_scope import is_ci

        if not is_ci():
            return [(InstallScope.PROJECT, None, True), (InstallScope.USER, None, True)]
    if verb in ("lock", "update"):
        return [(InstallScope.PROJECT, None if discovered is None else discovered.parent, True)]
    if (
        verb in ("approve", "deny")
        and params.get("user_scope")
        and not manifest_file(cwd).is_file()
    ):
        return [(InstallScope.USER, None, True)]
    return [(InstallScope.PROJECT, None, True)]
