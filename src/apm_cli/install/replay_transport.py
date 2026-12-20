"""Declared Git transport for lock-pinned scratch replay (#3374).

The lockfile pins *what* to fetch (host, repo, commit) but not the transport
the manifest declared (``git@host:...`` or ``ssh://`` vs ``https://``).
Install reads that transport from the declaration its breadth-first resolver
selects, so a replay that rebuilt references from the lockfile alone fell back
to the shorthand HTTPS default.

This module records the same manifests install reads -- the project's
``apm.yml`` and each materialized package's ``apm.yml`` -- and replays the
resolver's selection order to find the declaration install used for each lock
key. Declarations are expanded through the resolver itself
(:meth:`APMDependencyResolver.expand_transitive_declaration`). The selected
scheme is handed to the canonical transport owner
(:mod:`apm_cli.deps.transport_selection`) through
``DependencyReference.explicit_scheme``; this module never selects a transport.
Read-only commands that query a locked dependency's remote (``apm outdated``,
#5954) take the same index from :func:`project_declared_transports`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apm_cli.core.scope import manifest_file

if TYPE_CHECKING:
    from apm_cli.deps.apm_resolver import APMDependencyResolver
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.reference import DependencyReference


def _resolution_key(dep: DependencyReference) -> str:
    return dep.get_resolution_key()


@dataclass
class DeclaredTransportIndex:
    """Mirror of install's declaration selection, keyed by lock unique key.

    Install enqueues root declarations (prod, then dev) and, level by level,
    the declarations of each level's selected packages in manifest order. The
    first declaration of each resolution key is admitted; per unique key the
    winner is the shallowest, then lexically smallest resolution key, and only
    winners are expanded. Shorthand declarations take part, so they keep a
    key on the default transport even when a later manifest declares SSH.

    Recording a package only reads its manifest; its declarations are expanded
    against the declaration that selects it, inside one selection pass, so
    recording N packages costs one pass rather than one per package.
    """

    modules_dir: Path | None = None
    _root: list[DependencyReference] = field(default_factory=list)
    _packages: dict[str, tuple[APMPackage, LockedDependency]] = field(default_factory=dict)
    # Expanded declarations per (package key, the declaration that selected it).
    _children: dict[tuple[str, int], list[DependencyReference]] = field(default_factory=dict)
    _selected: dict[str, DependencyReference] | None = field(default=None, repr=False)
    _resolver: APMDependencyResolver | None = field(default=None, repr=False)
    _unrecovered: set[str] = field(default_factory=set, repr=False)
    selection_passes: int = field(default=0, repr=False)

    def record(self, dependencies: Iterable[DependencyReference]) -> None:
        """Record root manifest declarations in install's enqueue order."""
        self._root.extend(dep for dep in dependencies if not dep.is_parent_repo_inheritance)
        self._selected = None

    def record_package(self, package_root: Path, lock_dep: LockedDependency) -> None:
        """Record the manifest of the package materialized for *lock_dep*."""
        parent_key = lock_dep.get_unique_key()
        if parent_key in self._packages:
            return
        manifest_path = manifest_file(package_root)
        if not manifest_path.is_file():
            return
        from apm_cli.models.apm_package import APMPackage

        try:
            package = APMPackage.from_apm_yml(
                manifest_path, source_path=package_root, create_config=False
            )
        except Exception:
            # Install's resolver also skips a package whose apm.yml cannot be
            # loaded; replay surfaces content problems through its own checks.
            return
        self._packages[parent_key] = (package, lock_dep)
        self._selected = None

    def _children_of(self, selected: DependencyReference) -> list[DependencyReference]:
        """Declarations of the recorded package *selected* names, expanded once."""
        key = selected.get_unique_key()
        cached = self._children.get((key, id(selected)))
        if cached is not None:
            return cached
        recorded = self._packages.get(key)
        if recorded is None:
            return []
        package, lock_dep = recorded
        # Expand against the declaration install selected (its node reference);
        # a replacement row expands against its lock-derived reference.
        parent = lock_dep.to_dependency_ref() if lock_dep.replacement is not None else selected
        if not lock_dep.is_local_source and not package.source:
            package = replace(package, source=parent.repo_url)
        resolver = self._expansion_resolver()
        expanded = [
            dep
            for declared in package.get_apm_dependencies()
            if (dep := resolver.expand_transitive_declaration(parent, package, declared))
            is not None
        ]
        self._children[key, id(selected)] = expanded
        return expanded

    def apply(
        self, lock_dep: LockedDependency, dep_ref: DependencyReference
    ) -> DependencyReference:
        """Return *dep_ref* carrying the transport its selected declaration states."""
        if lock_dep.replacement is not None or dep_ref.explicit_scheme:
            return dep_ref
        declared = self._selection().get(lock_dep.get_unique_key())
        if declared is None:
            from apm_cli.deps.host_backends import noted_ssh_reference

            noted = noted_ssh_reference(dep_ref)
            if noted is not dep_ref:
                return noted
            self._unrecovered_port(lock_dep, dep_ref)
            return dep_ref
        scheme = (declared.explicit_scheme or "").lower()
        if not scheme or declared.is_local:
            return replace(dep_ref, transport_unknown=False)
        return replace(
            dep_ref, explicit_scheme=scheme, ssh_user=declared.ssh_user, transport_unknown=False
        )

    def _unrecovered_port(self, lock_dep: LockedDependency, dep_ref: DependencyReference) -> None:
        """Notice for a locked remote dependency on a port no manifest declares (#7253).

        The lock pins host and port, not the scheme. Parents replay before their
        children, so this happens only for an edited lock or a parent not on disk;
        the row keeps ``transport_unknown`` and its HTTPS requests go anonymously.
        """
        if not dep_ref.transport_unknown:
            return
        key = lock_dep.get_unique_key()
        if key in self._unrecovered:
            return
        self._unrecovered.add(key)
        from apm_cli.utils.console import _rich_warning

        parent = lock_dep.resolved_by or "the project manifest"
        _rich_warning(
            f"Transport for {key} could not be recovered from {parent}; fetching it anonymously.",
            symbol="warning",
        )

    def _selection(self) -> dict[str, DependencyReference]:
        if self._selected is None:
            self._selected = self._select()
        return self._selected

    def _select(self) -> dict[str, DependencyReference]:
        self.selection_passes += 1
        selected: dict[str, DependencyReference] = {}
        admitted: set[str] = set()
        level = list(self._root)
        while level:
            fresh: list[DependencyReference] = []
            for dep in level:
                key = _resolution_key(dep)
                if key in admitted or dep.get_unique_key() in selected:
                    continue
                admitted.add(key)
                fresh.append(dep)
            winners: dict[str, DependencyReference] = {}
            for dep in fresh:
                unique_key = dep.get_unique_key()
                current = winners.get(unique_key)
                if current is None or _resolution_key(dep) < _resolution_key(current):
                    winners[unique_key] = dep
            selected.update(winners)
            level = [
                child
                for dep in fresh
                if winners[dep.get_unique_key()] is dep
                for child in self._children_of(dep)
            ]
        return selected

    def _expansion_resolver(self) -> APMDependencyResolver:
        if self._resolver is None:
            from apm_cli.deps.apm_resolver import APMDependencyResolver

            self._resolver = APMDependencyResolver(read_only=True, apm_modules_dir=self.modules_dir)
        return self._resolver


