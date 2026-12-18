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

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .local_bundle_native_inventory import (  # the executable inventory's owner
    _CANVAS,
    _HOOKS,
    _LSP,
    _MCP,
    _canvas_files,
    _executables,
    _hook_files,
    _json,
    _markdown_hooks,
    _native_servers,
    _scripts,
    _unshared,
)

BUNDLE_PLUGINS_RELATIVE = ".agents/bundle-plugins"
_PROJECT_PATH = f"./{BUNDLE_PLUGINS_RELATIVE}"
_PROJECT_PREFIX = "apm-p-"
_USER_PREFIX = "apm-b-"
_RECEIPT_VERSION = 1
_CLAUDE = "claude"
_MANIFESTS = ("plugin.json", ".claude-plugin/plugin.json")
_NEVER_COPIED = frozenset({"apm.lock.yaml", "apm.yml"})


class BundleNativeError(RuntimeError):
    """The native registration could not be completed; nothing was published."""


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


# -- planning ----------------------------------------------------------------


def plan_native_route(bundle_info: Any, targets: list[Any], **plan: Any) -> tuple[Any, list[Any]]:
    """``(native plan, loose targets)``: a native Claude bundle gets no loose copy (#6823)."""
    native = plan_bundle_native(bundle_info, targets, **plan)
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
) -> NativeBundlePlan | None:
    """Decide whether *bundle_info* goes native for Claude; None keeps today's route.

    Runs after ``admit_bundle``: a refused bundle never reaches it.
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
    _refuse_rebound_alias(slug, name, user_scope=user_scope, logger=logger)
    _warn_loose_hooks(slug, targets, user_scope=user_scope, logger=logger)
    approved = frozenset(t for t in present if _approved(allow_executables, approval_key, t))
    withheld = frozenset(present) - approved
    if approval_key is not None:
        from apm_cli.security.executables import local_bundle_approval_hint

        for exec_type in sorted(withheld):
            logger.warning(
                f"Skipped bundle {exec_type.upper()} from {slug} in native plugin '{name}'. "
                + local_bundle_approval_hint(approval_key, exec_type, user_scope=user_scope)
            )
    return NativeBundlePlan(slug, name, approval_key, approved, withheld, loose, False, files)


def _refuse_rebound_alias(slug: str, name: str, *, user_scope: bool, logger: Any) -> None:
    """Refuse, before any write, an ``--as`` name already registering another plugin:
    its receipt row is that plugin's only uninstall and revocation evidence (#6826)."""
    root = Path.home() if user_scope else Path.cwd()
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


def _warn_loose_hooks(slug: str, targets: list[Any], *, user_scope: bool, logger: Any) -> None:
    """Name an earlier loose install's Claude hooks: with the native plugin they load twice.

    Retiring them on this transition is a carry-over (#6823); until then one
    line names the step that removes them.
    """
    from apm_cli.install.local_bundle_hook_trust import deployed_bundle_hook_keys

    claude = [target for target in targets if getattr(target, "name", None) == _CLAUDE]
    root = Path.home() if user_scope else Path.cwd()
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


def _declaration(server: Any) -> tuple[Any, ...]:
    return (server.name, server.transport, server.url, server.command)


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
        )
        for server in servers
    ]


def _declared_natively(name: str, *, user_scope: bool) -> bool:
    """Whether the scope's lockfile records a declared native plugin named *name*."""
    from apm_cli.core.scope import InstallScope, get_apm_dir
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.native_plugins.record import lock_native_plugins

    scope = InstallScope.USER if user_scope else InstallScope.PROJECT
    try:
        lock = LockFile.read(get_lockfile_path(get_apm_dir(scope)))
    except Exception:
        return False
    return any(record.name == name for record in lock_native_plugins(lock).values())


# -- the receipt -------------------------------------------------------------


