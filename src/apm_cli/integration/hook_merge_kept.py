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
        claimed |= _rendered_claims(claimed, target, user_scope)
        pattern = _claimed_script_pattern(
            claimed, _root_forms(target, project_root, user_scope), bare=not user_scope
        )
        _adopt_identical_twins(hooks, marker, pattern)
    if diagnostics is None or not _holds_unmarked(hooks):
        return  # a full adoption keeps nothing: silent
    json_path = project_root / target.root_dir / config.config_filename
    lines = _ho.unrecorded_entry_notices(
        json_path,
        hook_cleanup_root(target, project_root),
        config,
        target,
        name=name,
        markers=set(markers),
        managed_files=managed_files,
        user_scope=user_scope,
    )
    if lines and _writes_record(hooks):
        # R151: the line describes the state when the command ends. This merge rewrites
        # apm-hooks.json, which then exists and holds no record of the kept entries.
        shown = f"{target.root_dir}/{config.config_filename}"
        lines = _ho._unrecorded_notice(lines, shown, target.root_dir, "has no record of it")
    for line in lines:
        diagnostics.warn(line)


def _rendered_claims(claimed: set[str], target, user_scope: bool) -> set[str]:
    """Project-scope claims as this target renders them (Antigravity runs from .agents, #5551)."""
    from apm_cli.integration.hook_integrator import HookIntegrator

    if user_scope or target.name == "claude":
        return set()
    render = HookIntegrator._project_scoped_command_path
    return {render("", target.name, path, None).removeprefix("./") for path in claimed}


def _root_forms(target, root: Path, user_scope: bool) -> list[str]:
    """The root prefixes this target and scope render before a deployed script (R135).

    Project scope: none, ``./``, the absolute project root, and Claude's
    ``${CLAUDE_PROJECT_DIR}/`` (``$env:CLAUDE_PROJECT_DIR/`` for PowerShell).
    User scope: the absolute home root, ``~/``, ``$HOME/``, ``${HOME}/`` and
    the target's own home reference. Any other variable runs a different file.
    """
    from apm_cli.integration.hook_integrator import CLAUDE_PROJECT_DIR

    roots = {root.as_posix(), root.resolve().as_posix()}
    forms = [re.escape(f"{r}/") for r in sorted(roots)]
    if user_scope:
        reference = getattr(getattr(target, "user_hook_home_reference", None), "reference", None)
        homes = {"~", "$HOME", "${HOME}", *([reference] if isinstance(reference, str) else [])}
        return forms + [re.escape(f"{home}/") for home in sorted(homes)]
    forms.append(re.escape("./"))
    if target.name == "claude":
        forms += [
            re.escape(f"${{{CLAUDE_PROJECT_DIR}}}/"),
            re.escape(f"$env:{CLAUDE_PROJECT_DIR}/"),
        ]
    return forms


def _claimed_script_pattern(
    claimed: set[str], forms: list[str], bare: bool = True
) -> re.Pattern[str]:
    """A claimed script as APM renders it: a whole token after one of *forms*, or bare.

    The path starts a token (start, whitespace, a quote or ``=``) and ends at
    a token boundary; ``../``, ``evil/``, ``x``, another variable such as
    ``$TMPDIR/``, or a trailing ``.bak`` never matches.
    """
    # A bare relative path is rendered at project scope only; at user scope it would
    # resolve against the working directory, a different file.
    rooted = f"(?:{'|'.join(forms)})" + ("?" if bare else "")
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


def _adopt_identical_twins(hooks: dict, marker: str, pattern: re.Pattern[str]) -> int:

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


def _writes_record(hooks: dict) -> bool:
    """Whether this merge writes apm-hooks.json: some entry carries an ownership marker."""
    return any(
        isinstance(entry, dict) and isinstance(entry.get("_apm_source"), str)
        for entries in hooks.values()
        if isinstance(entries, list)
        for entry in entries
    )


def _holds_unmarked(hooks: dict) -> bool:
    return any(
        isinstance(entry, dict) and "_apm_source" not in entry
        for entries in hooks.values()
        if isinstance(entries, list)
        for entry in entries
    )
