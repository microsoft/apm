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

from .skill_read_overlap import AFTER_RETIRE


def retire_on_publication(
    ctx: Any, bundle_info: Any, targets: list[Any], *, global_: bool, logger: Any
) -> None:
    """Retire *bundle_info*'s loose install when the command exits with its plugin loaded.

    Reports that read the deployed files (``AFTER_RETIRE`` in ``ctx.meta``) run after
    the retirement, so they never name a loose file this command removes.
    """
    from apm_cli.core.scope import InstallScope, get_deploy_root

    root = get_deploy_root(InstallScope.USER if global_ else InstallScope.PROJECT)
    after: list = ctx.meta.setdefault(AFTER_RETIRE, [])

    def _close() -> None:
        from apm_cli.claude_plugins.registrar import PUBLISHED_NATIVE

        published = ctx.meta.get(PUBLISHED_NATIVE, {})
        retire_superseded(bundle_info, targets, root, global_, logger, published=published)
        for report in after:
            report()

    ctx.call_on_close(_close)


def retire_superseded(
    bundle_info: Any,
    targets: list[Any],
    root: Path,
    user_scope: bool,
    logger: Any,
    *,
    published: dict[str, str] | None = None,
) -> None:
    """Retire the loose install of *bundle_info* in *root* only when this command proved
    its native plugin registered (fail closed): this command's registration committed it
    under a marketplace, that exact ``name@marketplace`` is enabled, and this bundle's own
    lock row records the same binding. A same-named plugin enabled from another
    marketplace (even beside this one), or a parked, refused, failed or rolled-back
    registration, retires nothing."""
    from apm_cli.core.scope import InstallScope, get_apm_dir

    plugin = str((getattr(bundle_info, "plugin_json", None) or {}).get("name") or "")
    slug = str(bundle_info.package_id)
    from apm_cli.native_plugins.scopes import CLAUDE, settings_path

    name = plugin or slug
    marketplace = (published or {}).get(name)
    lock_dir = get_apm_dir(InstallScope.USER if user_scope else InstallScope.PROJECT)
    # The settings the registrar wrote: CLAUDE_CONFIG_DIR's at user scope.
    settings = settings_path(CLAUDE, user_scope=user_scope, project_root=root)
    if not (
        marketplace
        and _registered(settings, name, marketplace)
        and _locked_binding(lock_dir, name, marketplace)
    ):
        return  # parked, refused, failed or another marketplace's: the loose install stays
    hooks = _retire_hooks(root, targets, slug, lock_dir, user_scope, logger)
    others = _another_bundle_stands(root, targets, lock_dir, slug, user_scope)
    removed, kept, shared = _retire_files(bundle_info, root, lock_dir, user_scope, others)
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
    if removed:
        logger.info(
            f"Retired {len(removed)} file(s) from the loose install of local bundle "
            f"'{slug}'; its native plugin now provides them. If another local bundle "
            "installed the same files, re-run its install."
        )
    elif hooks:
        logger.info(
            f"Retired the hooks from the loose install of local bundle '{slug}'; its "
            "native plugin now provides them."
        )


def _registered(settings: Path, name: str, marketplace: str) -> bool:
    from apm_cli.native_plugins.settings import ENABLED_KEY, NativeSettingsError, read_settings

    try:
        enabled = read_settings(settings).get(ENABLED_KEY)
    except NativeSettingsError:
        return False
    if not isinstance(enabled, dict) or enabled.get(f"{name}@{marketplace}") is not True:
        return False
    # A same-named plugin enabled from another marketplace may be what the harness loads.
    return not any(
        key.startswith(f"{name}@") and key != f"{name}@{marketplace}" and value
        for key, value in enabled.items()
        if isinstance(key, str)
    )


def _locked_binding(lock_dir: Path, name: str, marketplace: str) -> bool:
    """Whether a local row of the scope's lock records the native plugin *name* under
    *marketplace*: this bundle's own registration, not a same-named one."""
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    return lockfile is not None and any(
        dep.source == "local"
        and dep.native_plugin is not None
        and dep.native_plugin.name == name
        and dep.native_plugin.marketplace == marketplace
        for dep in lockfile.dependencies.values()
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


def _retire_files(bundle_info: Any, root: Path, lock_dir: Path, user_scope: bool, others: bool):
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
    slug = str(bundle_info.package_id)
    others = others or any(_hook_slug(c) not in (None, slug) for c in lockfile.local_deployed_files)
    if others or len(proven) != len(claims):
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


def _another_bundle_stands(
    root: Path, targets: list[Any], lock_dir: Path, slug: str, user_scope: bool
) -> bool:
    """Whether any record names a local bundle other than *slug* in this scope.

    The lock records no bundle per loose file, so the bundle's files retire only
    when it is provably the scope's sole loose bundle: no other bundle's hook
    marker, Markdown hook record, approval key, pending record or compile staging
    slug. A record APM cannot read counts as another bundle (it keeps everything).
    """
    try:
        return bool(_other_bundle_slugs(root, targets, lock_dir, user_scope) - {slug})
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
        return True


def _other_bundle_slugs(
    root: Path, targets: list[Any], lock_dir: Path, user_scope: bool
) -> set[str]:
    from apm_cli.core.scope import scope_manifest_path
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.security.executables import load_project_executables, load_user_executables

    from .local_bundle_hook_scope import bundle_hook_cleanup_targets
    from .local_bundle_hook_trust import deployed_bundle_hook_keys, local_bundle_paths
    from .local_bundle_markdown_hooks import _records
    from .local_bundle_pending import recorded_bundle_slugs

    cleanup = bundle_hook_cleanup_targets(targets, user_scope=user_scope)
    slugs = set(deployed_bundle_hook_keys(root, cleanup, local_bundle_paths(lock_dir)))
    slugs |= {record.slug for record in _records(root, cleanup)}
    slugs |= set(recorded_bundle_slugs(lock_dir))
    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    slugs |= set(lockfile.local_staging_slugs()) if lockfile is not None else set()
    if user_scope:
        allow = load_user_executables(migrate_legacy=False)[0]
    else:
        allow = load_project_executables(scope_manifest_path(root, user_scope=False))[0]
    slugs |= {key.split("#", 1)[0] for key in allow if "#" in key and "@sha256:" in key}
    return slugs


def _hook_path(claim: str) -> bool:
    """A hook script a bundle deployed (``<root>/hooks/<slug>/...``): the hook owner's."""
    return "hooks" in Path(claim).parts[:-1]


def _hook_slug(claim: str) -> str | None:
    """The bundle a hook-script row names (``<root>/hooks/<slug>/...``), else ``None``."""
    parts = Path(claim).parts
    index = parts.index("hooks") if "hooks" in parts[:-1] else -1
    return parts[index + 1] if 0 <= index < len(parts) - 2 else None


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
