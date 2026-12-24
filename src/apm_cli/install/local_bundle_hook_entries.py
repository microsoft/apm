"""Merged hook entries of a local bundle: what they run, and who records them (#5667).

Scans the merged hook configs (``.claude/settings.json`` and peers) for the
trust owner, :mod:`apm_cli.install.local_bundle_hook_trust`: the commands an
entry runs, the configs whose unowned entries run a bundle's scripts,
bundles only an ownership record names, and whether a bundle's deployed
hooks are admitted.
"""

from __future__ import annotations

import contextlib
import copy
from collections.abc import Collection
from pathlib import Path
from typing import Any

from apm_cli.install.hook_script_refs import resolves_to_script, runs_script, script_refs


def hook_entry_commands(entry: Any) -> list[str]:
    """The commands one merged hook entry runs (#5667).

    Only a hook's command fields run anything, at the entry level (flat
    format) or in its nested handlers (matcher groups).
    """
    from apm_cli.hook_contract import HOOK_COMMAND_KEYS

    if not isinstance(entry, dict):
        return []
    handlers = [entry, *(h for h in entry.get("hooks") or () if isinstance(h, dict))]
    return [
        value
        for handler in handlers
        for key in HOOK_COMMAND_KEYS
        if isinstance(value := handler.get(key), str)
    ]


def configs_still_running(
    project_root: Path, targets: Any, slug: str, scripts: Collection[str]
) -> set[str]:
    """Return merged hook configs with an entry *slug* no longer owns that runs its scripts.

    Read before retirement removes anything: an entry the user edited (another
    matcher) lost the bundle's ownership marker, so retirement would leave it
    registered while discarding the ownership that keeps the bundle visible to
    trust checks. Only the target's hook event container counts; permissions
    or environment values naming a script do not run it.
    """
    from apm_cli.install.local_bundle_hook_trust import _record_value
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.hook_ownership import (
        LocalBundleMarkers,
        read_hook_object,
        reinject_apm_source_from_sidecar,
    )

    commands = hook_entry_commands
    markers = LocalBundleMarkers(slug)
    found: set[str] = set()
    refs = script_refs(project_root, scripts)
    for target in targets or ():
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", None))
        if config is None:
            continue
        target_root = project_root / target.root_dir
        json_path = target_root / config.config_filename
        # A hook in any target may run a script by any spelling (#5106).
        if not refs[0] or not json_path.is_file():
            continue
        try:
            hooks = read_hook_object(json_path).get(config.event_container_key)
            sidecar = read_hook_object(json_path.parent / _APM_HOOKS_SIDECAR, regular_only=True)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(hooks, dict):
            continue
        if sidecar:
            reinject_apm_source_from_sidecar(hooks, sidecar)
        foreign = [
            entry
            for entries in hooks.values()
            if isinstance(entries, list)
            for entry in entries
            if not (isinstance(entry, dict) and entry.get("_apm_source") in markers)
        ]
        texts = [text for entry in foreign for text in commands(entry)]
        if any(
            runs_script(text, refs, (project_root, target_root), project_root) for text in texts
        ):
            found.add(_record_value(json_path, project_root))
    return found


def add_record_only_bundles(found: dict[str, Any], recorded: set[str]) -> None:
    """Add bundles only an ownership record names: every entry was edited (#5667).

    An edited entry no longer matches its record, so no entry carries the
    bundle's marker; its record names the bundle and the approval key,
    so trust re-checks the bundle and a withdrawn approval retires it.
    """
    from apm_cli.install.local_bundle_hook_states import _BundleHookState
    from apm_cli.integration.hook_ownership import parse_local_bundle_hook_source

    marked = set(found)
    for marker in recorded:
        parsed = parse_local_bundle_hook_source(marker)
        if parsed is not None and parsed[0] not in marked:
            found.setdefault(parsed[0], _BundleHookState()).keys.add(parsed[1])


def bundle_hooks_withdrawn(
    project_root: Path, targets: Any, slug: str, allow_executables: Any, lock_dir: Path | None
) -> bool:
    """Whether *slug*'s deployed hooks are no longer admitted by *allow_executables* (#5667).

    A reinstall that ships no hooks then retires the earlier ones as a
    revocation, not a drop. Judged as :func:`unadmitted_bundle_hooks` does.
    """
    from apm_cli.install.local_bundle_hook_trust import (
        deployed_bundle_hook_keys,
        local_bundle_paths,
    )
    from apm_cli.security.executables import (
        EXEC_TYPE_HOOKS,
        exec_map_authorizes_all,
        package_type_approved,
    )

    state = deployed_bundle_hook_keys(project_root, targets, local_bundle_paths(lock_dir)).get(slug)
    if state is None or exec_map_authorizes_all(allow_executables):
        return False
    if state.unreadable or None in state.keys:
        return True
    return not all(
        package_type_approved(allow_executables, (key,), EXEC_TYPE_HOOKS) for key in state.keys
    )


def bundle_script_runner(project_root: Path, targets: Any, lock_paths: Any):
    """``runs(slug, value)``: whether *slug*'s own hook entries run the script row *value*.

    The evidence a shared hook root needs when a script row reads as two installed
    bundles (#7373): a merged target's entries that carry the bundle's marker, and the
    per-file hook configs recorded for it. Each bundle's commands are read once.
    """
    from apm_cli.install.local_bundle_hook_states import read_bundle_hook_states
    from apm_cli.install.local_bundle_hook_trust import _relative_value, deployed_bundle_hook_keys
    from apm_cli.integration.hook_ownership import (
        LocalBundleMarkers,
        read_hook_object,
        reinject_apm_source_from_sidecar,
    )

    root = Path(project_root)
    read: dict[str, list[tuple[str, Path]]] = {}
    # A bundle whose recorded hook file cannot be read may run anything: fail closed.
    unreadable: set[str] = set()

    def commands(slug: str) -> list[tuple[str, Path]]:
        if slug in read:
            return read[slug]
        markers, found = LocalBundleMarkers(slug), []
        for state in read_bundle_hook_states(root, targets).merged:
            hooks = copy.deepcopy((state.config or {}).get(state.container))
            if not isinstance(hooks, dict):
                continue
            if state.sidecar:
                reinject_apm_source_from_sidecar(hooks, state.sidecar)
            found += [
                (text, root / state.target.root_dir)
                for entries in hooks.values()
                if isinstance(entries, list)
                for entry in entries
                if isinstance(entry, dict) and entry.get("_apm_source") in markers
                for text in hook_entry_commands(entry)
            ]
        bundle = deployed_bundle_hook_keys(root, targets, lock_paths).get(slug)
        for value in sorted(bundle.hook_files if bundle else ()):
            path = root / _relative_value(value, root)
            with contextlib.suppress(OSError, ValueError, TypeError):
                hooks = read_hook_object(path).get("hooks") or {}
                if not isinstance(hooks, dict):
                    unreadable.add(slug)
                    continue
                for entries in hooks.values():
                    found += [
                        (text, path.parent)
                        for entry in (entries if isinstance(entries, list) else ())
                        for text in hook_entry_commands(entry)
                    ]
        read[slug] = found
        return found

    def runs(slug: str, value: str) -> bool:
        # As written, or the same file by identity: a command spelled through one root's
        # link runs a row recorded at the folder it reaches (#7562), whatever the roots' names.
        refs, script = script_refs(root, [value]), [root / _relative_value(value, root)]
        found = commands(slug)
        if slug in unreadable:
            return True
        return any(
            runs_script(text, refs, (root, base), root) or resolves_to_script(text, script, (base,))
            for text, base in found
        )

    return runs
