"""Content of a local bundle that needs a registered Claude plugin (#6823).

The local-bundle route (``apm install <bundle>``) deploys a bundle's files and
registers no plugin, so nothing sets ``${CLAUDE_PLUGIN_ROOT}`` for it. A bundle
MCP or LSP server run from that root is skipped and named here, never written broken;
hook commands get the same rule in ``local_bundle_hook_roots``. Declaring the
bundle folder in apm.yml is the route that loads it as a native Claude plugin.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..agent_plugins.errors import AgentPluginError
from ..bundle.local_bundle import clean_up_on_exit


def route_bundle(
    ctx: Any, bundle_info: Any, path: Path, target: Any, logger: Any
) -> tuple[Any, bool]:
    """``(the bundle the local-bundle route deploys, or None; declared)`` for *path*.

    *declared*: a Claude plugin bundle that :func:`declared_route_targets` sends to
    the install pipeline, which declares and installs it by its path like any local
    folder, an archive included (#6823). An ``--as`` alias names a local-bundle
    install, so it keeps that route. A declared bundle passes the local-bundle route's
    admission first (integrity and org policy, :func:`admit_declared_bundle`).
    """
    params = ctx.params
    alias, global_ = params["alias"], bool(params["global_"])
    if bundle_info is None or alias:
        return bundle_info, False
    targets = declared_route_targets(bundle_info, path, target=target, global_=global_)
    if targets is None or not _admitted_or_declared(bundle_info, path, global_, params):
        return bundle_info, False
    clean_up_on_exit(ctx, bundle_info)
    _refuse_unloadable(bundle_info, path, targets, global_)
    from ..core.scope import InstallScope

    names = frozenset(getattr(target, "name", None) for target in targets) - {None}
    _refuse_unusable_harness_homes(names, global_)
    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    _refuse_linked_native_state(scope, _loads_native(names, global_) | (names & {"claude"}))
    from .bundle_admission import admit_declared_bundle

    admit_declared_bundle(bundle_info, targets, user_scope=global_, logger=logger, flags=params)
    earlier = _earlier_declarations(bundle_info, path, global_)
    # Before the scope's hook re-check or any other write, as the loose route refuses.
    try:
        _refuse_owned_servers(bundle_info, path, global_, earlier)
    except ValueError as exc:
        import click

        raise click.ClickException(str(exc)) from exc
    from .bundle_supersede import retire_on_publication

    if not params.get("dry_run"):  # a preview retires nothing
        # A 1.0.0 loose install of this bundle retires once its plugin is registered.
        retire_on_publication(ctx, bundle_info, targets, global_=global_, logger=logger)
    ctx.meta[_SUPERSEDED] = earlier
    return None, True


_SUPERSEDED = "apm.bundle_route.superseded_declarations"


def drop_superseded_declarations(current_deps: list) -> None:
    """Remove from *current_deps*, in place, the earlier paths of the bundle this command
    declares, keeping the manifest's comments and layout.

    A new version of a local packed bundle, named by a new path, replaces the
    declaration of the same bundle (the same package and plugin name) as 1.0.0's
    install replaced it; a same-named plugin from any other source stays refused.
    """
    earlier = set(_superseded().values())
    for index in reversed(range(len(current_deps))):
        if earlier & _declared_spellings(current_deps[index]):
            del current_deps[index]


def _declared_spellings(entry: Any) -> set[str]:
    """The local path a manifest entry declares, as written and as the canonical parser
    reads it, for the string and the ``{path: ...}`` mapping form alike."""
    from ..models.dependency.reference import DependencyReference

    try:
        if isinstance(entry, str):
            reference = DependencyReference.parse(entry)
        elif isinstance(entry, dict):
            reference = DependencyReference.parse_from_dict(entry)
        else:
            return set()
    except Exception:
        return {entry} if isinstance(entry, str) else set()
    written = entry if isinstance(entry, str) else entry.get("path")
    local = reference.local_path if getattr(reference, "is_local", False) else None
    return {str(spelled) for spelled in (written, local) if spelled}


def superseded_bundle_keys() -> frozenset[str]:
    """The lock keys of the declarations :func:`drop_superseded_declarations` drops:
    the install retires them as ``apm update`` retires a migrated root."""
    return frozenset(_superseded())


def _superseded() -> dict[str, str]:
    import click

    ctx = click.get_current_context(silent=True)
    return ctx.meta.get(_SUPERSEDED, {}) if ctx is not None else {}


def _earlier_declarations(bundle_info: Any, path: Path, global_: bool) -> dict[str, str]:
    from ..core.scope import InstallScope, get_apm_dir
    from ..deps.lockfile import LockFile, get_lockfile_path

    lock_dir = get_apm_dir(InstallScope.USER if global_ else InstallScope.PROJECT)
    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    if lockfile is None:
        return {}
    plugin = str(bundle_info.plugin_json.get("name") or bundle_info.package_id)
    here = path.resolve()
    earlier: dict[str, str] = {}
    for key, dep in lockfile.dependencies.items():
        record, spelled = dep.native_plugin, dep.local_path
        if dep.source != "local" or record is None or not spelled or dep.name != plugin:
            continue
        if record.name.casefold() != plugin.casefold():
            continue
        old = Path(spelled).expanduser()
        old = old if old.is_absolute() else lock_dir / old
        if old.resolve() == here or (old.is_dir() and not _packed_folder(old)):
            continue  # the same path, or a source folder rather than a packed bundle
        earlier[key] = spelled
    return earlier


def _packed_folder(folder: Path) -> bool:
    from ..bundle.local_bundle import detect_local_bundle

    try:
        return detect_local_bundle(folder) is not None  # a folder: nothing extracted
    except (OSError, ValueError, AgentPluginError):
        return False


def _refuse_owned_servers(
    bundle_info: Any,
    path: Path,
    global_: bool,
    earlier: dict[str, str],
    *,
    inventory: bool = True,
) -> None:
    """Refuse the bundle's MCP or LSP server names another owner holds (#7232), with
    the identity the native caller uses: a bundle this scope already declares (by this
    path or an earlier version's) owns what it recorded, any other the loose route's."""
    if bundle_info.source_dir is None:
        return
    from ..bundle.local_bundle import bundle_declares_mcp
    from ..claude_plugins.admission import refuse_bundle_server_owners
    from ..core.scope import InstallScope, get_apm_dir, get_modules_dir
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..integration.mcp_integrator import MCPIntegrator
    from .local_bundle_handler import _parse_bundle_lsp_servers, _parse_legacy_bundle_mcp_servers

    source = Path(bundle_info.source_dir)
    mcp = (
        _parse_legacy_bundle_mcp_servers(source, bundle_format=bundle_info.format)
        if bundle_declares_mcp(bundle_info)
        else []
    )
    lsp = list(_parse_bundle_lsp_servers(source))
    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    lock_dir = get_apm_dir(scope)
    lockfile = LockFile.read(get_lockfile_path(lock_dir)) if (mcp or lsp) else None
    if lockfile is None:
        return
    here = path.resolve()
    refuse_bundle_server_owners(
        lockfile,
        mcp_names=MCPIntegrator.get_server_names(mcp),
        lsp=lsp,
        recorded=[
            key
            for key, dep in lockfile.dependencies.items()
            if dep.source == "local"
            and dep.local_path
            and (key in earlier or _resolved(dep.local_path, lock_dir) == here)
        ],
        package_name=str(bundle_info.plugin_json.get("name") or bundle_info.package_id),
        package_dir=source,
        package_id=bundle_info.package_id,
        # Before a bundle is declared, names other locked packages declare count too.
        inventory=(get_modules_dir(scope), lock_dir) if inventory else None,
    )


def refuse_declared_bundle_servers(scope: Any, apm_package: Any, cli_target: Any) -> None:
    """Refuse, before the command writes anything, a declared local bundle whose server
    names another owner holds: the named route's check (#7232), so the scope's hook
    re-check never writes ahead of the integrate-time refusal."""
    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo("install.bundle_route.declared_server_preflight")
    local = tuple(
        sorted(
            str(dependency.local_path)
            for dependency in apm_package.get_apm_dependencies()
            if getattr(dependency, "is_local", False) and dependency.local_path
        )
    )
    key = (str(scope), str(getattr(apm_package, "package_path", "")), local, repr(cli_target))
    if memo is not None and key in memo:
        return  # this command already checked the same declarations
    import click

    try:
        _refuse_declared_bundle_servers(scope, apm_package, cli_target)
    except ValueError as exc:
        raise _preflight_refusal(str(exc)) from exc
    except click.ClickException as exc:  # the linked native state's refusal
        raise _preflight_refusal(exc.message) from exc
    if memo is not None:
        memo[key] = True


_PREFLIGHT_REFUSAL = "apm_declared_bundle_preflight"


def _preflight_refusal(message: str) -> Exception:
    import click

    refusal = click.ClickException(message)
    setattr(refusal, _PREFLIGHT_REFUSAL, True)
    return refusal


def declared_preflight_refusal(error: BaseException) -> str | None:
    """The cause of a declared bundle's preflight refusal, else None: the dry run names it
    once as "[!] Would fail:", as the install refuses it (#7294's preview contract)."""
    return getattr(error, "message", None) if getattr(error, _PREFLIGHT_REFUSAL, False) else None


def _refuse_declared_bundle_servers(scope: Any, apm_package: Any, cli_target: Any) -> None:
    """The named route's owner preflight for each packed bundle apm.yml declares, where
    the run reaches Claude: the bundle loads natively there (QL 07:18), or the MCP
    services write the team's servers there (their resolved write set, never --target)."""
    import shutil

    from ..bundle.formats import BundleFormat
    from ..core.scope import is_user_scope

    base = getattr(apm_package, "package_path", None)
    if base is None:
        return
    from .bundle_trust_keys import declared_bundle_shape

    declared = [
        _declared_path(base, dependency.local_path)
        for dependency in apm_package.get_apm_dependencies()
        if getattr(dependency, "is_local", False) and dependency.local_path
    ]
    # No local dependency, no Claude: nothing to probe, no target resolution either.
    if not declared:
        return
    global_ = is_user_scope(scope)
    names, claude = _run_target_names(scope, apm_package, cli_target)
    reached = names | claude
    if reached:  # the named route's home preflight on every target, in the preview too
        _refuse_unusable_harness_homes(reached, global_)
    bundles = [path.resolve() for path in declared if declared_bundle_shape(path)]
    # A Claude plugin folder loads natively too (dependency route): the same preflight
    # before any write, wherever a harness that loads it natively is deployed.
    loads = _loads_native(names, global_)
    if (bundles and claude) or (loads and _has_native_plugin_folder(declared)):
        # The named route's preflights, in the preview too: the dry run refuses alike.
        _refuse_linked_native_state(scope, loads | (claude & {"claude"}))
    if not claude:
        return
    for path in bundles:
        info = _declared_bundle(path)
        if info is None:
            continue
        try:
            if info.format == BundleFormat.CLAUDE_PLUGIN.value:
                # The integrate-time rule, before the hook re-check writes anything.
                _refuse_owned_servers(info, path, global_, {}, inventory=False)
        finally:
            if info.temp_dir is not None:
                shutil.rmtree(info.temp_dir, ignore_errors=True)


def refuse_resolved_native_links(
    scope: Any, apm_package: Any, cli_target: Any, resolved: Any
) -> None:
    """A dependency the resolve phase turned into a local Claude plugin folder apm.yml does
    not name by path (a marketplace entry with a local source) takes the same native
    preflight as a declared one: before any write, in the dry run alike."""
    import click

    from ..core.scope import is_user_scope

    base = getattr(apm_package, "package_path", None)
    if base is None:
        return
    named = {
        str(dependency.local_path)
        for dependency in apm_package.get_apm_dependencies()
        if getattr(dependency, "is_local", False) and dependency.local_path
    }
    unnamed = [
        _declared_path(base, dependency.local_path)
        for dependency in resolved or ()
        if getattr(dependency, "is_local", False)
        and dependency.local_path
        and str(dependency.local_path) not in named
    ]
    if not unnamed:
        return
    loads = _loads_native(
        _run_target_names(scope, apm_package, cli_target)[0], is_user_scope(scope)
    )
    if not loads or not _has_native_plugin_folder(unnamed):
        return
    try:
        _refuse_linked_native_state(scope, loads)
    except click.ClickException as exc:
        raise _preflight_refusal(exc.message) from exc


def _refuse_linked_native_state(scope: Any, harnesses: frozenset[str] | None = None) -> None:
    """A native install refuses linked native state before any lock, .gitignore or
    primitive write (I7), with the declaration's own refusal (native_plugins/layout):
    the plugins folder, and the project settings of *harnesses*."""
    import click

    from ..core.scope import get_deploy_root, is_user_scope
    from ..native_plugins.layout import NativeLayoutError, refuse_linked_native_state

    try:
        refuse_linked_native_state(
            get_deploy_root(scope), user_scope=is_user_scope(scope), harnesses=harnesses
        )
    except NativeLayoutError as exc:
        raise click.ClickException(f"Native plugin declaration failed: {exc}") from exc


def _has_native_plugin_folder(declared: list[Path]) -> bool:
    """Whether a local dependency is a Claude plugin folder (its
    ``.claude-plugin/plugin.json``, the admission's own probe). Asked only when a deployed
    target loads it natively; one stat per dependency, up to the first folder."""
    from ..claude_plugins.admission import claude_manifest_path

    return any(claude_manifest_path(path, sealed_root=False) for path in declared)


def _loads_native(names: frozenset[str], user_scope: bool) -> frozenset[str]:
    """The deployed targets that load a Claude plugin natively at this scope."""
    from ..native_plugins.scopes import plugin_harnesses

    return plugin_harnesses(agent_plugin=False, user_scope=user_scope) & names


def _run_target_names(
    scope: Any, apm_package: Any, cli_target: Any
) -> tuple[frozenset[str], frozenset[str]]:
    """``(deploy target names, the Claude reach)``: the reach is :func:`_reaches_claude`'s."""
    deployed: set[str] = set()
    reached = _reaches_claude(scope, apm_package, cli_target, deployed)
    return frozenset(deployed), reached


def _reaches_claude(
    scope: Any, apm_package: Any, cli_target: Any, deployed: set | None = None
) -> frozenset[str]:
    """The run's deploy target names (with Claude) when it deploys to Claude or its MCP
    services write Claude's servers, else empty: the deploy targets, and the MCP write set
    its one owner resolves (team_service_decision, which may fall back to the team set for a
    personal --target). *deployed* receives the deploy target names either way."""
    from types import SimpleNamespace

    from ..core.scope import get_deploy_root, is_user_scope
    from ..core.target_detection import resolve_package_target_decision
    from ..integration.targets import resolve_targets
    from ..native_plugins.scopes import CLAUDE
    from ..utils.path_security import PathTraversalError
    from .overlay_services import team_service_decision

    root, global_ = get_deploy_root(scope), is_user_scope(scope)
    try:
        decision = resolve_package_target_decision(  # the manifest the caller loaded
            root,
            package=apm_package,
            explicit_target=cli_target or None,
            user_scope=global_,
            auto_detect=False,
            create_config=False,
        )
        deploys = resolve_targets(root, global_, decision.value, create_config=False)
        writes = team_service_decision(SimpleNamespace(project_root=root), decision, apm_package)
    except PathTraversalError:
        raise  # an unusable harness home (a relative CODEX_HOME): the install's own refusal
    except Exception:
        return frozenset()  # the pipeline names an unreadable manifest
    names = {getattr(target, "name", None) for target in deploys}
    if deployed is not None:
        deployed.update(names - {None})
    if CLAUDE in names or CLAUDE in _decision_names(writes):
        return frozenset({*names, CLAUDE} - {None})
    return frozenset()


def _decision_names(decision: Any) -> set[str]:
    """The harness names a target decision resolves to (none for an empty decision)."""
    if decision is None:
        return set()
    canonical = getattr(decision, "canonical_targets", None)
    if canonical:
        return set(canonical)
    value = decision.value
    return set() if value is None else ({value} if isinstance(value, str) else set(value))


def _declared_path(base: Any, local_path: str) -> Path:
    """A declared local dependency's path, against the manifest's folder (not resolved:
    the shape check stats it, and only a packed bundle pays the resolve)."""
    path = Path(local_path).expanduser()
    return path if path.is_absolute() else Path(base) / path


def _declared_bundle(path: Path) -> Any:
    """The packed bundle at a declared *path*, or None (the pipeline reports the rest)."""
    from ..bundle.local_bundle import detect_local_bundle, looks_like_local_bundle

    try:
        return detect_local_bundle(path) if looks_like_local_bundle(path) else None
    except Exception:
        return None


def _admitted_or_declared(bundle_info: Any, path: Path, global_: bool, params: Any) -> bool:
    """Whether ``apm install <bundle>`` takes the declared route: the scope already
    declares this path, or the bundle's native plugin would run now.

    A plugin the executables gate would hold installs as on 1.0.0 instead, by the
    local-bundle route, which declares nothing; once its exact content is approved
    (the key that route prints), installing it again declares it natively. The
    verdict is the native plugin's own (:func:`admit_native_plugin`), read-only.
    """
    from ..core.scope import InstallScope, get_apm_dir, get_deploy_root, get_manifest_path
    from ..deps.lockfile import LockFile, get_lockfile_path
    from ..security.trust import admit_native_plugin
    from .exec_gate import discovered_exec_policy, trust_context_for_policy
    from .local_bundle_handler import bundle_content_key

    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    lock_dir = get_apm_dir(scope)
    lockfile = LockFile.read(get_lockfile_path(lock_dir))
    here = path.resolve()
    if lockfile is not None and any(
        dep.source == "local" and dep.local_path and _resolved(dep.local_path, lock_dir) == here
        for dep in lockfile.dependencies.values()
    ):
        return True
    try:
        policy = None if params.get("no_policy") else discovered_exec_policy(get_deploy_root(scope))
        trust = trust_context_for_policy(get_manifest_path(scope), policy)
    except Exception:
        return True  # the declared route's own preflight reports an unreadable policy
    keys = (bundle_content_key(bundle_info), *_path_keys(path))
    return admit_native_plugin(trust, keys, Path(bundle_info.source_dir)).allowed


def _path_keys(path: Path) -> tuple[str, ...]:
    """The approval key the declared route gives this path's dependency, if it parses."""
    from ..models.apm_package import DependencyReference
    from ..security.executables import dependency_approval_key

    (spelled,) = declared_package((str(path),), True)
    try:
        return (dependency_approval_key(DependencyReference.parse(spelled)),)
    except (ValueError, TypeError):
        return ()


def _resolved(spelled: str, lock_dir: Path) -> Path:
    old = Path(spelled).expanduser()
    return (old if old.is_absolute() else lock_dir / old).resolve()


_LOCAL_PREFIXES = ("./", "../", "/", "~/", ".\\", "..\\", "~\\")


def declared_package(packages: tuple[str, ...], declared: bool) -> tuple[str, ...]:
    """The package argument the install pipeline receives for a declared bundle: its
    path spelled as a local path, so ``build/x`` is never read as ``owner/repo`` and a
    bare ``x.zip`` is never a single-file primitive (#6823)."""
    if not declared:
        return packages
    (argument,) = packages
    if argument.startswith(_LOCAL_PREFIXES) or Path(argument).is_absolute():
        return packages
    return (f"./{argument}",)


def _refuse_unusable_harness_homes(names: frozenset[str], global_: bool) -> None:
    """A relocated harness home the hook containment owner refuses (the filesystem root,
    or a folder holding HOME) fails the native route before any preview or write, as it
    fails the loose route (#7186): every home a variable may relocate among the targets
    this run writes (Codex's too), asked through the one owner, harness_user_root."""
    if not global_:
        return
    from ..integration.user_root_paths import USER_ROOT_VARIABLES
    from ..native_plugins.scopes import harness_user_root

    for harness in sorted(names & set(USER_ROOT_VARIABLES)):
        harness_user_root(harness)


def _refuse_unloadable(bundle_info: Any, path: Path, targets: list[Any], global_: bool) -> None:
    """A named bundle whose Claude plugin cannot load whole fails before any write, where
    the same plugin declared in apm.yml would park with a warning."""
    import click

    from ..claude_plugins.admission import local_bundle_native_refusal
    from ..core.scope import InstallScope

    why = local_bundle_native_refusal(
        Path(bundle_info.source_dir),
        bundle_format=bundle_info.format,
        targets=targets,
        scope=InstallScope.USER if global_ else InstallScope.PROJECT,
    )
    if why is not None:
        raise click.ClickException(
            f"Local bundle {path}: nothing was written, because its Claude plugin "
            f"cannot load whole: {why}"
        )


def bundle_targets(
    project_root: Path, *, target: Any, global_: bool, create_config: bool, validate: bool = True
) -> tuple[Any, list[Any]]:
    """``(explicit choice, targets)`` an ``apm install <bundle>`` deploys to.

    The bundle never edits apm.yml for this choice; its targets still restrict where
    files land (--target > apm.yml > apm config > auto-detect).
    """
    from ..core.scope import InstallScope, get_manifest_path
    from ..core.target_detection import resolve_manifest_target_decision
    from ..integration.targets import resolve_targets

    scope = InstallScope.USER if global_ else InstallScope.PROJECT
    explicit = resolve_manifest_target_decision(
        project_root,
        manifest_path=get_manifest_path(scope),
        explicit_target=target or None,
        user_scope=global_,
        auto_detect=False,
        create_config=create_config,
    ).value
    # Routing may skip root validation (names only); the installing route validates.
    return explicit, resolve_targets(
        project_root,
        global_,
        explicit,
        create_config=create_config,
        validate_project_roots=validate,
    )


def declared_route_targets(
    bundle_info: Any, path: Path, *, target: Any, global_: bool
) -> list[Any] | None:
    """The targets when ``apm install <bundle>`` installs *bundle_info* declared, else ``None``.

    A ``--format claude-plugin`` bundle (a folder or its archive) whose Claude plugin
    has a manifest installs, for a Claude target, exactly as declaring its path in
    apm.yml does (#6823, D6 = B): the declared route loads it whole, natively, at
    both scopes, so one bundle has one installed shape whichever way it is named.
    A bundle without a manifest, and every other target, keeps the local-bundle
    route, as on 1.0.0.
    """
    from ..bundle.formats import BundleFormat
    from ..claude_plugins.admission import claude_manifest_path
    from ..native_plugins.scopes import CLAUDE

    source = getattr(bundle_info, "source_dir", None)
    if source is None:
        return None
    if bundle_info.format != BundleFormat.CLAUDE_PLUGIN.value:
        return None
    from ..core.scope import InstallScope, get_deploy_root

    root = get_deploy_root(InstallScope.USER if global_ else InstallScope.PROJECT)
    import click

    # Routing reads target names only; the route that installs validates its roots.
    try:
        _, names = bundle_targets(
            root, target=target, global_=global_, create_config=False, validate=False
        )
    except click.UsageError:
        raise
    except Exception:
        return None  # the local-bundle route names an unreadable manifest once (#5667)
    if not any(getattr(resolved, "name", None) == CLAUDE for resolved in names):
        return None  # no Claude target: nothing of the bundle is read for routing
    manifest = claude_manifest_path(Path(source))
    if manifest is None or not _routes_declared(Path(source), manifest, bundle_info, global_):
        return None
    return bundle_targets(root, target=target, global_=global_, create_config=False)[1]


# D6 = B (QL 00:05): a Claude plugin bundle with a manifest installs the same shape
# whether declared or named on the command line, natively. The narrower fallback,
# native only for a bundle that needs the plugin root, is ``_needs_plugin_root``.
_EVERY_MANIFEST_BUNDLE_DECLARED = True


def _routes_declared(source: Path, manifest: Path, bundle_info: Any, global_: bool) -> bool:
    """Whether ``apm install <bundle>`` takes the declared route for this Claude plugin."""
    if _EVERY_MANIFEST_BUNDLE_DECLARED:
        return True
    return _needs_plugin_root(source, manifest, bundle_info, global_)


def _needs_plugin_root(source: Path, manifest: Path, bundle_info: Any, global_: bool) -> bool:
    """Whether the plugin runs something from ``${CLAUDE_PLUGIN_ROOT}`` the local-bundle
    route cannot resolve: an MCP server, a JSON hook, or a Markdown frontmatter hook."""
    from ..claude_plugins.admission import loads_whole_at_project

    if _runs_from_plugin_root(source, manifest, bundle_info):
        return True
    whole = global_ or loads_whole_at_project(source)
    return whole and _frontmatter_runs_from_plugin_root(source, bundle_info)


def _sealed_files(bundle_info: Any) -> dict[str, str]:
    """The bundle's ``pack.bundle_files``: the files its lock sealed."""
    lock = getattr(bundle_info, "lockfile", None)
    pack = lock.get("pack") if isinstance(lock, dict) else None
    files = pack.get("bundle_files") if isinstance(pack, dict) else None
    return dict(files) if isinstance(files, dict) else {}


def _runs_from_plugin_root(source: Path, manifest_path: Path, bundle_info: Any) -> bool:
    """Whether the plugin starts an MCP server, or runs a hook command the local-bundle
    route cannot rewrite, from ``${CLAUDE_PLUGIN_ROOT}``, which only a plugin root sets."""
    from ..deps.plugin_root_render import contains_plugin_root
    from .hook_script_refs import hook_commands
    from .local_bundle_hook_roots import hook_command_rewritable
    from .local_bundle_inventory import _HOOKS, _MCP, _executables, _json

    manifest = _json(manifest_path)
    present = _executables(
        source, _sealed_files(bundle_info), manifest if isinstance(manifest, dict) else {}
    )
    if contains_plugin_root(present.get(_MCP) or {}):
        return True
    commands = hook_commands(present.get(_HOOKS) or {})
    return any(not hook_command_rewritable(command, source) for command in commands)


def _frontmatter_runs_from_plugin_root(source: Path, bundle_info: Any) -> bool:
    """Whether a sealed Markdown file's frontmatter hook runs from ``${CLAUDE_PLUGIN_ROOT}``,
    whatever the JSON hooks say (Copilot #7186): no route rewrites Markdown."""
    from .local_bundle_hook_roots import _frontmatter_plugin_root_command
    from .local_bundle_inventory import _markdown_hooks

    markdown = _markdown_hooks(source, _sealed_files(bundle_info))
    return any(
        _frontmatter_plugin_root_command(source / rel) is not None for rel in sorted(markdown)
    )


def folder_route_fix(*, archive: bool, user_scope: bool = False) -> str:
    """The one next step for content that needs a registered Claude plugin (#6823).

    A bundle declared in apm.yml loads as a native Claude plugin (when it carries
    ``.claude-plugin/plugin.json``); ``apm unpack`` refuses plugin-format archives,
    so an archive is extracted with an archive tool first. Rendered for the scope
    that printed it (FfeBf): user scope names the resolved user manifest
    (``APM_HOME`` honoured) and ``apm install -g`` without the bundle argument.
    """
    lead = (
        "Extract the archive with an archive tool, then declare the folder that holds plugin.json"
        if archive
        else "Declare the bundle folder"
    )
    if user_scope:
        from ..core.scope import get_apm_home, manifest_file

        where, run = f"in {manifest_file(get_apm_home())}", "'apm install -g'"
        tail = " without the bundle argument"
    else:
        where, run, tail = "in apm.yml", "'apm install'", ""
    return f"{lead} under dependencies.apm {where}, then run {run}{tail}."


FRONTMATTER_ROOT_FIX = (
    "Install it for a Claude target (add claude to targets, with no skills: selection), "
    "where Claude loads the bundle whole as a native plugin."
)


def withheld_plugin_root_skills(
    package_info: Any, *, user_scope: bool, diagnostics: Any, package_name: str
) -> frozenset[str]:
    """Skills of a packed bundle a project install deploys loose that it must withhold.

    A Claude target loads an ``apm pack`` bundle with a root plugin.json as a native
    plugin (D6 = B); a skills: selection or a target without a native harness loads
    it loose, where nothing sets
    ``${CLAUDE_PLUGIN_ROOT}`` and no route rewrites Markdown: a skill whose
    frontmatter hook runs from it would be written with the literal variable. Each
    such skill is withheld and named once with the Claude route.
    """
    from ..claude_plugins.admission import claude_manifest_path
    from ..models.validation import PackageType

    # Only a Claude plugin can be such a bundle: any other package costs no probe.
    if user_scope or package_info.package_type is not PackageType.MARKETPLACE_PLUGIN:
        return frozenset()
    root = Path(package_info.install_path)
    if claude_manifest_path(root) is None:
        return frozenset()
    from .local_bundle_hook_roots import _frontmatter_plugin_root_command

    skills = root / "skills"
    withheld = set()
    for skill in sorted(skills.iterdir()) if skills.is_dir() else ():
        command = _frontmatter_plugin_root_command(skill / "SKILL.md")
        if command is None:
            continue
        withheld.add(skill.name)
        if diagnostics is not None:
            diagnostics.warn_once(
                f"Skipped skill '{skill.name}': its frontmatter hook runs from "
                "${CLAUDE_PLUGIN_ROOT}, which a project install of this bundle cannot "
                f"set. {FRONTMATTER_ROOT_FIX}",
                package=package_name,
                key=f"plugin-root-skill:{skill.name}",
            )
    return frozenset(withheld)


def refuse_plugin_root_servers(
    dependencies: list[Any],
    *,
    bundle_arg: str,
    archive: bool,
    logger: Any,
    kind: str = "MCP",
    user_scope: bool = False,
) -> list:
    """Drop bundle *kind* (MCP or LSP) servers run from the plugin root; the local-bundle
    route has none.

    Only a registered Claude plugin gets ``${CLAUDE_PLUGIN_ROOT}`` set, and this
    route registers no plugin, so such a server would be written broken (#6823).
    """
    from ..deps.plugin_root_render import PLUGIN_ROOT_PLACEHOLDER, contains_plugin_root

    fix = folder_route_fix(archive=archive, user_scope=user_scope)
    kept = []
    for dependency in dependencies:
        if not contains_plugin_root(dependency.to_dict()):  # values only, as rendering
            kept.append(dependency)
            continue
        logger.warning(
            f"Skipped {kind} server '{dependency.name}' from {bundle_arg}: it runs from "
            f"{PLUGIN_ROOT_PLACEHOLDER}, which only a registered Claude plugin sets, and "
            f"this install registers no plugin. {fix}"
        )
    return kept
