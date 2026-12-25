"""Private implementation for HookIntegrator.reconcile_dropped_targets.

Split out of ``hook_integrator.py`` purely to respect that file's line-count
budget (CI file-length guardrail) -- this module is NOT a second
target-cleanup authority. ``HookIntegrator.reconcile_dropped_targets`` is
still the sole public entry point every caller uses; everything here is a
private implementation detail invoked only from that one method, and all
JSON mutation still runs through ``HookIntegrator._clean_apm_entries_from_json``,
the unchanged, single canonical primitive for merge-hook JSON writes.

## Why this exists

``HookIntegrator.sync_integration``/``reconcile_after_removal`` are
intentionally scoped (#2250) to the SAME resolved ``targets`` the rebuild
loop uses -- correct for that bug, but it permanently walls prune/uninstall
off from a target DROPPED from ``targets:`` entirely, since the rebuild loop
never touches it again. ``reconcile_dropped_targets`` is the canonical owner
of that gap: called once from ``manifest_reconcile.
reconcile_dropped_merge_hook_targets`` with the complement of the caller's
active/declared target union (see that module for the "allowed = active |
declared" rule).

Names not registered in ``_MERGE_HOOK_TARGETS`` (e.g. ``copilot``, which uses
per-file, not merged, hook deployment already tracked/cleaned via
``deployed_files``) are silently skipped -- only true merge-hook targets are
acted on here.

A user-scope config this APM_HOME holds no write receipt for (another home's, or
an earlier release's) goes to ``hook_unrecorded_retire``: only entries the hook
owner proves are this home's current install are removed there.

## Fail-closed partial-state handling

This is stricter than ``_clean_apm_entries_from_json``'s best-effort posture
for its existing prune/uninstall callers (unchanged): a sidecar-only orphan
(native JSON absent, ownership sidecar remains -- a case that primitive's own
early-return never reaches) is validated as parseable before being unlinked,
and any malformed native/sidecar JSON is left byte-identical with an
actionable warning logged, never silently swallowed.
"""

from __future__ import annotations

import json
from pathlib import Path

from apm_cli.core.remediation import HOOK_CONFIG_UNREADABLE, HOOK_SIDECAR_UNREADABLE
from apm_cli.integration import write_seam
from apm_cli.utils.console import _rich_warning
from apm_cli.utils.path_security import PathTraversalError

from . import hook_integrator as _hi


def retirement_hook_config(name: str):
    """The merged config a retirement edits: an active merge target's, or a retired one's."""
    return _hi._MERGE_HOOK_TARGETS.get(name) or _hi._RETIRED_HOOK_TARGETS.get(name)


