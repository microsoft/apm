"""What survives an uninstall: the surviving direct declarations, the surviving
local declarations that share a removed package's install slot, and what a
surviving package ships."""

from __future__ import annotations

from pathlib import Path

from ...models.apm_package import DependencyReference
from ...models.dependency.selection import (
    parse_dependency_entry as _parse_dependency_entry,
)
from ...utils.path_security import PathTraversalError


def _surviving_local_refs_at_install_path(
    package: object,
    surviving_dependencies: list[object],
    apm_modules_dir: Path,
) -> list[DependencyReference]:
    """Return surviving local declarations that share a package install slot."""
    try:
        removed_ref = _parse_dependency_entry(package)
        removed_path = removed_ref.get_install_path(apm_modules_dir)
    except (ValueError, TypeError, AttributeError, KeyError, PathTraversalError):
        return []

    survivors: list[DependencyReference] = []
    for entry in surviving_dependencies:
        try:
            survivor = _parse_dependency_entry(entry)
            if survivor.is_local and survivor.get_install_path(apm_modules_dir) == removed_path:
                survivors.append(survivor)
        except (ValueError, TypeError, AttributeError, KeyError, PathTraversalError):
            continue
    return survivors


def survivor_ships_hooks(lockfile: object, key: str, modules_dir: Path) -> bool:
    """Whether the materialized copy of the surviving locked package *key* carries hook files."""
    from ...integration.hook_integrator import HookIntegrator

    dependency = (getattr(lockfile, "dependencies", None) or {}).get(key)
    if dependency is None:
        return False
    try:
        install_path = dependency.to_dependency_ref().get_install_path(modules_dir)
    except (ValueError, PathTraversalError):
        return False
    return install_path.is_dir() and bool(HookIntegrator().find_hook_files(install_path))


def read_survivor_direct_refs(apm_yml_path, packages_to_remove):
    """Parse apm.yml's direct APM dependencies, excluding *packages_to_remove*.

    Seeds the forward reachability walk (see
    :func:`apm_cli.deps.reachability.compute_forward_reachable_keys`) with
    the project's SURVIVING direct dependencies. For the real uninstall
    path and ``--dry-run`` preview, *apm_yml_path* is still pre-edit.
    Identity subtraction turns the pre-edit dependency list into the
    correct post-removal survivor set, mirroring the identity
    matching ``_validate_uninstall_packages`` already uses.

    Returns ``(production_refs, dev_refs)`` so the walk can apply install's
    ``is_dev`` rule. Returns empty lists -- never raises -- if *apm_yml_path* is ``None``,
    missing, or malformed; the project's own manifest is a Step-1/3
    concern here, not part of this walk's fail-closed contract, which
    covers the manifests visited DURING the walk, not this seed step.
    The single survivor projection: ``apm audit --ci``'s allow-list advice
    (#4570) proves its uninstall against the same survivors.
    """
    if apm_yml_path is None:
        return [], []

    removed_identities = set()
    for pkg in packages_to_remove:
        try:
            removed_identities.add(_parse_dependency_entry(pkg).get_identity())
        except (ValueError, TypeError, AttributeError, KeyError):
            continue

    import yaml

    from ...utils.yaml_io import load_yaml

    try:
        data = load_yaml(apm_yml_path) or {}
    except (FileNotFoundError, yaml.YAMLError):
        return [], []

    refs: dict[str, list] = {"dependencies": [], "devDependencies": []}
    for section_name, section_refs in refs.items():
        section = data.get(section_name) if isinstance(data, dict) else None
        # ``devDependencies: null`` (accepted by the manifest parser) declares nothing.
        entries = section.get("apm") if isinstance(section, dict) else None
        for dep_entry in entries if isinstance(entries, list) else ():
            try:
                ref = _parse_dependency_entry(dep_entry)
            except (ValueError, TypeError, AttributeError, KeyError):
                continue
            if ref.get_identity() not in removed_identities:
                section_refs.append(ref)
    return refs["dependencies"], refs["devDependencies"]


def _reintegration_error_detail(
    dependency: DependencyReference,
    error: Exception,
) -> str:
    """Return verbose failure detail without exposing a local declaration."""
    error_type = type(error).__name__
    if dependency.is_local:
        return error_type
    return f"{error_type}: {error}"


def survivor_skill_winners(
    survivors, lockfile, default_targets, declared=None, integrator=None
) -> object:
    """The one same-name skill decision the survivor rebuild consumes (#5832).

    *survivors* are ``(dep_ref, package_info, targets)`` for every surviving
    package, rebuilt or not: each claims the skill names it would deploy at
    its locked depth, so a name goes to the shallowest declaration (equal
    depths: the first declared in *declared*), as install decides. *default_targets* stand in for a survivor whose
    own targets are not known (``None``); an empty target list deploys, and claims, nothing.
    """
    from ...install.package_resolution import effective_dependency_selection
    from ...install.skill_winners import (
        SkillClaim,
        effective_skill_names,
        locked_depth,
        node_id,
        select_skill_winners,
        selected_route_sources,
        skill_target_names,
    )
    from ...integration.skill_preflight import selected_skill_sources

    claims = []
    for dep_ref, package_info, targets in survivors:
        target_names = skill_target_names(default_targets if targets is None else targets)
        if not target_names:
            continue  # rebuilds no skill, so shadows nothing
        key = dep_ref.get_unique_key()
        selection = effective_dependency_selection(dep_ref)
        claims.append(
            SkillClaim(
                dep_key=key,
                depth=locked_depth(lockfile, key),
                node_id=node_id(dep_ref),
                order=(declared or {}).get(key, SkillClaim.order),
                names=effective_skill_names(
                    package_info,
                    selected=selection.skill_subset,
                    skill_pairing=selection.skill_pairing,
                    target_names=target_names,
                    source_selection=selected_route_sources(
                        selected_skill_sources(package_info), package_info, selection.skill_subset
                    ),
                ),
            )
        )
    winners = select_skill_winners(claims)
    if integrator is not None:
        # The rebuild writes each tied member once, as install decides (#6662).
        from types import SimpleNamespace

        from ...install.skill_winners import member_writers

        listings, plans, pairings = {}, {}, {}
        for dep_ref, package_info, targets in survivors:
            key = dep_ref.get_unique_key()
            source = selected_skill_sources(package_info)
            listings[key] = (package_info, source)
            plans[key] = SimpleNamespace(
                projection_targets=default_targets if targets is None else targets,
                source_plan=None,
            )
            pairings[key] = effective_dependency_selection(dep_ref).skill_pairing
        integrator.skill_member_writers = member_writers(
            winners, listings, plans, lockfile, pairings
        )
    return winners
