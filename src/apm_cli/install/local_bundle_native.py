"""The native side of the local-bundle trust owner: plugin-root artifacts (#6823).

A bundle made by ``apm pack --format claude-plugin`` whose hooks or MCP
servers run from ``${CLAUDE_PLUGIN_ROOT}`` loads in Claude Code only as a
plugin: Claude sets the variable for a plugin root. For a Claude target, such
a bundle is registered natively instead of deployed loose (one route per
bundle, never both):

- The projection is every non-executable file plus ONLY the executables the
  local-bundle trust owner approved for the bundle's content-bound key
  (``name#version@sha256``, the same ``package_type_approved`` decision the
  loose route asks). An unapproved type is absent and named once.
- Every copied byte is read through :mod:`apm_cli.utils.sealed_files` against
  the bundle's ``pack.bundle_files`` digests, which the approval key binds:
  a changed file is not published and is named.
- The copy, its catalog and the Claude settings declaration go through the
  ``native_plugins`` primitives under this route's own plugins directory and
  marketplace, never the declared registrar or a lock dependency row.
- A machine-local receipt records what this route wrote, so revocation
  (:func:`retire_unadmitted_bundle_natives`, from the scope re-check) and
  ``apm uninstall <bundle>`` (:func:`retire_bundle_native`) remove exactly that.
- When apm.yml declares the same native plugin, the declared route wins: this
  route retires its own registration and copy, and says so.

A bundle without ``.claude-plugin/plugin.json`` keeps the skip-and-name guard
(deferred, #6823).
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .local_bundle_native_inventory import (  # the executable inventory's owner
    _CANVAS,
    _HOOKS,
    _LSP,
    _MCP,
    _bundle_relative,
    _canvas_files,
    _executables,
    _hook_files,
    _json,
    _markdown_hooks,
    _native_servers,
    _scripts,
    _unshared,
)
from .local_bundle_native_receipt import (  # the receipt layer's owner
    _CLAUDE,
    BUNDLE_PLUGINS_RELATIVE,
    BundleNativeError,
    _binding,
    _Receipt,
    _settings_file,
    _suppress_copilot,
    _sync_registry,
    _write_settings,
)

_MANIFESTS = ("plugin.json", ".claude-plugin/plugin.json")
_NEVER_COPIED = frozenset({"apm.lock.yaml", "apm.yml"})


@dataclass
class NativeBundlePlan:
    """What the trust owner decided for one bundle's native registration."""

    slug: str
    name: str
    key: str | None
    approved: frozenset[str]
    """Executable types present and approved (``hooks``, ``mcp``, ``lsp``, ``canvas``)."""
    withheld: frozenset[str]
    """Executable types present and not approved: absent from the projection."""
    loose_targets: list[Any]
    """The resolved targets other than Claude, which keep the loose route."""
    declared: bool = False
    """apm.yml declares the same native plugin: the declared route wins."""
    files: dict[str, str] = field(default_factory=dict)
    source: Path | None = None
    """The bundle directory the projection reads (preflight and publication alike)."""
    staged: tuple[Path, str] | None = None
    """The verified projection and its fingerprint, built before any write (#6826)."""


# -- planning ----------------------------------------------------------------


# The slug whose Claude install now takes the loose route: its native registration, if
# any, retires once the install publishes (#6826 GSPx7).
_LOOSE_FOR_CLAUDE: ContextVar[str | None] = ContextVar("apm_bundle_loose_claude", default=None)


def plan_native_route(bundle_info: Any, targets: list[Any], **plan: Any) -> tuple[Any, list[Any]]:
    """``(native plan, loose targets)``: a native Claude bundle gets no loose copy (#6823)."""
    native = plan_bundle_native(bundle_info, targets, **plan)
    claude = any(getattr(target, "name", None) == _CLAUDE for target in targets)
    _LOOSE_FOR_CLAUDE.set(str(plan["slug"]) if native is None and claude else None)
    return native, (targets if native is None else native.loose_targets)