def reconcile_dropped_targets(
    project_root: Path,
    dropped_target_names: list[str] | set[str],
    *,
    user_scope: bool = False,
) -> dict[str, int]:
    """Clean merge-hook JSON entries/sidecars for targets no longer declared.

    Returns counts (``files_removed``, ``errors``) and ``changed_paths``: every
    hook config or ownership sidecar the pass rewrote or removed (additive).
    """
    from .hook_native_formats import retired_hook_target
    from .hook_ownership import target_user_scope
    from .hook_shared_scope import other_scope_owner
    from .targets import KNOWN_TARGETS, scoped_profile_or_none

    stats: dict[str, int] = {"files_removed": 0, "errors": 0}
    # Two APM_HOMEs can share one HOME harness folder; a project has one installation,
    # so the ownership guards below apply at user scope only (#7497).
    own: list[frozenset[str] | None] = []  # read once, only when a hook file exists
    for name in dropped_target_names:
        config = retirement_hook_config(name)
        if config is None:
            continue
        profile = KNOWN_TARGETS.get(name)
        if profile is None:
            continue
        scoped = scoped_profile_or_none(profile, user_scope=user_scope)
        if scoped is None:
            continue
        target_dir = scoped.deploy_path(project_root)
        json_path = target_dir / config.config_filename
        sidecar_path = target_dir / _hi._APM_HOOKS_SIDECAR
        if not json_path.exists() and not sidecar_path.exists():
            continue  # nothing of this target's on disk, as on main
        guarded = user_scope and not retired_hook_target(name)
        if guarded and not own:
            own.append(_own_markers(project_root, user_scope))
        own_markers = own[0] if guarded else None
        if guarded and not _wrote_here(json_path, sidecar_path):
            # Another APM_HOME's hooks in a harness folder both homes reach (#7497), or
            # an earlier release's without a receipt: only this home's proven ones go.
            from .hook_unrecorded_retire import UNPROVEN, retire_unrecorded

            errors_before, refused_before = stats["errors"], len(stats.get("refusals", []))
            found = retire_unrecorded(
                scoped, json_path, sidecar_path, own_markers, stats, project_root
            )
            if found == UNPROVEN:
                _note_unproven(json_path, project_root, user_scope)
            _name_kept_unreadable(stats, errors_before, refused_before, json_path)
            _keep_shape(stats, json_path)
            continue
        if guarded and own_markers is None:
            # No readable lockfile proves which entries are this home's: retire none.
            shown = json_path if json_path.exists() else sidecar_path
            _note_unproven(shown, project_root, user_scope)
            _keep_shape(stats, json_path)
            continue

        ownership = None
        if guarded and json_path.exists():
            from .hook_unrecorded_retire import home_hook_ownership

            ownership = home_hook_ownership(json_path, own_markers)
            # A record that cannot attribute its entries keeps main's rule on its first
            # dropped-target pass; every later pass removes only proven entries.
            if not ownership.attributed and ownership.drop_passed:
                _retire_unattributed(
                    scoped, json_path, sidecar_path, own_markers, stats, project_root
                )
                continue
        if not json_path.exists():
            if sidecar_path.exists():
                old = _bytes_or_none(sidecar_path)
                _reconcile_sidecar_only_orphan(sidecar_path, stats)
                if _bytes_or_none(sidecar_path) != old:  # removed: named like the rest (O6)
                    stats.setdefault("changed_paths", []).append(sidecar_path.as_posix())
            continue
        errors_before, refused_before = stats["errors"], len(stats.get("refusals", []))
        before = {path: _bytes_or_none(path) for path in (json_path, sidecar_path)}
        unrecorded: set[str] = set()
        try:
            if retired_hook_target(name):
                _retire_claimed_bundles(project_root, scoped, sidecar_path, stats)
            _hi.HookIntegrator._clean_apm_entries_from_json(
                json_path,
                stats,
                container=config.event_container_key,
                sidecar_path=sidecar_path,
                defaults=config.top_level_defaults,
                root=project_root,
                user_scope=target_user_scope(scoped),
                shared=_only_own_entries(
                    other_scope_owner(scoped, json_path, user_scope=target_user_scope(scoped)),
                    own_markers
                    if ownership is None or not ownership.attributed
                    else ownership.removable(),
                    unrecorded,
                ),
            )
            if ownership is not None:
                _settle(
                    json_path,
                    sidecar_path,
                    ownership,
                    unrecorded,
                    before,
                    stats,
                    errors_before,
                    project_root,
                )
        except PathTraversalError as exc:
            if not retired_hook_target(name):
                raise
            # A retired target's config behind a link the user does not own is never
            # written through; when APM's own entries sit there it is named once (I7).
            if sidecar_path.exists():
                stats["errors"] += 1
                stats.setdefault("refusals", []).append(str(exc))
            continue
        # Each config or sidecar this pass rewrote or removed, so a caller names it (O6).
        stats.setdefault("changed_paths", []).extend(
            path.as_posix() for path, old in before.items() if _bytes_or_none(path) != old
        )
        _name_kept_unreadable(stats, errors_before, refused_before, json_path)
    return stats


def _name_kept_unreadable(stats: dict, errors_before: int, refused_before: int, json_path) -> None:
    # A parse refusal is reported once, as an install error (#5596).
    refused = len(stats.get("refusals", [])) > refused_before
    if stats["errors"] > errors_before:
        if not refused:
            _rich_warning(
                f"Hook config {json_path} is unreadable or malformed; left "
                f"unmodified. {HOOK_CONFIG_UNREADABLE.sentence()}"
            )
        # Diagnostics only: the line above (or the install error) is the one the
        # user sees; a WARNING could reach stderr again via logging's lastResort (I9).
        _hi._log.debug(
            "Dropped-target hook config %s is unreadable/malformed; "
            "left unmodified for manual review.",
            json_path,
        )


def _wrote_here(json_path: Path, sidecar_path: Path) -> bool:
    """Whether this APM_HOME's config-file receipts record writing either hook file.

    A receipt the running command made first (an earlier step of this install wrote
    the file) is no proof of an earlier write, so it does not count.
    """
    from .config_file_provenance import config_file_origin, first_recorded_this_command

    return any(
        config_file_origin(path) is not None and not first_recorded_this_command(path)
        for path in (json_path, sidecar_path)
    )


