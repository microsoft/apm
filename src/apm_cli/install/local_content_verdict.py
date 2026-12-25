"""The one local-dependency content verdict for install --frozen and audit --ci (#4447)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from apm_cli.core.scope import manifest_file

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.reference import DependencyReference


def _locked_local_catalog_plugins(
    lockfile: LockFile, manifest_deps: list[DependencyReference]
) -> list[DependencyReference]:
    """Marketplace declarations a local catalog resolved, as their local lock rows (#4639)."""
    from apm_cli.drift import locked_marketplace_row

    index = lockfile.marketplace_index()
    plugins = []
    for dep in manifest_deps:
        locked = locked_marketplace_row(dep, lockfile, index)
        if locked is not None and locked.is_local_source:
            plugins.append(locked.to_edge_reference(dep))
    return plugins


def local_catalog_selection_reasons(
    lockfile: LockFile, manifest_deps: list[DependencyReference]
) -> list[str]:
    """Name local-catalog declarations whose catalog no longer selects the lock row.

    Reads only the local catalog files, so ``install --frozen`` refuses a
    changed selection before lifecycle scripts or materialization (#4639).
    The resolver keeps :func:`apm_cli.drift.local_catalog_refusal` as a safeguard.
    """
    from apm_cli.drift import local_catalog_refusal, locked_marketplace_row
    from apm_cli.marketplace.catalog_origin import require_locked_catalog_origin
    from apm_cli.marketplace.dependency_confusion import admit_marketplace_resolution
    from apm_cli.marketplace.resolver import resolve_marketplace_plugin
    from apm_cli.models.dependency.reference import DependencyReference

    index = lockfile.marketplace_index()
    reasons: list[str] = []
    for dep in manifest_deps:
        locked = locked_marketplace_row(dep, lockfile, index)
        if locked is None or not locked.is_local_source:
            continue
        try:
            require_locked_catalog_origin(
                dep.marketplace_name, dep.marketplace_plugin_name, lockfile
            )
            resolution = resolve_marketplace_plugin(
                dep.marketplace_plugin_name,
                dep.marketplace_name,
                version_spec=dep.marketplace_version_spec,
                enforce_ref_pins=False,
            )
            admit_marketplace_resolution(resolution)
            resolved = resolution.dependency_reference or DependencyReference.parse(
                resolution.canonical
            )
        except Exception as exc:  # any lookup failure is a refusal under --frozen
            reasons.append(f"  - {dep.get_display_name()}: {exc}")
            continue
        refusal = local_catalog_refusal(dep, resolved, lockfile)
        if refusal is not None:
            reasons.append(f"  - {dep.get_display_name()}: {refusal}")
    return reasons


def _only_packed_lockfile_changed(
    dependency: LockedDependency, source: Path, modules: Path
) -> bool:
    """Whether bundle *source* differs from its locked snapshot only in its packed lockfile.

    A repack records a new packing time (#7375). The installed image supplies
    the locked ``apm.lock.yaml`` bytes; the lock row's hash stays the oracle.
    """
    from apm_cli.bundle.local_bundle import detect_local_bundle
    from apm_cli.deps.lockfile_regular import read_lockfile_bytes
    from apm_cli.install.phases.local_content import compute_local_package_hash

    if not (source.is_dir() and (source / "apm.lock.yaml").is_file()):
        return False
    try:
        # The path route's directory rule: an APM source package is no bundle.
        if detect_local_bundle(source) is None:
            return False
        image = dependency.to_dependency_ref().get_install_path(modules)
        locked = image / "apm.lock.yaml"
        if locked.is_symlink() or not locked.is_file():
            return False
        observed = compute_local_package_hash(
            source,
            framed=dependency.content_hash_framed,
            overlay={"apm.lock.yaml": read_lockfile_bytes(locked)},
        )
    except (OSError, ValueError):
        return False
    return dependency.content_hash in (observed, observed.removeprefix("sha256:"))


def local_content_reasons(
    apm_package: APMPackage,
    lockfile: LockFile,
    manifest_deps: list[DependencyReference],
    modules_dir: Path | None = None,
    *,
    special_files: list[str] | None = None,
) -> list[str]:
    """Name selected local dependencies whose content differs from the lock.

    The one local-content verdict that ``install --frozen`` and the ``apm
    audit --ci`` replay apply (#4447). *modules_dir* is the installed image
    (``install --root DIR`` keeps sources in $PWD and the image under DIR).
    A caller that prints its own remedy for a special file passes *special_files*: it
    collects each dependency refused for one, whose reason then carries no remedy (#7554).
    """
    from collections import deque
    from dataclasses import replace

    from apm_cli.compilation.output_writer import CompiledOutputSpecialFileError
    from apm_cli.deps.apm_resolver import APMDependencyResolver
    from apm_cli.deps.local_identity import locked_spelling, transitive_local_identity
    from apm_cli.deps.local_identity import root_local_dirs as collect_root_local_dirs
    from apm_cli.deps.path_anchoring import (
        LocalResolutionError,
        build_local_parent_index,
        resolve_local_dep_dir,
    )
    from apm_cli.install.phases.local_content import compute_local_package_hash
    from apm_cli.install.plan import lockfile_satisfies_manifest
    from apm_cli.install.service import InstallService
    from apm_cli.models.apm_package import APMPackage
    from apm_cli.models.dependency.replacement import build_replacement_index

    queue = deque(dep for dep in manifest_deps if dep.is_local)
    queue.extend(_locked_local_catalog_plugins(lockfile, manifest_deps))
    queue.extend(InstallService._selected_locked_replacements(lockfile, manifest_deps))
    if not queue:
        return []
    package_root = Path(apm_package.package_path).resolve()
    consumer_root = apm_package.source_path or package_root
    modules = modules_dir or package_root / "apm_modules"
    rules = build_replacement_index(apm_package.replace_rules or [])
    root_local_dirs = collect_root_local_dirs(manifest_deps, consumer_root)
    parent_index = build_local_parent_index(lockfile)
    resolved_cache: dict[str, Path] = {}
    seen: set[str] = set()
    reasons: list[str] = []
    while queue:
        declared = queue.popleft()
        key = declared.get_unique_key()
        if key in seen:
            continue
        seen.add(key)
        satisfied, missing = lockfile_satisfies_manifest(lockfile, [declared])
        if not satisfied:
            reasons.extend(missing)
            continue
        dependency = lockfile.get_dependency(key)
        try:
            source = resolve_local_dep_dir(
                dependency,
                lockfile,
                consumer_root,
                parent_index=parent_index,
                resolved_cache=resolved_cache,
            )
            selected_source = source
            if source.is_file():
                # Admission must see the selected leaf, not a resolved symlink.
                source_base = resolve_local_dep_dir(
                    replace(dependency, local_path="."),
                    lockfile,
                    package_root,
                    parent_index=parent_index,
                )
                selected_source = source_base / Path(dependency.local_path).expanduser()
            observed_hash = compute_local_package_hash(
                selected_source, framed=dependency.content_hash_framed
            )
            expected_hash = dependency.content_hash
            # v0.1 readers also accept the identical SHA-256 digest without its envelope.
            if (
                observed_hash != expected_hash
                and observed_hash.removeprefix("sha256:") != expected_hash
            ):
                from apm_cli.install.bundle_admission import declared_bundle_refusal

                # A bundle that fails its own packed manifest is named as install names it.
                if refusal := declared_bundle_refusal(selected_source, warn=False):
                    first, *rest = refusal.splitlines()
                    reasons.extend((f"  - {first}", *(f"    {line}" for line in rest)))
                    continue
                if _only_packed_lockfile_changed(dependency, selected_source, modules):
                    reasons.append(
                        f"  - local bundle {declared.local_path!r} was repacked: its packed "
                        "apm.lock.yaml changed and the rest matches its locked snapshot"
                    )
                    continue
                reasons.append(
                    f"  - local dependency {declared.local_path!r} content differs "
                    "from its locked snapshot"
                )
                continue
            # Only selected, verified local manifests can introduce further
            # local declarations. Do not inspect orphan lock entries or
            # expand local paths declared by untrusted remote packages.
            if manifest_file(source).is_file():
                from apm_cli.models.validation import agent_plugin_package

                package = agent_plugin_package(source) or APMPackage.from_apm_yml(
                    manifest_file(source), source_path=source
                )
                for child in package.get_apm_dependencies():
                    child = rules.bind(
                        child,
                        consumer_root=consumer_root,
                        modules_dir=modules,
                        parent=key,
                        is_dev=dependency.is_dev,
                    )
                    if not child.is_local:
                        # A local package's marketplace child resolved through a
                        # local catalog is verified like a root declaration.
                        queue.extend(_locked_local_catalog_plugins(lockfile, [child]))
                        continue
                    if child.replacement is not None:
                        queue.append(child)
                        continue
                    anchored = APMDependencyResolver._compute_dep_source_path(
                        child, package, source
                    )
                    root = apm_package.source_path or package_root
                    child = transitive_local_identity(
                        child,
                        declaring_parent=key,
                        anchored=anchored,
                        root=root,
                        root_local_dirs=root_local_dirs,
                    )
                    queue.append(
                        locked_spelling(child, lockfile.dependencies, root, directory=anchored)
                    )
        except (LocalResolutionError, OSError, ValueError) as exc:
            detail = str(exc)
            if special_files is not None and isinstance(exc, CompiledOutputSpecialFileError):
                special_files.append(key)
                detail = exc.refusal
            reasons.append(
                f"  - local dependency {declared.local_path!r} cannot be verified: {detail}"
            )
    return reasons


def frozen_local_reasons(
    apm_package: APMPackage,
    lockfile: LockFile,
    manifest_deps: list[DependencyReference],
    modules_dir: Path,
) -> list[str]:
    """``install --frozen``'s :func:`local_content_reasons`; a special file is refused here.

    ``--no-frozen`` stops on a special file too, and moving a locked file aside changes the
    content, so with one present only restoring the locked content converges (#7554).
    """
    special_files: list[str] = []
    reasons = local_content_reasons(
        apm_package, lockfile, manifest_deps, modules_dir, special_files=special_files
    )
    if special_files:
        from apm_cli.core.remediation import FROZEN_LOCAL_SPECIAL_FILE
        from apm_cli.install.errors import FrozenInstallError

        raise FrozenInstallError(
            "--frozen: local dependency content does not match apm.lock.yaml.",
            reasons=reasons,
            tip=FROZEN_LOCAL_SPECIAL_FILE.same_command_sentence(),
        )
    return reasons
