"""What an install or update merge keeps in a shared hook config, and how it is named.

R137/R134: an edited merged hook entry the merge keeps, named once and still claimed.
R135 (#5642): an exact unrecorded twin is adopted, the rest named once via R133.

A package still shipping a hook re-merges it on install or update. An
entry of its that the user edited no longer matches the package's record in
``apm-hooks.json``, so the merge never treats it as APM's: it stays byte for
byte, and the deployed entry is written beside it. This module names that
kept entry once per run, with a next step, and keeps its record so later
runs name it again until the user removes it (exit code unchanged, R132r).
Only a record no marked entry matches any more is considered, so a user's
own entry in the same slot as an intact APM entry is never named. On the drop
path, the scripts any kept entry still runs stay claimed (R94d).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from apm_cli.integration import hook_ownership as _ho
from apm_cli.utils.paths import portable_relpaths

# Tags a kept edited entry's record: it names the entry, never proves one (R163, #5681).
_KEPT = "_apm_kept"


def owned_by(entry: object, markers) -> bool:
    """Whether *entry* carries one of *markers*; a non-text marker is never APM's (QL)."""
    source = entry.get("_apm_source") if isinstance(entry, dict) else None
    return isinstance(source, str) and source in markers


def _sidecar_bytes(path: Path) -> bytes | None:
    """The hook sidecar's bytes, or None when absent: APM's own state, never package content."""
    if not path.is_file():
        return None
    return path.read_bytes()  # sealed-source-exempt: APM's own hook sidecar, never a package source


@dataclass(frozen=True)
class MergeKeeps:
    """The edited entries one merge keeps (*kept*) and the records that stay (*retained*)."""

    kept: list = field(default_factory=list)
    retained: dict = field(default_factory=dict)
    # The live merged hooks and the merging package's markers: the notice states
    # what the merge left (R151), not what it might have written.
    hooks: dict = field(default_factory=dict)
    markers: frozenset = frozenset()
    # Taken before write_sidecar strips the inline markers the decision reads.
    beside: dict = field(default_factory=dict)

    def write_sidecar(
        self, hooks: dict, sidecar_path: Path, project_root: Path, user_scope
    ) -> bool:
        """Write the merged sidecar, then put the kept entries' records back (R134).

        The merge rebuilt the sidecar from marked entries alone, so each kept
        entry holds exactly one extra record, the same on every run. One equal
        to a fresh entry's record is tagged ``_apm_kept``: it names the edited
        entry but never proves one (R163); untagged, it would prove a user's
        byte-identical twin too. A lone record stays untagged, so a restored
        deployed entry is still proven and retires (I1). No record repeats.

        Returns whether the sidecar's bytes changed, so the install line names it
        only then (#6756).
        """
        from apm_cli.integration.hook_ownership import remove_hook_sidecar, write_hook_sidecar

        self.beside.update({id(entry): self._written(event, entry) for event, entry in self.kept})
        data = sidecar_with_retained(hooks, self.retained)
        before = _sidecar_bytes(sidecar_path)
        if data:  # kept records alone still keep the file (an emptied descriptor)
            write_hook_sidecar(sidecar_path, data, project_root, user_scope)
            # A preview writes nothing, so a sidecar that did not exist still does not.
            return _sidecar_bytes(sidecar_path) != before
        if sidecar_path.exists():
            remove_hook_sidecar(sidecar_path)
            return True
        return False

    def _written(self, event: str, entry: dict) -> bool:
        """Whether this merge left a deployed entry of its own in *entry*'s slot."""
        from apm_cli.integration.hook_ownership import _same_slot

        entries = self.hooks.get(event) if isinstance(self.hooks, dict) else None
        if not isinstance(entries, list):
            return False
        return any(owned_by(e, self.markers) and _same_slot(e, entry, event) for e in entries)

    def warn(self, diagnostics, integrator, package_info, project_root: Path, target, json_path):
        """Name each kept edited entry once on the merge path (R137); exit stays 0."""
        if not self.kept or diagnostics is None:
            return
        owner = integrator._get_package_name(package_info, project_root)
        shown = f"{getattr(target, 'root_dir', json_path.parent.name)}/{json_path.name}"

        def written(event: str, entry: dict) -> bool:
            return self.beside.get(id(entry), self._written(event, entry))

        for line in merge_edited_notice(self.kept, owner, shown, written):
            diagnostics.warn(line, package=owner)


