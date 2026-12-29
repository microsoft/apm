"""Which apm.yml entry a ``--skill`` request names when a registry serves it."""

from __future__ import annotations

import builtins
import copy
from collections.abc import Iterable
from typing import Any

from apm_cli.install import registry_wiring
from apm_cli.install.package_resolution import (
    get_existing_dep_ref_for_identity,
    parsed_dependency_entries,
)
from apm_cli.models.apm_package import routes_unscoped_to_registry


def _registry_identity(dep_ref: Any) -> str:
    """Return the identity *dep_ref* has once a registry serves it."""
    routed = copy.copy(dep_ref)
    routed.source = "registry"
    return routed.get_identity()


def _spelled_as_declared_id(dep_ref: Any, existing_ref: Any) -> bool:
    """Whether *dep_ref* spells the declared registry ``id:`` letter for letter.

    A string reads a third segment as a path, whose casing counts; an ``id:`` folds
    it. Any other casing could name a path of another package, so it is no match.
    """

    def spelling(ref: Any) -> tuple:
        name = f"{ref.repo_url}/{ref.virtual_path}" if ref.virtual_path else ref.repo_url
        return ref.host, ref.port, ref.artifactory_prefix, name

    return existing_ref.source == "registry" and spelling(existing_ref) == spelling(dep_ref)


def skill_pin_identity(
    dep_ref: Any,
    current_deps: builtins.list,
    default_registry: str | None,
    *,
    dependency_reference_cls: Any,
    folds_casing: bool = True,
) -> str:
    """Return the identity under which apm.yml declares *dep_ref*, else its own.

    A registry folds the case of ``owner/repo``; an enterprise default host may
    not. A shorthand request therefore also matches a registry-served entry
    that differs from it only in that casing, unless *folds_casing* is false.
    """
    identity = dep_ref.get_identity()
    if not routes_unscoped_to_registry(dep_ref):
        return identity
    match = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if match is not None:
        return identity
    wanted = _registry_identity(dep_ref)
    for existing_ref in parsed_dependency_entries(current_deps, dependency_reference_cls):
        served = existing_ref.source == "registry" or (
            registry_wiring.should_skip_github_probe_for_dep(existing_ref, default_registry)
        )
        if folds_casing and served and _registry_identity(existing_ref) == wanted:
            return existing_ref.get_identity()
        if _spelled_as_declared_id(dep_ref, existing_ref):
            return existing_ref.get_identity()
    return identity


def adopt_declared_id(dep_ref: Any, declared: Any) -> None:
    """Serve *dep_ref* from the registry entry that declares it, under its id (#7758).

    A string reads as ``owner/repo`` plus a path, while an ``id:`` may hold more
    segments, so the same identity can split differently: the declared split wins.
    A request that names a version keeps its own casing of an equal split.
    """
    dep_ref.source = "registry"
    dep_ref.registry_name = declared.registry_name
    if not dep_ref.reference or dep_ref.virtual_path != declared.virtual_path:
        dep_ref.repo_url = declared.repo_url
        dep_ref.virtual_path = declared.virtual_path
        dep_ref.is_virtual = declared.is_virtual


def adopt_declared_version(
    dep_ref: Any,
    current_deps: builtins.list,
    identity: str,
    default_registry: str | None,
    *,
    catalog_source: bool,
    selecting: bool,
    dependency_reference_cls: Any,
) -> Any | None:
    """Return the entry that supplies the version a bare *dep_ref* leaves out (#7646).

    A registry needs a version, and apm.yml already names one for a declared
    package. An explicit ``git:`` entry keeps *dep_ref* on Git. *selecting* marks
    a ``--skill`` request, which rewrites the entry and so must carry its version.
    ``None`` when the request names a version, a catalog names its source, no
    registry would serve it, or apm.yml does not declare it.
    """
    if catalog_source or dep_ref.reference:
        return None
    if not (
        dep_ref.source == "registry"
        or registry_wiring.should_skip_github_probe_for_dep(dep_ref, default_registry)
    ):
        return None
    declared = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if declared is None:
        return None
    if declared.source == "git":
        dep_ref.source = "git"
    if selecting:
        dep_ref.reference = declared.reference
    return declared


def probe_reference(dep_ref: Any, declared_ref: Any | None) -> Any:
    """Return *dep_ref* at the ref its declared ``git:`` entry names (#7646).

    A copy: a bare request leaves the entry, and so its own reference, alone.
    """
    if declared_ref is None or declared_ref.source != "git" or dep_ref.reference:
        return dep_ref
    probed = copy.copy(dep_ref)
    probed.reference = declared_ref.reference
    return probed


