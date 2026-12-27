"""Register a local plugin bundle's hooks through the canonical hook integrator.

A plugin bundle ships its hooks as plugin-native ``hooks.json`` plus
``hooks/`` resources. Copying them as files would leave them unregistered,
so this module stages the verified bundle bytes, interprets them with the
same Claude-plugin normalization a source install uses, and hands the
resulting package view to :meth:`HookIntegrator.integrate_hooks_for_target`.
It never writes hook configuration itself (#3700).
"""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any

from ..utils.path_security import ensure_path_within, validate_path_segments
from .local_bundle_paths import is_plugin_hook_path
from .local_bundle_relocated_preview import (
    relocated_record,
    relocated_stand_ins,
    seed_hook_file,
    seed_stand_ins,
    stand_in_claims,
)


@dataclass
class BundleHookResult:
    """Files the hook integrator deployed for one local bundle."""

    scripts: list[str] = field(default_factory=list)
    script_hashes: dict[str, str] = field(default_factory=dict)
    # Scripts actually written this run, never adopted identical files (#4223).
    written: list[str] = field(default_factory=list)
    hook_files: int = 0
    # Display only. Configs and sidecars never become deployed script claims.
    integrated_paths: list[str] = field(default_factory=list)
    state_paths: list[str] = field(default_factory=list)
    skipped: int = 0
    # Hook configs and ownership sidecars the run writes beside the scripts; a
    # dry run lists them (#4956).
    configs: list[str] = field(default_factory=list)
    # The configs among them whose ownership verifies once written (#5277).
    verified_configs: list[str] = field(default_factory=list)
    # Bundle-relative hook source files actually deployed/adopted per target (#7596).
    source_files: dict[str, frozenset[str]] = field(default_factory=dict)

    def record_hooks(self, target: Any, outcome: Any, sidecar: str | None) -> None:
        """Report fresh integrations and sidecar-only changes like a package install."""
        from .deployed_paths import hook_state_paths, hooks_config_path, written_paths

        self.hook_files += outcome.files_integrated
        if outcome.files_integrated:
            config = hooks_config_path(target) or f"{target.root_dir}/hooks/"
            self.integrated_paths.extend(written_paths("hooks", config, outcome))
        else:
            self.state_paths.extend(hook_state_paths("hooks", target, outcome))
        if sidecar:
            paths = self.integrated_paths if outcome.files_integrated else self.state_paths
            paths.append(sidecar)


@dataclass(frozen=True)
class HookRun:
    """How one bundle hook registration runs.

    *deployed* are the bundle files the install deploys before its hooks
    (#5488): a dry run previews the target roots they create.
    """

    force: bool = False
    dry_run: bool = False
    deployed: Sequence[str] = ()
    personal_targets: Sequence[str] = ()