def _own_markers(project_root: Path, user_scope: bool) -> frozenset[str] | None:
    """The hook markers this installation's lockfile records (``None`` when unknown)."""
    from apm_cli.core.scope import InstallScope, get_apm_dir

    from .hook_shared_scope import own_hook_markers

    return own_hook_markers(get_apm_dir(InstallScope.USER) if user_scope else project_root)


def _keep_shape(stats: dict, json_path: Path) -> None:
    """A config this pass leaves in place reports no change, as one it read and kept."""
    if json_path.exists():
        stats.setdefault("changed_paths", [])


def _note_unproven(path: Path, project_root: Path, user_scope: bool) -> None:
    from apm_cli.core.remediation import kept_note

    from .hook_config_io import shown_config_path

    _rich_warning(
        kept_note(
            f"APM's hooks in {shown_config_path(path, project_root, user_scope=user_scope)}",
            "no readable apm.lock.yaml proves which of them this installation wrote",
            "Restore apm.lock.yaml, then run the install again.",
        )
    )


def _forget_written(json_path: Path, sidecar_path: Path) -> None:
    """This home holds nothing in the config any more: forget having written it, so the
    next install leaves the other home's entries there without naming them again."""
    from .config_file_provenance import forget_config_file

    for path in (json_path, sidecar_path):
        forget_config_file(path)


def _settle(json_path, sidecar_path, ownership, kept, before, stats, errors_before, project_root):
    """Name the kept entries :class:`HomeHookOwnership` names; then, after a clean pass,
    keep only the recorded markers still in the file, or forget the record once
    nothing it names is left (#7606)."""
    named = ownership.named(kept)
    if named:
        _note_unrecorded(json_path, named, project_root, True)
    if stats["errors"] != errors_before:
        return
    if not named and not _holds_bundle_records(before[sidecar_path]):
        _forget_written(json_path, sidecar_path)
    elif ownership.attributed:
        from .config_file_provenance import prune_hook_markers

        prune_hook_markers(json_path, named)
    else:
        from .config_file_provenance import note_hook_drop_pass
        from .hook_config_io import shown_config_path

        try:
            note_hook_drop_pass(json_path)
        except OSError as exc:
            shown = shown_config_path(json_path, project_root, user_scope=True)
            _rich_warning(
                f"Could not record this cleanup of {shown} ({exc.strerror or exc}); the next "
                "install repeats it by this installation's apm.lock.yaml, as on this run."
            )


def _retire_unattributed(target, json_path, sidecar_path, own_markers, stats, project_root) -> None:
    """A record that cannot attribute its entries (an earlier APM began it): remove only
    the entries the hook owner proves are this home's, name every unrecorded marker on
    every run, and keep the record while any APM entry stays (#7606)."""
    from .hook_unrecorded_retire import retire_unrecorded

    errors_before, refused_before = stats["errors"], len(stats.get("refusals", []))
    left: set[str] = set()
    retire_unrecorded(target, json_path, sidecar_path, own_markers, stats, project_root, left)
    unrecorded = sorted(left - own_markers)
    if unrecorded:
        _note_unrecorded(json_path, unrecorded, project_root, True)
    _name_kept_unreadable(stats, errors_before, refused_before, json_path)
    if stats["errors"] == errors_before and not left and json_path.exists():
        _forget_written(json_path, sidecar_path)
    _keep_shape(stats, json_path)


def _holds_bundle_records(sidecar_bytes: bytes | None) -> bool:
    """Whether the sidecar held a local-bundle record, which no drop pass retires."""
    from .hook_ownership import is_local_bundle_hook_source

    try:
        sidecar = json.loads(sidecar_bytes) if sidecar_bytes is not None else {}
    except ValueError:
        return True
    return any(
        isinstance(entry, dict)
        and isinstance(entry.get("_apm_source"), str)
        and is_local_bundle_hook_source(entry["_apm_source"])
        for entries in (sidecar.values() if isinstance(sidecar, dict) else ())
        for entry in (entries if isinstance(entries, list) else ())
    )


