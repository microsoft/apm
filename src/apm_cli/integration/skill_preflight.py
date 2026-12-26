"""Read-only skill source routing and unmanaged-file collision preflight."""

from __future__ import annotations

import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from apm_cli.core.remediation import SKILL_CONFLICT_UNMANAGED
from apm_cli.install.deployed_paths import deployed_path_entry, refuse_symlinked_deploy
from apm_cli.integration.base_integrator import (
    BaseIntegrator,
    recovery_directory,
    untrusted_baseline_message,
)
from apm_cli.integration.skill_adoption import (
    installing_commit,
    is_skill_dir_identical_to_source,
    skill_tree_baselines,
    trusted_output,
)
from apm_cli.integration.skill_support import skill_dir_has_content, skill_root_target_names
from apm_cli.models.dependency.subsets import skill_subset_filter_tokens, skill_subset_selects_all
from apm_cli.utils.diagnostics import DiagnosticCollector, printable_ascii_text
from apm_cli.utils.paths import relative_to, resolve_path

if TYPE_CHECKING:
    from apm_cli.install.deployable_source_plan import DeployableSourcePlan
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.integration.targets import TargetProfile
    from apm_cli.models.apm_package import PackageInfo
    from apm_cli.models.dependency.subsets import SkillTargetSelection


@dataclass(frozen=True)
class SkillSourceSelection:
    """The existing native, bundle, or subskill route, before subset filtering."""

    route: Literal["native", "bundle", "subskills", "none"]
    native_root: Path | None
    children: dict[str, Path]


def selected_skill_sources(package_info: PackageInfo) -> SkillSourceSelection:
    """Resolve the one source route consumed by deployment and preflight."""
    from apm_cli.integration.skill_discovery import walks_package
    from apm_cli.integration.skill_integrator import SkillIntegrator, should_install_skill
    from apm_cli.models.apm_package import PackageType
    from apm_cli.utils.realpath import resolve_path

    root = resolve_path(package_info.install_path)
    subskills = root / ".apm" / "skills"

    def local_children() -> dict[str, Path]:
        from apm_cli.deps.plugin_parser import deployable_skill_dirs

        # .apm/skills children, then a normalized plugin's receipt sources: a
        # raw-hashed local install maps them with no .apm/skills copy (#5838).
        found = {
            name: subskills / name for name in SkillIntegrator._skill_names_in_directory(subskills)
        }
        if package_info.package_type is not PackageType.MARKETPLACE_PLUGIN:
            return found  # only a normalized plugin has a receipt: no extra I/O
        # The receipt's source wins over a same-name legacy mirror: deploy reads the
        # bytes the executable disclosure scans, never an edited mirror.
        for name, source in deployable_skill_dirs(root).items():
            if (source / "SKILL.md").is_file():
                found[name] = source
        return found

    if not should_install_skill(package_info):
        return SkillSourceSelection("subskills", None, local_children())
    dependency = package_info.dependency_ref
    if dependency and dependency.is_virtual and not dependency.is_virtual_subdirectory():
        return SkillSourceSelection("none", None, {})
    if (root / "SKILL.md").exists():
        return SkillSourceSelection("native", root, local_children())
    children = SkillIntegrator.skill_source_paths(root, package_info.package_type, package_info)
    # A walked bundle stays a bundle with an empty implicit set: `--skill <path>` picks.
    if (
        package_info.package_type is PackageType.MARKETPLACE_PLUGIN
        or (children and all(source.parent == root / "skills" for source in children.values()))
        or (package_info.package_type is PackageType.SKILL_BUNDLE and walks_package(root))
    ):
        return SkillSourceSelection("bundle", None, children)
    return SkillSourceSelection("subskills", None, local_children())


# Planned maps per live source plan: every primitive of one package asks for
# the same target's map, so the skill trees are walked once per target.
_PLANNED_BY_PLAN: dict[int, dict[tuple, Mapping[Path, Path]]] = {}


def planned_skill_files(
    package_info: PackageInfo,
    target: TargetProfile,
    project_root: Path,
    source_plan: DeployableSourcePlan | None,
    skill_pairing: SkillTargetSelection | None = None,
    skill_targets: Sequence[TargetProfile] | None = None,
) -> Mapping[Path, Path]:
    """Map each source file a promoted skill deploys for *target* to its destination.

    Read-only; callers must not mutate the returned map. It is computed once
    per source plan, target, project root, pairing and skill targets.
    """
    if source_plan is None or not target.supports("skills"):
        return {}
    plan_key = id(source_plan)
    if plan_key not in _PLANNED_BY_PLAN:
        _PLANNED_BY_PLAN[plan_key] = {}
        weakref.finalize(source_plan, _PLANNED_BY_PLAN.pop, plan_key, None)
    key = (
        str(package_info.install_path),
        target.name,
        str(project_root),
        skill_pairing,
        tuple(profile.name for profile in skill_targets or ()),
    )
    cached = _PLANNED_BY_PLAN[plan_key]
    if key not in cached:
        # Read-only view: a caller that mutates the shared map fails loudly.
        cached[key] = MappingProxyType(
            _plan_skill_files(
                package_info, target, project_root, source_plan, skill_pairing, skill_targets
            )
        )
    return cached[key]


