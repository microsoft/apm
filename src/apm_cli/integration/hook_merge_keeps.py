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

import contextlib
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
    # Set when write_sidecar replaced a symlinked sidecar (#7818).
    link_replaced: list = field(default_factory=list)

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
        if user_scope:
            from apm_cli.integration.hook_source_cleanup import leaf_markers

            # A -g plain-name record repeating its owner's names an edit, never proves.
            if leaves := leaf_markers(self.markers):
                data = {event: kept_leaf_copies(records, leaves) for event, records in data.items()}
        before = _sidecar_bytes(sidecar_path)
        was_link = sidecar_path.is_symlink()
        if data:  # kept records alone still keep the file (an emptied descriptor)
            write_hook_sidecar(sidecar_path, data, project_root, user_scope)
            if was_link and not sidecar_path.is_symlink():
                self.link_replaced.append(sidecar_path.name)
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
        if diagnostics is None or (not self.kept and not self.link_replaced):
            return
        owner = integrator._get_package_name(package_info, project_root)
        shown = f"{getattr(target, 'root_dir', json_path.parent.name)}/{json_path.name}"
        for name in self.link_replaced:
            diagnostics.info(
                f"{shown.rsplit('/', 1)[0]}/{name} was a symbolic link; "
                "install replaced it with a regular file",
                package=owner,
            )

        def written(event: str, entry: dict) -> bool:
            return self.beside.get(id(entry), self._written(event, entry))

        for line in merge_edited_notice(self.kept, owner, shown, written, self.markers):
            diagnostics.warn(line, package=owner)


def retained_records(hooks: dict, sidecar: dict, exclude=frozenset()) -> dict:
    """The records of edited entries that survive a rebuild of *hooks*' sidecar (R134, R179).

    Every owner's (a sibling's too), except *exclude*: a retirement restores its
    own owner's claims itself. *hooks* must hold the markers
    :func:`reinject_apm_source_from_sidecar` restored from *sidecar*. A twin
    byte-identical to a proving record is a user's copy, not an edit (R163): it
    keeps no record, so a repeated record collapses instead of being retained.
    A moved entry's record stays through its own owner's merge too (an update may
    drop that content, and the moved copy still runs), unless its owner is retiring
    (*exclude*, matched by ``in`` so a bundle's keyed record counts).
    """
    from apm_cli.integration.hook_moved_entry import is_moved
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
    # A moved entry's record stays too, so later commands still name it; it stays
    # event-exact, so it never proves the moved copy (#7744).
    edits = [
        (event, entry)
        for event, entry in kept_unproven_entries(hooks, sidecar, owners)
        if (_content_key(entry) not in proving_any and _edited_copy(event, entry, sidecar, owners))
        or (is_moved(entry, owners) and not is_moved(entry, exclude))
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


def kept_record(record: dict) -> dict:
    """*record* tagged ``_apm_kept``: it names an entry but never proves one (R163)."""
    return {**record, _KEPT: True}


def kept_leaf_copies(records: list, leaves) -> list:
    """*records* with each *leaves* record that repeats its owner's content tagged ``_apm_kept``.

    Its owner is spelled in full or by its -g plain name: the copy names, never proves.
    """
    from apm_cli.integration.hook_ownership import _content_key

    def same(a: dict, b: dict) -> bool:
        x, y = a.get("_apm_source"), b.get("_apm_source")
        if not isinstance(x, str) or not isinstance(y, str) or _KEPT in b:
            return False
        owner = x == y or x == y.rsplit("/", 1)[-1] or y == x.rsplit("/", 1)[-1]
        return owner and _content_key(a) == _content_key(b)

    tagged = [
        {**r, _KEPT: True}
        if owned_by(r, leaves) and any(same(r, o) for o in records if o is not r)
        else r
        for r in records
    ]
    return [r for i, r in enumerate(tagged) if r not in tagged[:i]]


def merge_edited_keeps(hooks: dict, sidecar: dict, markers) -> MergeKeeps:
    """The edited entries of *markers* the merge keeps and the records that stay.

    *hooks* must hold the markers :func:`reinject_apm_source_from_sidecar`
    restored from *sidecar*; call before the merge rewrites any event.
    """
    from apm_cli.integration.hook_moved_entry import is_moved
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
        if (_content_key(entry) not in proving and _edited_copy(event, entry, retained, markers))
        or is_moved(entry, markers)  # a moved entry of this package is named only (#7744)
    ]
    return MergeKeeps(kept, retained, hooks, frozenset(markers))