def _note_unrecorded(path: Path, markers: list[str], project_root: Path, user_scope: bool) -> None:
    from apm_cli.core.remediation import kept_note

    from .hook_config_io import shown_config_path

    _rich_warning(
        kept_note(
            f"APM's hooks of {', '.join(markers)} in "
            f"{shown_config_path(path, project_root, user_scope=user_scope)}",
            "this installation's apm.lock.yaml records none of those packages, so APM "
            "cannot prove they are this installation's",
            "Remove those entries from that file yourself if no other APM_HOME installs "
            "those packages.",
        )
    )


def _only_own_entries(
    shared, own_markers: frozenset[str] | None, unrecorded: set[str] | None = None
):
    """*shared* that also keeps every entry whose marker this lockfile does not record.

    Two APM_HOMEs can write one harness folder; dropping a target in one of them
    retires only that home's entries (#7497). Only a retired hook target (#6694)
    reaches here without a readable lockfile; it keeps its own rule.
    """
    from dataclasses import replace

    if own_markers is None:
        return shared
    other_keep = shared.root_keep

    def keep(entry: object) -> bool:
        if other_keep is not None and other_keep(entry):
            return True
        marker = entry.get("_apm_source") if isinstance(entry, dict) else None
        if not isinstance(marker, str) or marker in own_markers:
            return False
        if unrecorded is not None:
            unrecorded.add(marker)
        return True

    return replace(shared, root_keep=keep)


def _bytes_or_none(path: Path) -> bytes | None:
    if not path.is_file() or path.is_symlink():
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _retire_claimed_bundles(project_root: Path, target, sidecar_path: Path, stats) -> None:
    """Hand a retired hook target's local-bundle entries to the bundle trust owner."""
    from apm_cli.install.local_bundle_hook_trust import retire_bundles_on_retired_hook_target

    stats["errors"] += retire_bundles_on_retired_hook_target(project_root, target, sidecar_path)


def _reconcile_sidecar_only_orphan(sidecar_path: Path, stats: dict[str, int]) -> None:
    """Remove an ownership sidecar whose native hook JSON is already gone.

    ``_clean_apm_entries_from_json`` never reaches this state (it returns
    immediately when the native file is absent), so a sidecar left behind
    lingers forever in every existing caller. Validates the sidecar parses
    before deleting it -- malformed JSON fails closed (left in place,
    counted as an error, warned).
    """
    try:
        with open(sidecar_path, encoding="utf-8") as f:
            json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        stats["errors"] += 1
        _rich_warning(
            f"Hook ownership sidecar {sidecar_path} is unreadable or "
            f"malformed; left in place. {HOOK_SIDECAR_UNREADABLE.sentence()}"
        )
        # Diagnostics only: the warning above is the one line the user sees (I9).
        _hi._log.debug(
            "Orphaned hook ownership sidecar %s is unreadable/malformed (%s); "
            "leaving it in place for manual review.",
            sidecar_path,
            exc,
        )
        return
    try:
        write_seam.unlink(sidecar_path)
        stats["files_removed"] += 1
    except OSError as exc:
        stats["errors"] += 1
        _hi._log.warning("Failed to remove orphaned hook sidecar %s: %s", sidecar_path, exc)


def retire_removed_on_dropped_targets(
    result: dict,
    project_root: Path,
    survivors,
    resolved_targets,
    *,
    user_scope: bool,
    markers: frozenset[str] | None = None,
    logger=None,
) -> dict:
    """Retire removed dependencies' proven entries on merged targets outside *resolved_targets*.

    Uninstall and prune scope their wipe to the manifest's current targets
    (#2250), so a target dropped from ``targets:`` without a reinstall kept the
    removed package's entries (R149). Only entries APM can prove it wrote for
    the removed markers go (R161a): an edited one, or a legacy inline marker
    with no ownership record, is kept, keeps its claim (R134) and is named once.
    Survivors' and the other scope's entries stay. Counts, kept paths and the
    kept lines (``kept_notices``) fold into *result*.
    """
    from apm_cli.core.scope import get_apm_home

    from .hook_shared_scope import removed_markers

    if markers is None:
        markers = removed_markers(get_apm_home() if user_scope else project_root, survivors)
    markers = frozenset(markers)
    for target in dropped_hook_targets(project_root, resolved_targets, markers, user_scope):
        config = _hi._MERGE_HOOK_TARGETS[target.name]
        json_path = project_root / target.root_dir / config.config_filename
        _retire_proven(result, project_root, target, _home_markers(json_path, markers, user_scope))
    if user_scope:
        result.setdefault("kept_notices", []).extend(
            _linked_config_keeps(project_root, resolved_targets, markers)
        )
    for line in result.get("kept_notices", []) if logger is not None else ():
        logger.warning(line)  # each unproven entry named once (R161a)
    return result