def _plan_skill_files(
    package_info: PackageInfo,
    target: TargetProfile,
    project_root: Path,
    source_plan: DeployableSourcePlan,
    skill_pairing: SkillTargetSelection | None,
    skill_targets: Sequence[TargetProfile] | None,
    *,
    on_skill: Callable[[Path, Path], None] | None = None,
) -> dict[Path, Path]:
    """Map each source file a promoted skill deploys for *target* to its destination.

    Read-only projection of the route, name filter, destination and copy filter
    skill deployment uses, so other primitives can link to the deployed copy
    instead of gitignored ``apm_modules/`` (#5523). A plugin's normalized
    ``.apm/skills/<name>`` mirror is keyed too: in-package links resolve there.
    Unknown plans, native skills and executables yield no entry (the caller
    keeps its fallback), so the map never names a file deployment skips.
    *skill_targets* are the targets skill deployment receives: a skills root
    shared by several of them deploys the union of their paired skills.
    """
    from apm_cli.integration.skill_bundle_routes import promoted_skill_name
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.integration.skill_support import _build_deployable_copy_ignore
    from apm_cli.models.apm_package import PackageType
    from apm_cli.utils.realpath import resolve_path

    selection = selected_skill_sources(package_info)
    if selection.route not in ("bundle", "subskills"):
        return {}

    def root_of(profile: TargetProfile) -> Path:
        # The root both promotion routes write (Cowork's configured folder too).
        return SkillIntegrator._target_skills_root(profile, project_root)

    skills_root = root_of(target)
    sharing: tuple[str, ...] = (target.name,)
    if skill_pairing is not None and skill_targets:
        # Group targets by shared skills root, as skill deployment does. Only a
        # per-target pairing differs across them, so skip the resolves otherwise.
        sharing = skill_root_target_names(skill_targets, root_of).get(
            skills_root.resolve(), sharing
        )
    # The effective pairing deployment receives, not the raw dependency one.
    name_filter = SkillIntegrator._paired_name_filter(
        source_plan.selected_skill_names, skill_pairing, sharing
    )
    mirror_root = resolve_path(package_info.install_path) / ".apm" / "skills"
    is_plugin = package_info.package_type is PackageType.MARKETPLACE_PLUGIN
    ignore = _build_deployable_copy_ignore(skip_bin=True, source_plan=source_plan)
    walker = BaseIntegrator()
    planned: dict[Path, Path] = {}
    parents: dict[Path, Path] = {}
    for key, source in selection.children.items():
        if not (source / "SKILL.md").is_file():
            continue
        if name_filter is not None and source.name not in name_filter:
            continue
        destination = skills_root / promoted_skill_name(source.name)
        # Siblings share one resolved parent: one realpath walk per skills
        # directory, not per skill; a linked skill still resolves itself.
        if source.is_symlink():
            source = source.resolve()
        else:
            parent = parents.get(source.parent)
            if parent is None:
                parent = parents[source.parent] = resolve_path(source.parent)
            source = parent / source.name
        aliases = (source, mirror_root / key) if is_plugin else (source,)
        if on_skill is not None:
            on_skill(source, destination)
        # The same admitted-member walk the skill copy performs.
        for member in walker.admitted_source_members(source, ignore):
            relative = member.relative_to(source)
            for alias in aliases:
                planned[alias / relative] = destination / relative
    return planned


def skill_destinations(
    package_info: PackageInfo,
    target: TargetProfile,
    project_root: Path,
    source_plan: DeployableSourcePlan,
    skill_targets: Sequence[TargetProfile],
) -> tuple[dict[Path, Path], dict[Path, Path]]:
    """``(skill directory -> destination directory, source file -> destination file)``.

    The planner's own route, name filter, destination and copy filter
    (:func:`planned_skill_files`), with no link-resolver discovery, for a
    replayed local plugin (#5838 8b). Raw skill sources only: the normalized
    ``.apm/skills`` mirror aliases are left out.
    """
    skills: dict[Path, Path] = {}
    planned = _plan_skill_files(
        package_info,
        target,
        project_root,
        source_plan,
        None,
        skill_targets,
        on_skill=skills.__setitem__,
    )
    return skills, {
        source: destination
        for source, destination in planned.items()
        if any(source.is_relative_to(skill) for skill in skills)
    }