def retained_records(hooks: dict, sidecar: dict, exclude=frozenset()) -> dict:
    """The records of edited entries that survive a rebuild of *hooks*' sidecar (R134, R179).

    Every owner's (a sibling's too), except *exclude*: a retirement restores its
    own owner's claims itself. *hooks* must hold the markers
    :func:`reinject_apm_source_from_sidecar` restored from *sidecar*. A twin
    byte-identical to a proving record is a user's copy, not an edit (R163): it
    keeps no record, so a repeated record collapses instead of being retained.
    """
    from apm_cli.integration.hook_ownership import (
        _content_key,
        edited_records,
        kept_unproven_entries,
    )

    if not sidecar or not isinstance(hooks, dict):
        return {}
    owners = {
        record["_apm_source"]
        for records in sidecar.values()
        if isinstance(records, list)
        for record in records
        if isinstance(record, dict) and isinstance(record.get("_apm_source"), str)
    } - set(exclude)
    proving_any = {
        _content_key(r)
        for rs in sidecar.values()
        if isinstance(rs, list)
        for r in rs
        if isinstance(r, dict) and isinstance(r.get("_apm_source"), str) and _KEPT not in r
    }
    edits = [
        (event, entry)
        for event, entry in kept_unproven_entries(hooks, sidecar, owners)
        if _content_key(entry) not in proving_any and _edited_copy(event, entry, sidecar, owners)
    ]
    return edited_records(hooks, sidecar, owners, edits) if owners else {}


def _edited_copy(event: str, entry: dict, sidecar: dict, owners) -> bool:
    """Whether *entry* is an edited copy of an *owners* record in its slot (S27, one owner)."""
    from apm_cli.integration.hook_shared_scope import edited_copy_of

    return any(
        owned_by(record, owners) and edited_copy_of(event, entry, record)
        for record in sidecar.get(event) or ()
    )


def sidecar_with_retained(hooks: dict, retained: dict) -> dict:
    """The sidecar of *hooks*' marked entries, plus *retained* records (the one rebuild, R192).

    A retained record equal to a fresh one is tagged ``_apm_kept``: it names the
    edited entry but never proves one (R163). A lone record stays untagged, so
    a restored deployed entry is still proven and retires (I1). No record repeats.
    """
    from apm_cli.integration.hook_ownership import extract_apm_source_sidecar

    data = extract_apm_source_sidecar(hooks)
    for event, records in retained.items():
        entries = data.setdefault(event, [])
        if isinstance(entries, list):
            for record in records:
                if record in entries:  # it equals a fresh record: name, never prove
                    record = {**record, _KEPT: True}
                if record not in entries:
                    entries.append(record)
    return data