def install_selector(dep_ref: Any, declared_ref: Any | None, canonical: str) -> str:
    """Return the name that selects a bare *dep_ref* in the resolved graph (#7646).

    A registry folds the casing of a declared shorthand, which *canonical* keeps on
    an enterprise host, so *canonical* would select nothing.
    """
    if declared_ref is None or declared_ref.source == "git":
        return canonical
    routed = copy.copy(dep_ref)
    routed.source = "registry"
    return routed.to_canonical()


def refuse_unrouted_skill_pin(dep_ref: Any, declared_ref: Any | None) -> None:
    """Refuse a bare ``--skill`` pin that would move a registry package to Git (#7646).

    ``route_skill_pin_to_default_registry`` leaves a shorthand on another host
    unrouted, because an ``id:`` entry cannot name that host.
    """
    if (
        declared_ref is not None
        and dep_ref.skill_subset
        and declared_ref.source not in {"git", "registry"}
        and dep_ref.source != "registry"
    ):
        raise ValueError(
            f"cannot add skills to '{dep_ref.to_canonical()}': the default registry serves it, "
            "but a skill selection cannot keep its host. Declare it in apm.yml with "
            "'- id:' and 'skills:' for the registry, or '- git:' for Git"
        )


def declared_skill_pin_requests(
    packages: Iterable[str],
    other_deps: builtins.list,
    default_registry: str | None,
    *,
    selecting: bool,
    dependency_reference_cls: Any,
) -> builtins.list:
    """Replace each request *other_deps* declares in another spelling by that entry.

    A ``--skill`` request (*selecting*) and one without a version, which takes it
    from the declaration (#7646), match in any casing. One that names a version
    matches only an ``id:`` it spells exactly (#7758).

    The other section is searched by plain identity, which misses a
    registry-served declaration whose casing the enterprise host keeps.
    """
    requests: builtins.list = []
    for package in packages:
        declared: Any = package
        for dep_ref in parsed_dependency_entries([package], dependency_reference_cls):
            identity = skill_pin_identity(
                dep_ref,
                other_deps,
                default_registry,
                dependency_reference_cls=dependency_reference_cls,
                folds_casing=selecting or not dep_ref.reference,
            )
            if identity == dep_ref.get_identity():
                continue
            for entry in other_deps:
                refs = parsed_dependency_entries([entry], dependency_reference_cls)
                if any(ref.get_identity() == identity for ref in refs):
                    declared = entry
                    break
        requests.append(declared)
    return requests


def same_declared_package(existing_ref: Any, dep_ref: Any) -> bool:
    """Whether *existing_ref* declares *dep_ref*'s package: on a GitHub host its host
    and repository in any casing (an enterprise host may keep it); its port, prefix
    and virtual path exactly. Any other host matches on its exact identity."""
    if existing_ref.get_identity() == dep_ref.get_identity():
        return True
    from apm_cli.utils.github_host import default_host, is_github_hostname

    return (
        is_github_hostname(existing_ref.host or default_host())
        and (existing_ref.host or "").lower() == (dep_ref.host or "").lower()
        and existing_ref.port == dep_ref.port
        and existing_ref.artifactory_prefix == dep_ref.artifactory_prefix
        and (existing_ref.repo_url or "").lower() == (dep_ref.repo_url or "").lower()
        and (existing_ref.virtual_path or "") == (dep_ref.virtual_path or "")
    )


def check_reset_spelling(
    dep_ref: Any, current_deps: builtins.list, cross_section: Any, dependency_reference_cls: Any
) -> None:
    """Refuse a second spelling before resetting skills on a case-preserving host (#7688).

    An exact-identity lookup can miss a declaration in either manifest section.
    """
    other_deps = cross_section.other_deps if cross_section else ()
    identity = dep_ref.get_identity()
    for declared in parsed_dependency_entries(
        [*current_deps, *other_deps], dependency_reference_cls
    ):
        if declared.get_identity() == identity or declared.repo_url == dep_ref.repo_url:
            continue
        if same_declared_package(declared, dep_ref):
            raise ValueError(
                f"Cannot reset skills for '{dep_ref.repo_url}': "
                f"apm.yml declares '{declared.repo_url}'; use that spelling."
            )


