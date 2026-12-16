"""Replay a verified unchanged local plugin's deploy instead of re-planning it (#5838 8b).

A local skills-only plugin whose image resolve sealed this run (source digest,
image bytes and in-memory synthesis verified) deployed exactly its sealed skill
members last time when every deployed file still holds the sealed bytes. Such a
package skips link-resolver discovery and skill planning: its deployed path set
is derived from the seal by the planner's own mapping
(:func:`skill_preflight.skill_destinations`) under the CURRENT run's targets,
and must equal the lock row's set exactly. The lock only says where to look,
never what is correct: each deployed file is read and must hash to the sealed
member digest, so a rendered (link-rewritten) member, a user edit or a missing
file sends that package down the full integrate.

The scanner judges every replayed package (any finding takes the full path, which
reports it as today), and a policy in effect disables replay for the run.
"""

from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class PluginReplay:
    """One package whose deploy is proven current: what integrate records for it."""

    dep_key: str
    targets: frozenset[str]
    current_values: frozenset[str]
    skill_values: frozenset[str]
    skill_dirs: frozenset[str]
    complete: bool
    verified_hashes: tuple[tuple[str, str], ...] = ()
    plan: Any = field(default=None, compare=False)


def replay_allowed(ctx: Any) -> bool:
    """Whether this run may replay at all (P4: no policy in effect)."""
    from apm_cli.core.invocation_memo import invocation_active

    fetch = getattr(ctx, "policy_fetch", None)
    return bool(
        invocation_active()
        and ctx.targets
        and ctx.existing_lockfile is not None
        and getattr(ctx, "sealed_local_plugins", None)
        and not getattr(ctx, "dry_run", False)
        and not getattr(ctx, "force", False)
        and not getattr(ctx, "policy_enforcement_active", False)
        and getattr(fetch, "policy", None) is None
        and not getattr(ctx, "skill_subset_from_cli", False)
        and not getattr(ctx, "skill_subset", None)
    )


def select_replays(ctx: Any, materialized: list) -> dict[str, PluginReplay]:
    """The packages of *materialized* whose deploy replays, keyed by dependency key."""
    if not replay_allowed(ctx):
        return {}
    from apm_cli.install.service import InstallService

    if InstallService.frozen_disposition(ctx).replay:
        return {}
    replays: dict[str, PluginReplay] = {}
    for source, materialization in materialized:
        replay = _replay_for(ctx, source, materialization)
        if replay is not None:
            replays[materialization.dep_key] = replay
    return _drop_claimed(ctx, materialized, replays)


def _replay_for(ctx: Any, source: Any, materialization: Any) -> PluginReplay | None:
    from apm_cli.native_plugins.scopes import carried_native_row

    dep_key = materialization.dep_key
    seal = ctx.sealed_local_plugins.get(dep_key)
    package_info = materialization.package_info
    row = ctx.existing_lockfile.get_dependency(dep_key)
    if seal is None or package_info is None or row is None or not row.deployed_files:
        return None
    image = Path(package_info.install_path)
    if not _still_sealed(image, seal):
        return None
    dep_ref = source.dep_ref
    from apm_cli.install.empty_team import native_run_targets

    target_names = native_run_targets(ctx, (target.name for target in ctx.targets))
    if carried_native_row(ctx.existing_lockfile, dep_key, dep_ref.target_subset, target_names):
        return None
    plan = _plan(ctx, source, materialization)
    if plan is None:
        return None
    try:
        return _proven_replay(ctx, dep_key, image, seal, row, plan, package_info)
    except (OSError, ValueError):  # a refused or unmappable path takes the full path
        return None


def _still_sealed(image: Path, seal: Any) -> bool:
    from apm_cli.utils import sealed_files

    member = next(iter(sorted(seal.members)), None)
    return member is not None and sealed_files.member_digest(image / member) is not None


