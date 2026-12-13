"""Fresh local plugin apply: NEW local skills-only plugins in one pass (#5838 L1).

The one exception, beside the locked fast path, to "every install goes through
run_install_pipeline" (owner record ``install-entry-routing``). It serves only
``apm install -g <paths>`` of new, local, skills-only Claude plugins on POSIX,
and every durable decision goes through its existing owner: the policy gate,
local source admission, the one-read image scan and seal, the normalization
synthesis, the validator, ContentScanner, the write seam's one-pass directory
build inside the install transaction's journal, the deploy store, the lockfile
and deployment ledger, the receipt session and the package records. Any shape
it does not model declines BEFORE the first write and the full pipeline runs.
Only install/service.py dispatches here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from apm_cli.install.transaction import transactional_pipeline

_TARGET = "opencode"
_SKILLS = ".config/opencode/skills"
_SKILL_SOURCES = ".apm/.plugin-skill-sources.json"


def _count_engagement() -> None:
    """The engagement counter (``calls.local_image_fast_path``): one call per package."""


def _shape(request: Any) -> list[Path] | None:
    """The new local plugin sources *request* names, or None for any other shape."""
    from apm_cli.core.scope import InstallScope

    if os.name == "nt" or request.scope is not InstallScope.USER:
        return None
    if (
        request.dry_run
        or request.frozen
        or request.update_refs
        or request.refresh
        or request.force
        or request.lockfile_only
        or request.skill_subset
        or request.legacy_skill_paths
        or request.target not in (_TARGET, [_TARGET], (_TARGET,))
        or not request.only_packages
    ):
        return None
    wanted = set(request.only_packages)
    sources = []
    for dep in request.apm_package.get_apm_dependencies():
        key = dep.get_unique_key()
        if key in wanted or str(getattr(dep, "local_path", "")) in wanted:
            if not (dep.is_local and dep.local_path and Path(dep.local_path).is_absolute()):
                return None
            sources.append(dep)
    if len(sources) != len(wanted) or request.apm_package.get_all_mcp_dependencies():
        return None
    return sources


def _plan(dep: Any, source_root: Path, lock: Any, modules_root: Path, skills_root: Path):
    """Everything one plugin needs, read once; None to decline."""
    from apm_cli.deps.plugin_parser import expected_skills_only_normalization
    from apm_cli.install.local_image_build import scan_modelled_source
    from apm_cli.install.local_plugin_image import _plain_legacy_plugin, _skills_only
    from apm_cli.install.phases.local_content import (
        LocalPackageError,
        read_local_package_source,
    )
    from apm_cli.security.content_scanner import ContentScanner

    try:
        admitted = read_local_package_source(dep, source_root)
    except LocalPackageError:
        return None
    source = admitted.path
    key = dep.get_unique_key()
    image = modules_root / source.name
    if admitted.content is not None or key in lock.dependencies or os.path.lexists(image):
        return None
    plain, plugin_json = _plain_legacy_plugin(dep, source)
    if not plain or plugin_json is None or not _skills_only(source, plugin_json):
        return None
    scan = scan_modelled_source(source)
    rel_json = plugin_json.relative_to(source).as_posix()
    if scan is None or rel_json not in scan.payload:
        return None
    try:
        meta = json.loads(scan.kept[rel_json])
    except ValueError:
        return None
    if not isinstance(meta, dict) or not meta.get("name"):
        return None
    for rel in sorted(scan.payload):
        try:
            text = scan.kept[rel].decode("utf-8")
        except UnicodeDecodeError:
            continue
        if ContentScanner.scan_text(text, filename=rel):
            return None  # any finding: the full path reports it
    manifest, receipt, copies = expected_skills_only_normalization(
        source, plugin_json, scan.payload
    )
    skills = {rel.split("/")[1] for rel in scan.payload if rel.startswith("skills/")}
    if not skills or any(os.path.lexists(skills_root / name) for name in skills):
        return None
    return SimpleNamespace(
        dep=dep, key=key, source=source, image=image, scan=scan, meta=meta,
        manifest=manifest, receipt=receipt, copies=copies, skills=sorted(skills),
    )  # fmt: skip


def _policy(request: Any, home: Path, lock: Any) -> Any:
    """The policy-gate owner (as install/fast_output.py runs it); None when a policy applies."""
    from apm_cli.install.phases import policy_gate

    package = request.apm_package
    gate = SimpleNamespace(
        project_root=home, scope=request.scope, apm_package=package, logger=request.logger,
        no_policy=bool(request.no_policy), dry_run=False, only_packages=None,
        deps_to_install=[], all_apm_deps=list(package.get_apm_dependencies()),
        existing_lockfile=lock, dependency_graph=None, declared_direct_refs=None,
        marketplace_provenance=None, prefetch_policy_denials=[],
        direct_mcp_deps=list(package.get_all_mcp_dependencies()), policy_fetch=None,
        policy_enforcement_active=False,
    )  # fmt: skip
    policy_gate.run(gate)
    fetch = gate.policy_fetch
    return None if fetch is not None and getattr(fetch, "policy", None) is not None else gate


def apply(request: Any) -> Any:
    """Install *request* in one pass, or return None (before any write) to run the pipeline."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.integration.targets import resolve_user_root, user_root_is_default

    deps = _shape(request)
    if deps is None or not user_root_is_default(_TARGET):
        return None
    home = Path(os.path.realpath(Path.home()))
    if Path(os.path.realpath(resolve_user_root(_TARGET))) != home / ".config" / "opencode":
        return None
    apm_root = Path(os.path.realpath(get_apm_home()))
    skills_root = home / _SKILLS
    lock_path = get_lockfile_path(apm_root)
    lock = LockFile.read(lock_path)
    if lock is None or not skills_root.is_dir() or skills_root.is_symlink():
        return None
    modules_root = apm_root / "apm_modules" / "_local"
    plans = []
    for dep in deps:
        plan = _plan(dep, home, lock, modules_root, skills_root)
        if plan is None:
            return None
        plans.append(plan)
    gate = _policy(request, home, lock)
    if gate is None:
        return None
    return _apply(
        request,
        (plans, lock, lock_path, home, modules_root, gate),
        transaction=request.transaction,
        scope=request.scope,
        logger=request.logger,
    )