def dropped_hook_targets(
    project_root: Path, resolved_targets, markers, user_scope: bool, *, recorded: bool = False
) -> list:
    """Merged-hook targets outside *resolved_targets* whose config holds an entry of *markers*.

    The one answer to which dropped targets a removal retires entries on
    (R149): the retirement acts on them, and uninstall's pre-mutation
    preflight judges the same configs, so neither touches a config the other
    never saw. With *recorded* (the preflight, R1), a config that cannot be read
    counts too when its sidecar records an entry of *markers*: it is refused
    before any change instead of leaving the removed entry silently (I7).
    """
    from .targets import KNOWN_TARGETS, scoped_profile_or_none

    markers = frozenset(markers or ())
    if not markers:
        return []
    resolved = {getattr(target, "name", "") for target in resolved_targets or ()}
    return [
        target
        for name, config in _hi._MERGE_HOOK_TARGETS.items()
        if name not in resolved and name in KNOWN_TARGETS
        if (target := scoped_profile_or_none(KNOWN_TARGETS[name], user_scope=user_scope))
        if (json_path := project_root / target.root_dir / config.config_filename)
        if _holds_markers(
            json_path, config, _home_markers(json_path, markers, user_scope), recorded
        )
    ]


def _home_markers(json_path: Path, markers: frozenset[str], user_scope: bool) -> frozenset[str]:
    """The removed *markers* this installation may retire from *json_path*: at user
    scope, another APM_HOME may share the file, so only those its own receipt lets it
    wipe (#7606); a project has one installation."""
    if not user_scope or not markers:
        return markers
    from .hook_unrecorded_retire import home_wipe_markers

    return home_wipe_markers(json_path, json_path.parent / _hi._APM_HOOKS_SIDECAR, markers)


def held_dropped_target_scripts(
    project_root: Path, resolved_targets, markers, removed_scripts, user_scope: bool
) -> set[str]:
    """Removed scripts an entry the retirement keeps on a dropped target runs (R161a, R189c).

    The retirement keeps an edited or unrecorded entry there, so the script it
    runs stays deployed too: no kept entry is left running a missing file.
    """
    from .hook_merge_keeps import _runs_any, name_former_twins
    from .hook_ownership import read_hook_object

    dropped = dropped_hook_targets(project_root, resolved_targets, markers, user_scope)
    held = set(name_former_twins(project_root, dropped, removed_scripts, None))
    scripts = {str(s).replace("\\", "/") for s in removed_scripts if "/hooks/" in str(s)}
    if user_scope and scripts:
        held |= _linked_kept_scripts(project_root, resolved_targets, markers, scripts)
    for target in dropped if scripts else ():
        config = _hi._MERGE_HOOK_TARGETS[target.name]
        json_path = project_root / target.root_dir / config.config_filename
        unproven = _unrecorded_inline(json_path, config, frozenset(markers))
        try:
            hooks = read_hook_object(json_path, regular_only=True).get(config.event_container_key)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        for event, entries in (hooks if isinstance(hooks, dict) and unproven else {}).items():
            for entry in entries if isinstance(entries, list) else ():
                if isinstance(entry, dict) and _marked_key(entry) in unproven:
                    held |= {script for script in scripts if _runs_any(event, entry, {script})}
    return held


def _linked_dropped_configs(project_root: Path, resolved_targets, markers: frozenset[str]):
    """Each dropped -g config that is a user's file link whose sidecar records a removed entry.

    Yields ``(shown, referent, owners)``. The retirement never writes through
    such a link (it judges only a regular config, R139), so the removed
    package's entries stay there, and so must the scripts they run.
    """
    from apm_cli.utils.path_security import owned_link_target

    from .hook_ownership import read_hook_object
    from .targets import KNOWN_TARGETS, scoped_profile_or_none

    resolved = {getattr(target, "name", "") for target in resolved_targets or ()}
    for name, config in _hi._MERGE_HOOK_TARGETS.items() if markers else ():
        if name in resolved or name not in KNOWN_TARGETS:
            continue
        target = scoped_profile_or_none(KNOWN_TARGETS[name], user_scope=True)
        json_path = project_root / target.root_dir / config.config_filename if target else None
        if json_path is None or not json_path.is_symlink():
            continue
        referent = owned_link_target(json_path)
        if referent is None or not referent.is_file():
            continue  # another user's link is refused where it is written, never named here
        try:
            sidecar = read_hook_object(json_path.parent / _hi._APM_HOOKS_SIDECAR, regular_only=True)
        except (OSError, ValueError, TypeError):
            continue
        owners = sorted(
            {
                entry["_apm_source"]
                for entries in (sidecar.values() if isinstance(sidecar, dict) else ())
                for entry in (entries if isinstance(entries, list) else ())
                if isinstance(entry, dict) and entry.get("_apm_source") in markers
            }
        )
        if owners:
            yield f"{target.root_dir}/{config.config_filename}", referent, config, owners


