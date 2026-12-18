"""Scratch-tree helpers for the audit replay in :mod:`apm_cli.install.drift`.

Clearing a scratch path, building the replay's integrator set, walking the
governed roots, and telling a gate-retired hook owner from a local edit (RA-028).
``drift`` re-exports them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from shutil import copytree, rmtree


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


def compare_replay_files(
    scratch_files,
    project_files,
    claims,
    scratch_root,
    project_root,
    targets,
    tracked_files,
    merge_config_specs,
    merge_sidecar_paths,
):
    """Compare files produced by replay against their live ownership and bytes."""
    from apm_cli.install.drift import DriftFinding
    from apm_cli.install.drift_render import _inline_diff_for
    from apm_cli.utils.normalization import _normalize

    tracked = claims.tracked
    findings: list[DriftFinding] = []
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.utils.diagnostics import DiagnosticCollector

    collision_diagnostics = DiagnosticCollector()
    managed = set(tracked)
    skill_roots = [
        target.skills_deploy_path(project_root) for target in targets if target.supports("skills")
    ]

    for rel, scratch_path in sorted(scratch_files.items()):
        project_path = project_files.get(rel)
        if project_path is None:
            # A case-only variant occupies the destination on a
            # case-insensitive filesystem: install skipped it as user-authored.
            if claims.unclaimed(rel) and (project_root / rel).is_file():
                findings.append(DriftFinding(path=rel, kind="unmanaged-conflict", package=""))
                continue
            if tracked_files is not None and rel not in tracked_files:
                continue
            findings.append(
                DriftFinding(
                    path=rel,
                    kind="unintegrated",
                    package=tracked.get(rel, ""),
                )
            )
            continue
        unmanaged_skill = any(project_path.is_relative_to(root) for root in skill_roots) and (
            BaseIntegrator.check_collision(
                project_path, rel, managed, False, diagnostics=collision_diagnostics
            )
        )
        unmanaged = unmanaged_skill or claims.unclaimed(rel)
        try:
            s_bytes = _normalize(scratch_path.read_bytes())
            p_bytes = _normalize(project_path.read_bytes())
            if projection_spec := merge_config_specs.get(rel):
                from apm_cli.integration.hook_ownership import project_apm_owned_hook_entries

                sidecar_rel, key = projection_spec
                # This scope's rows only, before the duplicate check (#5658).
                rows = [
                    _normalize((r / sidecar_rel).read_bytes()) for r in (scratch_root, project_root)
                ]
                rows = own_scope(tuple(rows), targets, sidecar_rel, project_root)
                s_bytes = project_apm_owned_hook_entries(s_bytes, rows[0], key)
                p_bytes = project_apm_owned_hook_entries(p_bytes, rows[1], key)
            elif rel in merge_sidecar_paths:
                from apm_cli.integration.hook_ownership import canonicalize_hook_sidecar

                s_bytes = canonicalize_hook_sidecar(s_bytes)
                p_bytes = canonicalize_hook_sidecar(p_bytes)
                s_bytes, p_bytes = own_scope((s_bytes, p_bytes), targets, rel, project_root)
        except (OSError, ValueError) as exc:
            findings.append(
                DriftFinding(
                    path=rel,
                    kind="unmanaged-conflict" if unmanaged else "modified",
                    package=tracked.get(rel, ""),
                    inline_diff=f"(read error: {exc})",
                )
            )
            continue
        if s_bytes != p_bytes or (
            unmanaged_skill
            and not BaseIntegrator.is_content_identical_to_source(project_path, scratch_path)
        ):
            findings.append(
                DriftFinding(
                    path=rel,
                    kind="unmanaged-conflict" if unmanaged else "modified",
                    package=tracked.get(rel, ""),
                    inline_diff=_inline_diff_for(scratch_path, project_path),
                    owned_entries_only=not unmanaged
                    and (projection_spec is not None or rel in merge_sidecar_paths)
                    and _only_retired_sources_differ(s_bytes, p_bytes),
                )
            )
        elif claims.unclaimed(rel):
            # Content agrees, so nothing else in the audit will ever look at
            # this file again: no manifest entry means no hash baseline and no
            # Unicode scan. Reported only in the content-clean case -- when the
            # bytes differ, a content or ownership finding already reports
            # the failure with its appropriate remedy.
            findings.append(DriftFinding(path=rel, kind="unrecorded", package=""))
    return findings


def start_replay_memory_trace(verbose: bool) -> bool:
    """Start optional replay profiling without interfering with verification."""
    if verbose:
        import tracemalloc

        try:
            tracemalloc.start()
        except RuntimeError:
            return False
        return True
    return False


def finish_replay_memory_trace(snapshot_started: bool) -> None:
    import tracemalloc

    import click

    from apm_cli.utils.console import STATUS_SYMBOLS

    if snapshot_started:
        try:
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            click.echo(
                f"{STATUS_SYMBOLS['info']} drift replay peak memory: {peak / (1024 * 1024):.2f} MB",
                err=True,
            )
        except RuntimeError:
            pass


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