def integrate_local_bundle_hooks(
    bundle_info: Any,
    pack_files: dict[str, str],
    project_root: Path,
    *,
    targets: Any,
    slug: str,
    allow_executables: Any,
    approval_key: str | None,
    run: HookRun,
    scope: Any,
    diagnostics: Any = None,
    logger: Any = None,
) -> BundleHookResult:
    """Register the bundle's plugin hooks for every hook-capable target.

    *allow_executables* is the trust map: it approves, leaves pending or
    denies this exact bundle's hooks, and a reinstall shipping no hooks
    retires earlier hooks it no longer admits as a revocation (#5667).
    """
    force, dry_run = run.force, run.dry_run
    hooks_approved = bundle_hooks_approval(allow_executables, approval_key)
    from .local_bundle_paths import bundle_pack_files, bundle_slug_validation_error

    result = BundleHookResult()
    hook_paths = sorted(rel for rel in pack_files if is_plugin_hook_path(rel))
    from .overlay_withhold import active_personal_bundle_targets, filter_personal_merge_hook_targets

    # A reinstall whose hooks will not register retires the earlier version's.
    retire = not dry_run and bundle_slug_validation_error(slug) is None
    personal = tuple(run.personal_targets) or active_personal_bundle_targets()
    warn_withheld = (
        (lambda msg: _warn(msg, slug, diagnostics, logger))
        if hook_paths and (diagnostics is not None or logger is not None)
        else None
    )
    allowed_targets = (
        filter_personal_merge_hook_targets(targets, personal, warn=warn_withheld)
        if personal
        else list(targets)
    )
    if not hook_paths:
        if retire and allowed_targets:
            _retire_bundle_hooks(
                project_root,
                allowed_targets,
                slug,
                scope=scope,
                diagnostics=diagnostics,
                logger=logger,
                revoked=_withdrawn(project_root, allowed_targets, slug, scope, allow_executables),
            )
        return result
    hook_targets = [target for target in allowed_targets if target.supports("hooks")]
    if not hook_targets:
        return result
    if not hooks_approved:
        result.skipped = len(hook_paths)
        retired = retire and _retire_bundle_hooks(
            project_root,
            allowed_targets,
            slug,
            scope=scope,
            diagnostics=diagnostics,
            logger=logger,
            revoked=True,
        )
        from ..core.scope import InstallScope
        from ..security.executables import local_bundle_approval_hint

        lead = (
            f"Retired hooks from local bundle '{slug}'"
            if retired
            else f"Skipped {len(hook_paths)} bundle hook file(s) from {slug}"
        )
        user_scope = scope == InstallScope.USER
        if hooks_approved is None:
            from .local_bundle_handler import bundle_denied_hint

            reason = bundle_denied_hint(
                str(approval_key),
                "hooks",
                user_scope=user_scope,
                allow_executables=allow_executables,
            )
        else:
            reason = (
                "hooks are executable and not approved for this exact bundle content. "
                + local_bundle_approval_hint(str(approval_key), "hooks", user_scope=user_scope)
            )
        _warn(f"{lead}: {reason}", slug, diagnostics, logger)
        return result

    verified_files = bundle_pack_files(bundle_info)
    if not verified_files:
        result.skipped = len(hook_paths)
        if retire:
            _retire_bundle_hooks(
                project_root,
                allowed_targets,
                slug,
                scope=scope,
                diagnostics=diagnostics,
                logger=logger,
                revoked=True,
            )
        _warn(
            f"Skipped {len(hook_paths)} bundle hook file(s) from {slug}: the bundle has "
            "no integrity manifest. Repack it with 'apm pack' to register its hooks.",
            slug,
            diagnostics,
            logger,
        )
        return result

    if slug_error := bundle_slug_validation_error(slug):
        result.skipped = len(hook_paths)
        _warn(
            f"Skipped bundle hooks for unsafe slug {slug!r}: {slug_error}",
            slug,
            diagnostics,
            logger,
        )
        return result
    if dry_run:
        if logger is not None:
            logger.verbose_detail(f"[dry-run] would register hooks from {len(hook_paths)} file(s)")
        _preview_hook_claims(
            result,
            project_root,
            bundle_info,
            verified_files,
            hook_targets,
            slug,
            approval_key,
            scope,
            force=force,
            materialized=created_roots(run.deployed, project_root)
            | _selected_roots(allowed_targets, project_root),
        )
        return result

    from ..core.scope import InstallScope
    from ..integration.hook_integrator import _HOOK_EVENT_MAP, HookIntegrator
    from ..utils.content_hash import compute_file_hash

    user_scope = scope == InstallScope.USER
    managed_files = _prior_bundle_claims(project_root, user_scope=user_scope)
    with tempfile.TemporaryDirectory(prefix="apm-bundle-hooks-") as tmp:
        package_info = _bundle_hook_package(bundle_info, verified_files, Path(tmp) / slug, slug)
        package_info.local_bundle_approval = approval_key
        integrator = HookIntegrator()
        # Only here may a hook file a refused earlier install left be adopted (#7229).
        integrator.relocated_hook_roots = tuple(
            Path(target.root_dir)
            for target in hook_targets
            if user_scope and target.name == "copilot" and Path(target.root_dir).is_absolute()
        )
        # Refuse hooks no target can render before retiring the installed ones (#5551).
        selection = integrator.select_deployable_hook_sources(
            package_info.install_path, tuple(target.name for target in hook_targets)
        )
        selection.require_deployable(package_info, _HOOK_EVENT_MAP)
        # Entries recorded under an earlier key are replaced, never kept beside.
        from ..integration.hook_ownership import local_bundle_hook_source_marker
        from .local_bundle_hook_trust import retire_merged_bundle_entries
        from .local_bundle_paths import deployed_hook_source_paths

        keep = _refused_claude_events(integrator, package_info, hook_targets)
        current = local_bundle_hook_source_marker(slug, approval_key)
        refused_all = _antigravity_refused_all(integrator, package_info, hook_targets)
        if refused_all:
            # Nothing would deploy: name each refusal and leave the earlier version to the
            # drop path below, which retires it or, for a kept edited script, holds it.
            _warn_antigravity_refusals(integrator, package_info, project_root)
        else:
            retire_merged_bundle_entries(project_root, allowed_targets, slug, current, keep=keep)
        registered = 0
        for target, outcome, sidecar in (
            ()
            if refused_all
            else _integrate_hook_targets(
                integrator,
                hook_targets,
                package_info,
                project_root,
                slug,
                approval_key,
                user_scope,
                force=force,
                managed_files=managed_files,
                diagnostics=diagnostics,
                scope=scope,
            )
        ):
            result.record_hooks(target, outcome, sidecar)
            registered += outcome.hooks_registered
            result.source_files[target.name] = deployed_hook_source_paths(
                selection.bundle_files.get(target.name, frozenset()),
                outcome.target_paths,
                stage_root=package_info.install_path,
                target_name=target.name,
                target_root=str(target.root_dir),
                slug=slug,
                project_root=project_root,
            )
            for target_path in outcome.target_paths:
                dest = Path(target_path)
                record = _record_path(dest, project_root, user_scope=user_scope)
                if record in result.script_hashes:
                    continue
                result.scripts.append(record)
                result.script_hashes[record] = compute_file_hash(dest)
        written = {
            _record_path(Path(path), project_root, user_scope=user_scope)
            for path in integrator.take_rendered_writes()
        }
        result.written = [record for record in result.scripts if record in written]
    if refused_all and not registered and not result.scripts:
        # Antigravity refused every entry (#5551 R63), the only target: retire what an
        # earlier version deployed, as when a bundle stops shipping hooks. A skip that
        # kept a user's file is never a refusal, so it never reaches here.
        _retire_bundle_hooks(
            project_root, allowed_targets, slug, scope=scope, diagnostics=diagnostics, logger=logger
        )
    if result.hook_files and logger is not None:
        logger.verbose_detail(f"Registered {result.hook_files} hook file(s) from bundle '{slug}'")
    return result


