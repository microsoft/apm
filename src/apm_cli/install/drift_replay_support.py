"""Scratch-tree helpers for the audit replay in :mod:`apm_cli.install.drift`.

Clearing a scratch path, building the replay's integrator set, walking the
governed roots, and telling a gate-retired hook owner from a local edit (RA-028).
``drift`` re-exports them.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from shutil import copytree, rmtree
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.drift import DriftFinding


def _owned_entries_by_source(canonical: bytes) -> dict[str | None, list[str]]:
    """Group canonical hook-ownership JSON (``{event: [entries]}``) by ``_apm_source``.

    Entries without a string marker, and malformed events, group under ``None``.
    """
    grouped: dict[str | None, list[str]] = {}
    data = json.loads(canonical or b"{}")
    for event_name, entries in data.items() if isinstance(data, dict) else ():
        for entry in entries if isinstance(entries, list) else [entries]:
            source = entry.get("_apm_source") if isinstance(entry, dict) else None
            grouped.setdefault(source if isinstance(source, str) else None, []).append(
                event_name + json.dumps(entry, sort_keys=True)
            )
    return {source: sorted(items) for source, items in grouped.items()}


def _only_retired_sources_differ(replayed: bytes, on_disk: bytes) -> bool:
    """Return whether every differing owner is on disk but absent from the replay.

    The replay applies the current executables gate, so an owner it no longer
    deploys at all was retired by the gate. A user edit to an APM entry drops
    that entry's ownership marker instead, so its owner stays in the replay:
    that drift keeps its local-edit classification.
    """
    expected = _owned_entries_by_source(replayed)
    actual = _owned_entries_by_source(on_disk)
    changed = {
        source
        for source in expected.keys() | actual.keys()
        if expected.get(source) != actual.get(source)
    }
    return (
        bool(changed)
        and None not in changed
        and all(source in actual and source not in expected for source in changed)
    )


def _clear_path(path: Path) -> None:
    """Remove one file tree so a fresh materialization can replace it."""
    if not path.exists():
        return
    if path.is_dir():
        rmtree(path)
        return
    path.unlink()


def _copy_install_tree(source: Path, target: Path) -> None:
    """Clone one materialized package tree into the scratch modules root."""
    _clear_path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    copytree(source, target, symlinks=True)


def _make_integrators():
    """Build a fresh integrator set for one replay run.

    Mirrors ``apm_cli.install.phases.targets:208-215`` so the replay
    behaves identically to a real ``apm install --integrate``.
    """
    from apm_cli.integration.agent_integrator import AgentIntegrator
    from apm_cli.integration.command_integrator import CommandIntegrator
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.instruction_integrator import InstructionIntegrator
    from apm_cli.integration.prompt_integrator import PromptIntegrator
    from apm_cli.integration.skill_integrator import SkillIntegrator

    return {
        "prompt": PromptIntegrator(),
        "agent": AgentIntegrator(),
        "skill": SkillIntegrator(),
        "command": CommandIntegrator(),
        "hook": HookIntegrator(),
        "instruction": InstructionIntegrator(),
    }


def _walk_managed(
    root: Path,
    governed_roots: set[str],
    *,
    linked_configs: frozenset[str] = frozenset(),
    follow: bool = False,
) -> dict[str, Path]:
    """Return a mapping of project-relative posix paths to absolute paths.

    A merged hook config in *linked_configs* (absolute paths, a ``-g`` audit's own
    ``<root>/<config>`` files) that is a link ``-g`` writes through is read through
    it, as install wrote it (#5662 review); every other link is skipped. With
    *follow* (a ``-g`` audit) a directory link ``-g`` writes through
    (``~/.claude/skills`` into dotfiles) is descended too, under its logical path.
    """
    out: dict[str, Path] = {}
    if not root.exists():
        return out

    def managed(path: Path) -> bool:
        if not path.is_symlink():
            return path.is_file()
        return os.path.abspath(path) in linked_configs and _permitted_user_link(path)

    for top in governed_roots:
        base = root / top
        if not base.exists():
            continue
        if base.is_file():
            if managed(base):
                out[top] = base
            continue
        for p in _walk_files(base, follow):
            if managed(p):
                rel = p.relative_to(root).as_posix()
                out[rel] = p
    # AGENTS.md is a flat top-level file in some target layouts.
    agents_md = root / "AGENTS.md"
    if agents_md.is_file() and not agents_md.is_symlink():
        out["AGENTS.md"] = agents_md
    return out


def _walk_files(base: Path, follow_user_dirs: bool):
    """Every non-directory entry below *base*, spelled under *base* (logical paths).

    A directory link is descended only with *follow_user_dirs* and only when
    ``-g`` writes through it. A directory already on the current ancestor chain
    is not entered again, so a link back to an ancestor ends that branch; a
    sibling alias of the same directory is still walked under its own logical
    path, so no recorded deployment path is dropped.
    """
    stack: list[tuple[Path, frozenset[tuple[int, int]]]] = [(base, frozenset())]
    while stack:
        directory, ancestors = stack.pop()
        try:
            info = os.stat(directory)
            identity = (info.st_dev, info.st_ino)
            if identity in ancestors:
                continue
            chain = ancestors | {identity}
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            path = directory / entry.name
            try:
                if entry.is_dir(follow_symlinks=False) or (
                    entry.is_symlink() and follow_user_dirs and _permitted_user_dir(path)
                ):
                    stack.append((path, chain))
                    continue
            except OSError:
                continue
            yield path


def _permitted_user_dir(path: Path) -> bool:
    """Whether a ``-g`` command writes through the directory link *path* (read-only check)."""
    from apm_cli.utils.path_security import owned_link_target

    target = owned_link_target(path)
    return target is not None and target.is_dir()


def merged_config_paths(root: Path, targets) -> frozenset[str]:
    """Each target's merged hook config under *root*, the only links ``-g`` writes through.

    Every other deployed file that is a link is refused by the integrators, so the
    audit reports it as drift (I6), even one named like a config deeper in a root.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    return frozenset(
        os.path.abspath(root / target.root_dir / _MERGE_HOOK_TARGETS[target.name].config_filename)
        for target in targets or ()
        if getattr(target, "name", None) in _MERGE_HOOK_TARGETS
    )


def _permitted_user_link(path: Path) -> bool:
    """Whether a ``-g`` command writes through the file link *path* (read-only check)."""
    from apm_cli.utils.path_security import owned_link_target

    target = owned_link_target(path)
    return target is not None and target.is_file()


def own_scope(pair: tuple[bytes, ...], targets, rel: str, project_root: Path) -> tuple:
    """Canonical hook projections without the other sharing scope's entries (#5658)."""
    from apm_cli.integration.hook_shared_scope import own_scope_hook_entries

    def one(raw: bytes) -> bytes:
        entries = own_scope_hook_entries(json.loads(raw), targets, rel, project_root)
        return json.dumps(entries, sort_keys=True, separators=(",", ":")).encode("utf-8")

    return tuple(one(side) for side in pair)


@dataclass(frozen=True)
class HookRecordReplay:
    """The hook records a replay compares, judged as install would judge them (#7843).

    Install writes no second copy of a hook when the project config already
    holds an identical entry it neither recorded nor adopts, and records nothing
    for it. Only identical content counts.
    """

    scratch_root: Path
    project_root: Path
    specs: dict  # merged config path -> (record path, event container key)
    targets: tuple
    tracked: Collection[str]  # the paths the lockfile claims
    lockfile: LockFile

    def rows(self, config_rel: str) -> tuple[bytes, bytes]:
        """This scope's expected and recorded rows of a merged config."""
        from apm_cli.utils.normalization import _normalize
        from apm_cli.utils.path_security import read_regular_file

        sidecar_rel = self.specs[config_rel][0]
        record = self.project_root / sidecar_rel
        expected, recorded = self.expected(config_rel), b"{}"
        if expected != b"{}" or os.path.lexists(record):
            raw = read_regular_file(record, follow_links=True)  # sealed-source-exempt: hook record
            recorded = _normalize(raw)
        # This scope's rows only, before the duplicate check (#5658).
        return own_scope((expected, recorded), self.targets, sidecar_rel, self.project_root)

    def expected_record(self, sidecar_rel: str) -> bytes:
        """The expected bytes of the record *sidecar_rel* itself."""
        return self.expected(next(c for c, spec in self.specs.items() if spec[0] == sidecar_rel))

    def expects_none(self, rel: str) -> bool:
        """Whether *rel* is a record rightly missing: unowned entries satisfy every row."""
        if all(rel != record for record, _ in self.specs.values()):
            return False
        try:
            return self.expected_record(rel) == b"{}"
        except (OSError, ValueError, TypeError):
            return False

    def take_lost(
        self, scratch_files: dict[str, Path], project_files: dict[str, Path]
    ) -> list[DriftFinding]:
        """Report each lost record, and take it out of both trees with the config it covers.

        Without its record nobody can tell which entries in a merged config are
        APM's: comparing it would call an untouched file modified (#7233). A config
        that no longer holds each replayed hook stays: that shows without a record.
        """
        from apm_cli.install.drift import DriftFinding

        found = []
        for config, (record, _) in self.specs.items():
            if config not in scratch_files or config not in project_files:
                continue
            if not (kind := self._lost_kind(record)):
                continue
            found.append(DriftFinding(path=record, kind=kind, lost_record=config))
            unverified = [record, config] if self._holds_replayed(config) else [record]
            for files in (scratch_files, project_files):
                for rel in unverified:
                    files.pop(rel, None)
        return found

    def _lost_kind(self, record_rel: str) -> str:
        """``unintegrated`` for a missing record, ``modified`` for one APM cannot use, else ``""``.

        A record rightly missing is not lost, and install reads the same way: it
        refuses a record it cannot read (#7843) or whose owner is not text (#7890).
        """
        from apm_cli.integration.hook_config_ownership import read_merge_record
        from apm_cli.integration.hook_event_validation import _refuse_non_text_marker

        path = self.project_root / record_rel
        if not os.path.lexists(path):
            return "" if self.expects_none(record_rel) else "unintegrated"
        try:
            record = read_merge_record(path, self.project_root, user_scope=False)
            _refuse_non_text_marker(record, path)
        except (OSError, ValueError, TypeError):
            return "modified"
        malformed = any(rows and not isinstance(rows, list) for rows in record.values())
        return "modified" if malformed else ""

    def _holds_replayed(self, config_rel: str) -> bool:
        """Whether a merged config is well formed and holds each replayed hook, whoever owns it."""
        from apm_cli.integration.hook_ownership import (
            _content_key,
            project_apm_owned_hook_entries,
            read_hook_object,
        )
        from apm_cli.utils.normalization import _normalize
        from apm_cli.utils.path_security import read_regular_file

        sidecar_rel, container = self.specs[config_rel]
        path = self.project_root / config_rel
        try:
            raw = read_regular_file(path, follow_links=True)  # sealed-source-exempt: hook config
            project_apm_owned_hook_entries(_normalize(raw), b"{}", container)
        except (OSError, ValueError):
            return False
        replayed = read_hook_object(self.scratch_root / sidecar_rel)
        live = read_hook_object(path).get(container)

        def contents(events, event: str) -> Counter:
            return Counter(map(_content_key, _hook_rows(events, event)))

        return all(contents(replayed, event) <= contents(live, event) for event in replayed)

    def expected(self, config_rel: str) -> bytes:
        """The replayed record of *config_rel*, less each row an unowned entry satisfies."""
        from apm_cli.integration.hook_ownership import read_hook_object

        sidecar_rel, container = self.specs[config_rel]
        replayed = read_hook_object(self.scratch_root / sidecar_rel)
        recorded = read_hook_object(self.project_root / sidecar_rel)  # {} when missing
        live = read_hook_object(self.project_root / config_rel).get(container)
        rendered = read_hook_object(self.scratch_root / config_rel).get(container)
        adopts = self._adoption(config_rel)
        left = {}
        for event, entries in replayed.items():
            if isinstance(entries, list):
                satisfied = _satisfied_rows(
                    event,
                    _hook_rows(recorded, event),
                    [e for e in _hook_rows(live, event) if "_apm_source" not in e],
                    _hook_rows(rendered, event),
                    adopts,
                )
                kept = [row for row in entries if not (isinstance(row, dict) and satisfied(row))]
                if entries and not kept:
                    continue  # an event install would not record either
                entries = kept
            left[event] = entries
        return json.dumps(left).encode()

    def _adoption(self, config_rel: str):
        """Whether install adopts an exact twin of a row, by its own rule: adoption_pattern."""
        from apm_cli.integration.hook_merge_keeps import adoption_pattern, runs_script
        from apm_cli.integration.hook_ownership import (
            dependency_hook_source_marker,
            dependency_hook_sources,
            target_user_scope,
        )
        from apm_cli.integration.hook_source_markers import (
            lockfile_leaf_identities,
            resolve_hook_source_markers,
        )

        root = self.project_root
        json_path = root / config_rel
        path = os.path.abspath(json_path)
        target = next(t for t in self.targets if path in merged_config_paths(root, [t]))
        user_scope = target_user_scope(target)
        deps: dict[str, tuple[object, str]] = {}
        for locked in self.lockfile.get_package_dependencies():
            ref = locked.to_dependency_ref()
            deps[dependency_hook_source_marker(ref)] = (ref, ref.get_install_path(Path("m")).name)
        leaf_identities = lockfile_leaf_identities(self.lockfile)
        dep_sources: set[str] | None = None
        patterns: dict = {}

        def adopts(event: str, row: dict) -> bool:
            owner = row.get("_apm_source")
            if not isinstance(owner, str):
                return False
            if owner not in patterns:
                if owner in deps:
                    ref, name = deps[owner]
                    primary, legacy = resolve_hook_source_markers(
                        owner,
                        name,
                        root,
                        dependency_ref=ref,
                        lockfile=self.lockfile,
                        leaf_identities=leaf_identities,
                        user_scope=user_scope,
                    )
                else:
                    # A root-local owner is "_local" or "_local/<project name>".
                    name = owner.rpartition("/")[2]
                    root_local = owner == "_local" or owner.startswith("_local/")
                    nonlocal dep_sources
                    if root_local and dep_sources is None:
                        dep_sources = dependency_hook_sources(root)
                    primary, legacy = resolve_hook_source_markers(
                        owner,
                        name,
                        root,
                        root_local=root_local,
                        dependency_sources=dep_sources,
                    )
                markers = frozenset({primary, *legacy})
                patterns[owner] = adoption_pattern(
                    json_path, markers, self.tracked, name, target, root, user_scope
                )
            pattern = patterns[owner]
            return pattern is not None and runs_script(event, row, pattern)

        return adopts


def _hook_rows(events, event: str) -> list[dict]:
    """The entries of *event*, ignoring malformed shapes."""
    entries = events.get(event) if isinstance(events, dict) else None
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _satisfied_rows(event: str, recorded: list, unmarked: list, rendered: list, adopts):
    """A test for one event's replayed rows, over content counted once: whether an
    identical entry no record claims stands in for the row."""
    from apm_cli.integration.hook_merge_keeps import _body
    from apm_cli.integration.hook_ownership import _content_key

    known = {json.dumps(row, sort_keys=True) for row in recorded}
    spare = Counter(map(_content_key, unmarked))
    spare.subtract(Counter(map(_content_key, recorded)))
    written = {_body(entry) for entry in rendered}  # adoption is byte-exact
    exact = {_content_key(entry) for entry in unmarked if _body(entry) in written}

    def satisfied(row: dict) -> bool:
        key = _content_key(row)
        if spare[key] <= 0 or json.dumps(row, sort_keys=True) in known:
            return False
        return not (key in exact and adopts(event, row))

    return satisfied


def own_hook_entries_remain(project_root: Path, rel: str, spec, targets) -> bool:
    """Whether this scope still owns entries in a merged hook config replay leaves empty.

    Unreadable or non-hook JSON is user-owned (#3924); entries the other scope
    sharing the config owns are not this scope's (#5658).
    """
    from apm_cli.integration.hook_ownership import project_apm_owned_hook_entries
    from apm_cli.utils.normalization import _normalize

    sidecar = project_root / spec[0]
    try:
        raw = _normalize(sidecar.read_bytes()) if sidecar.is_file() else b"{}"
        (rows,) = own_scope((raw,), targets, spec[0], project_root)
        own = project_apm_owned_hook_entries(
            _normalize((project_root / rel).read_bytes()), rows, spec[1]
        )
    except (OSError, ValueError, TypeError):
        return False
    return own != b"{}"


def _owned_rows(raw: bytes) -> dict[str, list[str]]:
    """Each event's owned entries as canonical JSON, in order (audit compares order too).

    The sidecar records rows in the config's order after ``canonical_hook_order``,
    so a reordered managed entry is an edit for frozen install as for audit.
    """
    parsed = json.loads(raw)
    return {
        event: [json.dumps(entry, sort_keys=True) for entry in rows]
        for event, rows in parsed.items()
        if isinstance(rows, list) and rows
    }


def _unmatched_markers(recorded: dict, live: dict) -> list[str]:
    """The ``_apm_source`` markers of recorded entries the live config no longer holds."""
    from collections import Counter

    markers: set[str] = set()
    for event, rows in recorded.items():
        for row in (Counter(rows) - Counter(live.get(event, []))).elements():
            marker = json.loads(row).get("_apm_source")
            if isinstance(marker, str):
                markers.add(marker)
    return sorted(markers)


def owned_hook_entry_drift(deploy_root: Path, targets) -> list[tuple[str, list[str]]]:
    """Merged hook configs where an entry this scope recorded is edited or gone (#5688).

    The ownership sidecar records each APM-written entry; an entry the user
    edited no longer matches its row. The other sharing scope's entries are
    filtered from both sides (#5658), so each scope judges only its own.
    Returns each such config with the markers of its unmatched recorded entries.
    """
    from apm_cli.install.manifest_reconcile import merge_hook_config_projection_specs
    from apm_cli.integration.hook_ownership import (
        canonicalize_hook_sidecar,
        project_apm_owned_hook_entries,
    )
    from apm_cli.utils.normalization import _normalize

    edited: list[tuple[str, list[str]]] = []
    for rel, (sidecar_rel, key) in sorted(merge_hook_config_projection_specs(targets).items()):
        sidecar, config = deploy_root / sidecar_rel, deploy_root / rel
        if not sidecar.is_file():
            continue
        try:
            # This scope's rows only, before the duplicate check (#5658).
            raw = canonicalize_hook_sidecar(_normalize(sidecar.read_bytes()))
            (rows,) = own_scope((raw,), targets, sidecar_rel, deploy_root)
            live = _normalize(config.read_bytes()) if config.is_file() else None
            present = project_apm_owned_hook_entries(live, rows, key) if live else b"{}"
            recorded, live_rows = _owned_rows(rows), _owned_rows(present)
            if recorded != live_rows:
                edited.append((rel, _unmatched_markers(recorded, live_rows)))
        except (OSError, ValueError, TypeError):
            edited.append((rel, []))
    return edited


def _assert_scratch_bound(project_root: Path, scratch_root: Path) -> None:
    """Defense-in-depth: a scratch dir must NOT live inside the project tree.

    Prevents the replay engine from accidentally writing into the live
    project (which would defeat the read-only contract).
    """
    project_root = project_root.resolve()
    scratch_root = scratch_root.resolve()
    try:
        scratch_root.relative_to(project_root)
    except ValueError:
        return
    raise RuntimeError(
        f"drift scratch dir {scratch_root!s} is inside project tree "
        f"{project_root!s}; refusing to proceed"
    )


def replay_rank_inputs(config):
    """``(attributing, declared, recorded)`` for one replay, all from the lock it replays.

    ``config.lockfile_path`` is the lock ``run_replay`` checks ownership against and
    renders from (a frozen or re-anchored lock, not always the one beside the
    manifest), so the tie rank and the recorded winners come from it too (#6662).
    """
    from apm_cli.core.scope import manifest_root
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.skill_winners import project_declaration_order

    recorded = LockFile.read(config.lockfile_path)
    root = manifest_root(config.project_root, user_scope=config.user_scope)
    return config.on_package is not None, project_declaration_order(root, recorded), recorded


def replay_skill_winners(
    prepared,
    converged_targets,
    attributing: bool = False,
    skill_integrator=None,
    declared=None,
    *,
    config=None,
):
    """The one same-name skill decision for a replay, before its first scratch write (#5832).

    *prepared* are ``(lock_dep, install_path, package_info, selection)`` for every package
    the replay deploys or serves; the root's own entry takes no part. Each claims the skill names it would deploy
    with the targets its recorded layout selects, at its locked depth, and
    ``select_skill_winners`` decides once, as install does. A replay *config* supplies
    the attribution mode and the manifest's declaration order (#6300).
    """
    recorded = None
    if config is not None:
        attributing, declared, recorded = replay_rank_inputs(config)
    if skill_integrator is not None:
        skill_integrator.skill_source_memo = {}  # this replay's listings only, never a prior one
    if attributing:
        # A per-package attribution (an uninstall re-anchor) needs every provider's
        # own render; its caller picks the writer with the selector itself.
        from apm_cli.install.skill_winners import NO_COLLISIONS

        return NO_COLLISIONS
    from apm_cli.install.audit_target_roots import replay_targets
    from apm_cli.install.package_resolution import effective_dependency_selection
    from apm_cli.install.skill_winners import (
        SkillClaim,
        decided_skill_sources,
        effective_skill_names,
        honor_recorded_winners,
        node_id,
        select_skill_winners,
        skill_target_names,
    )
    from apm_cli.install.target_filter import resolve_effective_package_targets
    from apm_cli.native_plugins.scopes import record_harnesses

    claims = []
    for lock_dep, _install_path, package_info, selection in prepared:
        if not lock_dep.depth:
            continue  # the root's own skills deploy outside the selector, as install does
        dependency_ref = getattr(package_info, "dependency_ref", None)
        # The targets the replay deploys this package to, narrowed as its deploy is.
        targets = resolve_effective_package_targets(
            replay_targets(converged_targets, recorded_paths=lock_dep.deployed_files),
            effective_dependency_selection(dependency_ref).target_subset,
            package_info,
            None,
            lock_dep.get_unique_key(),
        ).targets
        record = lock_dep.native_plugin
        native = (
            frozenset()
            if record is None
            else record_harnesses(lock_dep.package_type, record.marketplace_path)
        )
        target_names = skill_target_names(targets, native)
        if not target_names:
            continue  # deploys no skill this replay, so shadows nothing
        claims.append(
            SkillClaim(
                dep_key=lock_dep.get_unique_key(),
                depth=lock_dep.depth,
                node_id=node_id(dependency_ref),
                order=(declared or {}).get(lock_dep.get_unique_key(), SkillClaim.order),
                names=effective_skill_names(
                    package_info,
                    selected=selection.skill_subset,
                    skill_pairing=selection.skill_pairing,
                    target_names=target_names,
                    source_selection=(
                        decided_skill_sources(
                            skill_integrator, package_info, selection.skill_subset
                        )
                        if skill_integrator is not None
                        else None
                    ),
                ),
            )
        )
    winners = select_skill_winners(claims)
    # A replay reproduces what the lock records: it keeps each tied skill's recorded owner.
    return winners if recorded is None else honor_recorded_winners(winners, recorded)


def without_personal(project_root: Path, files: dict) -> dict:
    """*files* without this clone's personal ones (#5955 (c)): receipt-proven and kept out
    of git by APM's exclude block, so personal, never unrecorded or a conflict."""
    from apm_cli.install.overlay_state import excluded_personal_files

    personal = excluded_personal_files(project_root) if files else frozenset()
    return {rel: path for rel, path in files.items() if rel not in personal} if personal else files


def _bin_rows(lock_dep) -> dict[str, set[str]]:
    """``{skill folder: its recorded bin/ rows}`` at the layout ``--trust-bin`` writes.

    A row ``<folder>/bin/<path>`` counts only beside that folder's own
    ``SKILL.md`` row (or the folder's row): a skill folder named ``bin`` or a
    ``bin`` folder nested deeper is no deployed top-level ``bin/``.
    """
    recorded = {
        str(path).replace("\\", "/").rstrip("/")
        for path in (*lock_dep.deployed_files, *(lock_dep.deployed_file_hashes or {}))
    }
    rows: dict[str, set[str]] = {}
    for path in recorded:
        folder, marker, rest = path.partition("/bin/")
        parts = PurePosixPath(path).parts
        if (
            not marker
            or not rest
            or PurePosixPath(path).is_absolute()
            or PureWindowsPath(path).anchor
            or ".." in parts
        ):
            continue  # only a plain relative row names a deployed skill folder
        if folder in recorded or f"{folder}/SKILL.md" in recorded:
            rows.setdefault(folder, set()).add(path)
    return rows


class ReplayBinPosture:
    """The audit replay's per-file ``bin/`` posture, read from each lock row (#7286).

    An install deploys a package's top-level ``bin/`` into its skill folder
    only when its run trusts it (``--trust-bin``), and the lock records each
    file. The replay renders exactly the recorded files the locked package
    source ships at that path, so they are compared with the source rather
    than reported as orphaned; nothing else under that ``bin/`` is rendered,
    and a live file there that no row records is drift
    (:func:`unrecorded_bin_findings`). Cost: one pass over each row's
    recorded paths; only for a row recording ``bin/`` files, one listing of
    the package's top-level ``bin/`` and of each scratch ``bin/`` it renders.
    """

    def __init__(self, scratch_root: Path) -> None:
        self._scratch = scratch_root
        self._rows: dict[str, set[str]] = {}

    def trust(self, lock_dep, install_path: Path) -> bool | None:
        """``True`` when the row records a file the package's top-level bin/ ships."""
        self._rows = {}
        if getattr(lock_dep, "local_path", None) == ".":
            return None  # the project's own content is always trusted
        source = Path(install_path) / "bin"
        rows = _bin_rows(lock_dep)
        if not rows or source.is_symlink() or not source.is_dir():
            return None
        shipped = {p.relative_to(source).as_posix() for p in source.rglob("*") if p.is_file()}
        self._rows = {
            folder: kept
            for folder, paths in rows.items()
            if (kept := {p for p in paths if p.partition("/bin/")[2] in shipped})
        }
        return True if self._rows else None

    def prune(self) -> None:
        """Remove from the scratch tree each rendered bin/ file no row records."""
        from apm_cli.utils.path_security import PathTraversalError, ensure_path_within

        for folder, paths in self._rows.items():
            rendered = self._scratch / folder / "bin"
            try:  # only ever inside the scratch tree the replay wrote
                ensure_path_within(rendered, self._scratch)
            except PathTraversalError:
                continue
            if rendered.is_symlink() or not rendered.is_dir():
                continue
            for path in sorted(rendered.rglob("*")):
                rel = f"{folder}/bin/{path.relative_to(rendered).as_posix()}"
                if path.is_file() and rel not in paths:
                    path.unlink()
        self._rows = {}


def unrecorded_bin_findings(project_root: Path, lockfile, findings) -> list:
    """Drift for each live file under a recorded skill ``bin/`` that no row records."""
    from apm_cli.install.drift import DriftFinding

    seen = {finding.path for finding in findings}
    found = []
    for key, dependency in (getattr(lockfile, "dependencies", None) or {}).items():
        if key == ".":
            continue
        for folder, paths in _bin_rows(dependency).items():
            live = Path(project_root) / folder / "bin"
            if live.is_symlink() or not live.is_dir():
                continue
            known = paths | seen
            for path in sorted(live.rglob("*")):
                rel = f"{folder}/bin/{path.relative_to(live).as_posix()}"
                if (path.is_file() or path.is_symlink()) and rel not in known:
                    found.append(DriftFinding(path=rel, kind="unrecorded", package=key))
    return sorted(found, key=lambda finding: (finding.path, finding.package))


def replay_exec_allow_map_type(config):
    """Return the allow-map class the replay builds for *config*.

    Cleanup evidence (``recorded_exec_authority``) renders the executables a
    lock row records as deployed even after a later deny, so the evidence gate
    can prove and remove the hooks APM wrote. Audit keeps the current gate (#3958).
    """
    from apm_cli.install.exec_gate import ReplayExecAllowMap

    if not getattr(config, "recorded_exec_authority", False):
        return ReplayExecAllowMap

    class RecordedExecAllowMap(ReplayExecAllowMap):
        def for_dependency(self, lock_dep, package_info=None):
            from apm_cli.security.executables import (
                AUTHORIZED_REPLAY,
                TRUST_DEPLOYED,
                authorized_exec_map,
            )

            if getattr(lock_dep, "exec_status", None) in (None, TRUST_DEPLOYED):
                return authorized_exec_map(AUTHORIZED_REPLAY)
            return super().for_dependency(lock_dep, package_info)

    return RecordedExecAllowMap