def plan_bundle_native(
    bundle_info: Any,
    targets: list[Any],
    *,
    slug: str,
    approval_key: str | None,
    allow_executables: Any,
    user_scope: bool,
    logger: Any,
    deploy_root: Path,
) -> NativeBundlePlan | None:
    """Decide whether *bundle_info* goes native for Claude; None keeps today's route.

    Runs after ``admit_bundle``: a refused bundle never reaches it. *deploy_root* is the
    install's own root (the handler's), where publication writes.
    """
    from apm_cli.native_plugins.record import is_safe_plugin_name

    if not native_eligible(bundle_info, targets, user_scope=user_scope):
        return None
    source = bundle_info.source_dir
    files = _bundle_files(bundle_info) or {}
    manifest = _json(source / ".claude-plugin" / "plugin.json")
    name = manifest.get("name") if isinstance(manifest, dict) else None
    if not is_safe_plugin_name(name):
        return None
    _refuse_unvetted_capability(source, manifest, slug, logger)
    present = _executables(source, files, manifest)
    unmodeled = _native_servers(source, manifest)[1]
    if unmodeled:
        from apm_cli.install.errors import InstallFailureAlreadyRendered

        logger.error(
            f"Local bundle '{slug}' declares MCP {unmodeled[0]}, which APM cannot read, so it "
            "cannot be checked or withheld; nothing was registered. Repack the bundle with "
            "servers in .mcp.json or plugin.json."
        )
        raise InstallFailureAlreadyRendered(f"unmodeled MCP entry in local bundle '{slug}'")
    loose = [target for target in targets if getattr(target, "name", None) != _CLAUDE]
    if _declared_natively(name, user_scope=user_scope):
        logger.warning(
            f"Local bundle '{slug}' provides native plugin '{name}', which apm.yml also "
            "declares: the declared install owns it, so the bundle is not registered for Claude."
        )
        return NativeBundlePlan(
            slug, name, approval_key, frozenset(), frozenset(), loose, True, files
        )
    _refuse_rebound_alias(slug, name, deploy_root, user_scope=user_scope, logger=logger)
    _warn_loose_hooks(slug, targets, deploy_root, user_scope=user_scope, logger=logger)
    approved = frozenset(t for t in present if _approved(allow_executables, approval_key, t))
    withheld = frozenset(present) - approved
    if approval_key is not None:
        from apm_cli.security.executables import local_bundle_approval_hint

        for exec_type in sorted(withheld):
            logger.warning(
                f"Skipped bundle {exec_type.upper()} from {slug} in native plugin '{name}'. "
                + local_bundle_approval_hint(approval_key, exec_type, user_scope=user_scope)
            )
    plan = NativeBundlePlan(
        slug, name, approval_key, approved, withheld, loose, False, files, Path(source)
    )
    _stage_or_refuse(plan, deploy_root, user_scope=user_scope, logger=logger)
    return plan


def _stage_or_refuse(
    plan: NativeBundlePlan, deploy_root: Path, *, user_scope: bool, logger: Any
) -> None:
    """Every native refusal, before the loose route writes anything (#6826 Nu6H, Law C):
    an unusable receipt, another bundle's claim on the name, an unverified projection
    and an unowned plugin folder. The verified projection is kept for publication.

    cost: the projection publication built anyway, moved earlier; nothing more.
    """
    import weakref

    try:
        receipt = _Receipt.load(deploy_root, user_scope=user_scope)
        receipt.verify(deploy_root, user_scope=user_scope)
        _refuse_claimed(receipt, plan)
        staging, fingerprint = _staged_projection(plan, plan.source)
        weakref.finalize(plan, shutil.rmtree, str(staging), True)  # a run that never publishes
        plan.staged = (staging, fingerprint)
        target = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE / plan.name
        owned = receipt.plugins.get(plan.slug, {}).get("name") == plan.name
        if target.exists() and not owned:
            _refuse_unowned(target, fingerprint, _native_digest())
    except _native_errors() as exc:
        _refused(plan, logger, exc)


def _refuse_rebound_alias(
    slug: str, name: str, root: Path, *, user_scope: bool, logger: Any
) -> None:
    """Refuse, before any write, an ``--as`` name already registering another plugin:
    its receipt row is that plugin's only uninstall and revocation evidence (#6826)."""
    bound = _Receipt.load(root, user_scope=user_scope).plugins.get(slug, {}).get("name")
    if bound is not None and bound != name:
        from apm_cli.install.errors import InstallFailureAlreadyRendered

        logger.error(
            f"Local bundle '{slug}' already registers native plugin '{bound}'; uninstall "
            f"'{slug}' first or install '{name}' under another --as name. Nothing was written."
        )
        raise InstallFailureAlreadyRendered(f"--as '{slug}' is bound to native plugin '{bound}'")


def _refuse_unvetted_capability(source: Path, manifest: dict, slug: str, logger: Any) -> None:
    """The declared route's capability and containment verdict, before any write (#6826)."""
    from apm_cli.claude_plugins.admission import _unsupported_capability

    unsupported = _unsupported_capability(source, manifest, route="local-bundle")
    if unsupported is not None:
        from apm_cli.install.errors import InstallFailureAlreadyRendered

        logger.error(
            f"Local bundle '{slug}' cannot be registered for Claude: {unsupported.why}; "
            f"nothing was written. {unsupported.step}."
        )
        raise InstallFailureAlreadyRendered(f"unvetted native capability in '{slug}'")


def uninstall_by_name_remedy(*, user_scope: bool) -> Any:
    """The one remedy that uninstalls an installed local bundle by its name, per scope."""
    from apm_cli.core.remediation import LOCAL_BUNDLE_UNINSTALL_BY_NAME

    if user_scope:
        return LOCAL_BUNDLE_UNINSTALL_BY_NAME.with_command("apm uninstall -g <installed-name>")
    return LOCAL_BUNDLE_UNINSTALL_BY_NAME