def merge_edited_keeps(hooks: dict, sidecar: dict, markers) -> MergeKeeps:
    """The edited entries of *markers* the merge keeps and the records that stay.

    *hooks* must hold the markers :func:`reinject_apm_source_from_sidecar`
    restored from *sidecar*; call before the merge rewrites any event.
    """
    from apm_cli.integration.hook_ownership import (
        _content_key,
        kept_unproven_entries,
    )

    if not sidecar or not isinstance(hooks, dict):
        return MergeKeeps()
    markers = set(markers)
    # Every owner's edited-entry records survive this rebuild (a sibling's included);
    # only this package's kept entries are named by this merge.
    retained = retained_records(hooks, sidecar)
    candidates = kept_unproven_entries(hooks, sidecar, markers)
    # A candidate byte-identical to a proving record is a user's twin, not an edit (R163).
    proving = {
        _content_key(record)
        for records in sidecar.values()
        if isinstance(records, list)
        for record in records
        if owned_by(record, markers) and _KEPT not in record
    }
    # An edited copy only (the provenance owner shared with audit and uninstall, S27):
    # a user's own entry in the slot is never claimed or called edited.
    kept = [
        (event, entry)
        for event, entry in candidates
        if _content_key(entry) not in proving and _edited_copy(event, entry, retained, markers)
    ]
    return MergeKeeps(kept, retained, hooks, frozenset(markers))


def merge_edited_notice(
    kept: list, owner: str, shown: str, written=lambda _e, _x: True
) -> list[str]:
    """One [!] line per kept edited entry of *owner*, true about the end state (R151).

    *written* says whether the merge left its deployed entry in that slot: then
    the edit sits beside it; otherwise nothing replaced it and the next step
    is the retire path's.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_ownership import _commands_suffix
    from apm_cli.utils.diagnostics import printable_ascii_text

    lines = []
    for event, entry in kept:
        matcher = entry.get("matcher")
        slot = printable_ascii_text(
            f"{owner}'s {event}/{matcher if isinstance(matcher, str) else '(no matcher)'}"
        )
        beside = written(event, entry)
        lines.append(
            kept_note(
                f"an edited hook entry in {shown} that matches {slot} entry"
                f"{_commands_suffix([(event, entry)])}",
                "it differs from what APM deployed, so APM left it and wrote the deployed "
                "entry beside it"
                if beside
                else "it differs from what APM deployed, so APM did not remove it",
                "Remove the edited entry yourself if it is no longer wanted."
                if beside
                else "Remove it yourself if it is no longer wanted, or restore the deployed "
                "entry so the next install retires it.",
            )
        )
    return list(dict.fromkeys(lines))


def _config_readable(json_path: Path, container: str | None = None) -> bool:
    """Whether the merged config is absent or parses; never blocks on a special file.

    With *container*, a config (or its sidecar) the shape owner refuses -- a non-object
    container, a non-text ``_apm_source`` -- is unreadable too: cleanup kept its entries,
    so their scripts stay (S19, R171b). The shape owner already named it once (I9).
    """
    from apm_cli.integration.user_config_reader import non_string_marker, require_object_member

    try:
        data = _ho.read_hook_object(json_path)
        if container is not None:
            require_object_member(data, container, json_path.name)
            sidecar = json_path.with_name("apm-hooks.json")
            if os.path.lexists(sidecar) and non_string_marker(_ho.read_hook_object(sidecar)):
                return False
    except (OSError, ValueError, TypeError):
        return False
    return True


def named_script_claims(project_root: Path, target, name, markers, managed, diagnostics):
    """:func:`kept_script_claims`, naming once the scripts an unreadable config keeps (I7)."""
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    kept = kept_script_claims(project_root, target, name, markers, managed)
    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if diagnostics is not None and kept.target_paths and config is not None:
        json_path = project_root / target.root_dir / config.config_filename
        shown = f"{target.root_dir}/{config.config_filename}"
        for line in _unreadable_config_keeps(json_path, shown):
            diagnostics.warn(line, package=name)
    return kept


def _unreadable_config_keeps(json_path: Path, shown: str) -> list[str]:
    """Name, once per config per command, the scripts an unreadable config keeps (I7).

    With no readable record, APM cannot tell which of the config's entries still
    run a package's scripts, so it keeps them all (R171b); never silently.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import kept_note

    if _config_readable(json_path):
        return []
    named = invocation_memo("hook-unreadable-config-keeps")
    if named is not None:
        if shown in named:
            return []
        named[shown] = True
    return [
        kept_note(
            f"hook scripts its entries may run in {shown}",
            "the file could not be read, so APM cannot tell which entries still run them",
            "Make it a readable, valid regular file (not a link or special file); "
            "the next install retires the entries and their scripts.",
        )
    ]