def _linked_config_keeps(project_root: Path, resolved_targets, markers: frozenset[str]) -> list:
    """One kept line per dropped -g config behind a user's file link holding a removed entry (I7)."""
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.diagnostics import printable_ascii_text

    reason = "it is a link, and removing a package never writes through one"
    return [
        kept_note(
            shown,
            reason,
            f"Remove the entries of {printable_ascii_text(', '.join(owners))} "
            f"in {shown} yourself; keep the file.",
        )
        for shown, _referent, _config, owners in _linked_dropped_configs(
            project_root, resolved_targets, markers
        )
    ]


def _linked_kept_scripts(project_root: Path, resolved_targets, markers, scripts) -> set[str]:
    """Removed *scripts* an entry kept behind a dropped -g config link runs (R189c)."""
    from .hook_merge_keeps import _runs_any
    from .hook_ownership import read_hook_object

    held: set[str] = set()
    for _shown, referent, config, _owners in _linked_dropped_configs(
        project_root, resolved_targets, frozenset(markers)
    ):
        try:
            hooks = read_hook_object(referent, regular_only=True).get(config.event_container_key)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        for event, entries in (hooks if isinstance(hooks, dict) else {}).items():
            for entry in entries if isinstance(entries, list) else ():
                if isinstance(entry, dict):
                    held |= {script for script in scripts if _runs_any(event, entry, {script})}
    return held


def _retire_proven(result: dict, project_root: Path, target, markers: frozenset[str]) -> None:
    from apm_cli.integration.cleanup_verdict import kept_file_line

    from .hook_bundle import hook_cleanup_root
    from .hook_ownership import (
        clean_source_entries,
        edited_entry_notice,
        kept_entry_claims,
        restore_records,
        target_user_scope,
    )
    from .hook_shared_scope import retirement_keep

    config = _hi._MERGE_HOOK_TARGETS[target.name]
    json_path = project_root / target.root_dir / config.config_filename
    # dropped_hook_targets passed only a config the removed package wrote into:
    # never a FIFO, a link or another target's file the cleanup does not touch (R139).
    shared_keep = retirement_keep(target, json_path, markers)
    stats: dict = {"errors": 0, "files_removed": 0}
    if shared_keep is None:  # the other scope's lockfile is unreadable: refuse (#5595)
        stats["errors"], stats["failed_paths"] = 1, [json_path.as_posix()]
    else:
        notices = result.setdefault("kept_notices", [])
        notices += edited_entry_notice(project_root, target, set(markers), "the removed package")
        claims = kept_entry_claims(project_root, target, set(markers))
        unproven = _unrecorded_inline(json_path, config, markers)

        def keep(entry, event=None) -> bool:
            return shared_keep(entry, event) or _marked_key(entry) in unproven

        clean_source_entries(
            json_path,
            markers,
            stats,
            container=config.event_container_key,
            sidecar_path=json_path.parent / _hi._APM_HOOKS_SIDECAR,
            defaults=config.top_level_defaults,
            root=hook_cleanup_root(target, project_root),
            user_scope=target_user_scope(target),
            keep=keep,
        )
        if unproven:
            notices.append(
                kept_file_line(f"{target.root_dir}/{config.config_filename}", "unproven")
            )
        if claims and not stats["errors"]:
            restore_records(*claims)  # an edited entry stays claimed (R134)
    result["files_removed"] = result.get("files_removed", 0) + stats["files_removed"]
    result["errors"] = result.get("errors", 0) + stats["errors"]
    result.setdefault("failed_paths", []).extend(stats.get("failed_paths", []))
    result.setdefault("refusals", []).extend(stats.get("refusals", []))  # named by the caller