@dataclass
class _Receipt:
    """What this route wrote for one deploy root (machine-local)."""

    path: Path
    deploy_root: str
    marketplace: str = ""
    marketplace_path: str = ""
    settings: str = ""
    plugins: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def load(cls, deploy_root: Path, *, user_scope: bool) -> _Receipt:
        """The receipt bound to *deploy_root*'s real path and scope; empty when there is none.

        Read without following a link and only as a regular file. A receipt that
        cannot be read, or that names another root, raises: nothing is removed.
        """
        from apm_cli.core.scope import get_apm_home
        from apm_cli.utils.path_security import read_regular_file

        root = str(Path(deploy_root).resolve())
        scope = "user" if user_scope else "project"
        digest = hashlib.sha256(f"{scope}:{root}".encode()).hexdigest()[:16]
        path = get_apm_home() / "bundle-native" / f"{digest}.json"
        receipt = cls(path, root)
        if not os.path.lexists(path):
            return receipt
        try:
            raw = read_regular_file(path)  # sealed-source-exempt: APM's own receipt
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError) as exc:
            raise BundleNativeError(f"Cannot read {path}: {exc}") from exc
        if not isinstance(data, dict) or data.get("root") != root:
            raise BundleNativeError(f"{path} does not record {root}")
        receipt.marketplace = str(data.get("marketplace") or "")
        receipt.marketplace_path = str(data.get("marketplace_path") or "")
        receipt.settings = str(data.get("settings") or "")
        plugins = data.get("plugins")
        receipt.plugins = dict(plugins) if isinstance(plugins, dict) else {}
        return receipt

    def verify(self, deploy_root: Path, *, user_scope: bool) -> None:
        """Refuse a receipt that names anything this route did not write here.

        Its binding, settings file and every plugin name must be the ones this
        route derives for *deploy_root* and lists in its own generated catalog.
        """
        from apm_cli.native_plugins.layout import catalog_plugins

        if not self.plugins:
            return
        root = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE
        expected_path = _binding(deploy_root, user_scope=user_scope)[1]
        settings = _settings_file(deploy_root, user_scope=user_scope)
        listed = catalog_plugins(root, self.marketplace)
        if (
            not self.marketplace.startswith(_PROJECT_PREFIX if not user_scope else _USER_PREFIX)
            or self.marketplace_path != expected_path
            or Path(self.settings) != settings
            or not self.names() <= listed
        ):
            raise BundleNativeError(f"{self.path} names entries APM did not write here")

    def names(self, *, without: str | None = None) -> frozenset[str]:
        return frozenset(
            str(record["name"]) for slug, record in self.plugins.items() if slug != without
        )

    def save(self) -> None:
        from apm_cli.integration.write_seam import atomic_write_text, mkdir

        if not self.plugins:
            if self.path.is_file() and not self.path.is_symlink():
                self.path.unlink()
            return
        if self.path.is_symlink():
            raise BundleNativeError(f"{self.path} is a link; APM does not write through it")
        mkdir(self.path.parent, mode=0o700, parents=True, exist_ok=True)
        document = {
            "version": _RECEIPT_VERSION,
            "root": self.deploy_root,
            "marketplace": self.marketplace,
            "marketplace_path": self.marketplace_path,
            "settings": self.settings,
            "plugins": self.plugins,
        }
        text = json.dumps(document, indent=2, sort_keys=True) + "\n"
        atomic_write_text(self.path, text, new_file_mode=0o600)


def _binding(deploy_root: Path, *, user_scope: bool) -> tuple[str, str]:
    """``(marketplace name, path as written)``: per APM home, or per project."""
    from apm_cli.core.scope import get_apm_home
    from apm_cli.native_plugins.scopes import project_identity

    # Claude's project registry admits only ``apm-p-<8 hex>`` names; the digest
    # differs from the declared route's, so the two marketplaces never meet.
    if user_scope:
        prefix, identity = _USER_PREFIX, str(get_apm_home().resolve())
        path = str(Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE)
    else:
        prefix, identity = _PROJECT_PREFIX, project_identity(Path(deploy_root))
        path = _PROJECT_PATH
    digest = hashlib.sha256(f"bundles:{identity}".encode()).hexdigest()
    return f"{prefix}{digest[:8]}", path