@transactional_pipeline
def _apply(request: Any, decided: tuple, *, transaction: Any, scope: Any, logger: Any) -> Any:
    """The writes, inside the same install transaction the pipeline runs in."""
    return _write(request, transaction, *decided)


def _seal_and_members(plan: Any) -> tuple[list, dict[str, list]]:
    """Seal the image to the one read; members of the image and of each skill directory."""
    from apm_cli.utils import sealed_files

    scan = plan.scan
    served = {"apm.yml": plan.manifest, _SKILL_SOURCES: plan.receipt, **scan.kept}
    digests = dict(scan.file_digests)
    for path, member in plan.copies.items():
        served[member] = scan.kept[path]
        digests[member] = scan.file_digests[path]
    import hashlib

    image_members = []
    for rel in sorted(served):
        digest = digests.get(rel) or hashlib.sha256(served[rel]).hexdigest()
        image_members.append((rel, served[rel], digest, scan.stats.get(rel)))
    sealed_files.seal_image(
        plan.image, served, digests, owner=plan.dep.get_display_name(), key=plan.key
    )
    skills: dict[str, list] = {name: [] for name in plan.skills}
    for rel in sorted(scan.payload):
        if rel.startswith("skills/"):
            _, name, inner = rel.split("/", 2)
            skills[name].append((inner, scan.kept[rel], scan.file_digests[rel], scan.stats[rel]))
    return image_members, skills


def _plan_with_owners(plan: Any, verdict: Any, home: Path, profile: Any, request, logger) -> None:
    """Where the skills land, from the deployment-plan and link-resolver owners (arch 2, D1).

    The skill directories this pass builds must be exactly the plan's; anything
    else is a defect, raised so the transaction rolls back.
    """
    from apm_cli.install.deployment_plan import prepare_package_deployment
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.models.apm_package import PackageInfo
    from apm_cli.utils.diagnostics import DiagnosticCollector

    info = PackageInfo(
        package=verdict.package,
        install_path=plan.image,
        dependency_ref=plan.dep,
        package_type=verdict.package_type,
    )
    deployment = prepare_package_deployment(
        info,
        home,
        targets=[profile],
        diagnostics=DiagnosticCollector(),
        package_name=plan.key,
        logger=None,
        scope=request.scope,
        skill_subset=None,
    )
    if [t.name for t in deployment.projection_targets] != [_TARGET]:
        raise RuntimeError(f"{plan.key}: deployment plan disagrees with the one-pass shape")
    SkillIntegrator().init_target_link_resolver(
        info, home, profile, deployment.source_plan, None, [profile]
    )