def reset_git_entry(declared: dict, reference: str | None) -> dict:
    """*declared* ``git:`` entry reset to its full bundle: its source coordinates kept,
    its ``skills``, ``targets`` and ``alias`` dropped, *reference* as its ref if given."""
    entry = {k: v for k, v in declared.items() if k not in ("skills", "targets", "alias")}
    if reference:
        entry["git"] = builtins.str(entry["git"]).split("#", 1)[0]
        entry["ref"] = reference
    if entry.get("ref") is None:
        entry.pop("ref", None)
    return entry


def keep_declared_fields(
    current_deps: builtins.list, dep_ref: Any, dependency_reference_cls: Any, entries: dict
) -> bool:
    """A named ``--skill`` on a declared ``git:``, ``id:`` or local ``path:`` entry keeps
    every declared field (#7664): only ``skills`` grows, and a ref or version the
    request names replaces the declared one. True when a declared entry was kept."""
    version_key: str | None
    if dep_ref.source == "registry":
        declared = declared_registry_entry(current_deps, dep_ref, dependency_reference_cls)
        if declared is not None:  # the request's id and version; declared fields it lacks
            entry = dep_ref.to_apm_yml_entry()
            entry.update({k: v for k, v in declared.items() if k not in entry})
            entries[dep_ref.to_canonical()] = entry
        return declared is not None
    if dep_ref.is_local:
        declared = declared_local_entry(current_deps, dep_ref, dependency_reference_cls)
        version_key = None
    else:
        declared = explicit_git_entry(current_deps, dep_ref, dependency_reference_cls)
        version_key = "ref"
    if declared is None:
        return False
    entry = builtins.dict(declared)
    if dep_ref.reference and version_key:
        if version_key == "ref":
            entry["git"] = builtins.str(entry["git"]).split("#", 1)[0]
        entry[version_key] = dep_ref.reference
    entry["skills"] = sorted(dep_ref.skill_subset or ())
    entries[dep_ref.to_canonical()] = entry
    return True


def declared_local_entry(
    current_deps: builtins.list, dep_ref: Any, dependency_reference_cls: Any
) -> dict | None:
    """The declared local ``path:`` object entry for *dep_ref*, or None."""
    for entry in current_deps:
        if not isinstance(entry, builtins.dict) or "path" not in entry:
            continue
        if "git" in entry or "id" in entry:
            continue
        try:
            parsed = dependency_reference_cls.parse_from_dict(entry)
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        if parsed.is_local and parsed.get_identity() == dep_ref.get_identity():
            return entry
    return None


def declared_registry_entry(
    current_deps: builtins.list, dep_ref: Any, dependency_reference_cls: Any
) -> dict | None:
    """The declared ``id:`` object entry a registry-served *dep_ref* names, or None."""
    wanted = _registry_identity(dep_ref)
    for entry in current_deps:
        if not isinstance(entry, builtins.dict) or "id" not in entry:
            continue
        try:
            parsed = dependency_reference_cls.parse_from_dict(entry)
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        if _registry_identity(parsed) == wanted:
            return entry
    return None


def explicit_git_entry(
    current_deps: builtins.list, dep_ref: Any, dependency_reference_cls: Any
) -> dict | None:
    """The declared ``git:`` object entry with *dep_ref*'s exact identity, or None.

    Exact, not case-folded: a request in another casing that a host keeps distinct
    stays its own declaration, so the install refuses the pair as v1.0.0 does.
    """
    for entry in current_deps:
        if not isinstance(entry, builtins.dict) or "git" not in entry:
            continue
        try:
            parsed = dependency_reference_cls.parse_from_dict(entry)
        except (ValueError, TypeError, AttributeError, KeyError):
            continue
        if parsed.get_identity() == dep_ref.get_identity():
            return entry
    return None


def declared_pin_ref(
    current_deps: builtins.list, dep_ref: Any, dependency_reference_cls: Any
) -> Any:
    """The declared entry a ``--skill`` request names, its casing folded for ``git:``.

    An enterprise host keeps ``owner/repo`` casing, so ``Acme/C`` misses a declared
    ``git: acme/c``; that entry must still keep the request off the registry, or
    the routed request would replace it.
    """
    identity = dep_ref.get_identity()
    match = get_existing_dep_ref_for_identity(
        current_deps, identity, dependency_reference_cls=dependency_reference_cls
    )
    if match is not None:
        return match
    for existing_ref in parsed_dependency_entries(current_deps, dependency_reference_cls):
        if existing_ref.source == "git" and same_declared_package(existing_ref, dep_ref):
            return existing_ref
    return None