def preflight_skill_selection(
    package_info: PackageInfo,
    *,
    skill_subset: tuple[str, ...] | None,
    source_plan: DeployableSourcePlan | None,
    diagnostics: DiagnosticCollector | None = None,
    logger=None,
    source_selection: SkillSourceSelection | None = None,
) -> bool:
    """Report an unmatched skill selection before any primitive of the package writes.

    Uses the same route and availability that skill deployment consumes, so a
    selection refused here is exactly one deployment would also refuse (#3373).
    """
    from apm_cli.integration.skill_discovery import resolved_skill_paths, walks_bundle
    from apm_cli.integration.skill_integrator import SkillIntegrator

    # The listing this run's same-name decision made, when there is one (#5832).
    selection = (
        source_selection if source_selection is not None else selected_skill_sources(package_info)
    )
    if selection.route not in ("bundle", "subskills"):
        return True
    name_filter = (
        source_plan.selected_skill_names
        if source_plan is not None
        else skill_subset_filter_tokens(skill_subset)
    )
    children = selection.children
    if skill_subset and walks_bundle(package_info):
        # A selection may name one member of a same-name conflict by its path (#5990).
        children = resolved_skill_paths(Path(package_info.install_path), skill_subset, package_info)
    available = frozenset(children)
    dependency = package_info.dependency_ref
    package_key = (
        dependency.get_unique_key() if dependency is not None else package_info.install_path.name
    )
    # #3204 holds per declaring edge: a merged union must not hide one
    # parent's selection that matches nothing (#3735).
    for edge in getattr(dependency, "selection_contributors", ()) or ():
        edge_filter = skill_subset_filter_tokens(edge.skill_subset)
        if SkillIntegrator._skill_filter_misses_available(
            edge_filter, available, selects_all=skill_subset_selects_all(edge.skill_subset)
        ):
            SkillIntegrator._error_no_skill_filter_match(
                available,
                tuple(edge.skill_subset or ()),
                package_key,
                diagnostics=diagnostics,
                logger=logger,
                declared_by=edge.declared_by() if edge.parent_chain else None,
            )
            return False
    if not SkillIntegrator._skill_filter_misses_available(
        name_filter, available, selects_all=skill_subset_selects_all(skill_subset)
    ):
        return True
    SkillIntegrator._error_no_skill_filter_match(
        available,
        tuple(skill_subset or ()),
        package_key,
        diagnostics=diagnostics,
        logger=logger,
    )
    return False


@dataclass(frozen=True)
class SkillConflict:
    """A differing file at a selected physical skill destination.

    ``untrusted`` marks a managed file that materialization would refuse to
    replace because it has no trustworthy local deployment baseline (#3625).
    """

    skill: str
    package: str
    source: Path
    path: str
    targets: tuple[str, ...]
    untrusted: bool = False
    directory: str | None = None
    user_scope: bool = False
    reason: str | None = None  # a refusal an owner already worded (policy, #6608)
    # The bytes this run's deploy would write at *path*, read only when asked (#6608 8eW4).
    planned: Callable[[], bytes] | None = field(default=None, compare=False, repr=False)

    def message(self) -> str:
        """Name the source, local file and affected targets in ordinary output."""
        if self.reason:
            return printable_ascii_text(self.reason)
        if self.untrusted:
            return printable_ascii_text(
                untrusted_baseline_message(self.path, self.directory, user_scope=self.user_scope)
            )
        return printable_ascii_text(
            f"Installation refused: skill '{self.skill}' from '{self.package}' "
            f"(source: {self.source}) conflicts with unmanaged file '{self.path}'. "
            f"Affected targets: {', '.join(self.targets)}."
        )


def format_skill_conflicts(conflicts: Sequence[SkillConflict]) -> str:
    """Group conflict facts with one nondestructive remedy, for the scope that refused."""
    remedy = SKILL_CONFLICT_UNMANAGED
    if any(conflict.user_scope for conflict in conflicts):
        remedy = remedy.with_command("apm install -g")
    return "\n".join([*(conflict.message() for conflict in conflicts), remedy.sentence()])


