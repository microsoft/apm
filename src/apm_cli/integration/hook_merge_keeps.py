"""An edited merged hook entry the install merge keeps, named once and still claimed (R137, R134).

A package still shipping a hook re-merges it on install or update. An
entry of its that the user edited no longer matches the package's record in
``apm-hooks.json``, so the merge never treats it as APM's: it stays byte for
byte, and the deployed entry is written beside it. This module names that
kept entry once per run, with a next step, and keeps its record so later
runs name it again until the user removes it (exit code unchanged, R132r).
Only a record no marked entry matches any more is considered, so a user's
own entry in the same slot as an intact APM entry is never named. On the drop
path, the scripts an unrecorded kept entry still runs stay claimed (R94d).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class MergeKeeps:
    """The edited entries one merge keeps (*kept*) and the records that stay (*retained*)."""

    kept: list = field(default_factory=list)
    retained: dict = field(default_factory=dict)

    def write_sidecar(self, hooks: dict, sidecar_path: Path, project_root: Path, user_scope):
        """Write the merged sidecar, then put the kept entries' records back (R134).

        The merge rebuilt the sidecar from marked entries alone, so each kept
        entry holds exactly one extra record, the same on every run (appended
        even when the fresh entry's record is identical).
        """
        from apm_cli.integration.hook_ownership import (
            extract_apm_source_sidecar,
            read_hook_object,
            remove_hook_sidecar,
            write_hook_sidecar,
        )

        sidecar_out = extract_apm_source_sidecar(hooks)
        if not sidecar_out:
            if sidecar_path.exists():
                remove_hook_sidecar(sidecar_path)
            return
        write_hook_sidecar(sidecar_path, sidecar_out, project_root, user_scope)
        if not self.retained:
            return
        try:
            data = read_hook_object(sidecar_path, regular_only=True)
        except (OSError, ValueError, TypeError):
            return
        for event, records in self.retained.items():
            entries = data.setdefault(event, [])
            if isinstance(entries, list):
                entries.extend(records)
        write_hook_sidecar(sidecar_path, data, project_root, user_scope)

    def warn(self, diagnostics, integrator, package_info, project_root: Path, target, json_path):
        """Name each kept edited entry once on the merge path (R137); exit stays 0."""
        if not self.kept or diagnostics is None:
            return
        owner = integrator._get_package_name(package_info, project_root)
        shown = f"{getattr(target, 'root_dir', json_path.parent.name)}/{json_path.name}"
        for line in merge_edited_notice(self.kept, owner, shown):
            diagnostics.warn(line, package=owner)


def merge_edited_keeps(hooks: dict, sidecar: dict, markers) -> MergeKeeps:
    """The edited entries of *markers* the merge keeps and the records that stay.

    *hooks* must hold the markers :func:`reinject_apm_source_from_sidecar`
    restored from *sidecar*; call before the merge rewrites any event.
    """
    from apm_cli.integration.hook_ownership import (
        _same_slot,
        edited_records,
        kept_unproven_entries,
    )

    if not sidecar or not isinstance(hooks, dict):
        return MergeKeeps()
    markers = set(markers)
    candidates = kept_unproven_entries(hooks, sidecar, markers)
    retained = edited_records(hooks, sidecar, markers, candidates)
    kept = [
        (event, entry)
        for event, entry in candidates
        if any(_same_slot(record, entry, event) for record in retained.get(event, ()))
    ]
    return MergeKeeps(kept, retained)


def merge_edited_notice(kept: list, owner: str, shown: str) -> list[str]:
    """One [!] line per kept edited entry of *owner*, with the merge-path next step."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_ownership import _commands_suffix
    from apm_cli.utils.diagnostics import printable_ascii_text

    lines = []
    for event, entry in kept:
        matcher = entry.get("matcher")
        slot = printable_ascii_text(
            f"{owner}'s {event}/{matcher if isinstance(matcher, str) else '(no matcher)'}"
        )
        lines.append(
            kept_note(
                f"an edited hook entry in {shown} that matches {slot} entry"
                f"{_commands_suffix([(event, entry)])}",
                "it differs from what APM deployed, so APM left it and wrote the deployed "
                "entry beside it",
                "Remove the edited entry yourself if it is no longer wanted.",
            )
        )
    return list(dict.fromkeys(lines))


def unrecorded_script_claims(project_root: Path, target, sidecar: dict, name, markers, managed):
    """Keep claimed the scripts an unrecorded kept entry still runs (R134, R94d).

    With no record of *name* in *target*'s config, an unmarked entry still
    running one of its deployed scripts stays (S4, R133). Its scripts stay
    deployed and claimed, so the entry keeps working and each later run names
    the file again until the user resolves it. Otherwise nothing is claimed.
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_command_paths import hook_scripts_parent
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS, HookIntegrationResult
    from apm_cli.integration.hook_ownership import (
        _owned_view,
        kept_unproven_entries,
        target_user_scope,
    )

    config = _MERGE_HOOK_TARGETS[target.name]
    prefix = f"{hook_scripts_parent(config.target_key, target.root_dir)}{name}/"
    claimed = sorted({str(path) for path in managed or () if str(path).startswith(prefix)})
    paths: list[Path] = []
    if claimed:
        json_path = project_root / target.root_dir / config.config_filename
        root = hook_cleanup_root(target, project_root)
        view = _owned_view(json_path, root, config, sidecar, target_user_scope(target))
        if kept_unproven_entries(view, {}, set(markers), (prefix,)):
            paths = [project_root / path for path in claimed if (project_root / path).is_file()]
    return HookIntegrationResult(
        files_integrated=0, files_updated=0, files_skipped=0, target_paths=paths
    )