def kept_script_claims(project_root: Path, target, name, markers, managed, *, preview=False):
    """Keep claimed the deployed scripts of *name* an entry left in *target*'s config runs (R94d).

    Called after a retirement decided what stays: an edited entry, a user's
    twin, an entry with no readable record, or one a failed rewrite left.
    None is proven APM's, but each still runs the package's script, so the
    script it runs stays deployed and claimed (R134); no entry ever runs a
    missing file. A script only retired entries ran is not claimed, so it goes.
    *preview* (``--dry-run``) reads the config before the retirement: the
    entries proven *markers*' are the ones it would remove, so they keep nothing.
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_command_paths import hook_scripts_parent
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS, HookIntegrationResult
    from apm_cli.integration.hook_ownership import (
        _owned_view,
        _sidecar_owners,
        kept_unproven_entries,
        target_user_scope,
    )

    paths: list[Path] = []
    config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
    if config is None:  # a per-file hook target merges nothing to keep
        return HookIntegrationResult(
            files_integrated=0, files_updated=0, files_skipped=0, target_paths=paths
        )
    prefix = f"{hook_scripts_parent(config.target_key, target.root_dir)}{name}/"
    # The memoized prefix index answers "no scripts here" without a scan (perf).
    if prefix in _ho._hook_script_claims(managed):
        claimed = sorted({str(path) for path in managed if str(path).startswith(prefix)})
        json_path = project_root / target.root_dir / config.config_filename
        if not _config_readable(json_path, config.event_container_key):
            # An unreadable or malformed config may still run any of these scripts:
            # keep them all with its entries until the next install can read it (R171b).
            return HookIntegrationResult(
                files_integrated=0,
                files_updated=0,
                files_skipped=0,
                target_paths=[
                    project_root / path for path in claimed if (project_root / path).is_file()
                ],
            )
        root = hook_cleanup_root(target, project_root)
        try:  # the record as the retirement left it; unreadable proves nothing
            sidecar = _sidecar_owners(json_path.parent / "apm-hooks.json")[0]
        except (OSError, ValueError, TypeError):
            sidecar = {}
        view = _owned_view(json_path, root, config, sidecar, target_user_scope(target))
        # An entry proven another package's is theirs; any other entry left running
        # this package's script (edited, a twin, unrecorded, or one a failed rewrite
        # left, still marked as this package's) keeps the script.
        mine = {
            event: [
                {k: v for k, v in e.items() if k != "_apm_source"} if owned_by(e, markers) else e
                for e in entries
                if not (preview and owned_by(e, markers))
            ]
            for event, entries in view.items()
            if isinstance(entries, list)
        }
        # Cursor and Antigravity render a script relative to their config dir.
        root_prefix = f"{target.root_dir}/"
        local = prefix[len(root_prefix) :] if prefix.startswith(root_prefix) else ""
        kept = kept_unproven_entries(
            mine, {}, set(markers), (prefix, local) if local else (prefix,)
        )
        commands = [
            command.replace("\\", "/")
            for event, entry in kept
            for command in _ho._entry_commands(event, entry)
        ]
        # Only the exact files a kept entry runs, matched as R135 matches them (an
        # anchored whole token); a retired entry's script goes (R94d).
        user_scope = target_user_scope(target)
        forms = _root_forms(target, project_root, user_scope)

        def runs(path: str) -> bool:
            patterns = [_claimed_script_pattern({path}, forms, bare=not user_scope)]
            if local and path.startswith(root_prefix):
                patterns.append(_claimed_script_pattern({path[len(root_prefix) :]}, [r"\./"]))
            return any(pattern.search(c) for pattern in patterns for c in commands)

        paths = [
            project_root / path
            for path in claimed
            if (project_root / path).is_file() and runs(path)
        ]
    return HookIntegrationResult(
        files_integrated=0, files_updated=0, files_skipped=0, target_paths=paths
    )


# -- R135 (#5642): adopt an exact unrecorded twin, name the rest once -------------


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
    json_path = project_root / target.root_dir / config.config_filename
    # Exact script files this package claims (lock rows, or this run's deployments);
    # scanned only when a twin exists, so a healthy merge never walks managed_files.
    # A readable record of the package already proved its entry (R163): a twin
    # beside it is the user's, so only an unrecorded twin is adopted (R135).
    claimed = (
        _has_twin(hooks, marker)
        and not _recorded(json_path, markers)
        and {
            path
            for path in (*map(str, managed_files or ()), *portable_relpaths(deployed, project_root))
            if path.startswith(scripts)
        }
    )
    adopted: list = []
    if claimed:
        claimed |= _rendered_claims(claimed, target, user_scope)
        pattern = _claimed_script_pattern(
            claimed, _root_forms(target, project_root, user_scope), bare=not user_scope
        )
        adopted = _adopt_identical_twins(hooks, marker, pattern)
    if diagnostics is None or not _holds_unmarked(hooks):
        return  # a full adoption keeps nothing: silent
    _name_unrecorded_twins(hooks, marker, markers, json_path, target, config, diagnostics)
    lines = _ho.unrecorded_entry_notices(
        json_path,
        hook_cleanup_root(target, project_root),
        config,
        target,
        name=name,
        markers=set(markers),
        managed_files=managed_files,
        user_scope=user_scope,
        adopted=adopted,  # an adopted twin is APM's entry, not a kept one (R135, R151)
    )
    if lines and _writes_record(hooks):
        # R151: the line describes the state when the command ends. This merge rewrites
        # apm-hooks.json, which then exists and holds no record of the kept entries.
        shown = f"{target.root_dir}/{config.config_filename}"
        lines = _ho._unrecorded_notice(lines, shown, target.root_dir, "has no record of it")
    elif _writes_record(hooks):
        _restate_end_state(diagnostics, f"{target.root_dir}/{config.config_filename}", target)
    for line in lines:
        diagnostics.warn(line)


class _WarningSink:
    """Where the owner's line goes when a route passes no diagnostics collector (#7320)."""

    def warn(self, message: str) -> None:
        from apm_cli.utils.console import _rich_warning

        _rich_warning(message, symbol="warning")