def _holds_markers(json_path: Path, config, markers: frozenset[str], recorded=False) -> bool:
    """Whether a regular *json_path* (or its record) holds an entry of *markers*.

    An unreadable config is never the retirement's to touch (R139); with
    *recorded* it still counts when its sidecar alone records one (R1).
    """
    import os
    import stat

    from .hook_ownership import read_hook_object

    sidecar_path = json_path.parent / _hi._APM_HOOKS_SIDECAR
    try:
        if not stat.S_ISREG(os.lstat(json_path).st_mode):
            raise OSError("not a regular file")
        documents = [read_hook_object(json_path, regular_only=True).get(config.event_container_key)]
        if os.path.lexists(sidecar_path):
            documents.append(read_hook_object(sidecar_path, regular_only=True))
    except (OSError, ValueError, TypeError, AttributeError):
        if not (recorded and os.path.lexists(json_path) and os.path.lexists(sidecar_path)):
            return False
        try:
            documents = [read_hook_object(sidecar_path, regular_only=True)]
        except (OSError, ValueError, TypeError):
            return False
    return any(
        isinstance(entry, dict) and entry.get("_apm_source") in markers
        for document in documents
        for entries in (document.values() if isinstance(document, dict) else ())
        for entry in (entries if isinstance(entries, list) else ())
    )


def _marked_key(entry: object) -> tuple | None:
    from .hook_ownership import _content_key

    if not isinstance(entry, dict) or not isinstance(entry.get("_apm_source"), str):
        return None
    return entry["_apm_source"], _content_key(entry)


def _unrecorded_inline(json_path: Path, config, markers: frozenset[str]) -> set:
    """Entries of *markers* marked inline in the config with no matching ownership record."""
    from .hook_ownership import read_hook_object

    try:
        hooks = read_hook_object(json_path, regular_only=True).get(config.event_container_key)
        sidecar_path = json_path.parent / _hi._APM_HOOKS_SIDECAR
        sidecar = read_hook_object(sidecar_path, regular_only=True) if sidecar_path.exists() else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return set()  # the retirement itself reports an unreadable file

    def marked(document) -> set:
        return {
            key
            for entries in (document.values() if isinstance(document, dict) else ())
            for entry in (entries if isinstance(entries, list) else ())
            if (key := _marked_key(entry)) is not None and key[0] in markers
        }

    return marked(hooks) - marked(sidecar)