def _plan(ctx: Any, source: Any, materialization: Any) -> Any:
    """The current run's deployment plan for the package, or None if it is not plain skills."""
    from apm_cli.agent_plugins.errors import (
        AgentPluginDeploymentBoundaryError,
        AgentPluginTargetExcludedError,
    )
    from apm_cli.copilot_plugins.capability import admits_native_plugin
    from apm_cli.install.package_resolution import effective_dependency_selection
    from apm_cli.install.services import enforce_agent_plugin_deployment_boundary
    from apm_cli.install.template import dependency_deployment_plan
    from apm_cli.security.gate import BLOCK_POLICY

    package_info = materialization.package_info
    try:
        enforce_agent_plugin_deployment_boundary(package_info)
    except (AgentPluginTargetExcludedError, AgentPluginDeploymentBoundaryError):
        return None
    if admits_native_plugin(package_info):
        return None
    selection = effective_dependency_selection(
        source.dep_ref, ctx, package_root=package_info.install_path
    )
    if selection.skill_subset or selection.skill_pairing or selection.target_subset:
        return None
    plan = dependency_deployment_plan(ctx, source, materialization)
    if (
        plan.source_plan is None
        or plan.claude_native is not None
        or plan.codex_native is not None
        or plan.target_selection.excluded_targets
        or not plan.projection_targets
        or not all(target.supports("skills") for target in plan.projection_targets)
    ):
        return None
    # RP5: the scanner judges the sealed bytes; any finding is reported by the full path.
    if plan.source_plan.scan_security(policy=BLOCK_POLICY, force=False).has_findings:
        return None
    return plan


def _proven_replay(
    ctx: Any, dep_key: str, image: Path, seal: Any, row: Any, plan: Any, package_info: Any
) -> PluginReplay | None:
    from apm_cli.install.deployed_paths import deployed_path_entry
    from apm_cli.integration.skill_preflight import skill_destinations
    from apm_cli.utils.realpath import resolve_path

    project_root = Path(ctx.project_root)
    targets = list(plan.target_selection.targets)
    root = resolve_path(image)
    expected: dict[str, tuple[Path, Path, str]] = {}  # entry -> (dest, skills root, digest)
    skill_dirs: set[str] = set()
    for target in plan.projection_targets:
        skills, files = skill_destinations(
            package_info, target, project_root, plan.source_plan, plan.projection_targets
        )
        if not skills or not files:
            return None
        skill_dirs.update(
            deployed_path_entry(dest, project_root, targets) for dest in skills.values()
        )
        for source_file, destination in files.items():
            skill_dir = next(d for s, d in skills.items() if source_file.is_relative_to(s))
            digest = seal.members.get(source_file.relative_to(root).as_posix())
            if digest is None:
                return None  # CG3: an unmappable member never replays partly
            entry = deployed_path_entry(destination, project_root, targets)
            expected[entry] = (destination, skill_dir.parent, digest)
    # RP2: the seal-derived set equals the lock's set exactly; the lock never adds a path.
    if set(row.deployed_files) != set(expected) | skill_dirs:
        return None
    # RP1/P7: every deployed file holds the sealed bytes (a rendered member never does).
    recorded: dict[str, str] = {}
    for entry, (path, scope, digest) in expected.items():
        lock_hash = _holds(path, scope, digest)
        if lock_hash is None:
            return None
        recorded[entry] = lock_hash
    return PluginReplay(
        dep_key=dep_key,
        targets=frozenset(target.name for target in plan.projection_targets),
        current_values=frozenset(expected) | frozenset(skill_dirs),
        skill_values=frozenset(expected),
        skill_dirs=frozenset(skill_dirs),
        complete=plan.source_plan.skill_discovery_complete is True,
        verified_hashes=tuple(sorted(recorded.items())),
        plan=plan,
    )


def _holds(path: Path, skills_root: Path, digest: str) -> str | None:
    """The lock hash of *path* if it is a regular file, unlinked below *skills_root*,
    whose raw bytes hash to the sealed *digest*; else None.

    Both digests come from one read: the raw sha256 the seal binds and the
    line-ending-normalized one :func:`compute_file_hash` records (apm#1952).
    """
    from apm_cli.integration.skill_layout import linked_below
    from apm_cli.utils.content_hash import content_hash_of_bytes

    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or linked_below(skills_root, path):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as handle:
        data = handle.read()
    if hashlib.sha256(data).hexdigest() != digest:
        return None
    return content_hash_of_bytes(data)