def replay_sources(
    cache_only: bool, project_root: Path, apm_modules_dir: Path
) -> tuple[Any, Any, dict[str, str] | None, DeclaredTransportIndex | None]:
    """The downloader, registry resolver, registries and declared transports a replay fetches with.

    A cache-only replay fetches nothing, so all four are ``None``.
    """
    if cache_only:
        return None, None, None, None
    from apm_cli.core.auth import AuthResolver
    from apm_cli.deps.github_downloader import GitHubPackageDownloader
    from apm_cli.deps.registry.resolver import RegistryPackageResolver

    registries: dict[str, str] | None = None
    registry_resolver = None
    downloader = GitHubPackageDownloader(auth_resolver=AuthResolver())
    declared_transports = DeclaredTransportIndex(modules_dir=apm_modules_dir)
    manifest = _record_root_declarations(declared_transports, project_root)
    if manifest is not None:
        registries = getattr(manifest, "registries", None) or {}
        if registries:
            registry_resolver = RegistryPackageResolver(registries)
    return downloader, registry_resolver, registries, declared_transports


def _record_root_declarations(
    index: DeclaredTransportIndex, project_root: Path
) -> APMPackage | None:
    """Record the project's prod then dev declarations; return its manifest, if any."""
    apm_yml = manifest_file(project_root)
    if not apm_yml.exists():
        return None
    from apm_cli.models.apm_package import APMPackage

    manifest = APMPackage.from_apm_yml(apm_yml)
    index.record([*manifest.get_apm_dependencies(), *manifest.get_dev_apm_dependencies()])
    return manifest


def project_declared_transports(
    project_root: Path, apm_modules_dir: Path, lockfile: LockFile
) -> DeclaredTransportIndex:
    """The declared transports of a project's locked dependencies, for read-only remote queries.

    Records the root manifest, then the manifest of each locked package
    installed under *apm_modules_dir*, shallowest first, as the audit replay
    does, local packages included (their installed image). Every installed
    package is read, not only the lock row's ``resolved_by`` parent: that names
    the nearest lowest-key parent, while install selects the first-admitted
    declaration, which another parent may own (#5954). A package that is not
    installed contributes no declarations, so its children keep the lockfile's
    default transport.
    """
    index = DeclaredTransportIndex(modules_dir=apm_modules_dir)
    _record_root_declarations(index, project_root)
    for lock_dep in lockfile.get_package_dependencies():
        try:
            install_path = lock_dep.to_dependency_ref().get_install_path(apm_modules_dir)
        except (OSError, ValueError):
            # An unsafe or unresolvable path contributes no declarations.
            continue
        index.record_package(install_path, lock_dep)
    return index