def shared_edited_entry_lines(
    project_root: Path,
    survivors,
    targets,
    *,
    user_scope: bool,
    markers: frozenset[str] | None = None,
    predicted: bool = False,
) -> list[str]:
    """One kept line per edited entry of the removed markers in a config both scopes use.

    Taken before the cleanup rewrites the ownership record. The entry stays
    (it no longer matches its record), and the next step is about that entry,
    never about the shared file the other scope still uses (R143a). Copies
    identical to a record that no record proves are counted and named in any
    config, shared or not, and never called edited (R163b).
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.scope import get_apm_home

    from .cleanup_verdict import kept_file_line, kept_twin_entry_line
    from .hook_ownership import (
        _content_key,
        _target_view,
        edited_records,
        kept_unproven_entries,
        target_user_scope,
    )
    from .hook_shared_scope import NO_SHARED_OWNER, other_scope_owner, removed_markers

    if markers is None:
        markers = removed_markers(get_apm_home() if user_scope else project_root, survivors)
    lines: list[str] = []
    for target in targets or () if markers else ():
        config = _hi._MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        shared = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
        view = _target_view(project_root, target)
        if view is None:
            continue
        _sidecar_path, sidecar, hooks, shown = view
        recorded = sorted(
            {
                record.get("_apm_source")
                for records in sidecar.values()
                if isinstance(records, list)
                for record in records
                if isinstance(record, dict) and record.get("_apm_source") in markers
            }
        )
        kept = kept_unproven_entries(hooks, sidecar, set(markers))
        if named := invocation_memo("hook-former-twins"):  # the twin owner named these (I9)
            kept = [(e, item) for e, item in kept if (shown, e, _content_key(item)) not in named]
        if recorded and kept:
            # Only a real lockfile of the other scope shares the file; an owner
            # derived because both scopes resolve to one path does not (R163b).
            other = shared.claims_file
            edited = edited_records(hooks, sidecar, set(markers), kept)
            if edited and shared is NO_SHARED_OWNER:
                continue  # an unshared edit is refused before any change
            if edited:
                line = kept_file_line(
                    shown,
                    "edited",
                    predicted=predicted,
                    shared_entry=recorded[0],
                    other_scope=other,
                )
            else:  # identical copies no record proves: never "edited", every copy counted (R163b)
                # Only a copy of a record is the package's twin; a different entry in
                # the same slot is not, and one no record names is unrecorded_twin_lines'.
                record_keys = {
                    (event, _content_key(record))
                    for event, records in sidecar.items()
                    for record in (records if isinstance(records, list) else ())
                    if isinstance(record, dict) and record.get("_apm_source") in markers
                }
                copies = sum(
                    1
                    for event, entries in hooks.items()
                    for entry in (entries if isinstance(entries, list) else ())
                    if isinstance(entry, dict)
                    and (event, entry) in kept
                    and (event, _content_key(entry)) in record_keys
                )
                if not copies:
                    continue
                line = kept_twin_entry_line(
                    shown, recorded[0], copies, predicted=predicted, other_scope=other
                )
            lines.append(line)
    return list(dict.fromkeys(lines))


def unrecorded_twin_lines(package_info, project_root: Path, targets, *, user_scope: bool) -> list:
    """``(config path, kept line)`` per merged config holding the package's hooks unrecorded.

    Taken before uninstall deletes the package folder. Counted per entry: an
    entry identical to one of the package's rendered hooks that no ownership
    record (of any package) names stays, since nothing proves APM wrote it,
    and it still runs. A recorded content is the cleanup's to report (R163b).
    Any read error raises, so the caller names the package as unchecked.
    """
    from apm_cli.install.withheld_merged_hooks import _rendered_keys

    from .cleanup_verdict import kept_twin_entry_line
    from .hook_ownership import target_user_scope
    from .hook_shared_scope import other_scope_owner

    integrator = _hi.HookIntegrator()
    name = integrator._get_package_name(package_info, project_root)
    marker, legacy = integrator._get_hook_source_markers(package_info, project_root, name)
    markers = (marker, *sorted(legacy))
    lines = []
    for target in targets or ():
        config = _hi._MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        json_path = project_root / target.root_dir / config.config_filename if config else None
        if json_path is None or not json_path.exists():
            continue
        try:
            wanted = _rendered_keys(
                integrator, package_info, name, target, config, project_root, user_scope
            )
        except (TypeError, AttributeError) as exc:
            # A malformed hook source (``"hooks": null``, a non-string command).
            raise ValueError(f"cannot render hook source: {exc}") from exc
        shown = f"{target.root_dir}/{config.config_filename}"
        if copies := _unrecorded_copies(json_path, config, wanted, integrator, (shown, markers)):
            shared = other_scope_owner(target, json_path, user_scope=target_user_scope(target))
            line = kept_twin_entry_line(
                shown, marker, copies, predicted=False, other_scope=shared.claims_file
            )
            lines.append((json_path, line))
    return lines


def _unrecorded_copies(json_path: Path, config, wanted: dict, integrator, named_as) -> int:
    """Unmarked entries of *json_path* in *wanted* whose content no sidecar record names.

    An entry the cleanup's slot notice already named this command is not named twice (S27).
    """
    from apm_cli.core.invocation_memo import invocation_memo

    from .hook_ownership import _user_entry_notice, read_hook_object

    hooks = read_hook_object(json_path).get(config.event_container_key, {})
    if not isinstance(hooks, dict) or not all(isinstance(e, list) for e in hooks.values()):
        raise ValueError(f"{json_path.name}: '{config.event_container_key}' is not an event map")
    sidecar_path = json_path.parent / _hi._APM_HOOKS_SIDECAR
    # A malformed record proves nothing: skipping it can only name more copies.
    sidecar = read_hook_object(sidecar_path, regular_only=True)
    records = [
        (event, record)
        for event, items in sidecar.items()
        for record in (items if isinstance(items, list) else ())
        if isinstance(record, dict)
    ]
    recorded = {(event, integrator._hook_entry_content_key(record)) for event, record in records}
    printed = invocation_memo("uninstall-user-hook-entries") or {}
    shown, markers = named_as
    return sum(
        1
        for event, entries in hooks.items()
        for entry in entries
        if isinstance(entry, dict)
        and "_apm_source" not in entry
        and (key := integrator._hook_entry_content_key(entry)) in wanted.get(event, ())
        and (event, key) not in recorded
        and not any(
            _user_entry_notice([(event, entry)], owner, shown)[0] in printed for owner in markers
        )
    )