def _drop_claimed(
    ctx: Any, materialized: list, replays: dict[str, PluginReplay]
) -> dict[str, PluginReplay]:
    """P5: a skill directory another package of this run also deploys is never replayed."""
    if not replays:
        return replays
    contested: set[str] = set()
    for _source, materialization in materialized:
        if materialization.dep_key in replays or materialization.package_info is None:
            continue
        contested |= _claimed_skill_dirs(ctx, materialization.package_info)
    seen: dict[str, str] = {}
    for key, replay in replays.items():
        for entry in replay.skill_dirs:
            if entry in seen:
                contested.add(entry)
            seen.setdefault(entry, key)
    return {key: replay for key, replay in replays.items() if not (replay.skill_dirs & contested)}


def _claimed_skill_dirs(ctx: Any, package_info: Any) -> set[str]:
    """Skill directories *package_info* deploys this run, by name (no file walk)."""
    from apm_cli.install.deployed_paths import deployed_path_entry
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.integration.skill_preflight import selected_skill_sources

    selection = selected_skill_sources(package_info)
    if selection.route not in ("bundle", "subskills"):
        return set()
    project_root = Path(ctx.project_root)
    entries: set[str] = set()
    for target in ctx.targets:
        if not target.supports("skills"):
            continue
        if selection.route == "bundle":
            skills_root = project_root / target.skills_rel_root
        else:
            skills_root = SkillIntegrator._target_skills_root(target, project_root)
        for source in selection.children.values():
            destination = skills_root / promoted_skill_name(source.name)
            entries.add(deployed_path_entry(destination, project_root, list(ctx.targets)))
    return entries


def split_replays(ctx: Any, materialized: list) -> tuple[dict[str, PluginReplay], list]:
    """``(replays, the rest)``: only the rest is planned by skill preflight."""
    replays = select_replays(ctx, materialized)
    if not replays:
        return replays, materialized
    return replays, [pair for pair in materialized if pair[1].dep_key not in replays]


def gate_plans(deployment_plans: dict, replays: dict[str, PluginReplay]) -> dict:
    """Every package's plan for the commit gate: a replayed claim stays visible to it."""
    return {**deployment_plans, **{key: replay.plan for key, replay in replays.items()}}


def record_replay(
    ctx: Any, materialization: Any, replay: PluginReplay | None, terminal: dict | None
) -> dict | None:
    """Record a replayed package as a converged full integrate would; else *terminal*."""
    if replay is None:
        return terminal
    from apm_cli.core.deployment_state import CompletedReintegration
    from apm_cli.install.diff_apply import capture_body
    from apm_cli.install.outcome import package_install_count

    deltas = materialization.deltas
    for key in (
        "prompts",
        "agents",
        "skills",
        "sub_skills",
        "instructions",
        "commands",
        "hooks",
        "canvases",
        "links_resolved",
    ):
        deltas[key] = 0
    deltas["installed"] = package_install_count(
        {"files_changed": 0}, fetched=bool(deltas.get("installed"))
    )
    dep_key = replay.dep_key
    ctx.package_deployed_files[dep_key] = sorted(replay.current_values)
    if dep_key in ctx.package_verified_hashes:
        raise RuntimeError(f"{dep_key} was replayed twice in one run")
    ctx.package_verified_hashes[dep_key] = replay.verified_hashes  # N1: never re-read
    if replay.complete:
        ctx.package_completed_reintegrations[dep_key] = CompletedReintegration(
            owner=dep_key,
            targets=replay.targets,
            current_values=replay.current_values,
            skill_values=replay.skill_values,
        )
    logger = capture_body(ctx.logger, dep_key)
    if logger:
        logger.tree_item("  |-- (files unchanged)")
    return deltas
