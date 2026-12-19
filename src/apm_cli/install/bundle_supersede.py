"""The loose install a native bundle plugin supersedes retires once the plugin loads (#6823).

1.0.0 installed ``apm install <bundle>`` loose: the skill and other primitive files,
the hook entries and the hook scripts, all owned by the local-bundle route. The
candidate installs the same command as a declared, natively registered plugin, so
re-running it would leave both copies active (the hook would run twice). Once the
plugin is registered, the loose install of that bundle retires through the owners
that already retire a local bundle's hooks and lock rows; a loose file goes only
when APM can prove it is the bundle's (its recorded hash is a sealed bundle file's
at the same relative path, and the bytes on disk are unchanged and not a link).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def retire_on_publication(
    ctx: Any, bundle_info: Any, targets: list[Any], *, global_: bool, logger: Any
) -> None:
    """Retire *bundle_info*'s loose install when the command exits with its plugin loaded."""
    root = Path.home() if global_ else Path.cwd()
    ctx.call_on_close(lambda: retire_superseded(bundle_info, targets, root, global_, logger))


def retire_superseded(
    bundle_info: Any, targets: list[Any], root: Path, user_scope: bool, logger: Any
) -> None:
    """Retire the loose install of *bundle_info* in *root* if its native plugin is registered."""
    from apm_cli.core.scope import InstallScope, get_apm_dir

    plugin = str((getattr(bundle_info, "plugin_json", None) or {}).get("name") or "")
    slug = str(bundle_info.package_id)
    if not _registered(root / ".claude" / "settings.json", plugin or slug):
        return  # parked, refused or failed: the loose install stays
    lock_dir = get_apm_dir(InstallScope.USER if user_scope else InstallScope.PROJECT)
    hooks = _retire_hooks(root, targets, slug, lock_dir, user_scope, logger)
    removed, kept, shared = _retire_files(bundle_info, root, lock_dir, user_scope)
    from apm_cli.core.remediation import kept_note

    if shared:
        logger.warning(
            kept_note(
                f"{len(shared)} file(s) from the loose install of local bundle '{slug}'",
                "another local bundle's files are installed in this scope, and the lock "
                "does not record which bundle deployed each file",
                "Remove them yourself if the native plugin replaces them.",
            )
        )
    for path in kept:
        logger.warning(
            kept_note(
                f"{path} from the loose install of local bundle '{slug}'",
                "APM cannot prove it is unchanged since it wrote it",
                "Remove it yourself if the native plugin replaces it.",
            )
        )
    if hooks or removed:
        logger.info(
            f"Retired the loose install of local bundle '{slug}' that its native plugin "
            f"replaces: {len(removed)} file(s){' and its hooks' if hooks else ''}."
        )


def _registered(settings: Path, name: str) -> bool:
    from apm_cli.native_plugins.settings import ENABLED_KEY, NativeSettingsError, read_settings

    try:
        enabled = read_settings(settings).get(ENABLED_KEY)
    except NativeSettingsError:
        return False
    return isinstance(enabled, dict) and any(
        key.split("@", 1)[0] == name and value is True for key, value in enabled.items()
    )


def _retire_hooks(
    root: Path, targets: list[Any], slug: str, lock_dir: Path, user_scope: bool, logger: Any
) -> bool:
    from .local_bundle_hook_scope import bundle_hook_cleanup_targets
    from .local_bundle_hook_trust import retire_bundle_hooks

    cleanup = bundle_hook_cleanup_targets(targets, user_scope=user_scope)
    retired = retire_bundle_hooks(
        root, cleanup, slug, lock_dir=lock_dir, reason=None, logger=logger, user_scope=user_scope
    )
    return bool(retired) and not retired.failed_paths


def _retire_files(bundle_info: Any, root: Path, lock_dir: Path, user_scope: bool):
    """Retire the loose files proven to be *bundle_info*'s; ``(removed, kept, shared)``.

    A claim is the bundle's when its recorded hash is a sealed bundle file's at the
    same bundle-relative path; hook scripts are the hook owner's, never matched here.
    The lock records no bundle per loose file, so while any other loose claim stands
    (another bundle's, or an older version's) a path may be shared: nothing retires
    and the proven files are returned as *shared*. The stale-file owner deletes a file
    only on deployment evidence (a receipt matching the bytes), never through a link
    and never outside the root; an edited, linked or unproven file is kept, and so is
    its lock row.
    """
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
    from apm_cli.utils.diagnostics import DiagnosticCollector

    from .local_bundle_hook_trust import _drop_lock_rows

    lock = getattr(bundle_info, "lockfile", None)
    pack = lock.get("pack") if isinstance(lock, dict) else None
    sealed = pack.get("bundle_files") if isinstance(pack, dict) else None
    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    if not isinstance(sealed, dict) or lockfile is None:
        return [], [], []
    recorded = lockfile.local_deployed_file_hashes
    claims = [claim for claim in lockfile.local_deployed_files if not _hook_path(claim)]
    proven = [c for c in claims if _sealed_at(c, str(recorded.get(c) or ""), sealed)]
    if len(proven) != len(claims):
        return [], [], proven  # another loose claim stands: any proven path may be shared
    if not user_scope:
        from apm_cli.install.overlay_pull_risk import cleanup_keeps

        keep = cleanup_keeps(root, proven)  # a personal overlay's file stays
        proven = [claim for claim in proven if claim not in keep]
    if not proven:
        return [], [], []
    diagnostics = DiagnosticCollector()
    evidence = DeploymentEvidence.collect(
        root,
        user_scope=user_scope,
        lockfile=lockfile,
        lockfile_root=lock_dir,
        diagnostics=diagnostics,
        kept=(),
    )
    cleanup = remove_stale_deployed_files(
        proven,
        root,
        dep_key=str(bundle_info.package_id),
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence,
        recorded_hashes=dict(recorded),
        user_scope=user_scope,
    )
    if cleanup.deleted_targets:
        BaseIntegrator.cleanup_empty_parents(cleanup.deleted_targets, root)
    gone = set(cleanup.deleted) | {c for c in proven if not _present(root, c)}
    if gone:
        _drop_lock_rows(lock_dir, gone)
    return sorted(gone), sorted(set(proven) - gone), []


def _hook_path(claim: str) -> bool:
    """A hook script a bundle deployed (``<root>/hooks/<slug>/...``): the hook owner's."""
    return "hooks" in Path(claim).parts[:-1]


def _sealed_at(claim: str, digest: str, sealed: dict) -> bool:
    digest = digest.removeprefix("sha256:")
    return bool(digest) and any(
        claim.endswith(f"/{rel}") and digest == str(value).removeprefix("sha256:")
        for rel, value in sealed.items()
    )


def _present(root: Path, claim: str) -> bool:
    path = Path(os.path.expanduser(claim))
    path = path if path.is_absolute() else root / path
    return os.path.lexists(path)
