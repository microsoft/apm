"""Install and update merge: adopt an exact unrecorded twin, name the rest once (#5642).

Split from :mod:`hook_ownership` (at its line budget); the identity rules,
script claims and the one R133 notice stay there.
"""

from __future__ import annotations

import json
import re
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
    first run adopts and a rerun is a fixed point) is APM's: it gives way to the
    fresh entry instead of being duplicated. Anything weaker is kept
    and named through :func:`unrecorded_entry_notices` (R133), read before
    the merge writes, so retire and merge paths share one line per config.
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    if target is None or not isinstance(hooks, dict):
        return
    scripts = f"{hook_scripts_parent(config.target_key, target.root_dir)}{name}/"
    # Exact script files this package claims (lock rows, or this run's deployments);
    # scanned only when a twin exists, so a healthy merge never walks managed_files.
    claimed = _has_twin(hooks, marker) and {
        path
        for path in (*map(str, managed_files or ()), *portable_relpaths(deployed, project_root))
        if path.startswith(scripts)
    }
    if claimed:
        _adopt_identical_twins(hooks, marker, claimed, project_root)
    if diagnostics is None or not _holds_unmarked(hooks):
        return  # a full adoption keeps nothing: silent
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


def _claimed_script_pattern(claimed: set[str], root: Path) -> re.Pattern[str]:
    """A claimed script as APM renders it: a whole token, optionally rooted.

    The path starts a token (start, whitespace, a quote or ``=``), optionally
    after ``./``, ``~/``, a root variable (``${CLAUDE_PROJECT_DIR}/``,
    ``$HOME/``) or this scope's absolute root; any other leading segment
    (``../``, ``evil/``, ``x``) and any trailing character are not it.
    """
    rooted = rf"(?:\./|~/|\$\{{?[A-Za-z_][A-Za-z0-9_]*\}}?/|{re.escape(root.as_posix())}/)?"
    paths = "|".join(re.escape(path) for path in sorted(claimed))
    return re.compile(rf"(?:^|(?<=[\s\"'=])){rooted}(?:{paths})(?![\w./-])")


def _body(entry: dict) -> str:
    return json.dumps({k: v for k, v in entry.items() if k != "_apm_source"})


def _has_twin(hooks: dict, marker: str) -> bool:
    """Whether an unmarked entry is byte-identical to one this merge renders (O(entries))."""
    for entries in hooks.values():
        if not isinstance(entries, list):
            continue
        dicts = [e for e in entries if isinstance(e, dict)]
        fresh = {_body(e) for e in dicts if e.get("_apm_source") == marker}
        if fresh and any("_apm_source" not in e and _body(e) in fresh for e in dicts):
            return True
    return False


def _adopt_identical_twins(hooks: dict, marker: str, claimed: set[str], root: Path) -> int:
    pattern = _claimed_script_pattern(claimed, root)

    def runs_claimed(event: str, entry: dict) -> bool:
        return any(pattern.search(command) for command in _ho._entry_commands(event, entry))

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
                    and _body(e) == _body(fresh)
                    and runs_claimed(event, e)
                ),
                None,
            )
            if twin is not None:
                # Adopt by keeping the fresh entry where every merge puts it, so the
                # first run already has the order a rerun reproduces (I2).
                del entries[next(i for i, e in enumerate(entries) if e is twin)]
                adopted += 1
    return adopted


def _holds_unmarked(hooks: dict) -> bool:
    return any(
        isinstance(entry, dict) and "_apm_source" not in entry
        for entries in hooks.values()
        if isinstance(entries, list)
        for entry in entries
    )