def _matches_deployed_file(
    integrator: SkillIntegrator, source: Path, target: Path, source_root: Path
) -> bool:
    """Compare the same bytes as copy plus optional Markdown link rewriting.

    A sealed image member is compared in its verified bytes (#5838).
    """

    from apm_cli.utils.sealed_probe import verified_bytes

    verified = verified_bytes(source)  # a sealed member's verified bytes, else None
    if source.suffix == ".md":
        content = (
            source.read_text(encoding="utf-8")
            if verified is None
            else verified.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        )
        resolved, count = integrator.resolve_links(
            content, source, target, preserved_source_root=source_root
        )
        if count:
            return BaseIntegrator.is_content_identical_to_text(
                target, resolved, lf_normalized_deploy=True
            )
    if verified is not None:
        try:
            return not target.is_symlink() and target.is_file() and target.read_bytes() == verified
        except OSError:
            return False
    return BaseIntegrator.is_content_identical_to_source(target, source)


def _planned_bytes(
    integrator: SkillIntegrator, resolver: tuple, source: Path, target: Path, source_root: Path
) -> bytes:
    """The bytes deployment writes at *target* for *source*: the copy plus optional
    Markdown link rewriting, as :func:`_matches_deployed_file` compares them."""
    from apm_cli.utils.sealed_probe import read_package_bytes, read_package_text

    if source.suffix == ".md":
        content = read_package_text(source)  # a sealed member's verified bytes, else the file
        integrator.link_resolver, integrator._link_scope = resolver
        resolved, count = integrator.resolve_links(
            content, source, target, preserved_source_root=source_root
        )
        if count:
            return resolved.encode("utf-8")
    return read_package_bytes(source)