def _warn_loose_hooks(
    slug: str, targets: list[Any], root: Path, *, user_scope: bool, logger: Any
) -> None:
    """Name an earlier loose install's Claude hooks: with the native plugin they load twice.

    Retiring them on this transition is a carry-over (#6823); until then one
    line names the step that removes them.
    """
    from apm_cli.install.local_bundle_hook_trust import deployed_bundle_hook_keys

    claude = [target for target in targets if getattr(target, "name", None) == _CLAUDE]
    try:
        loose = slug in deployed_bundle_hook_keys(root, claude)
    except (OSError, ValueError):
        return
    if not loose:
        return
    remedy = uninstall_by_name_remedy(user_scope=user_scope)
    logger.warning(
        f"Local bundle '{slug}' still has Claude hooks from an earlier install; with its "
        f"native plugin they would run twice. {remedy.sentence()} Then install it again."
    )


def native_eligible(bundle_info: Any, targets: list[Any], *, user_scope: bool) -> bool:
    """Whether Claude needs this bundle registered: content the loose route cannot load.

    A complete Claude plugin (``.claude-plugin/plugin.json``, verified digests)
    with an MCP server run from ``${CLAUDE_PLUGIN_ROOT}``, or a hook command
    whose plugin-root reference the loose route cannot rewrite. Every other
    bundle keeps the loose route unchanged, as does a project install rooted at
    HOME, whose plugins root and settings are the user scope's own.
    """
    from apm_cli.deps.plugin_root_render import contains_plugin_root
    from apm_cli.install.hook_script_refs import hook_commands
    from apm_cli.install.local_bundle_hook_roots import hook_command_rewritable

    if not any(getattr(target, "name", None) == _CLAUDE for target in targets):
        return False
    if not user_scope and Path.cwd().resolve() == Path.home().resolve():
        return False
    source = getattr(bundle_info, "source_dir", None)
    files = _bundle_files(bundle_info)
    if source is None or files is None or ".claude-plugin/plugin.json" not in files:
        return False
    manifest = _json(source / ".claude-plugin" / "plugin.json")
    if not isinstance(manifest, dict):
        return False
    present = _executables(source, files, manifest)
    if contains_plugin_root(present.get(_MCP) or {}):
        return True
    return any(
        not hook_command_rewritable(command, source)
        for command in hook_commands(present.get(_HOOKS) or {})
    )


def only_claude(targets: list[Any]) -> bool:
    """Whether Claude is the only resolved target: the loose route then gets nothing."""
    return all(getattr(target, "name", None) == _CLAUDE for target in targets)