def merge_edited_notice(
    kept: list, owner: str, shown: str, written=lambda _e, _x: True, owners=None
) -> list[str]:
    """One [!] line per kept edited entry of *owner*, true about the end state (R151).

    *written* says whether the merge left its deployed entry in that slot: then
    the edit sits beside it; otherwise nothing replaced it and the next step
    is the retire path's.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_moved_entry import moved_lines
    from apm_cli.integration.hook_ownership import _commands_suffix
    from apm_cli.utils.diagnostics import printable_ascii_text

    lines, rest = moved_lines(kept, shown, owners)
    for event, entry in rest:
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
    from apm_cli.integration.targets import posix_shell_words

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
        raw = [command for event, entry in kept for command in _ho._entry_commands(event, entry)]
        # As written, and as the shell reads a word #7711 quotes or escapes (one owner).
        try:
            read = [words for command in raw if (words := posix_shell_words(command))]
        except ValueError:  # no reading parses: it may run any script, so all stay (fail safe)
            read = None
        commands = [command.replace("\\", "/") for command in raw] + (read or [])
        # Only the exact files a kept entry runs, matched as R135 matches them (an
        # anchored whole token); a retired entry's script goes (R94d).
        user_scope = target_user_scope(target)
        forms = _root_forms(target, project_root, user_scope)

        def runs(path: str) -> bool:
            if read is None:
                return True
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
    proven: frozenset[tuple[str, str]],
) -> list:
    """Adopt an exact unrecorded twin, then name what an install merge kept (#5642).

    R135 (amends R94c): an unmarked entry in this config that is
    byte-identical to the entry this merge renders and runs a script this
    package claims (in the lock, or deployed by this run: *deployed*, so a
    first run adopts and a rerun is a fixed point) is APM's: it gives way to the
    fresh entry instead of being duplicated. Anything weaker is kept
    and named through :func:`unrecorded_entry_notices` (R133), read before
    the merge writes, so retire and merge paths share one line per config.
    A fresh entry whose twin is not adopted gives way to it (#7843); returns
    those kept twins (:func:`yield_to_identical_entries`).
    """
    from apm_cli.integration.hook_bundle import hook_cleanup_root

    if target is None or not isinstance(hooks, dict):  # None: deprecated entry points
        return []
    shown = f"{target.root_dir}/{config.config_filename}"
    json_path = project_root / target.root_dir / config.config_filename
    adopted: list = []
    # Claims are scanned only when a twin exists, so a healthy merge never walks managed_files.
    if _has_twin(hooks, marker):
        claims = (*map(str, managed_files or ()), *portable_relpaths(deployed, project_root))
        pattern = adoption_pattern(
            json_path, markers, claims, name, target, project_root, user_scope
        )
        if pattern is not None:
            adopted = _adopt_identical_twins(hooks, marker, pattern)
    yielded = yield_to_identical_entries(hooks, marker, proven)
    name_yielded(yielded, name, shown, diagnostics)
    if diagnostics is None or not _holds_unmarked(hooks):
        return yielded  # a full adoption keeps nothing: silent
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
        # An adopted twin is APM's entry; a yielded-to one is already named (R135, #7843).
        adopted=[*adopted, *yielded],
    )
    if lines and _writes_record(hooks):
        # R151: the line describes the state when the command ends. This merge rewrites
        # apm-hooks.json, which then exists and holds no record of the kept entries.
        lines = _ho._unrecorded_notice(lines, shown, target.root_dir, "has no record of it")
    elif _writes_record(hooks):
        _restate_end_state(diagnostics, shown, target)
    for line in lines:
        diagnostics.warn(line)
    return yielded


def adoption_pattern(
    json_path: Path, markers, claims, name: str, target, project_root: Path, user_scope: bool
) -> re.Pattern[str] | None:
    """The scripts an exact twin must run for APM to adopt it, or None to adopt nothing.

    The one adoption rule, for install and for the audit replay. A readable
    record of the package under any of *markers* (R163) already proved its
    entry, so a twin beside it is the user's. An unrecorded twin is adopted
    only when it runs an exact script file *claims* holds for the package
    *name* (R135).
    """
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    if _recorded(json_path, markers):
        return None
    scripts = f"{hook_scripts_parent(target.name, target.root_dir)}{name}/"
    claimed = {path for path in claims if path.startswith(scripts)}
    return script_pattern(claimed, target, project_root, user_scope) if claimed else None


def owned_contents(hooks: dict, markers) -> frozenset[tuple[str, str]]:
    """The ``(event, content)`` pairs a package provably owns in *hooks* before a merge (#7843)."""
    return frozenset(
        (event, _ho._content_key(entry))
        for event, entries in hooks.items()
        if isinstance(entries, list)
        for entry in entries
        if owned_by(entry, markers)
    )


def yield_to_identical_entries(hooks: dict, marker: str, proven) -> list:
    """Drop each fresh entry *hooks* already holds unproven; return those kept.

    Runs after adoption, so nothing proves who wrote the entry still there: it
    is neither claimed nor written a second time (#7843). An entry *proven*
    before the merge is not affected: an identical copy beside it is the user's.
    """
    kept = []
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            continue
        unmarked = {
            _ho._content_key(e): e
            for e in entries
            if isinstance(e, dict) and "_apm_source" not in e
        }

        def yields(entry, event=event, unmarked=unmarked) -> bool:
            if not (isinstance(entry, dict) and entry.get("_apm_source") == marker):
                return False
            key = _ho._content_key(entry)
            return key in unmarked and (event, key) not in proven

        fresh = [entry for entry in entries if yields(entry)]
        if fresh:
            entries[:] = [entry for entry in entries if not yields(entry)]
            kept += [(event, unmarked[_ho._content_key(entry)]) for entry in fresh]
    return kept


def name_yielded(yielded: list, name: str, shown: str, diagnostics) -> None:
    """Name each entry a package's identical hook gave way to, once per command (#7843)."""
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.core.remediation import kept_note
    from apm_cli.utils.diagnostics import printable_ascii_text

    if diagnostics is None:
        return
    named = invocation_memo("hook-yielded-entries")
    for event, entry in yielded:
        key = (shown, event, _ho._content_key(entry))
        if named is not None:
            if key in named:
                continue
            named[key] = True
        diagnostics.info(
            kept_note(
                f"a {_slot(event, entry)} hook entry in {shown}"
                f"{_ho._commands_suffix([(event, entry)])}",
                f"it is identical to {printable_ascii_text(name)}'s hook, but APM has no record "
                "of writing it, so APM does not own it and wrote no second copy",
                "To let APM manage it, remove the entry, then re-run.",
            )
        )


def without_yielded(pending: list, yielded: list) -> list:
    """The per-file display rows of a merge, less the entries that gave way (#7843)."""
    if not yielded:
        return pending
    contents = {(event, _ho._content_key(entry)) for event, entry in yielded}
    rows = []
    for label, path, hook_file, events in pending:
        written = {
            event: [e for e in entries if (event, _ho._content_key(e)) not in contents]
            for event, entries in events.items()
        }
        written = {event: entries for event, entries in written.items() if entries}
        if written:
            rows.append((label, path, hook_file, written))
    return rows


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
        references = [reference] if isinstance(reference, str) else []
        # A spaced home writes the reference as one shell word, ``"$HOME"/`` (#7907).
        homes = {"~", "$HOME", "${HOME}", *references, *(f'"{r}"' for r in ["$HOME", *references])}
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


def script_pattern(paths: set[str], target, root: Path, user_scope: bool) -> re.Pattern[str]:
    """The claimed scripts *paths* as a hook of *target* runs them."""
    rendered = paths | _rendered_claims(paths, target, user_scope)
    return _claimed_script_pattern(
        rendered, _root_forms(target, root, user_scope), bare=not user_scope
    )


def runs_script(event: str, entry: dict, pattern: re.Pattern[str]) -> bool:
    """Whether a command of *entry* runs a script *pattern* names."""
    return any(pattern.search(command) for command in _ho._entry_commands(event, entry))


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
    if named is not None:
        if shown in named:
            return
        named[shown] = True
    for line in _ho._unrecorded_notice(twins, shown, target.root_dir, "has no record of it"):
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
                    and runs_script(event, e, pattern)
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
    from apm_cli.integration.hook_moved_entry import moved_entries, moved_line
    from apm_cli.utils.path_security import has_symlink_component

    scripts = _hook_scripts(removed_scripts)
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
        records = [(e, r) for e, rs in sidecar.items() if isinstance(rs, list) for r in rs]
        moved_entries(hooks, [(e, r) for e, r in records if _ho._owned_entry(r)])  # memo it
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
                # A moved entry's one line names its package entry and the script kept (#7744).
                notice = moved_line(event, entry, shown, scripts=runs)
                warn(notice or _former_twin_notice(event, entry, shown))
    return held


def _hook_scripts(removed_scripts) -> set:
    return {str(s).replace("\\", "/") for s in removed_scripts if "/hooks/" in str(s)}


def _runs_any(event: str, entry: dict, scripts) -> bool:
    """Whether a command of *entry* names one of *scripts*, from its root or below it."""
    from apm_cli.integration.targets import posix_shell_words

    commands = []
    for command in _ho._entry_commands(event, entry):
        # A Windows command spells the script with backslashes (#5708 review), and one a shell
        # runs may escape a character of its name (#7689).
        commands.append(command.replace("\\", "/"))
        with contextlib.suppress(ValueError):  # no reading parses: only the text as written
            commands.append(posix_shell_words(command))
    spellings = set()
    for script in scripts:
        path = str(script).replace("\\", "/")
        spellings |= {path, path.split("/", 1)[-1]}  # cursor runs hooks/... from .cursor
    return any(spelling in command for command in commands for spelling in spellings)


def _slot(event: str, entry: dict) -> str:
    from apm_cli.utils.diagnostics import printable_ascii_text

    matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
    return printable_ascii_text(f"{event}/{matcher}")


def _former_twin_notice(event: str, entry: dict, shown: str) -> str:
    from apm_cli.core.remediation import kept_note

    return kept_note(
        f"a {_slot(event, entry)} hook entry in {shown} that runs a script of the removed package"
        f"{_ho._commands_suffix([(event, entry)])}",
        "no ownership record claims it, so APM left it and the script it runs in place",
        "Remove them yourself if they are no longer wanted.",
    )