def find_unmanaged_conflicts(
    integrator: SkillIntegrator,
    package_info: PackageInfo,
    project_root: Path,
    *,
    targets: list[TargetProfile],
    source_plan: DeployableSourcePlan,
    managed_files: set[str] | None,
    force: bool = False,
    skip_bin: bool = False,
    skill_pairing: SkillTargetSelection | None = None,
) -> tuple[SkillConflict, ...]:
    """Inspect admitted files without copying, claiming, or choosing a managed winner.

    Managed files that materialization would refuse for lack of a trustworthy
    baseline are reported as ``untrusted`` so no package writes before them.
    """
    if force:
        return ()
    from apm_cli.integration.skill_integrator import (
        _build_deployable_copy_ignore,
        normalize_skill_name,
    )
    from apm_cli.models.apm_package import PackageType

    selection = integrator.selected_skill_sources(package_info)
    roots = [
        *((selection.native_root,) if selection.native_root is not None else ()),
        *selection.children.values(),
    ]
    resolvers: dict[Path, tuple] = {}
    from apm_cli.install.empty_team import preserved_refusal

    managed = managed_files or set()
    conflicts: list[SkillConflict] = []
    collision_diagnostics = DiagnosticCollector()
    affected = tuple(target.name for target in targets if target.supports("skills"))
    allowed_prefixes = BaseIntegrator._get_integration_prefixes(targets=targets)
    # The source plan already traversed and authorized the files. Do not walk
    # the package again or infer authority from a shared destination directory.
    files_by_root: dict[Path, list[Path]] = {root: [] for root in roots}
    for relative in sorted(source_plan.paths):
        source = source_plan.source_root / relative
        for parent in source.parents:
            if parent in files_by_root:
                files_by_root[parent].append(source)
                break
    dependency = package_info.dependency_ref
    owner = dependency.get_unique_key() if dependency else "."
    session = integrator._materialization_session
    user_scope = integrator.install_user_scope()
    replay_owners = integrator._replay_owners
    adopted: dict[tuple[Path, Path], dict[Path, str]] = {}
    unchanged: dict[tuple[Path, Path], bool] = {}
    left_alone: dict[tuple[Path, Path], bool] = {}

    def user_skill_dir(source_root: Path, destination: Path, target: TargetProfile, ignore) -> bool:
        """Mirror materialization, which never writes into an unclaimed populated skill dir.

        Members of such a directory (for example ``apm install <bundle>``
        output) are skipped there, so they are not replacement refusals here. A tree
        equal to this install's output is the package's only when its copy would
        accept it (:func:`trusted_output`, #7697).
        """
        key = (source_root, destination)
        if key not in left_alone:
            left_alone[key] = (
                skill_dir_has_content(destination)
                and BaseIntegrator.check_collision(
                    destination,
                    deployed_path_entry(destination, project_root, [target]),
                    managed,
                    False,
                    diagnostics=DiagnosticCollector(),
                )
                and integrator._ownership_maps(project_root)[0].get(name) != owner
                and not (
                    source_root != selection.native_root
                    and is_skill_dir_identical_to_source(source_root, destination)
                )
                and not trusted_output(
                    integrator,
                    source_root,
                    destination,
                    ignore,
                    managed,
                    plan=source_plan,
                    owner=owner,
                    targets=targets,
                    commit=installing_commit(package_info),
                )
            )
        return left_alone[key]

    def claimed(path: Path, destination: Path) -> bool:
        entry = deployed_path_entry(path, project_root, targets)
        return entry in managed or (
            path == destination / "SKILL.md"
            and deployed_path_entry(destination, project_root, targets) in managed
        )

    for source_root, files in files_by_root.items():
        name = normalize_skill_name(source_root.name)
        ignore = _build_deployable_copy_ignore(
            skip_bin=skip_bin,
            source_plan=source_plan,
            exclude_apm=source_root == selection.native_root,
            exclude_apm_yml=(
                source_root == selection.native_root
                and package_info.package_type is PackageType.MARKETPLACE_PLUGIN
            ),
        )
        destinations: dict[Path, tuple[Path, TargetProfile]] = {}
        for target in targets:
            if target.supports("skills"):
                destination = integrator._target_skill_dir(target, project_root, name)
                try:
                    resolved = resolve_path(destination)
                except (OSError, RuntimeError):
                    # A link loop cannot be resolved; it is refused like any link (#5287).
                    refuse_symlinked_deploy(destination, project_root)
                    raise
                destinations.setdefault(resolved, (destination, target))
        for source in files:
            suffix = relative_to(source, source_root)
            parent = source_root
            for part in suffix.parts:
                if part in ignore(str(parent), [part]):
                    break
                parent /= part
            else:
                for destination, target in destinations.values():
                    path = destination / suffix
                    relative_target = deployed_path_entry(path, project_root, [target])
                    if not BaseIntegrator.validate_deploy_path(
                        relative_target, project_root, allowed_prefixes=allowed_prefixes
                    ):
                        from apm_cli.utils.file_ops import refuse_special_file
                        from apm_cli.utils.path_security import PathTraversalError

                        # A refused link on the way names that link, not the leaf (R81).
                        refuse_symlinked_deploy(path, project_root)
                        for folder in destination.parents:  # so does a named pipe (#7554)
                            refuse_special_file(folder)
                        raise PathTraversalError(
                            f"Unsafe skill destination '{relative_target}'; refusing deployment."
                        )
                    if preserved_refusal(relative_target) is not None:
                        continue  # the empty team's record keeps it; the deploy names it
                    unmanaged = BaseIntegrator.check_collision(
                        path, relative_target, managed, False, diagnostics=collision_diagnostics
                    )
                    if not unmanaged and (
                        session is None
                        or not path.is_file()
                        or (
                            replay_owners is not None
                            and replay_owners.get(relative_target, owner) != owner
                        )
                        or session.baseline(path, targets) is not None
                    ):
                        continue
                    if destination.parent not in resolvers:
                        # Render links as deployment does for this skills root (#5733).
                        integrator.init_target_link_resolver(
                            package_info, project_root, target, source_plan, skill_pairing, targets
                        )
                        resolvers[destination.parent] = (
                            integrator.link_resolver,
                            integrator._link_scope,
                        )
                    integrator.link_resolver, integrator._link_scope = resolvers[destination.parent]
                    identical = _matches_deployed_file(integrator, source, path, source_root)
                    if unmanaged and identical:
                        continue
                    if not unmanaged:
                        if user_skill_dir(source_root, destination, target, ignore):
                            continue
                        key = (source_root, destination)
                        if key not in adopted:
                            # Copies keep identical members only for a raw-identical sub-skill.
                            unchanged[key] = (
                                source_root != selection.native_root
                                and is_skill_dir_identical_to_source(source_root, destination)
                            )
                            adopted[key] = skill_tree_baselines(
                                integrator,
                                source_root,
                                destination,
                                ignore=ignore,
                                owned=partial(claimed, destination=destination),
                                force=False,
                                plan=source_plan,
                                owner=owner,
                                targets=targets,
                                commit=installing_commit(package_info),
                            )
                        if path in adopted[key] or (identical and unchanged[key]):
                            continue
                    conflicts.append(
                        SkillConflict(
                            name,
                            dependency.get_unique_key() if dependency else "_local",
                            source,
                            relative_target,
                            affected,
                            untrusted=not unmanaged,
                            directory=recovery_directory(
                                deployed_path_entry(destination, project_root, [target]),
                                destination,
                                user_scope=user_scope,
                            ),
                            user_scope=user_scope,
                            planned=partial(
                                _planned_bytes,
                                integrator,
                                resolvers[destination.parent],
                                source,
                                path,
                                source_root,
                            ),
                        )
                    )
    return tuple(conflicts)
