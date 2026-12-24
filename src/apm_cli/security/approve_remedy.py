"""Which packages and local bundles org dependency policy keeps ``apm approve`` from
approving, and why (#5236, #7371).

``apm approve`` (a named package or bundle, ``--all`` and ``--pending``) judges
each subject through :func:`approval_policy_denials`, the same dependency check
install, compile and audit apply, so a denied subject is named, never approved.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .executables import _strip_version


def approval_policy_denials(
    manifest: Path,
    declarations: Iterable[Any],
    policy: Any,
    *,
    bundles: Iterable[Any] = (),
) -> dict[str, str]:
    """``{identity: reason}`` for each of *declarations* a blocking org dependency policy denies.

    A dependency the deny list matches, or one outside a configured allow list,
    is named with that check. The same dependency check install, compile and
    audit apply (:func:`~apm_cli.install.exec_gate.policy_denied_dependencies`),
    under the same enforcement: ``block`` denies, ``warn`` and ``off`` admit.
    A no-lockfile scan uses a matching root-manifest reference when available;
    otherwise restrictions fail closed because the source cannot be verified.
    """
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.exec_gate import policy_denied_dependencies

    declarations = list(declarations)
    if getattr(policy, "enforcement", "block") != "block":
        return {}
    dependency_policy = getattr(policy, "dependencies", None)
    allow = getattr(dependency_policy, "allow", None)
    deny = getattr(dependency_policy, "deny", ()) or ()
    if allow is None and not deny:
        return {}

    keyed = [decl for decl in declarations if decl.lock_key]
    lockfile = LockFile.read(get_lockfile_path(manifest.parent)) if keyed else None
    locked = (
        {dep.get_unique_key(): dep for dep in lockfile.get_package_dependencies()}
        if lockfile is not None
        else {}
    )
    subjects = []
    denied = {}
    for declaration in declarations:
        dependency = locked.get(declaration.lock_key) if declaration.lock_key else None
        reference = (
            dependency.to_dependency_ref()
            if dependency is not None
            else _unlocked_dependency_ref(manifest, declaration)
        )
        identity = _strip_version(declaration.package_key)
        if reference is None:
            denied[identity] = "org policy: no authoritative dependency reference is available"
        else:
            subjects.append((identity, reference))
    denied.update(policy_denied_dependencies(subjects, policy))
    from apm_cli.policy.matcher import dependency_policy_subject

    bundle_names = []
    bundle_packages = []
    bundles_without_subjects = []
    bundles_without_packages: list[str] = []
    for bundle in bundles:
        policy_subjects = bundle.policy_subjects
        if policy_subjects is None:
            bundles_without_subjects.append(bundle)
            continue
        bundle_names.extend(
            (dependency_policy_subject(reference), reference) for reference in policy_subjects.names
        )
        bundle_packages.extend(
            (dependency_policy_subject(reference), reference)
            for reference in policy_subjects.packages
        )
        if not policy_subjects.packages and allow is not None:
            bundle_identity = (
                dependency_policy_subject(policy_subjects.names[0])
                if policy_subjects.names
                else bundle.approval_key
            )
            bundles_without_packages.append(bundle_identity)
    denied_names = policy_denied_dependencies(bundle_names, policy)
    denied.update(
        {
            identity: reason
            for identity, reason in denied_names.items()
            if "denied by pattern" in reason
        }
    )
    denied.update(policy_denied_dependencies(bundle_packages, policy))
    for bundle in bundles_without_subjects:
        denied[bundle.approval_key] = (
            "org policy: no authoritative dependency references are available"
        )
    for identity in bundles_without_packages:
        denied[identity] = "org policy: bundle records no packages for dependencies.allow to match"
    reasons = {}
    for identity, reason in denied.items():
        detail = reason.removeprefix("org policy: ")
        check = (
            "dependency-denylist"
            if "denied by pattern" in detail or allow is None
            else "dependency-allowlist"
        )
        remedy = (
            "reinstall the bundle to refresh its policy subjects"
            if "no authoritative dependency references" in detail
            else "ask its owner to change apm-policy.yml"
        )
        reasons[identity] = (
            f"denied by org policy ({check}: {detail}); approving cannot lift it: {remedy}"
        )
    return reasons


def _unlocked_dependency_ref(manifest: Path, declaration: Any) -> Any:
    """Resolve a no-lockfile declaration only from its matching root dependency entry."""
    if declaration.install_path is None:
        return None
    from apm_cli.models.apm_package import APMPackage

    try:
        package = APMPackage.from_apm_yml(manifest, create_config=False)
        installed_path = Path(declaration.install_path).resolve()
        modules_path = manifest.parent / "apm_modules"
        references = {}
        from apm_cli.models.dependency.replacement import project_manifest_dependencies

        for reference in project_manifest_dependencies(package, modules_dir=modules_path):
            try:
                candidate_path = reference.ownership_reference.get_install_path(
                    modules_path
                ).resolve()
            except (OSError, ValueError):
                continue
            if candidate_path == installed_path:
                references[reference.get_unique_key()] = reference
    except (OSError, ValueError):
        return None
    return next(iter(references.values())) if len(references) == 1 else None