def decide_hook_folders(
    pack_files: Any, targets: Any, project_root: Path, slug: str, approved: bool
) -> None:
    """Decide where approved bundle hooks land before the bundle writes anything (#7229).

    A hook root an absolute variable relocated is judged up front
    (``decide_relocated_hook_folders``), so a refused root leaves every path as it was.
    """
    if not approved or not any(is_plugin_hook_path(rel) for rel in pack_files):
        return
    from ..integration.hook_bundle import decide_relocated_hook_folders

    for target in targets:
        if target.supports("hooks"):
            decide_relocated_hook_folders(target, project_root, slug)


def _warn_antigravity_refusals(integrator: Any, package_info: Any, project_root: Path) -> None:
    """Print the per-entry refusals an Antigravity merge would print (R63, #5577)."""
    from ..integration.hook_integrator import _HOOK_EVENT_MAP
    from ..integration.hook_native_formats import (
        _to_antigravity_hook_entries,
        representable_hooks,
    )

    event_map = _HOOK_EVENT_MAP.get("antigravity", {})
    name = integrator._get_package_name(package_info, project_root)
    sources = integrator.select_deployable_hook_sources(package_info.install_path, ("antigravity",))
    for path in sources.descriptors_for("antigravity"):
        document = integrator._parse_hook_json(path)
        hooks, _ = representable_hooks(document, "antigravity", event_map, (name, path))
        for event, entries in hooks.items():
            if isinstance(entries, list) and entries:
                _to_antigravity_hook_entries(
                    entries, event_map.get(event, event), (name, path.name)
                )


def _refused_claude_events(integrator: Any, package_info: Any, hook_targets: Any) -> set[str]:
    """Claude events this bundle's hooks name but Claude Code does not document (#5584).

    Their earlier entries are never retired because of the refusal.
    """
    if "claude" not in {target.name for target in hook_targets}:
        return set()
    from ..integration.hook_integrator import _HOOK_EVENT_MAP
    from ..integration.hook_native_formats import representable_hooks

    keep: set[str] = set()
    sources = integrator.select_deployable_hook_sources(package_info.install_path, ("claude",))
    for path in sources.descriptors_for("claude"):
        document = integrator._parse_hook_json(path)
        representable_hooks(document, "claude", _HOOK_EVENT_MAP.get("claude", {}), None, keep)
    return keep


def _antigravity_refused_all(integrator: Any, package_info: Any, hook_targets: Any) -> bool:
    """Whether Antigravity, the only hook target, refused every staged entry (R63)."""
    if [target.name for target in hook_targets] != ["antigravity"]:
        return False
    from ..integration.hook_integrator import _HOOK_EVENT_MAP
    from ..integration.hook_native_formats import antigravity_refuses_every_entry

    sources = integrator.select_deployable_hook_sources(package_info.install_path, ("antigravity",))
    documents = [
        integrator._parse_hook_json(path) for path in sources.descriptors_for("antigravity")
    ]
    return antigravity_refuses_every_entry(documents, _HOOK_EVENT_MAP.get("antigravity", {}))


