"""Refuse an uninstall whose hook cleanup would be refused, before any write (#5593).

Uninstall cleans every merged hook config of the targets it resolves. When that
cleanup would keep a config unread (a linked project config, say), uninstall
refuses first: apm.yml, the lockfile and deployed files stay as they were, so
the package keeps its declaration and lock row for a retry, as #4851 requires.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


def _merged_hook_configs(
    deploy_root: Path, manifest_path: Path, lockfile: Any, *, user_scope: bool
) -> list[tuple[Path, Path, Path | None]]:
    """``(config, sidecar, cleanup root)`` for each merged hook config cleanup visits."""
    from apm_cli.integration.hook_bundle import hook_cleanup_root
    from apm_cli.integration.hook_integrator import _APM_HOOKS_SIDECAR, _MERGE_HOOK_TARGETS
    from apm_cli.integration.skill_layout import resolve_reintegration_targets
    from apm_cli.models.apm_package import APMPackage

    from .recorded_targets import lock_recorded_targets

    try:
        declared = list(APMPackage.from_apm_yml(manifest_path).canonical_targets)
    except Exception:
        # An unparseable manifest skips integration cleanup entirely.
        return []
    targets = resolve_reintegration_targets(
        deploy_root, user_scope=user_scope, explicit_target=declared or None
    )
    configs = []
    for target in lock_recorded_targets(targets, lockfile)[0]:
        config = _MERGE_HOOK_TARGETS.get(target.name)
        if config is None:
            continue
        json_path = deploy_root / target.root_dir / config.config_filename
        configs.append(
            (
                json_path,
                json_path.parent / _APM_HOOKS_SIDECAR,
                hook_cleanup_root(target, deploy_root),
            )
        )
    return configs


def refuse_refused_hook_cleanup(
    deploy_root: Path, manifest_path: Path, lockfile: Any, logger: Any, *, user_scope: bool
) -> None:
    """Exit 1, writing nothing, when hook cleanup would keep a merged config unread."""
    from apm_cli.integration.hook_ownership import hook_cleanup_refusal

    refused = []
    for json_path, sidecar, root in _merged_hook_configs(
        deploy_root, manifest_path, lockfile, user_scope=user_scope
    ):
        reason = hook_cleanup_refusal(json_path, sidecar, root)
        if reason is not None:
            # Lexical: resolving would print where a refused link points.
            shown = json_path.relative_to(deploy_root).as_posix()
            refused.append(f"~/{shown}" if user_scope else shown)
            logger.verbose_detail(f"Hook cleanup refusal for {shown}: {reason}")
    if not refused:
        return
    for shown in refused:
        logger.warning(f"Preserved managed hook path: {shown}")
    logger.error(
        "Uninstall stopped: managed hook cleanup is incomplete; apm.yml, apm.lock.yaml "
        "and deployed files were not changed."
    )
    logger.progress(
        "Replace a linked hook config with a regular file (or repair it), then rerun apm uninstall."
    )
    sys.exit(1)
