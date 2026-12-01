"""Install and update merge: adopt an exact unrecorded twin, name the rest once (#5642).

Split from :mod:`hook_ownership` (at its line budget); the identity rules,
script claims and the one R133 notice stay there.
"""

from __future__ import annotations

import json
from pathlib import Path

from apm_cli.integration import hook_ownership as _ho
from apm_cli.utils.paths import portable_relpaths


def name_merge_kept_entries(
    hooks: dict,
    marker: str,
    markers: frozenset[str],
    name: str,
    config,
    target,
    project_root: Path,
    managed_files,
    deployed: list[Path],
    user_scope: bool,
    diagnostics,
) -> None:
    """Adopt an exact unrecorded twin, then name what an install merge kept (#5642).

    R135 (amends R94c): an unmarked entry in this config that is
    byte-identical to the entry this merge renders and runs a script this
    package claims (in the lock, or deployed by this run: *deployed*, so a
    first run adopts and a rerun is a fixed point) is APM's, re-marked in place and the
    fresh copy dropped, instead of duplicating it. Anything weaker is kept
    and named through :func:`unrecorded_entry_notices` (R133), read before
    the merge writes, so retire and merge paths share one line per config.
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    if target is None or not isinstance(hooks, dict):
        return
    scripts = f"{hook_scripts_parent(config.target_key, target.root_dir)}{name}/"
    claimed = scripts in _ho._hook_script_claims(managed_files) or any(
        rel.startswith(scripts) for rel in portable_relpaths(deployed, project_root)
    )
    adopted = claimed and _adopt_identical_twins(hooks, marker, scripts)
    if diagnostics is None or not _holds_unmarked(hooks):
        return
    if adopted and not _ho.kept_unproven_entries(hooks, {}, set(markers), (scripts,)):
        # The on-disk view still shows the adopted twin unmarked; with it adopted and no
        # other entry running the package's script, nothing of this package is kept.
        return
    json_path = project_root / target.root_dir / config.config_filename
    for line in _ho.unrecorded_entry_notices(
        json_path,
        hook_cleanup_root(target, project_root),
        config,
        target,
        name=name,
        markers=set(markers),
        managed_files=managed_files,
        user_scope=user_scope,
    ):
        diagnostics.warn(line)


def _adopt_identical_twins(hooks: dict, marker: str, scripts: str) -> int:
    def body(entry: dict) -> str:
        return json.dumps({k: v for k, v in entry.items() if k != "_apm_source"})

    adopted = 0
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        for fresh in [e for e in entries if isinstance(e, dict) and e.get("_apm_source") == marker]:
            twin = next(
                (
                    e
                    for e in entries
                    if isinstance(e, dict)
                    and "_apm_source" not in e
                    and body(e) == body(fresh)
                    and any(scripts in c for c in _ho._entry_commands(event, e))
                ),
                None,
            )
            if twin is not None:
                twin["_apm_source"] = marker
                del entries[next(i for i, e in enumerate(entries) if e is fresh)]
                adopted += 1
    return adopted


def _holds_unmarked(hooks: dict) -> bool:
    return any(
        isinstance(entry, dict) and "_apm_source" not in entry
        for entries in hooks.values()
        if isinstance(entries, list)
        for entry in entries
    )