def _integrate_hook_targets(
    integrator: Any,
    hook_targets: Any,
    package_info: Any,
    root: Path,
    slug: str,
    approval_key: str | None,
    user_scope: bool,
    **options: Any,
):
    """Register the bundle's hooks per target under *root*; the one integrator call site."""
    for target in hook_targets:
        outcome = integrator.integrate_hooks_for_target(
            target, package_info, root, user_scope=user_scope, **options
        )
        sidecar = _record_per_file_approval(
            target, root, slug, approval_key, outcome.target_paths, user_scope
        )
        yield target, outcome, sidecar


def _preview_hook_claims(
    result: BundleHookResult,
    project_root: Path,
    bundle_info: Any,
    verified_files: dict[str, str],
    hook_targets: Any,
    slug: str,
    approval_key: str | None,
    scope: Any,
    *,
    force: bool,
    materialized: frozenset[str] = frozenset(),
) -> None:
    """List what the hook install writes, by running it in a scratch project (#4956).

    The run keeps the caller's ``force`` and the project's prior bundle claims
    over a copy of the destinations it reads (hook scripts, merged configs,
    sidecars, ``apm.yml``), so a script the real run would skip is no claim and
    every file written is a script claim, a hook config or an ownership
    sidecar. A target root the bundle's own files create (*materialized*)
    exists in the scratch project too (#5488). The project and its lockfile
    are untouched. A user-scope install writes under HOME, which a scratch
    project cannot stand in for, so its hook configs are planned read-only and
    only its scripts come from the scratch run, under the roots that plan reaches.
    """
    from ..core.scope import InstallScope
    from ..integration.config_file_provenance import replay_render
    from ..integration.hook_integrator import HookIntegrator
    from ..utils.content_hash import compute_file_hash
    from ..utils.paths import portable_relpath

    # A user-scope install writes under HOME, which the scratch project only stands in
    # for when planning scripts (#6826 FfeD9); its configs are planned read-only.
    user = scope == InstallScope.USER
    planned = _planned_user_hook_configs(project_root, hook_targets, materialized) if user else None
    reached = None if planned is None else _scratch_roots(planned)
    # A relocated root outside HOME is planned through a stand-in (#7267).
    # Only a root the writer reaches (planned above) gets a stand-in.
    stand_ins = relocated_stand_ins(project_root, hook_targets, planned) if user else {}
    if reached is not None:
        hook_targets = [t for t in hook_targets if _target_root(t) in reached]
        hook_targets += [target for _root, target in stand_ins.values()]
        reached |= set(stand_ins)
        if not hook_targets:
            result.configs = planned
            return
    managed_files = _prior_bundle_claims(project_root, user_scope=user)
    # The scratch run judges stand-in paths; the live check below keeps the real claims.
    scratch_claims = stand_in_claims(managed_files, stand_ins)
    with tempfile.TemporaryDirectory(prefix="apm-bundle-hook-preview-") as tmp:
        scratch = Path(tmp) / "project"
        scratch.mkdir()
        # The destinations the writers read are seeded (regular files only), so the
        # writers' own adopt, collision and descriptor decisions run here as they will
        # in the install (#6927); a user-scope run seeds only roots inside HOME.
        for root in reached or ():  # reached roots (nested or linked) exist before seeding
            (scratch / root).mkdir(parents=True, exist_ok=True)
        in_home = [t for t in hook_targets if _target_root(t) not in stand_ins]
        spec_files = _seed_preview_destinations(
            project_root, scratch, in_home, materialized, through_links=user
        )
        seed_stand_ins(scratch, stand_ins, _is_seedable)
        seeded = _file_hashes(scratch)
        try:
            package_info = _bundle_hook_package(
                bundle_info, verified_files, Path(tmp) / "stage" / slug, slug
            )
        except ValueError:
            return  # the real install refuses the same bytes
        package_info.local_bundle_approval = approval_key
        from ..integration.hook_ownership import local_bundle_hook_source_marker
        from .local_bundle_hook_trust import retire_merged_bundle_entries

        integrator = HookIntegrator()
        selection = integrator.select_deployable_hook_sources(
            package_info.install_path, tuple(target.name for target in hook_targets)
        )
        scripts: set[str] = set()
        with replay_render():  # a preview records no receipts
            current = local_bundle_hook_source_marker(slug, approval_key)
            retire_merged_bundle_entries(scratch, hook_targets, slug, current)  # as the real run
            outcomes = list(
                _integrate_hook_targets(
                    integrator,
                    hook_targets,
                    package_info,
                    scratch,
                    slug,
                    approval_key,
                    False,
                    force=force,
                    managed_files=scratch_claims,
                    scope=scope,
                )
            )
        from .local_bundle_paths import deployed_hook_source_paths

        for target, preview, _ in outcomes:
            kept_paths: list[Path] = []
            for target_path in preview.target_paths:
                record = portable_relpath(Path(target_path), scratch)
                scripts.add(record)
                real = relocated_record(record, stand_ins)
                if reached is not None and not _under_roots(record, reached):
                    continue  # unreached under HOME
                live = project_root / real
                # The scratch decides at project scope, but an unreadable file was seeded
                # empty there, so the install's own verdict decides it, as under HOME.
                verdict = (
                    HookIntegrator.collision_verdict(live, real, managed_files, force)
                    if reached is not None or (live.is_file() and not os.access(live, os.R_OK))
                    else "write"
                )
                if verdict == "refuse":
                    # A link is never seeded: the collision owner refuses it here, as in
                    # the install, with the same error and remedy.
                    HookIntegrator.check_collision(live, real, managed_files, force)
                if force and live.is_file():
                    # --force replaces the file and backs it up first: one APM may not
                    # read fails the install there, so the preview reads it alike.
                    live.resolve().read_bytes()  # sealed-source-exempt: the user's file
                if verdict == "skip" and live.is_file():
                    try:
                        kept = live.read_bytes()  # sealed-source-exempt: the user's deployed file
                    except OSError:
                        continue  # unreadable: the install keeps it as a differing user file
                    rendered = Path(target_path).read_bytes()  # sealed-source-exempt: scratch copy
                    if kept != rendered:
                        continue  # a differing unseeded user file: the install keeps it
                kept_paths.append(Path(target_path))
                record = real
                if record not in result.script_hashes:
                    result.scripts.append(record)
                    result.script_hashes[record] = compute_file_hash(Path(target_path))
            result.source_files[target.name] = deployed_hook_source_paths(
                selection.bundle_files.get(target.name, frozenset()),
                kept_paths,
                stage_root=package_info.install_path,
                target_name=target.name,
                target_root=str(target.root_dir),
                slug=slug,
                project_root=scratch,
            )
        integrator.take_rendered_writes()
        if planned is not None:
            result.configs = planned
            return
        after = _file_hashes(scratch)
        result.configs = [
            rel
            for rel, digest in after.items()
            if rel not in scripts and (seeded.get(rel) != digest or rel in spec_files)
        ]
        result.verified_configs = _verified_configs(scratch, project_root, result.configs)