def withhold_beside_unproven_copy(
    hooks,
    marker,
    markers,
    name,
    json_path: Path,
    target,
    config,
    project_root: Path,
    managed_files,
    user_scope: bool,
    diagnostics,
    package_info=None,
) -> list[Path] | None:
    """The scripts a withheld merge keeps, or ``None`` when the merge goes ahead (#7320).

    Asked after the merge rendered its entries in memory and before any write.
    True when ``apm-hooks.json`` (missing, unreadable, empty or without the
    package's record) proves none of the package's entries and an entry without
    an owner marker runs a hook script the package claims (R135: its lock rows)
    yet is no byte-identical twin of an entry this merge renders. An exact twin
    is adopted as before; anything else would leave two live copies, so the
    merge writes and records nothing for the package in this config, its
    scripts included, and the config is named once. The kept entries' scripts stay
    claimed (their existing lock rows, nothing new), so no cleanup leaves them
    dangling. Cost: nothing on a recorded config; one scan of its entries otherwise.
    """
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    if target is None or not isinstance(hooks, dict) or _recorded(json_path, markers):
        return None
    scripts = f"{hook_scripts_parent(config.target_key, target.root_dir)}{name}/"
    # Duplicate detection reads every recorded claim, an edited script's too, apart
    # from overwrite eligibility (managed_files leaves an edited claim out).
    recorded = getattr(package_info, "local_bundle_claims", None) or ()
    owned = sorted(p for p in {*map(str, managed_files or ()), *recorded} if p.startswith(scripts))
    if not owned:
        return None
    claimed = set(owned) | _rendered_claims(set(owned), target, user_scope)
    pattern = _claimed_script_pattern(
        claimed, _root_forms(target, project_root, user_scope), bare=not user_scope
    )
    # Only a claim a reinstall may overwrite (managed_files) lets a twin be adopted; one
    # that runs only an edited script cannot be, so it is withheld, never duplicated.
    eligible = {p for p in map(str, managed_files or ()) if p.startswith(scripts)}
    adoptable = (
        _claimed_script_pattern(
            eligible | _rendered_claims(eligible, target, user_scope),
            _root_forms(target, project_root, user_scope),
            bare=not user_scope,
        )
        if eligible
        else None
    )
    if not _unadoptable(hooks, marker, pattern, adoptable):
        return None
    sink = diagnostics if diagnostics is not None else _WarningSink()
    bundle_source = getattr(package_info, "local_bundle_source", None)
    _name_withheld(sink, name, json_path, target, config, user_scope, bundle_source)
    # An edited claim counts for detection only: it is never returned as a deployment,
    # so its recorded hash stays and the edit is never overwritten without --force.
    return [project_root / p for p in sorted(eligible) if (project_root / p).is_file()]