def _settings_file(deploy_root: Path, *, user_scope: bool) -> Path:
    from apm_cli.native_plugins.scopes import settings_path

    return settings_path(_CLAUDE, user_scope=user_scope, project_root=Path(deploy_root))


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
    root = Path(deploy_root).absolute() / BUNDLE_PLUGINS_RELATIVE
    fresh = not (root / plan.name).exists()
    owned = receipt.plugins.get(plan.slug, {}).get("name") == plan.name
    staging = Path(tempfile.mkdtemp(prefix="apm-bundle-native-"))
    try:
        _project(plan, Path(bundle_info.source_dir), staging, slug=plan.slug)
        fingerprint = compute_native_plugin_hash(staging)
        if not (fresh or owned):
            _refuse_unowned(root / plan.name, fingerprint, compute_native_plugin_hash)
        deployment = deploy_plugin(
            root, plan.name, staging, fingerprint, compute_native_plugin_hash
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    undo = _Undo(receipt, root, plan.name, deploy_root=deploy_root, user_scope=user_scope)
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
    """:func:`publish_bundle_native` (nothing without a plan); a failure fails the install."""
    if plan is None:
        return
    from apm_cli.install.errors import InstallFailureAlreadyRendered
    from apm_cli.native_plugins.layout import NativeLayoutError
    from apm_cli.native_plugins.settings import NativeSettingsError

    try:
        publish_bundle_native(
            plan, bundle_info, deploy_root=deploy_root, user_scope=user_scope, logger=logger
        )
    except (BundleNativeError, NativeLayoutError, NativeSettingsError, OSError) as exc:
        logger.error(f"Native plugin '{plan.name}' from local bundle '{plan.slug}': {exc}")
        raise InstallFailureAlreadyRendered(str(exc)) from exc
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
        elif fresh:
            catalog = self.root / ".claude-plugin" / "marketplace.json"
            if catalog.is_file() and not catalog.is_symlink():
                catalog.unlink()
        if deployment.replaced is not None:
            restore_replaced(self.root, self.name, deployment.replaced)
        elif fresh and deployment.changed and (self.root / self.name).is_dir():
            safe_rmtree(self.root / self.name, self.root)
        if self.root.is_dir():
            prune_empty(self.root)


def _project(plan: NativeBundlePlan, source: Path, staging: Path, *, slug: str) -> None:
    """Write the projection into *staging* from verified bytes only."""
    from apm_cli.utils import sealed_files
    from apm_cli.utils.sealed_probe import verified_bytes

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
        if isinstance(manifest.get("lspServers"), str):
            withheld_files.add(manifest["lspServers"].removeprefix("./"))
    if _CANVAS in plan.withheld:
        withheld_files.update(_canvas_files(plan.files))
    sealed_files.seal_image(source, {}, dict(plan.files), owner=slug, key=f"native-bundle:{slug}")
    try:
        for relative in sorted(plan.files):
            if relative in _NEVER_COPIED or relative in withheld_files:
                continue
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


def _suppress_copilot(
    deploy_root: Path,
    marketplace: str,
    path: str,
    names: frozenset[str],
    owned: frozenset[str],
    *,
    user_scope: bool,
    first: bool = False,
) -> None:
    """Switch the Claude-only plugins off for Copilot, which also reads .claude/settings.json.

    Through the declared route's one suppression owner (``copilot_suppression``):
    an APM-owned ``false`` in ``.github/copilot/settings.json`` at project scope.
    """
    if user_scope:
        return
    from apm_cli.claude_plugins.registrar import copilot_suppression
    from apm_cli.native_plugins.scopes import CLAUDE, COPILOT, settings_path
    from apm_cli.native_plugins.settings import SettingsDeclaration, write_declaration

    paths = {
        harness: settings_path(harness, user_scope=False, project_root=Path(deploy_root))
        for harness in (CLAUDE, COPILOT)
    }
    suppressed, managed = copilot_suppression(names, owned, paths, marketplace, user_scope=False)
    declaration = SettingsDeclaration(
        marketplace,
        path,
        frozenset(),
        None if first else frozenset(owned),
        None if first else (marketplace, path),
        suppressed,
        managed | frozenset(owned),
        catalog=frozenset(names),
    )
    write_declaration(paths[COPILOT], declaration)


def _write_settings(
    settings: Path, marketplace: str, path: str, plugins: frozenset[str], owned: Any
) -> None:
    from apm_cli.native_plugins.settings import SettingsDeclaration, write_declaration

    declaration = SettingsDeclaration(
        marketplace,
        path,
        frozenset(plugins),
        None if owned is None else frozenset(owned),
        previous_binding=None if owned is None else (marketplace, path),
    )
    change = write_declaration(settings, declaration)
    if change.diagnostics:
        raise BundleNativeError(
            f"{settings} already holds another '{marketplace}' binding; APM changed nothing "
            "there. Remove that entry, then retry."
        )


def _sync_registry(receipt: _Receipt, root: Path, *, user_scope: bool, logger: Any) -> None:
    """At project scope Claude loads a first session only from a registered marketplace."""
    if user_scope or not receipt.marketplace:
        return
    from apm_cli.native_plugins.claude_marketplaces import sync_project_marketplace

    sync_project_marketplace(
        receipt.marketplace,
        root,
        user_scope=False,
        claude_declared=bool(receipt.plugins),
        logger=logger,
        fingerprints={str(r["name"]): str(r["fingerprint"]) for r in receipt.plugins.values()},
    )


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
        receipt = _Receipt.load(deploy_root, user_scope=user_scope)
        receipt.verify(deploy_root, user_scope=user_scope)
    except BundleNativeError as exc:
        if logger is not None:
            logger.warning(_kept("local-bundle native plugins", exc))
        return
    if not receipt.plugins:
        return
    allow = None
    for slug, record in sorted(receipt.plugins.items()):
        reason = None
        if _declared_natively(str(record["name"]), user_scope=user_scope):
            reason = "apm.yml declares it"
        elif record.get("types"):
            # A gate-off install recorded no key: once the gate is on, nothing grants it.
            allow = allow_provider() if allow is None else allow
            if not all(_approved(allow, record["key"], t) for t in record["types"]):
                reason = "approval no longer granted"
        if reason is None:
            continue
        if dry_run:
            logger.dry_run_notice(f"Would retire native plugin from local bundle '{slug}'")
            continue
        retire_bundle_native(
            slug, deploy_root=deploy_root, user_scope=user_scope, logger=logger, reason=reason
        )


def yield_to_declared(lockfile: Any, *, deploy_root: Path, user_scope: bool, logger: Any) -> None:
    """Retire each bundle registration of a plugin *lockfile* now declares natively."""
    from apm_cli.native_plugins.record import lock_native_plugins

    if lockfile is None or deploy_root is None:
        return
    names = {record.name for record in lock_native_plugins(lockfile).values()}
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