def _file_hashes(root: Path) -> dict[str, str]:
    from ..utils.content_hash import compute_file_hash
    from ..utils.paths import portable_relpath

    return {
        portable_relpath(path, root): compute_file_hash(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def root_key(path: str) -> str:
    """One normal form for comparing deploy roots (#5488).

    POSIX separators, no trailing "/", and on Windows the case-insensitive
    spelling folded (``C:\\Users\\Me\\codex`` matches ``c:/users/me/codex``).
    """
    key = PurePath(path).as_posix().rstrip("/")
    return os.path.normcase(key).replace("\\", "/") if os.name == "nt" else key


def _selected_roots(targets: Any, project_root: Path) -> frozenset[str]:
    """The missing target roots the install creates before deploying (#7295).

    Auto-detection selects only targets whose root exists, so a selected target
    missing its root was selected explicitly, and the install creates it through
    the registry route's owner (``target_roots_to_create``).
    """
    from .phases.targets import target_roots_to_create

    missing = target_roots_to_create(targets, project_root, explicit=True)
    return frozenset(Path(str(target.root_dir)).as_posix() for target, _root in missing)


def created_roots(deployed: Sequence[str], root: Path | None = None) -> frozenset[str]:
    """The directories under *root* that writing the *deployed* files creates.

    Every ancestor directory of each file counts (``.kiro`` and
    ``.kiro/steering`` for ``.kiro/steering/a.md``). A relative record is
    relative to *root*; an absolute one under *root* is made relative, and one
    outside it keeps its absolute ancestors.
    """
    rels: list[str] = []
    for record in deployed:
        path = Path(record)
        if path.is_absolute() and root is not None and path.is_relative_to(root):
            path = path.relative_to(root)
        # A record outside *root* (a configured user root such as CODEX_HOME) keeps
        # its absolute ancestors, the format that target's root_dir takes.
        rels.extend(
            parent.as_posix() for parent in path.parents if parent.parts and parent != parent.parent
        )
    return frozenset(rels)


def _target_root(target: Any) -> str:
    return Path(str(target.root_dir)).as_posix().rstrip("/")


def _scratch_roots(planned: list[str]) -> set[str]:
    """The planned roots a scratch project can stand in for: plain paths inside HOME.

    Any anchor (POSIX '/', a Windows drive or UNC share), a '..' part, or an empty
    root (CLAUDE_CONFIG_DIR=/ normalizes to '') leaves HOME, where joining it to the
    scratch dir would reach the real disk (#6927 Fkvv2, Fnd36).
    """
    roots = {config.rsplit("/", 1)[0] for config in planned}
    return {
        root
        for root in roots
        if root not in ("", "/")
        and not PurePosixPath(root).is_absolute()
        and not PureWindowsPath(root).anchor
        and ".." not in PurePosixPath(root).parts
    }


def _under_roots(record: str, roots: set[str]) -> bool:
    """Whether *record* sits under one of *roots* by ancestry ('.' is HOME itself)."""
    path = PurePosixPath(record)
    return any(path.is_relative_to(PurePosixPath(root)) for root in roots)


def _planned_user_hook_configs(
    home: Path, hook_targets: Any, materialized: frozenset[str]
) -> list[str]:
    """The hook config files a user-scope hook install writes, planned read-only (#5488).

    Each hook target writes its ownership sidecar, and a merge target also its
    native config, when its writer reaches the root: the root exists, the
    bundle's own files create it (*materialized*), or the writer creates it
    (``require_dir=False`` or an ``auto_create`` target). A root reached through
    a link counts, as the writer follows it. Only path metadata is read;
    nothing under HOME is written.
    """
    from ..integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from ..integration.hook_root_rule import hook_writer_reaches

    created = {root_key(root) for root in materialized}
    planned: list[str] = []
    for target in hook_targets:
        root = _target_root(target)
        merge = _MERGE_HOOK_TARGETS.get(target.name)
        auto_create = bool(getattr(target, "auto_create", False))
        # The writers' own rule, asked of the root as it will stand at write time.
        reached = root_key(root) in created or hook_writer_reaches(
            target.name, home / root, auto_create=auto_create
        )
        if not reached:
            continue
        if merge is not None:
            planned.append(f"{root}/{merge.config_filename}")
        planned.append(f"{root}/{_APM_HOOKS_SIDECAR}")
    return planned


def _seed_preview_destinations(
    project_root: Path,
    scratch: Path,
    hook_targets: Any,
    materialized: frozenset[str],
    *,
    through_links: bool = False,
) -> set[str]:
    """Copy the destinations a hook install reads into *scratch*; return its config files.

    Opt-in targets (Kiro) write only into a directory that already exists, or
    that the bundle's own files create first (*materialized*, #5488). With
    *through_links* (user scope), a root or hooks directory that is a link to a
    directory is read through, as the writers write through it (#6927 FpmUw);
    a linked file is still never seeded.
    """
    is_dir = (lambda path: path.is_dir()) if through_links else _is_regular_dir
    from ..core.scope import manifest_file
    from .manifest_reconcile import merge_hook_config_projection_specs

    specs = merge_hook_config_projection_specs(list(hook_targets))
    config_files = {*specs, *(sidecar for sidecar, _key in specs.values())}
    created = {root_key(root) for root in materialized}
    for target in hook_targets:
        root = project_root / target.root_dir
        if not is_dir(root):
            if root_key(str(target.root_dir)) in created and not os.path.lexists(root):
                (scratch / target.root_dir).mkdir(parents=True, exist_ok=True)
            continue
        (scratch / target.root_dir).mkdir(parents=True, exist_ok=True)
        hooks = root / "hooks"
        if is_dir(hooks):
            shutil.copytree(
                hooks,
                scratch / target.root_dir / "hooks",
                ignore=lambda directory, names: [
                    name for name in names if not _is_seedable(Path(directory) / name)
                ],
                copy_function=seed_hook_file,
            )
    for rel in config_files:
        src = project_root / rel
        if (scratch / rel).parent.is_dir() and _is_regular_file(src):
            shutil.copy2(src, scratch / rel)
    manifest = manifest_file(project_root)
    if _is_regular_file(manifest):
        shutil.copy2(manifest, scratch / manifest.name)
    return config_files


def _is_regular_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _is_regular_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def _is_seedable(path: Path) -> bool:
    """Only regular files and real directories seed the scratch: a link never does."""
    return _is_regular_file(path) or _is_regular_dir(path)


def _verified_configs(scratch: Path, project_root: Path, configs: list[str]) -> list[str]:
    """The *configs* whose ownership verifies in *scratch* under the project's lockfile."""
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..integration.hook_ownership import verified_apm_hook_files

    lockfile = LockFile.read(get_lockfile_path(project_root)) or LockFile()
    verified = verified_apm_hook_files(scratch, lockfile)
    return [rel for rel in configs if rel in verified]


def _bundle_hook_package(bundle_info: Any, verified_files: dict[str, str], stage: Path, slug: str):
    """Stage integrity-listed bundle bytes and load them as the Claude plugin they are.

    Only files in ``pack.bundle_files`` are staged, and the staged copy is
    re-verified, so hooks come only from bytes the approval key covers.
    """
    from ..bundle.local_bundle import verify_bundle_integrity
    from ..models.apm_package import PackageInfo
    from ..models.validation import PackageType, validate_legacy_marketplace_plugin
    from ..utils.helpers import find_plugin_json

    bundle_dir = Path(bundle_info.source_dir)
    stage.mkdir(parents=True)
    for rel in verified_files:
        validate_path_segments(rel, context="bundle hook staging path")
        src = bundle_dir / rel
        if not src.is_file() or src.is_symlink():
            continue
        dest = stage / rel
        ensure_path_within(dest, stage)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest, follow_symlinks=False)
    if errors := verify_bundle_integrity(stage, bundle_info.lockfile):
        raise ValueError(f"Bundle hooks from {slug!r} changed after verification: {errors[0]}")
    validation = validate_legacy_marketplace_plugin(stage, find_plugin_json(stage))
    if validation.errors or validation.package is None:
        raise ValueError(
            f"Bundle hooks from {slug!r} could not be read: {'; '.join(validation.errors)}"
        )
    return PackageInfo(
        package=validation.package,
        install_path=stage,
        package_type=PackageType.MARKETPLACE_PLUGIN,
        local_bundle_id=slug,
    )


def _retire_bundle_hooks(
    project_root: Path,
    targets: Any,
    slug: str,
    *,
    scope: Any,
    diagnostics: Any = None,
    logger: Any = None,
    revoked: bool = False,
) -> bool:
    """Retire what this bundle deployed earlier through the hook trust owner (#4216).

    *revoked* is true when the bundle's hooks are no longer admitted: an
    edited hook config is then moved aside instead of kept in place (#5667).

    True when the bundle had deployed hooks and all of them were retired. Hooks
    that could not be retired stay for a retry and fail the install: recorded
    as an error diagnostic, or raised when there is no collector.
    """
    from ..core.scope import InstallScope, get_apm_dir
    from .local_bundle_hook_trust import BundleHookRetirementIncomplete, retire_bundle_hooks

    user_scope = scope == InstallScope.USER
    retired = retire_bundle_hooks(
        project_root,
        targets,
        slug,
        lock_dir=get_apm_dir(InstallScope.USER) if user_scope else project_root,
        reason=None,
        diagnostics=diagnostics,
        logger=logger,
        revoked=revoked,
        user_scope=user_scope,
    )
    if not retired.failed_paths:
        return bool(retired) and not retired.held
    error = BundleHookRetirementIncomplete(
        {slug: retired.failed_paths}, {slug: retired.linked_paths}
    )
    if diagnostics is None:
        raise error
    diagnostics.error(str(error), package=slug)
    return False


def preflight_scope_manifest(*, user_scope: bool, logger: Any):
    """Parse the scope's SOURCE manifest before an explicit bundle install reads it (#5667).

    The source manifest (:func:`get_manifest_path`, so ``--root`` reads the
    original directory's) is parsed before policy discovery, so one that cannot be
    parsed is one named refusal with its fix, before any read or write. Returns the
    parsed package, or ``None`` when the scope has no manifest.
    """
    import click

    from ..core.scope import InstallScope, get_manifest_path
    from ..models.apm_package import APMPackage
    from .errors import InstallFailureAlreadyRendered

    manifest = get_manifest_path(InstallScope.USER if user_scope else InstallScope.PROJECT)
    if not manifest.is_file():
        return None
    try:
        return APMPackage.from_apm_yml(manifest)
    except click.UsageError:
        raise
    except Exception as exc:
        if logger is not None:
            reason = " ".join(str(exc).split())
            logger.error(f"Failed to parse {manifest}: {reason}. Fix it, then rerun the install.")
        raise InstallFailureAlreadyRendered("Failed to parse the scope manifest") from exc


def recheck_scope_bundle_hooks(
    package: Any, *, user_scope: bool, no_policy: bool, logger: Any, dry_run: bool
):
    """Re-check the scope's deployed bundle hooks during an explicit bundle install (#5667).

    An explicit ``apm install <bundle>`` skips the install pipeline that runs
    this re-check, so an edited hook config whose approval was withdrawn would
    otherwise stay active through a hookless reinstall. The one re-check owner
    retires (or moves aside) whatever current trust no longer admits, for every
    local bundle of the scope (not only the one being installed). It runs after
    the bundle is validated and admitted, so a refused install changes nothing.
    A scope with no manifest (local bundles create none) is still re-checked
    against its user-level grants; one whose lock records no local bundle has
    nothing to re-check. Grants are read at the source root, as the handler reads them. *package* is :func:`preflight_scope_manifest`'s result.
    """
    from ..core.scope import InstallScope, get_apm_dir, get_source_root
    from .local_bundle_hook_trust import local_bundle_paths, reconcile_scope_bundle_hooks

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    if not local_bundle_paths(get_apm_dir(scope)):
        return
    reconcile_scope_bundle_hooks(
        scope,
        package,
        no_policy=no_policy,
        logger=logger,
        dry_run=dry_run,
        trust_root=get_source_root(scope),  # the grants the bundle handler reads (--root)
    )


def _prior_bundle_claims(project_root: Path, *, user_scope: bool = False) -> set[str]:
    """Return unedited bundle claims, project-relative, that a reinstall may overwrite.

    An edited claim is left out so the hook integrator's collision check keeps
    the edit unless ``--force`` is passed, as the bundle file copy does. At
    user scope the claims live in the user lockfile (``$APM_HOME``), recorded
    relative to the home deploy root.
    """
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.scope import InstallScope, get_apm_dir
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..utils.content_hash import compute_file_hash

    lock_dir = get_apm_dir(InstallScope.USER) if user_scope else project_root
    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    if lockfile is None:
        return set()
    ledger = DeploymentLedgerCodec.from_lockfile(lockfile)
    claims: set[str] = set()
    for value in DeploymentLedgerCodec.local_bundle_values(ledger):
        path = Path(value) if Path(value).is_absolute() else project_root / value
        recorded = lockfile.local_deployed_file_hashes.get(value)
        if not path.is_file() or recorded != compute_file_hash(path):
            continue
        claims.add(_record_path(path, project_root, user_scope=False))
    return claims


def _record_per_file_approval(
    target: Any,
    project_root: Path,
    slug: str,
    approval_key: str | None,
    target_paths: Any,
    user_scope: bool,
) -> str | None:
    """Record the per-file target's approval (#4027) and name a changed sidecar."""
    from ..integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from ..integration.hook_ownership import write_per_file_bundle_record

    if target.name in _MERGE_HOOK_TARGETS:
        return None
    hooks_dir = project_root / target.root_dir / "hooks"
    hook_files = [
        _record_path(Path(path), project_root, user_scope=user_scope)
        for path in target_paths
        if Path(path).suffix == ".json" and Path(path).parent == hooks_dir
    ]
    sidecar = project_root / target.root_dir / _APM_HOOKS_SIDECAR
    if write_per_file_bundle_record(
        sidecar, slug, approval_key, hook_files, project_root=project_root, user_scope=user_scope
    ):
        return f"{target.root_dir}/{_APM_HOOKS_SIDECAR}"
    return None


def _record_path(dest: Path, project_root: Path, *, user_scope: bool) -> str:
    """Record project paths relative to the project and user paths absolutely."""
    if not user_scope and dest.is_relative_to(project_root):
        return dest.relative_to(project_root).as_posix()
    return dest.as_posix()


def _withdrawn(
    project_root: Path, targets: Any, slug: str, scope: Any, allow_executables: Any
) -> bool:
    """Whether the bundle's earlier hooks are no longer admitted (#5667)."""
    from ..core.scope import InstallScope, get_apm_dir
    from .local_bundle_hook_entries import bundle_hooks_withdrawn

    user_scope = scope == InstallScope.USER
    lock_dir = get_apm_dir(InstallScope.USER) if user_scope else project_root
    return bundle_hooks_withdrawn(project_root, targets, slug, allow_executables, lock_dir)


def bundle_hooks_approval(allow_executables: Any, approval_key: str | None) -> bool | None:
    """``True`` approved, ``False`` pending, ``None`` denied: this exact bundle's hooks."""
    from ..security.executables import EXEC_TYPE_HOOKS, package_type_approved

    keys = () if approval_key is None else (approval_key,)
    if package_type_approved(allow_executables, keys, EXEC_TYPE_HOOKS):
        return True
    return None if hooks_denied_bundle(allow_executables, approval_key) else False


def _warn(message: str, slug: str, diagnostics: Any, logger: Any) -> None:
    if diagnostics is not None:
        diagnostics.warn(message=message, package=slug)
    elif logger is not None:
        logger.warning(message)


def hooks_denied_bundle(allow_executables: Any, approval_key: str | None) -> bool:
    """Whether a deny of this exact bundle, not a missing approval, withholds its hooks."""
    if approval_key is None:
        return False
    from ..security.executables import EXEC_TYPE_HOOKS
    from .local_bundle_handler import bundle_type_denied

    return bundle_type_denied(allow_executables, approval_key, EXEC_TYPE_HOOKS)