def _unadoptable(
    hooks: dict, marker: str, pattern: re.Pattern[str], adoptable: re.Pattern[str] | None
) -> bool:
    """Whether an unmarked entry runs a claimed script with no exact twin to adopt it.

    An exact twin is adopted only through a claim a reinstall may overwrite
    (*adoptable*); a twin running only an edited script cannot be.
    """
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        dicts = [e for e in entries if isinstance(e, dict)]
        fresh = {_body(e) for e in dicts if e.get("_apm_source") == marker}
        for entry in dicts:
            if "_apm_source" in entry:
                continue
            commands = _ho._entry_commands(event, entry)
            if not any(pattern.search(c) for c in commands):
                continue
            twin = _body(entry) in fresh
            if twin and adoptable is not None and any(adoptable.search(c) for c in commands):
                continue
            return True
    return False


def run_copies(copies) -> tuple[int, int]:
    """Run a merge's deferred script copies once it adds entries: ``(copied, adopted)``."""
    copied = adopted = 0
    for copy in copies:
        result = copy()
        copied += result.scripts_copied
        adopted += result.files_adopted
    return copied, adopted


def _name_withheld(
    sink, name: str, json_path: Path, target, config, user_scope: bool, bundle_source=None
) -> None:
    """The ONE [!] line for a config whose new entries were withheld, once per command.

    It names every package withheld in that config: a later one restates the line
    (I7: none is withheld silently; I9: one line per config). Its fix repeats the
    install: a local bundle is named by its path, which a bare ``apm install``
    never reinstalls.
    """
    import shlex

    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.diagnostics import printable_ascii_text

    shown = f"{target.root_dir}/{config.config_filename}"
    named = invocation_memo("hook-unrecorded-files")
    withheld = invocation_memo("hook-withheld-packages")
    prior = withheld.get(shown) if withheld is not None else None
    if prior is not None and name in prior[1]:
        return
    names = [*prior[1], name] if prior is not None else [name]
    try:
        sidecar = _ho._sidecar_owners(json_path.parent / "apm-hooks.json")[0]
        unreadable = False
    except (OSError, ValueError, TypeError):
        sidecar, unreadable = {}, True
    state = _ho._record_state(json_path, sidecar, unreadable)
    rerun = "apm install -g" if user_scope else "apm install"
    args = tuple(bundle_source or ())  # the bundle's path, then --as/--target/--root
    rerun += "".join(f" {shlex.quote(arg)}" for arg in args)
    # A command that cannot be printed byte-for-byte in ASCII is never printed lossily.
    lossless = all(printable_ascii_text(arg) == arg for arg in args)
    line = kept_note(
        f"the hook entries in {shown}",
        f"{target.root_dir}/apm-hooks.json {state}, so APM cannot prove which hook entries "
        f"APM wrote in {shown}; all kept, and the new hooks of "
        f"{printable_ascii_text(', '.join(names))} were not added beside them",
        f"Remove the old entries from it yourself, then run '{rerun}' again."
        if lossless
        else "Remove the old entries from it yourself, then repeat the install command you ran.",
    )
    earlier = named.get(shown) if named is not None else None
    old = prior[0] if prior is not None else (earlier[0][0] if earlier and earlier[0] else None)
    if withheld is not None:
        withheld[shown] = (line, names)
    if named is not None:
        named[shown] = ([line], [])
    if old is not None and hasattr(sink, "restate"):
        sink.restate(old, line)  # the config's one line now names this package too
    else:
        sink.warn(line)


