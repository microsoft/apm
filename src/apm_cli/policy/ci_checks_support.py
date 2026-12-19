"""Helpers of :mod:`apm_cli.policy.ci_checks`, kept here so that module stays under the length cap.

Re-exported by :mod:`apm_cli.policy.ci_checks`; behaviour is unchanged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Sequence  # noqa: UP035

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from ..deps.lockfile import LockFile
    from ..install.drift import DriftFinding
    from ..integration.targets import TargetProfile
    from ..models.apm_package import APMPackage
    from ..models.dependency.reference import DependencyReference


# The gitignore filter logs under ci_checks, where it was defined first.
_logger = logging.getLogger("apm_cli.policy.ci_checks")


def _filter_gitignored(project_root: Path, rel_paths: list[str]) -> list[str]:
    """Return only paths from rel_paths that are NOT gitignored.

    A gitignored path is absent by design on a fresh clone and must not be
    reported as a missing deployment.  Uses ``git check-ignore --stdin -z``
    for reliable, gitignore-spec-compliant evaluation.

    Falls back to returning the original list unchanged when git is not
    available or when ``project_root`` is not inside a git repository, so
    the behaviour reverts to the pre-fix state rather than silently passing.

    Args:
        project_root: Absolute path to the root of the git repository.
        rel_paths: Paths relative to ``project_root`` to evaluate.

    Returns:
        The subset of ``rel_paths`` whose entries are NOT gitignored.
    """
    if not rel_paths:
        return rel_paths
    try:
        import subprocess

        from ..utils.git_env import get_git_executable, git_subprocess_env

        git_exe = get_git_executable()
        result = subprocess.run(
            [git_exe, "check-ignore", "--stdin", "-z"],
            input="\x00".join(rel_paths),
            cwd=str(project_root),
            env=git_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        # git check-ignore exits 0 if at least one path is ignored, 1 if none
        # are ignored, and 128 on fatal errors.  We only care about stdout.
        ignored = {p for p in result.stdout.split("\x00") if p}
        return [p for p in rel_paths if p not in ignored]
    except (OSError, subprocess.SubprocessError, ImportError):
        _logger.warning(
            "Could not query gitignore status for %d path(s); reporting all absent paths as missing",
            len(rel_paths),
        )
        return rel_paths


def _missing_recorded_skill_subset_paths(
    modules_root: Path,
    dep_ref: DependencyReference,
    package_type: str | None,
    subset: list[str],
) -> tuple[str, ...]:
    """Return recorded skill subset paths absent from the materialized package."""
    if not subset:
        return ()

    from types import SimpleNamespace

    from ..install.outcome import missing_requested_components
    from ..integration.skill_integrator import SkillIntegrator
    from ..models.dependency.subsets import skill_subset_selects_all
    from ..models.validation import PackageType

    try:
        resolved_package_type = PackageType(package_type) if package_type else None
        package_info = SimpleNamespace(
            install_path=dep_ref.get_install_path(modules_root),
            package_type=resolved_package_type,
        )
        available = SkillIntegrator.available_skill_names(package_info)
    except (OSError, RuntimeError, ValueError):
        available = frozenset()
    if available is None:
        available = frozenset()
    if skill_subset_selects_all(subset):
        # ``skills: ["*"]`` needs only one skill to be present.
        return () if available else tuple(subset)
    return missing_requested_components(requested=subset, available=available)


@dataclass(frozen=True)
class DeployedHashDrift:
    """One deployed file whose on-disk bytes differ from its locked hash envelope."""

    owner: str
    path: str
    expected: str
    actual: str


def resolve_claim_targets(
    project_root: Path,
    lock: LockFile,
    *,
    user_scope: bool,
    targets: Sequence[TargetProfile],
) -> list[TargetProfile]:
    """Return the targets whose live roots resolve the lock's recorded claims (#5312).

    At user scope a claim may sit under the relocated root (``CLAUDE_CONFIG_DIR``)
    of a target the lock recorded but the manifest does not declare, from an
    ``install -g --target`` deploy. Those targets resolve through the same
    owner install uses; the audited target set itself is unchanged.
    """
    from ..core.deployment_ledger import DeploymentLedgerCodec
    from ..core.scope import get_workspace_deploy_root
    from ..integration.skill_layout import recorded_deployed_paths, resolve_reintegration_targets
    from ..integration.targets import KNOWN_TARGETS

    audited = {target.name for target in targets}
    recorded = {
        record.locator.target
        for record in DeploymentLedgerCodec.from_lockfile(lock).records.values()
    }
    undeclared = sorted(recorded.intersection(KNOWN_TARGETS).difference(audited))
    if not user_scope or not undeclared:
        return list(targets)
    return [
        *targets,
        *resolve_reintegration_targets(
            get_workspace_deploy_root(project_root),
            user_scope=True,
            explicit_target=undeclared,
            recorded_paths=recorded_deployed_paths(lock),
            create_config=False,
        ),
    ]


def _without_pre037_renders(
    findings: list[DriftFinding], lockfile: LockFile, deployment_root: Path
) -> list[DriftFinding]:
    """Drop rendering changes of files an APM before 0.37 deployed (#4398).

    ``install --frozen`` adopts such a file as committed and a plain install
    migrates it once, so audit agrees: it is not drift.
    """
    from ..core.legacy_lock_evidence import legacy_bytes_owned, legacy_lock_hashes

    recorded = legacy_lock_hashes(lockfile)
    if not recorded:
        return findings
    return [
        finding
        for finding in findings
        if not (
            finding.kind == "modified"
            and legacy_bytes_owned(deployment_root / finding.path, recorded.get(finding.path))
        )
    ]


class _PolicyRouteBlocks(Exception):
    """The audit's policy-outcome route blocks on its one discovery."""


def _audit_trust_provider(
    project_root: Path,
    manifest: APMPackage,
    user_scope: bool,
    policy_fetch: Callable[[], Any] | None,
    fallback: Callable[[], Any],
) -> Callable[[], Any]:
    """The executables trust context judged on the audit's own policy discovery.

    *policy_fetch* is the one discovery ``apm audit --ci`` routes its policy
    outcome from; it is classified exactly as that route classifies it, so a
    deferral here always coincides with the route failing the audit (#4821).
    Without it (no audit-level discovery) *fallback* resolves the context.
    """
    resolved: list[Any] = []

    def provide() -> Any:
        if resolved:
            return resolved[0]
        if policy_fetch is None:
            resolved.append(fallback())
            return resolved[0]
        from ..core.scope import scope_manifest_path
        from ..install.exec_gate import trust_context_for_policy
        from .outcome_routing import classify_discovery_outcome
        from .project_config import read_project_fetch_failure_default

        route = classify_discovery_outcome(
            policy_fetch(),
            fetch_failure_default=read_project_fetch_failure_default(project_root),
        )
        if route.blocks:
            raise _PolicyRouteBlocks(route.outcome)
        resolved.append(
            trust_context_for_policy(
                scope_manifest_path(project_root, user_scope=user_scope),
                route.policy,
                getattr(manifest, "allow_executables", None),
            )
        )
        return resolved[0]

    return provide


def _exclusion_mismatch(selection, locked_dep, modules_root: Path) -> str | None:
    """Why a locked ``skills: {exclude}`` row disagrees with the declaration (#3203).

    The declared intent must equal the lock's ``skill_exclude``, and the locked
    ``skill_subset`` must be exactly the package's skills minus that intent.
    """
    declared = selection.skill_exclude
    recorded = locked_dep.skill_exclude
    if declared is None or recorded is None:
        return (
            f"declared skills {'exclude ' + str(list(declared)) if declared is not None else 'selection'}"
            f" != lockfile skill_exclude {recorded}"
        )
    if sorted(declared) != sorted(recorded):
        return f"declared skills exclude {sorted(declared)} != lockfile skill_exclude {sorted(recorded)}"
    from types import SimpleNamespace

    from ..install.skill_exclusion import SkillExclusionError, kept_skills
    from ..models.dependency.subsets import SKILL_SELECT_NONE
    from ..models.validation import PackageType

    dep_ref = locked_dep.to_dependency_ref()
    try:
        package_type = PackageType(locked_dep.package_type) if locked_dep.package_type else None
        info = SimpleNamespace(
            install_path=dep_ref.get_install_path(modules_root), package_type=package_type
        )
        expected = kept_skills(locked_dep.get_unique_key(), recorded, info)
    except SkillExclusionError as exc:
        return str(exc)
    except (OSError, RuntimeError, ValueError):
        return "skills exclusion unverified -- the package tree could not be read"
    locked_skills = [n for n in sorted(locked_dep.skill_subset or ()) if n != SKILL_SELECT_NONE]
    if expected != locked_skills:
        return (
            f"skills exclude {sorted(recorded)} keeps {expected} != lockfile skill_subset "
            f"{locked_skills}"
        )
    return None