def _write(request, transaction, plans, lock, lock_path, home, modules_root, gate) -> Any:
    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.deployment_state import (
        DeploymentLedger,
        DeploymentLocator,
        DeploymentRecord,
        LocatorKind,
    )
    from apm_cli.deps.lockfile import LockedDependency
    from apm_cli.deps.lockfile_write_authority import after_lockfile_commit
    from apm_cli.install.commit_gate import LockFile, check_before_lockfile
    from apm_cli.install.diff_apply import capture_body
    from apm_cli.install.local_plugin_image import stamp_normalized_image
    from apm_cli.install.phases.lockfile_deploy_records import (
        stage_deployed_path,
        stage_instruction_records,
        stage_package_records,
    )
    from apm_cli.integration.fresh_tree import build_fresh_directory
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.results import InstallResult
    from apm_cli.models.validation import validate_apm_package

    profile = KNOWN_TARGETS[_TARGET].for_scope(user_scope=True)
    if profile is None:
        return None
    transaction.journal_deploy_writes(SimpleNamespace(project_root=home, frozen=False))
    modules_root.mkdir(parents=True, exist_ok=True)
    skills_root = home / _SKILLS
    ledger = dict(lock.deployment_ledger.records)
    hashes_by_key: dict[str, str] = {}
    files_by_key: dict[str, list[str]] = {}
    receipts = DeploymentMaterializationSession(home, request.scope, lock)
    logger = request.logger
    for plan in plans:
        _count_engagement()
        image_members, skill_members = _seal_and_members(plan)
        if build_fresh_directory(plan.image, image_members) is None:
            raise FileExistsError(plan.image)
        verdict = validate_apm_package(plan.image, source_path=plan.source, read_only=True)
        if not verdict.is_valid:
            raise RuntimeError(f"{plan.dep.get_display_name()}: {verdict.errors}")
        _plan_with_owners(plan, verdict, home, profile, request, logger)
        hashes: dict[str, str] = {}
        written: dict[Path, str] = {}
        for name in plan.skills:
            if build_fresh_directory(skills_root / name, skill_members[name]) is None:
                raise FileExistsError(skills_root / name)
            for inner, _data, _digest, _info in skill_members[name]:
                path = skills_root / name / inner
                canonical = stage_deployed_path(path)
                rel = f"{_SKILLS}/{name}/{inner}"
                hashes[rel] = f"sha256:{canonical}"
                written[path] = hashes[rel]
        deployed = sorted([*(f"{_SKILLS}/{name}" for name in plan.skills), *hashes])
        digests = plan.scan.digests(legacy=False)
        dep = LockedDependency.from_dependency_ref(
            plan.dep,
            None,
            1,
            None,
            package_name=plan.meta.get("name"),
            package_version=plan.meta.get("version"),
        )
        dep.package_type = "marketplace_plugin"
        dep.deployed_files = deployed
        dep.deployed_file_hashes = dict(sorted(hashes.items()))
        dep.content_hash = digests.framed
        lock.add_dependency(dep, project_ledger=False)
        for value in deployed:
            locator = DeploymentLocator(
                LocatorKind.PROJECT_RELATIVE, _TARGET, value, None, request.scope.value
            )
            owner = str(plan.dep.local_path)
            ledger[locator.key] = DeploymentRecord(locator, (owner,), owner, hashes.get(value))
        receipts.record(written, [profile], str(plan.dep.local_path))
        hashes_by_key[plan.key] = digests.framed
        files_by_key[plan.key] = deployed
        body = capture_body(logger, plan.key)
        if logger is not None:
            logger.download_complete(str(plan.dep.local_path), ref_suffix="local")
        if body is not None:
            body.tree_item(f"  |-- {len(plan.skills)} skill(s) integrated -> {_SKILLS}/")
    lock.deployment_ledger = DeploymentLedger(records=ledger)
    gate_ctx = SimpleNamespace(
        no_policy=gate.no_policy, policy_fetch=gate.policy_fetch, apm_dir=lock_path.parent
    )
    check_before_lockfile(gate_ctx, lock)
    lock.write(lock_path)
    receipts.flush()
    after_lockfile_commit(lambda: receipts.bind_committed_claims(LockFile.read(lock_path)))
    records = SimpleNamespace(
        package_hashes=hashes_by_key, package_deployed_files=files_by_key,
        policy_fetch=gate.policy_fetch, no_policy=gate.no_policy, existing_lockfile=None,
        project_root=home, targets=[profile], scope=request.scope,
        apm_modules_dir=modules_root.parent, package_verified_hashes={}, root_context_lists={},
    )  # fmt: skip
    stage_package_records(records, lock)
    stage_instruction_records(records, lock)
    for plan in plans:
        stamp_normalized_image(plan.image)
    return InstallResult(installed_count=len(plans))
