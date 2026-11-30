"""Targets uninstall reconciles after apm.yml changes its targets (#4636)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def lock_recorded_targets(targets: list[Any], lockfile: Any) -> tuple[list[Any], list[str]]:
    """Split *targets* into the ones apm.lock.yaml holds deployments for and the new ones.

    Uninstall reconciles only targets the project was installed for, so every
    file it writes is recorded (I1). The evidence is the target each recorded
    deployment row names, never ``manifest_targets``: any changed lock write
    refreshes that from the current apm.yml. A legacy row on a root several
    targets share (``.agents/``) counts only for the one candidate governing
    it. A target apm.yml declares since then is left to ``apm install``.
    """
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET, DeploymentLedgerCodec
    from apm_cli.install.target_governance import install_governance, is_governed_by_install

    if lockfile is None:
        return list(targets), []
    files = [
        record.locator
        for record in DeploymentLedgerCodec.from_lockfile(lockfile).records.values()
        if record.locator.runtime is None
    ]
    if not files:
        return list(targets), []
    named = {locator.target for locator in files}
    unattributed = [locator.value for locator in files if locator.target == UNATTRIBUTED_TARGET]
    governance = {target.name: install_governance([target]) for target in targets}

    def governing(path: str) -> list[str]:
        return [name for name, rule in governance.items() if is_governed_by_install(path, *rule)]

    exclusive = {names[0] for path in unattributed if len(names := governing(path)) == 1}
    kept = [target for target in targets if target.name in named | exclusive]
    kept_names = {target.name for target in kept}
    return kept, [target.name for target in targets if target.name not in kept_names]


def reconciled_targets(targets: list[Any], lockfile: Any, logger: Any) -> list[Any]:
    """Return the lock-recorded *targets*, naming once the ones left to ``apm install``."""
    from apm_cli.core.remediation import UNINSTALL_NEW_TARGET_UNDEPLOYED

    kept, new = lock_recorded_targets(targets, lockfile)
    if new:
        shown = ", ".join(new)
        logger.progress(
            f"Not deployed to {shown}: this project was not installed for it yet. "
            + UNINSTALL_NEW_TARGET_UNDEPLOYED.bind(targets=shown).sentence()
        )
    return kept


def uninstall_hook_targets(
    deploy_root: Path, manifest_path: Path, lockfile: Any, *, user_scope: bool
) -> list[Any]:
    """The targets whose merged hook configs uninstall cleans, as the engine resolves them."""
    from apm_cli.integration.skill_layout import resolve_reintegration_targets
    from apm_cli.models.apm_package import APMPackage

    try:
        declared = list(APMPackage.from_apm_yml(manifest_path).canonical_targets)
    except Exception:
        # An unparseable manifest skips integration cleanup entirely.
        return []
    targets = resolve_reintegration_targets(
        deploy_root, user_scope=user_scope, explicit_target=declared or None
    )
    return lock_recorded_targets(targets, lockfile)[0]


class _SurvivingRows:
    """The lockfile as uninstall leaves it: every row but the removed ones."""

    def __init__(self, lockfile: Any, removed_keys: Any) -> None:
        self._rows = [
            row
            for key, row in (lockfile.dependencies.items() if lockfile is not None else ())
            if key not in removed_keys
        ]

    def get_all_dependencies(self) -> list[Any]:
        return list(self._rows)


def refuse_refused_hook_cleanup(
    deploy_root: Path, manifest_path: Path, lockfile: Any, removed_keys: Any, logger: Any, **scope
) -> None:
    """Exit 1 before any change when hook cleanup would refuse or keep a removed package's hooks.

    Uninstall would write apm.yml and drop lock rows before its hook sync met
    a linked config (#5593), and would leave behind an entry it cannot prove
    it wrote (R94b: edited, or its record missing). Asked first, either
    refusal changes nothing, so the package keeps its declaration and lock row
    and a rerun retries; ``--dry-run`` reports the same refusal. *scope*
    carries ``user_scope`` and ``packages``.
    """
    import sys

    from apm_cli.core.remediation import (
        UNINSTALL_HOOK_CONFIG_REFUSED,
        UNINSTALL_HOOK_ENTRY_UNPROVEN,
    )
    from apm_cli.integration.hook_ownership import (
        edited_entries_left_by_removal,
        edited_hook_files,
        lock_hook_markers,
        refused_uninstall_hook_configs,
    )

    user_scope = scope["user_scope"]
    packages = " ".join(scope["packages"]) or "<package>"
    targets = uninstall_hook_targets(deploy_root, manifest_path, lockfile, user_scope=user_scope)
    refused = refused_uninstall_hook_configs(
        deploy_root, targets, lock_hook_markers(lockfile, removed_keys)
    )
    if refused:
        for shown in refused:
            logger.warning(f"Preserved managed hook path: {shown}")
        logger.error(
            "Uninstall stopped: managed hook cleanup is incomplete; apm.yml, apm.lock.yaml "
            "and deployed files were not changed."
        )
        logger.progress(UNINSTALL_HOOK_CONFIG_REFUSED.bind(packages=packages).sentence())
        sys.exit(1)
    removed_files = {
        path
        for key in removed_keys
        if lockfile is not None and (row := lockfile.get_dependency(key)) is not None
        for path in row.deployed_files
    }
    kept = edited_entries_left_by_removal(
        deploy_root, targets, _SurvivingRows(lockfile, removed_keys), removed_files
    )
    files = edited_hook_files(deploy_root, lockfile, removed_keys, targets)
    if not kept and not files:
        return
    for notice in kept:
        logger.warning(notice)
    for path in files:
        shown = f"~/{path}" if user_scope else path
        logger.warning(f"Kept an edited hook file: {shown} changed since APM deployed it.")
    logger.error(
        "Uninstall stopped: APM cannot prove it wrote the hook entries or files named above; "
        "apm.yml, apm.lock.yaml and deployed files were not changed."
    )
    logger.progress(UNINSTALL_HOOK_ENTRY_UNPROVEN.bind(packages=packages).sentence())
    sys.exit(1)