def _restate_end_state(diagnostics, shown: str, target) -> None:
    """R151: an earlier line for *shown* (a retire before this merge) states the end state.

    This merge rewrites apm-hooks.json, so when the command ends the record
    exists and holds no record of the kept entries; the one line says so.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("hook-unrecorded-files")
    prior = named.get(shown) if named is not None else None
    if not isinstance(prior, tuple) or not hasattr(diagnostics, "restate"):
        return
    lines, kept = prior
    end = _ho._unrecorded_notice(kept, shown, target.root_dir, "has no record of it")
    for old, new in zip(lines, end, strict=False):
        diagnostics.restate(old, new)
    named[shown] = (end, kept)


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


def _name_unrecorded_twins(hooks, marker, markers, json_path, target, config, diagnostics):
    """Name a kept twin of a fresh entry that no record covers, beside recorded ones (R163).

    A readable record of the package blocks adoption, so an unmarked entry
    byte-identical to one this merge writes is kept. When no record holds its
    content (a partial record), nothing else names it: one R133 file-level
    line, once per config per command. A twin of a recorded entry is the
    user's own copy and stays silent.
    """
    from apm_cli.core.invocation_memo import invocation_memo

    if not _recorded(json_path, markers):
        return  # no readable record: the R133 owner names the config
    try:
        sidecar = _ho._sidecar_owners(json_path.parent / "apm-hooks.json")[0]
    except (OSError, ValueError, TypeError):
        return  # unreadable: the R133 owner names it
    recorded = {
        _ho._content_key(record)
        for records in sidecar.values()
        if isinstance(records, list)
        for record in records
        if owned_by(record, markers)
    }
    twins = []
    for event, entries in hooks.items():
        dicts = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
        fresh = {_body(e) for e in dicts if e.get("_apm_source") == marker}
        twins += [
            (event, e)
            for e in dicts
            if "_apm_source" not in e and _body(e) in fresh and _ho._content_key(e) not in recorded
        ]
    if not twins:
        return
    shown = f"{target.root_dir}/{config.config_filename}"
    named = invocation_memo("hook-unrecorded-files")
    if named is not None and shown in named:
        return
    lines = list(_ho._unrecorded_notice(twins, shown, target.root_dir, "has no record of it"))
    if named is not None:
        named[shown] = (lines, twins)  # the memo's (lines, kept) shape, which others read
    for line in lines:
        diagnostics.warn(line)


def unique_records(records):
    """*records* with each identical record once, first-seen order kept (R163, #5681).

    A repeated identical ownership record proves one entry, so audit compares a
    legacy sidecar that repeats one as the merge now writes it.
    """
    if not isinstance(records, list):
        return records
    return list({json.dumps(r, sort_keys=True): r for r in records}.values())


def _recorded(json_path: Path, markers) -> bool:
    """Whether the config's readable apm-hooks.json holds a record of *markers* (R163)."""
    try:
        owners = _ho._sidecar_owners(json_path.parent / "apm-hooks.json")[1]
    except (OSError, ValueError, TypeError):
        return False  # unreadable: nothing is proven (R135)
    return any(owners[marker] for marker in markers)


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


def _adopt_identical_twins(hooks: dict, marker: str, pattern: re.Pattern[str]) -> list:
    """Drop each unmarked exact twin of *marker*'s fresh entries; return the adopted pairs."""

    def runs_claimed(event: str, entry: dict) -> bool:
        return any(pattern.search(command) for command in _ho._entry_commands(event, entry))

    adopted = []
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
                adopted.append((event, twin))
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


def name_former_twins(project_root: Path, targets, removed_scripts, warn) -> set:
    """Name each unclaimed entry running a removed package's script once; return what it holds (R189c).

    Read before uninstall removes anything: an unmarked merged entry (no live
    ownership record claims it) whose command runs one of *removed_scripts* is
    the user's, whatever the package's current entry looks like (a twin of a
    former version included). It stays, is named once per command with *warn*,
    and the scripts it runs are returned so they stay deployed: no entry is left
    running a missing file.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
    from apm_cli.utils.path_security import has_symlink_component

    scripts = {str(s).replace("\\", "/") for s in removed_scripts if "/hooks/" in str(s)}
    held: set = set()
    if not scripts:
        return held
    named = invocation_memo("hook-former-twins")
    for target in targets or ():
        config = _MERGE_HOOK_TARGETS.get(getattr(target, "name", ""))
        if config is None:
            continue
        json_path = project_root / target.root_dir / config.config_filename
        root = hook_cleanup_root(target, project_root)
        user_scope = _ho.target_user_scope(target)
        if not json_path.is_file() or (
            _ho.project_hook_config(root, json_path, user_scope=user_scope)
            and has_symlink_component(root, json_path.parent)
        ):
            continue
        try:
            sidecar = _ho._sidecar_owners(json_path.parent / "apm-hooks.json")[0]
        except (OSError, ValueError, TypeError):
            sidecar = {}  # no readable record: every entry is unclaimed
        hooks = _ho._owned_view(json_path, root, config, sidecar, user_scope)
        shown = f"{target.root_dir}/{config.config_filename}"
        for event, entries in hooks.items():
            for entry in entries if isinstance(entries, list) else ():
                if not isinstance(entry, dict) or "_apm_source" in entry:
                    continue
                runs = {script for script in scripts if _runs_any(event, entry, {script})}
                if not runs:
                    continue
                held |= runs
                if warn is None:  # the caller names the entry itself (R161a)
                    continue
                key = (shown, event, _ho._content_key(entry))
                if named is not None and key in named:
                    continue
                if named is not None:
                    named[key] = True
                warn(_former_twin_notice(event, entry, shown))
    return held


def _runs_any(event: str, entry: dict, scripts) -> bool:
    """Whether a command of *entry* names one of *scripts*, from its root or below it."""
    # A Windows command spells the script with backslashes (#5708 review).
    commands = [command.replace("\\", "/") for command in _ho._entry_commands(event, entry)]
    spellings = set()
    for script in scripts:
        path = str(script).replace("\\", "/")
        spellings |= {path, path.split("/", 1)[-1]}  # cursor runs hooks/... from .cursor
    return any(spelling in command for command in commands for spelling in spellings)


def _former_twin_notice(event: str, entry: dict, shown: str) -> str:
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.diagnostics import printable_ascii_text

    matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
    slot = printable_ascii_text(f"{event}/{matcher}")
    return kept_note(
        f"a {slot} hook entry in {shown} that runs a script of the removed package"
        f"{_ho._commands_suffix([(event, entry)])}",
        "no ownership record claims it, so APM left it and the script it runs in place",
        "Remove them yourself if they are no longer wanted.",
    )