class _Quiet:
    """A logger that names nothing: the native route ships what the guard would skip."""

    def warning(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def guarded_servers(
    servers: list[Any],
    bundle_info: Any,
    targets: list[Any],
    *,
    bundle_arg: str,
    user_scope: bool,
    logger: Any,
) -> tuple[list[Any], list[Any] | None]:
    """``(loose servers, servers policy and the pending record judge, or None)``.

    The loose route never gets a plugin-root server (``refuse_plugin_root_servers``);
    a native-eligible bundle ships them in its plugin, so org policy judges every
    one of them before anything is written (#6823).
    """
    from apm_cli.install.bundle_route import refuse_plugin_root_servers

    loose = refuse_plugin_root_servers(
        servers,
        bundle_arg=bundle_arg,
        archive=bundle_info.is_archive,
        logger=guard_logger(bundle_info, targets, logger, user_scope=user_scope),
        user_scope=user_scope,
    )
    if not native_eligible(bundle_info, targets, user_scope=user_scope):
        return loose, None
    # Every server the plugin would start, inline manifest forms included, is judged.
    judged = {_declaration(server) for server in servers}
    native = [s for s in native_policy_subjects(bundle_info) if _declaration(s) not in judged]
    _refuse_same_name([*servers, *native], bundle_arg, logger)
    return loose, [*servers, *native]


def guarded_lsp_servers(
    servers: list[Any],
    bundle_info: Any,
    targets: list[Any],
    *,
    bundle_arg: str,
    user_scope: bool,
    logger: Any,
) -> tuple[list[Any], list[Any]]:
    """``(loose LSP servers, every LSP server the pending record names)`` (#6847).

    The loose route never gets a plugin-root server; a native-eligible bundle ships
    it in its plugin, so the record names it for ``apm approve`` and a Claude-only
    install names no skip.
    """
    from apm_cli.install.bundle_route import refuse_plugin_root_servers

    loose = refuse_plugin_root_servers(
        servers,
        bundle_arg=bundle_arg,
        archive=bundle_info.is_archive,
        logger=guard_logger(bundle_info, targets, logger, user_scope=user_scope),
        kind="LSP",
        user_scope=user_scope,
    )
    if not native_eligible(bundle_info, targets, user_scope=user_scope):
        return loose, loose
    named = {server.name for server in servers}  # inline manifest servers too (#6847 :138)
    return loose, [*servers, *(s for s in _native_lsp(bundle_info) if s.name not in named)]


def _native_lsp(bundle_info: Any) -> list[Any]:
    """The LSP servers the native plugin would start, as dependencies."""
    from apm_cli.deps.plugin_parser import lsp_servers_to_apm_deps
    from apm_cli.models.dependency.lsp import LSPDependency

    source = Path(bundle_info.source_dir)
    manifest = _json(source / ".claude-plugin" / "plugin.json")
    present = _executables(
        source, _bundle_files(bundle_info) or {}, manifest if isinstance(manifest, dict) else {}
    )
    specs = lsp_servers_to_apm_deps(present.get(_LSP) or {}, source, warn_on_invalid=False)
    return [LSPDependency.from_dict(spec) for spec in specs]


def _declaration(server: Any) -> tuple[Any, ...]:
    """Everything a declaration sets that Claude would run (#6826 round 2)."""

    def frozen(value: Any) -> str:  # empty and absent are the same; any shape hashes
        return json.dumps(value or None, sort_keys=True, default=str)

    settings = (server.args, server.env, server.headers)
    return (server.name, server.transport, server.url, server.command, *map(frozen, settings))


def _refuse_same_name(servers: list[Any], bundle_arg: str, logger: Any) -> None:
    """Refuse two different declarations of one server name (#6847 :249).

    Claude may start either, while org policy judges one declaration per name.
    """
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.utils.diagnostics import printable_ascii_text

    seen: dict[str, Any] = {}
    for server in servers:
        first = seen.setdefault(server.name, server)
        if _declaration(first) == _declaration(server):
            continue
        name = printable_ascii_text(server.name)
        logger.error(
            f"Local bundle {bundle_arg} declares MCP server '{name}' twice with different "
            f"settings ({first.transport} and {server.transport}); Claude may start either, "
            "so policy cannot judge it. Nothing was registered. Keep one declaration per "
            "server name, then repack the bundle."
        )
        raise InstallFailureAlreadyRendered(f"MCP server '{name}' declared twice")


def guard_logger(bundle_info: Any, targets: list[Any], logger: Any, *, user_scope: bool) -> Any:
    """The logger the plugin-root guard names skips with (#6823).

    A Claude-only install of a native-eligible bundle registers the plugin, so
    the guard's "registers no plugin" skip would be false: it is not printed.
    """
    native = only_claude(targets) and native_eligible(bundle_info, targets, user_scope=user_scope)
    return _Quiet() if native else logger


def _approved(allow_map: Any, key: str | None, exec_type: str) -> bool:
    """The trust owner's own decision for this exact bundle key (``package_type_approved``)."""
    from apm_cli.security.executables import exec_map_authorizes_all, package_type_approved

    if exec_map_authorizes_all(allow_map):
        return True
    return key is not None and package_type_approved(allow_map, (key,), exec_type)


def _bundle_files(bundle_info: Any) -> dict[str, str] | None:
    """``pack.bundle_files`` (relative path -> sha256): the digests the key binds."""
    lock = getattr(bundle_info, "lockfile", None)
    pack = lock.get("pack") if isinstance(lock, dict) else None
    files = pack.get("bundle_files") if isinstance(pack, dict) else None
    if not isinstance(files, dict) or not files:
        return None
    return {str(path): str(digest) for path, digest in files.items()}


def native_policy_subjects(bundle_info: Any) -> list[Any]:
    """The MCP servers the native plugin would start, as org policy subjects."""
    from apm_cli.models.dependency.mcp import MCPDependency

    source = bundle_info.source_dir
    manifest = _json(source / ".claude-plugin" / "plugin.json")
    from apm_cli.deps.plugin_parser import claude_native_mcp_servers

    # Every occurrence, never one per name: Claude may start any of them (#6847 :249).
    servers, _unmodeled = claude_native_mcp_servers(
        source, manifest if isinstance(manifest, dict) else {}
    )
    return [
        MCPDependency(
            name=server["name"],
            transport=server["transport"],
            registry=False,
            url=server["url"],
            command=server["command"],
            args=server["spec"].get("args"),
            env=server["spec"].get("env"),
            headers=server["spec"].get("headers"),
        )
        for server in servers
    ]


def _declared_natively(name: str, *, user_scope: bool) -> bool:
    """Whether the scope's lockfile records a declared native plugin named *name*."""
    from apm_cli.core.scope import InstallScope, get_apm_dir
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    try:
        lock = LockFile.read(get_lockfile_path(get_apm_dir(scope)))
    except Exception:
        return False
    return name in _claude_declared(lock)


def _claude_declared(lockfile: Any) -> frozenset[str]:
    """Native plugin names *lockfile* declares for Claude; a Copilot-only row owns no
    Claude copy, so it never retires or blocks a bundle registration (#6826 GSPzD)."""
    from apm_cli.install.target_governance import native_row_harnesses

    if lockfile is None:
        return frozenset()
    return frozenset(
        locked.native_plugin.name
        for locked in lockfile.dependencies.values()
        if locked.native_plugin is not None and _CLAUDE in native_row_harnesses(locked)
    )


# -- the receipt -------------------------------------------------------------


# -- publishing --------------------------------------------------------------


def publish_bundle_native(
    plan: NativeBundlePlan,
    bundle_info: Any,
    *,
    deploy_root: Path,
    user_scope: bool,
    logger: Any,
) -> None:
    """Copy the approved projection, register it for Claude, and record the receipt."""
    from apm_cli.native_plugins.layout import deploy_plugin, discard_replaced
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    receipt = _Receipt.load(deploy_root, user_scope=user_scope)
    receipt.verify(deploy_root, user_scope=user_scope)
    if plan.declared:
        if plan.slug in receipt.plugins:
            retire_bundle_native(
                plan.slug,
                deploy_root=deploy_root,
                user_scope=user_scope,
                logger=logger,
                reason="apm.yml declares it",
            )
        return
    _refuse_claimed(receipt, plan)
    root = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE
    fresh = not (root / plan.name).exists()
    owned = receipt.plugins.get(plan.slug, {}).get("name") == plan.name
    # The rollback snapshot comes first: a settings file it cannot read deploys nothing.
    undo = _Undo(receipt, root, plan.name, deploy_root=deploy_root, user_scope=user_scope)
    staging, fingerprint = plan.staged or _staged_projection(plan, Path(bundle_info.source_dir))
    plan.staged = None
    try:
        if not (fresh or owned):
            _refuse_unowned(root / plan.name, fingerprint, compute_native_plugin_hash)
        deployment = deploy_plugin(
            root, plan.name, staging, fingerprint, compute_native_plugin_hash
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    try:
        _declare(receipt, plan, fingerprint, root, deploy_root=deploy_root, user_scope=user_scope)
    except Exception:
        # One unit: the copy, the catalog and the settings go back as they were.
        undo.restore(deployment, fresh=fresh)
        raise
    if deployment.replaced is not None:
        discard_replaced(root, deployment.replaced)
    _sync_registry(receipt, root, user_scope=user_scope, logger=logger)
    shipped = ", ".join(sorted(plan.approved)) or "no executables"
    logger.success(
        f"Registered native plugin '{plan.name}' from local bundle '{plan.slug}' "
        f"for Claude ({shipped})",
        symbol="check",
    )


def native_projected_writes(
    plan: NativeBundlePlan | None, deploy_root: Path, *, user_scope: bool
) -> tuple[str, ...]:
    """The files :func:`publish_bundle_native` writes, as ``unmanaged_files`` judges them.

    Every file of the plugin copy (the list publication writes), its catalog,
    the Claude settings declaration and, at project scope, the Copilot
    suppression. Nothing for a declared plugin, which this route only retires.
    """
    if plan is None or plan.declared:
        return ()
    from apm_cli.install.config_writes import _client_root_label, _project_relative
    from apm_cli.native_plugins.layout import CATALOG_RELATIVE
    from apm_cli.native_plugins.scopes import COPILOT, settings_path

    root = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE
    retained = _retained_files(plan, plan.source) if plan.source is not None else []
    paths = [
        # Each file the copy writes, so a rule on a path inside the plugin sees it.
        *(root / plan.name / relative for relative in retained or [""]),
        root / CATALOG_RELATIVE,
        _settings_file(deploy_root, user_scope=user_scope),
    ]
    if not user_scope:
        paths.append(settings_path(COPILOT, user_scope=False, project_root=Path(deploy_root)))
    found = (_project_relative(p, Path(deploy_root)) or _client_root_label(p) for p in paths)
    return tuple(rel for rel in found if rel is not None)


def _native_errors() -> tuple[type[BaseException], ...]:
    from apm_cli.native_plugins.layout import NativeLayoutError
    from apm_cli.native_plugins.settings import NativeSettingsError

    return (BundleNativeError, NativeLayoutError, NativeSettingsError, OSError)


def _native_digest() -> Callable[[Path], str]:
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    return compute_native_plugin_hash


def _refused(plan: NativeBundlePlan, logger: Any, exc: BaseException) -> None:
    """Name the refusal once; the install fails with it already rendered."""
    from apm_cli.install.errors import InstallFailureAlreadyRendered

    logger.error(f"Native plugin '{plan.name}' from local bundle '{plan.slug}': {exc}")
    raise InstallFailureAlreadyRendered(str(exc)) from exc


def _refuse_claimed(receipt: _Receipt, plan: NativeBundlePlan) -> None:
    claimed = sorted(
        slug
        for slug, record in receipt.plugins.items()
        if record.get("name") == plan.name and slug != plan.slug
    )
    if claimed:
        raise BundleNativeError(
            f"native plugin '{plan.name}' is already registered from local bundle "
            f"'{claimed[0]}'; uninstall that bundle first. Nothing was written."
        )


def _staged_projection(plan: NativeBundlePlan, source: Path | None) -> tuple[Path, str]:
    """The verified projection in a fresh staging folder, and its fingerprint."""
    staging = Path(tempfile.mkdtemp(prefix="apm-bundle-native-"))
    try:
        _project(plan, Path(source or "."), staging, slug=plan.slug)
        return staging, _native_digest()(staging)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _refuse_unowned(target: Path, fingerprint: str, digest: Callable[[Path], str]) -> None:
    """A plugin folder no receipt owns is replaced only by its own bytes, never discarded."""
    if target.is_dir() and not target.is_symlink() and digest(target) == fingerprint:
        return
    raise BundleNativeError(
        f"{BUNDLE_PLUGINS_RELATIVE}/{target.name} already exists and no local-bundle receipt "
        "owns it; move it aside, then install again. Nothing was written."
    )


def publish_or_refuse(
    plan: NativeBundlePlan | None,
    bundle_info: Any,
    *,
    deploy_root: Path,
    user_scope: bool,
    logger: Any,
) -> None:
    """:func:`publish_bundle_native` (nothing without a plan); a failure fails the install.

    Without a plan, a slug whose Claude install now takes the loose route retires the
    native registration an earlier version made, so Claude loads one route (#6826).
    """
    if plan is None:
        slug, _ = _LOOSE_FOR_CLAUDE.get(), _LOOSE_FOR_CLAUDE.set(None)
        if slug and slug in (native_bundle_slugs(deploy_root, user_scope=user_scope) or ()):
            reason = "the bundle now takes the loose route for Claude"
            retire_bundle_native(
                slug, deploy_root=deploy_root, user_scope=user_scope, logger=logger, reason=reason
            )
        return
    try:
        publish_bundle_native(
            plan, bundle_info, deploy_root=deploy_root, user_scope=user_scope, logger=logger
        )
    except _native_errors() as exc:
        _refused(plan, logger, exc)
    if not user_scope and not plan.declared:
        from apm_cli.install.local_bundle_handler import _bootstrap_project_manifest

        # A native-only install deploys no loose file, yet uninstall needs apm.yml.
        _bootstrap_project_manifest(logger)


class _Undo:
    """What :func:`publish_bundle_native` restores when its declaration fails."""

    def __init__(
        self, receipt: _Receipt, root: Path, name: str, *, deploy_root: Path, user_scope: bool
    ) -> None:
        from apm_cli.native_plugins.settings import snapshot_settings

        self.root, self.name = root, name
        self.marketplace = receipt.marketplace
        # A catalog already there is never this publish's to delete (#6826 round 2).
        self.catalog = root / ".claude-plugin" / "marketplace.json"
        self.catalog_existed = self.catalog.is_file() or self.catalog.is_symlink()
        self.names = receipt.names()
        self.settings = (
            Path(receipt.settings)
            if receipt.plugins
            else _settings_file(deploy_root, user_scope=user_scope)
        )
        self.snapshot = snapshot_settings(self.settings)
        self.copilot: Path | None = None
        if not user_scope:
            from apm_cli.native_plugins.scopes import COPILOT, settings_path

            self.copilot = settings_path(COPILOT, user_scope=False, project_root=Path(deploy_root))
            self.copilot_snapshot = snapshot_settings(self.copilot)

    def restore(self, deployment: Any, *, fresh: bool) -> None:
        from apm_cli.native_plugins.layout import prune_empty, restore_replaced, write_catalog
        from apm_cli.native_plugins.settings import restore_settings
        from apm_cli.utils.path_security import safe_rmtree

        restore_settings(self.settings, self.snapshot)
        if self.copilot is not None:
            restore_settings(self.copilot, self.copilot_snapshot)
        if self.marketplace:
            write_catalog(self.root, self.marketplace, self.names, owned=True)
        elif not self.catalog_existed and self.catalog.is_file() and not self.catalog.is_symlink():
            self.catalog.unlink()
        if deployment.replaced is not None:
            restore_replaced(self.root, self.name, deployment.replaced)
        elif fresh and deployment.changed and (self.root / self.name).is_dir():
            safe_rmtree(self.root / self.name, self.root)
        if self.root.is_dir():
            prune_empty(self.root)


def _retained_files(plan: NativeBundlePlan, source: Path) -> list[str]:
    """The bundle files the projection copies, in order: the one list the unmanaged-files
    preflight judges and publication writes (#6826)."""
    manifest = _json(source / ".claude-plugin" / "plugin.json") or {}
    hook_files = _hook_files(plan.files, manifest)
    withheld_files: set[str] = set()
    if _HOOKS in plan.withheld:
        withheld_files.update(_markdown_hooks(source, plan.files))
        withheld_files.update(hook_files)  # every configuration Claude would load
        if hook_files:
            retained = json.dumps(
                {t: v for t, v in _executables(source, plan.files, manifest).items() if t != _HOOKS}
            )
            withheld_files.update(
                script
                for relative in hook_files
                for script in _scripts(_json(source / relative), plan.files)
                if _unshared(script, retained)
            )
    if _MCP in plan.withheld:
        withheld_files.add(".mcp.json")
    if _LSP in plan.withheld:
        withheld_files.add(".lsp.json")
        if lsp_file := _bundle_relative(manifest.get("lspServers")):
            withheld_files.add(lsp_file)
    if _CANVAS in plan.withheld:
        withheld_files.update(_canvas_files(plan.files))
    return [
        relative
        for relative in sorted(plan.files)
        if relative not in _NEVER_COPIED and relative not in withheld_files
    ]


def _project(plan: NativeBundlePlan, source: Path, staging: Path, *, slug: str) -> None:
    """Write the projection into *staging* from verified bytes only."""
    from apm_cli.utils import sealed_files
    from apm_cli.utils.sealed_probe import verified_bytes

    retained = _retained_files(plan, source)
    sealed_files.seal_image(source, {}, dict(plan.files), owner=slug, key=f"native-bundle:{slug}")
    try:
        for relative in retained:
            try:
                data = verified_bytes(source / relative)
            except sealed_files.SealedImageChangedError as exc:
                raise BundleNativeError(
                    f"{relative} in local bundle '{slug}' changed after it was verified; "
                    "nothing was registered. Repack the bundle, then retry."
                ) from exc
            if data is None:
                raise BundleNativeError(f"{relative} in local bundle '{slug}' is not verified.")
            if relative in _MANIFESTS:
                data = _projected_manifest(data, plan.withheld)
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if (source / relative).stat().st_mode & 0o100:
                target.chmod(0o700)
    finally:
        sealed_files.unseal_image(source)


def _projected_manifest(data: bytes, withheld: frozenset[str]) -> bytes:
    document = json.loads(data.decode("utf-8"))
    if _HOOKS in withheld:
        document.pop("hooks", None)
    if _MCP in withheld:
        document.pop("mcpServers", None)
    if _LSP in withheld:
        document.pop("lspServers", None)
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


def _declare(
    receipt: _Receipt,
    plan: NativeBundlePlan,
    fingerprint: str,
    root: Path,
    *,
    deploy_root: Path,
    user_scope: bool,
) -> None:
    """Write the catalog and the settings declaration, then record them."""
    from apm_cli.native_plugins.layout import write_catalog

    marketplace, path = (
        (receipt.marketplace, receipt.marketplace_path)
        if receipt.plugins
        else _binding(deploy_root, user_scope=user_scope)
    )
    owned = receipt.names()
    names = owned | {plan.name}
    write_catalog(root, marketplace, names, owned=bool(owned))
    settings = (
        Path(receipt.settings)
        if receipt.plugins
        else _settings_file(deploy_root, user_scope=user_scope)
    )
    _write_settings(settings, marketplace, path, names, owned or None)
    _suppress_copilot(
        deploy_root, marketplace, path, names, owned, user_scope=user_scope, first=not owned
    )
    receipt.marketplace, receipt.marketplace_path, receipt.settings = (
        marketplace,
        path,
        str(settings),
    )
    receipt.plugins[plan.slug] = {
        "name": plan.name,
        "fingerprint": fingerprint,
        "key": plan.key,
        "types": sorted(plan.approved),
    }
    receipt.save()


# -- retirement --------------------------------------------------------------


def _kept(subject: str, exc: Exception) -> str:
    """One [!] line: an unusable receipt removes nothing (#6823)."""
    from apm_cli.core.remediation import kept_note

    return kept_note(
        subject,
        f"{exc}; APM removed nothing",
        "Inspect that receipt and the Claude settings entries it names, then retry.",
    )


def native_bundle_slugs(deploy_root: Path, *, user_scope: bool) -> frozenset[str] | None:
    """The local bundles this route registered for *deploy_root*; None when unreadable."""
    try:
        return frozenset(_Receipt.load(deploy_root, user_scope=user_scope).plugins)
    except BundleNativeError:
        return None


def native_bundle_keys(deploy_root: Path, *, user_scope: bool) -> dict[str, str]:
    """``{approval key: slug}`` of this route's registrations (an ``--as`` alias included)."""
    try:
        plugins = _Receipt.load(deploy_root, user_scope=user_scope).plugins
    except BundleNativeError:
        return {}
    return {str(record["key"]): slug for slug, record in plugins.items() if record.get("key")}


def retire_bundle_native(
    slug: str, *, deploy_root: Path, user_scope: bool, logger: Any, reason: str | None = None
) -> bool:
    """Remove *slug*'s copy, catalog entry and settings declaration; False when kept."""
    from apm_cli.native_plugins.layout import retire_plugin, write_catalog
    from apm_cli.utils.content_hash import compute_native_plugin_hash

    try:
        receipt = _Receipt.load(deploy_root, user_scope=user_scope)
        receipt.verify(deploy_root, user_scope=user_scope)
    except BundleNativeError as exc:
        logger.warning(_kept(f"the native plugin of local bundle '{slug}'", exc))
        return False
    record = receipt.plugins.get(slug)
    if record is None:
        return True
    root = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE
    name = str(record["name"])
    owned = receipt.names()
    remaining = receipt.names(without=slug)
    _write_settings(
        Path(receipt.settings), receipt.marketplace, receipt.marketplace_path, remaining, owned
    )
    _suppress_copilot(
        deploy_root,
        receipt.marketplace,
        receipt.marketplace_path,
        remaining,
        owned,
        user_scope=user_scope,
    )
    write_catalog(root, receipt.marketplace, remaining, owned=True)
    removed = retire_plugin(root, name, str(record["fingerprint"]), compute_native_plugin_hash)
    del receipt.plugins[slug]
    receipt.save()
    _sync_registry(receipt, root, user_scope=user_scope, logger=logger)
    because = f" ({reason})" if reason else ""
    if not removed:
        logger.warning(
            f"Unregistered native plugin '{name}' from local bundle '{slug}'{because}, but "
            f"kept {root / name}: it changed since APM wrote it. Remove it by hand."
        )
        return False
    logger.info(f"Retired native plugin '{name}' from local bundle '{slug}'{because}")
    return True


def has_bundle_natives(deploy_root: Path, *, user_scope: bool) -> bool:
    """Whether *deploy_root*'s receipt records a bundle registration (one stat, one read).

    A native-only bundle records no lockfile bundle path, so this receipt is what
    tells a re-check there is something to judge. An unreadable receipt counts: the
    re-check then names it and removes nothing.
    """
    try:
        return bool(_Receipt.load(deploy_root, user_scope=user_scope).plugins)
    except BundleNativeError:
        return True


def unadmitted_bundle_natives(
    deploy_root: Path, allow_provider: Callable[[], Any], *, user_scope: bool
) -> list[tuple[str, str]]:
    """``(slug, reason)`` for each registration its key no longer grants, or apm.yml declares.

    The one judgement install's retirement and ``apm audit --ci`` share. A receipt
    that cannot be read or verified raises :class:`BundleNativeError`.
    """
    receipt = _Receipt.load(deploy_root, user_scope=user_scope)
    receipt.verify(deploy_root, user_scope=user_scope)
    found: list[tuple[str, str]] = []
    allow = None
    for slug, record in sorted(receipt.plugins.items()):
        if _declared_natively(str(record["name"]), user_scope=user_scope):
            found.append((slug, "apm.yml declares it"))
        elif record.get("types"):
            # A gate-off install recorded no key: once the gate is on, nothing grants it.
            allow = allow_provider() if allow is None else allow
            if not all(_approved(allow, record["key"], t) for t in record["types"]):
                found.append((slug, "approval no longer granted"))
    return found


def retire_unadmitted_bundle_natives(
    deploy_root: Path,
    allow_provider: Callable[[], Any],
    *,
    user_scope: bool,
    logger: Any,
    dry_run: bool = False,
) -> None:
    """Retire a registration whose key no longer grants what it ships, or that apm.yml declares."""
    try:
        unadmitted = unadmitted_bundle_natives(deploy_root, allow_provider, user_scope=user_scope)
    except BundleNativeError as exc:
        if logger is not None:
            logger.warning(_kept("local-bundle native plugins", exc))
        return
    for slug, reason in unadmitted:
        if dry_run:
            logger.dry_run_notice(f"Would retire native plugin from local bundle '{slug}'")
            continue
        retire_bundle_native(
            slug, deploy_root=deploy_root, user_scope=user_scope, logger=logger, reason=reason
        )


def yield_to_declared(lockfile: Any, *, deploy_root: Path, user_scope: bool, logger: Any) -> None:
    """Retire each bundle registration of a plugin *lockfile* now declares for Claude."""
    if lockfile is None or deploy_root is None:
        return
    names = _claude_declared(lockfile)
    if not names:
        return
    try:
        receipt = _Receipt.load(deploy_root, user_scope=user_scope)
    except BundleNativeError as exc:
        logger.warning(_kept("local-bundle native plugins", exc))
        return
    for slug, record in sorted(receipt.plugins.items()):
        if str(record["name"]) in names:
            retire_bundle_native(
                slug,
                deploy_root=deploy_root,
                user_scope=user_scope,
                logger=logger,
                reason="apm.yml declares it; the declared install owns it",
            )
