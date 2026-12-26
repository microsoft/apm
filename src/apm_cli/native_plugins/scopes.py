"""Where each scope's native plugins are declared, and under which name.

One table answers, per scope, which harnesses load a natively activated
plugin, which documented settings file each harness reads, the marketplace
path written there, and the marketplace name (OpenAPM req-na-003, req-na-007).

Project scope (#3921) writes committed files with a relative path so a fresh
clone loads the plugins without APM:

* Claude Code reads ``.claude/settings.json``;
* GitHub Copilot CLI reads ``.github/copilot/settings.json``, and also reads
  ``.claude/settings.json``. :data:`COPILOT_PROJECT_SETTINGS_PRECEDENCE`
  records Copilot's file-priority order (later wins), pinned by a test.

User scope keeps per-machine files and an absolute path.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
from collections.abc import Collection, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

from apm_cli.integration.targets import KNOWN_TARGETS

from .record import PLUGINS_RELATIVE

CLAUDE = "claude"
COPILOT = "copilot"

PROJECT_MARKETPLACE_PATH = f"./{PLUGINS_RELATIVE}"
"""Marketplace path written at project scope, relative to the project root."""

PROJECT_SETTINGS_RELATIVE = {
    name: profile.native_plugin_settings
    for name, profile in KNOWN_TARGETS.items()
    if profile.native_plugin_settings
}
"""Project settings file per native-activation harness (target registry data)."""

HARNESSES = tuple(PROJECT_SETTINGS_RELATIVE)

COPILOT_PROJECT_SETTINGS_PRECEDENCE = (
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".github/copilot/settings.json",
    ".github/copilot/settings.local.json",
)
"""Project settings files GitHub Copilot CLI reads, lowest priority first.

A plugin enable value in a later file wins over the same key in an earlier
one, so a user's ``false`` in ``.github/copilot/settings.json`` turns a
plugin off for Copilot even when ``.claude/settings.json`` enables it for
Claude. Observed on Copilot CLI 1.0.112; pinned by an integration test.
"""

AGENT_PLUGIN_TYPE = "agent_plugin"

NativeRoutes = Mapping[str, frozenset[str]]
"""Dependency keys a run routes natively, admitted or parked, to the harnesses its
servers stay out of (:func:`withheld_service_harnesses`, #7465)."""


def native_routes(*parts: Mapping[str, Collection[str]] | None) -> NativeRoutes:
    """One read-only :data:`NativeRoutes`, uniting each key's harnesses across *parts*."""
    merged: dict[str, frozenset[str]] = {}
    for part in parts:
        for key, harnesses in (part or {}).items():
            merged[key] = merged.get(key, frozenset()) | frozenset(harnesses)
    return MappingProxyType(merged)


def planned_native_routes(write_plan: Any, targets: Any) -> dict[str, frozenset[str]]:
    """Each package a write plan deploys as a native plugin, with the harnesses its MCP and
    LSP servers stay out of (#7465): the plan's own :func:`withheld_service_harnesses`
    verdict, else that rule over its routed harnesses and *targets*. No second copy."""
    return {
        package_info.dependency_ref.get_unique_key(): (
            plan.claude_native.service_withheld
            or withheld_service_harnesses(plan.claude_native.harnesses, targets)
        )
        for package_info, plan, _managed in write_plan
        if getattr(plan, "claude_native", None) is not None
        and getattr(package_info, "dependency_ref", None) is not None
    }


def withheld_service_harnesses(
    routed: Collection[str], targets: Any, *, refused: bool = False
) -> frozenset[str]:
    """The harnesses a natively routed plugin's MCP and LSP servers stay out of (#7465).

    Those that load it natively (*routed*), and those its effective *targets* leave
    out, where it deploys nothing loose: its servers reach exactly the harnesses that
    get its skills and hooks loose. Install and update both judge it here. A
    *refused* (parked) plugin is deployed nowhere, so its servers stay out of both.
    """
    if refused:
        return frozenset({CLAUDE, COPILOT})
    names = {getattr(target, "name", target) for target in targets or ()}
    return frozenset(routed) | (frozenset({CLAUDE, COPILOT}) - names)


_PROJECT_PREFIX = "apm-p-"
_USER_PREFIX = "apm-u-"


def is_project_path(marketplace_path: str) -> bool:
    """A recorded marketplace path is project scope when it is the relative profile root."""
    return marketplace_path == PROJECT_MARKETPLACE_PATH


def plugin_harnesses(*, agent_plugin: bool, user_scope: bool) -> frozenset[str]:
    """Harnesses that load one native plugin of this kind at this scope.

    A Claude-format plugin (``.claude-plugin/plugin.json``) loads in Claude
    Code at both scopes and in Copilot at project scope, where both read the
    committed profile root. An Agent Plugins v1 package loads in Copilot only.
    The caller intersects the result with the dependency's effective targets.
    """
    if agent_plugin:
        return frozenset({COPILOT})
    return frozenset({CLAUDE}) if user_scope else frozenset({CLAUDE, COPILOT})


def record_harnesses(package_type: str | None, marketplace_path: str) -> frozenset[str]:
    """Harnesses a locked ``native_plugin`` record may be declared to."""
    return plugin_harnesses(
        agent_plugin=package_type == AGENT_PLUGIN_TYPE,
        user_scope=not is_project_path(marketplace_path),
    )


def replays_whole(dep: Any, package_info: Any, targets: Any, key: str) -> bool:
    """The routing owner's answer for one locked row (#6825 review): ``loads_whole``
    on the targets install deploys it to, resolved through the same
    ``resolve_effective_package_targets`` install uses, never every workspace target.

    A parked whole plugin has no ``native_plugin`` record (that records deployed
    ownership): its route is decided as install decided it, by
    ``native_claude_harnesses`` on the same package, selection, targets and scope.

    cost: none with a record; otherwise one plugin-manifest probe per locked row.
    """
    from apm_cli.claude_plugins.admission import loads_whole

    harnesses, effective = _routed_harnesses(dep, package_info, targets, key)
    return bool(harnesses) and loads_whole([t.name for t in effective], harnesses)


def _routed_harnesses(
    dep: Any, package_info: Any, targets: Any, key: str, ref: Any = None
) -> tuple[Any, Any]:
    """The harnesses install routes *dep* to natively, and its effective targets.

    *ref* is the declared dependency whose selection install judges; the locked
    row's own reference stands in when none is given.
    """
    from apm_cli.claude_plugins.admission import native_claude_harnesses
    from apm_cli.install.package_resolution import effective_dependency_selection
    from apm_cli.install.target_filter import resolve_effective_package_targets

    selection = effective_dependency_selection(ref if ref is not None else dep.to_dependency_ref())
    effective = resolve_effective_package_targets(
        list(targets or ()),
        selection.target_subset,
        package_info,
        None,
        key,
    )
    record = getattr(dep, "native_plugin", None)
    if record is not None:
        harnesses = record_harnesses(dep.package_type, record.marketplace_path)
    elif package_info is None or not getattr(package_info, "install_path", None):
        return set(), effective.targets
    else:
        harnesses = native_claude_harnesses(
            package_info,
            targets=list(effective.targets),
            scope=_install_scope_of(package_info),
            # The skill selection install judged, per-target pairing included (#6825).
            skill_subset=native_skill_selection(
                selection.skill_subset, selection.skill_pairing, effective.targets
            ),
        )
    return harnesses, effective.targets


# Lock package types the native route can take (``native_claude_harnesses``: a
# marketplace plugin or a virtual skill bundle; an Agent Plugin for Copilot); a
# row recording no type predates the field and is probed too.
_PLUGIN_PACKAGE_TYPES = frozenset({AGENT_PLUGIN_TYPE, "marketplace_plugin", "skill_bundle", None})


def locked_native_keys(
    lockfile: Any, modules_dir: Any, targets: Any, declared: Any = None
) -> NativeRoutes:
    """Lock keys install routes to a native harness, admitted or parked, from the lock (#7419),
    each with the harnesses it is routed to (#7465).

    The same answer install's routing phase records in ``claude_native_keys``,
    for a command that runs no routing phase (``apm update`` reconciling MCP and
    LSP): ``native_service_runtimes`` then keeps a parked plugin's servers out
    of every harness that could load them, exactly as install does. A row with
    a ``native_plugin`` record is answered by the record and is not listed.
    *declared* returns ``{key: dependency}`` for the current manifest (install
    judges that selection, ``skills:`` and ``targets:``, not the one the row
    recorded), or ``None``. It is called at most once, and only for a row it
    can change: a lock whose rows are all recorded or not plugins skips it.

    cost: at most 1 manifest stat per recordless row with a plugin-shaped install dir; 0 for recorded or non-plugin rows; 1 declared-graph walk only when such a row exists (22-40 ms at 50 packages).
    """
    from pathlib import Path

    from apm_cli.install.drift import _build_package_info

    keys: dict[str, frozenset[str]] = {}
    selections: list[Any] = []
    for key, dep in (getattr(lockfile, "dependencies", None) or {}).items():
        if key == "." or getattr(dep, "native_plugin", None) is not None:
            continue  # the record answers
        if getattr(dep, "package_type", None) not in _PLUGIN_PACKAGE_TYPES:
            continue  # only a plugin is ever routed whole
        install_path = dep.to_dependency_ref().get_install_path(Path(modules_dir))
        if not install_path.is_dir():
            continue
        if not selections:
            selections.append((declared() if declared is not None else None) or {})
        try:
            routed, effective = _routed_harnesses(
                dep,
                _build_package_info(dep, install_path),
                targets,
                key,
                selections[0].get(key),
            )
        except (OSError, ValueError):  # AgentPluginError is a ValueError
            continue
        if routed:  # any native route, as install's claude_native_keys records it
            # A recordless routed row is a parked plugin: deployed nowhere (as in 1.0.1).
            routed = frozenset({CLAUDE, COPILOT})
            keys[key] = withheld_service_harnesses(routed, effective)
    return native_routes(keys)


def declared_selections(
    lockfile: Any, project_root: Any, modules_dir: Any, direct: Any, dev: Any = ()
) -> dict[str, Any] | None:
    """``{key: dependency}`` carrying the selection install merges from every
    declaring edge, direct, dev and transitive (``declared_node_selections``).

    ``None`` when the walk is incomplete: missing evidence is not proof a
    selection is unused, so each locked row's recorded selection stands.
    """
    from apm_cli.deps.apm_resolver import _with_node_selection
    from apm_cli.deps.reachability import declared_node_selections

    rows = getattr(lockfile, "dependencies", None) or {}
    if not rows:
        return None
    declared = declared_node_selections(
        lockfile, project_root, modules_dir, list(direct), dev_refs=list(dev)
    )
    if not declared.complete:
        return None
    return {
        key: _with_node_selection(rows[key].to_dependency_ref(), selection)
        for key, selection in declared.selections.items()
        if key in rows
    }


def native_skill_selection(skill_subset: Any, skill_pairing: Any, targets: Any) -> Any:
    """The skill selection a whole-plugin load must honor, for install and replay alike.

    A per-target pairing (req-rs-018) can restrict one target while the flat
    subset is ``None`` (all); a native load cannot honor that, so any target
    restriction counts as a selection.
    """
    if skill_pairing is None:
        return skill_subset
    restricted = {
        skill
        for target in targets
        if skill_pairing.selects_target(target.name)
        for skill in skill_pairing.skills_for_target(target.name) or ()
    }
    return tuple(sorted(restricted)) or skill_subset


def _install_scope_of(package_info: Any) -> Any:
    """The scope whose ``apm_modules`` holds *package_info*: user scope when it is under
    ``$APM_HOME``'s modules, else ``None`` (project). A replay (``apm install -g``,
    ``apm audit -g --ci``) judges a record-less row with that scope's harnesses.

    cost: no filesystem call per row (a lexical prefix test); the user modules
    directory is resolved once per spelling, so a resolved install path matches too.
    """
    import os

    from apm_cli.core.scope import InstallScope, get_modules_dir

    try:
        installed = os.path.normpath(os.path.abspath(package_info.install_path))
        roots = _user_modules_spellings(str(get_modules_dir(InstallScope.USER)))
    except (OSError, ValueError):
        return None
    if any(installed == root or installed.startswith(root + os.sep) for root in roots):
        return InstallScope.USER
    return None


@functools.lru_cache(maxsize=8)
def _user_modules_spellings(user_modules: str) -> tuple[str, ...]:
    import os

    spelled = os.path.normpath(os.path.abspath(user_modules))
    try:
        resolved = os.path.normpath(os.path.realpath(user_modules))
    except OSError:
        return (spelled,)
    return tuple(dict.fromkeys((spelled, resolved)))


def native_source_current(locked: Any, source_root: Path) -> bool:
    """Whether a local native plugin's source still carries its recorded root digest.

    A changed source is re-copied so the executable gate re-judges it (#4446);
    an unchanged one never is, or its files would be rebuilt loose.
    """
    from apm_cli.claude_plugins.admission import (
        ClaudeNativePluginError,
        fingerprint_native_claude_source,
    )

    record = locked.native_plugin
    try:
        source = (Path(source_root) / locked.to_dependency_ref().local_path).resolve()
        observed = fingerprint_native_claude_source(
            source, portable=is_project_path(record.marketplace_path)
        )
    except (ClaudeNativePluginError, OSError, ValueError, TypeError):
        return False
    return observed == record.fingerprint


def native_harnesses(lockfile: Any, dep_key: str, package_info: Any = None) -> frozenset[str]:
    """Harnesses that load a locked dependency whole through its ``native_plugin`` record.

    A rebuild (uninstall's survivor re-integration) must never also deploy
    the dependency loose to them. *package_info*, rebuilt from the normalized
    ``apm_modules`` copy, takes the package type the lock recorded, as audit
    replay does, so its own deployment plan routes it (parked or native) as
    install did rather than as a loose APM package.
    """
    locked = None if lockfile is None else lockfile.dependencies.get(dep_key)
    if package_info is not None and getattr(locked, "package_type", None):
        from apm_cli.models.apm_package import PackageType

        with contextlib.suppress(ValueError):
            package_info.package_type = PackageType(locked.package_type)
    record = getattr(locked, "native_plugin", None)
    if record is None:
        return frozenset()
    return record_harnesses(locked.package_type, record.marketplace_path)


def carried_native_row(
    existing_lockfile: Any, dep_key: str, target_subset: Collection[str] | None, run_targets
) -> Any:
    """The previous lock row of a native plugin this run's targets never reach, else ``None``.

    The run's targets, narrowed by the dependency's own ``targets:`` and by
    the harnesses its format and scope allow, leave nothing: for example
    ``--target copilot`` on a ``targets: [claude]`` dependency. Such a run
    keeps that row whole and deploys nothing for the dependency, so the lock,
    the deployed root, its declarations and any loose files keep agreeing.
    """
    dependencies = getattr(existing_lockfile, "dependencies", None) or {}
    prior = dependencies.get(dep_key)
    record = getattr(prior, "native_plugin", None)
    if record is None:
        return None
    allowed = record_harnesses(prior.package_type, record.marketplace_path)
    if target_subset:
        allowed &= frozenset(target_subset)
    return None if allowed & frozenset(run_targets or ()) else prior


def settings_path(harness: str, *, user_scope: bool, project_root: Path) -> Path:
    """The settings file *harness* documents for this scope (criterion A1)."""
    if user_scope:
        from apm_cli.integration.targets import resolve_user_root

        return resolve_user_root(harness) / "settings.json"
    return Path(project_root) / PROJECT_SETTINGS_RELATIVE[harness]


def user_marketplace_name(apm_home: Path) -> str:
    """Deterministic user-scope marketplace name, unique per APM home (req-na-007)."""
    digest = hashlib.sha256(str(Path(apm_home).resolve()).encode("utf-8")).hexdigest()
    return f"{_USER_PREFIX}{digest[:8]}"


def project_identity(project_root: Path) -> str:
    """The project identity a project-scope marketplace name derives from.

    The ``origin`` remote as ``host/owner/repo`` (lowercase, no scheme, user or
    ``.git``), so every clone of one repository agrees; without a remote, the
    ``name`` in ``apm.yml``. Never the user, host or checkout path.
    """
    from apm_cli.policy._remote import (
        GitRemoteUnreadableError,
        _git_remote_origin_url,
        _remote_url_parts,
    )

    try:
        remote = _git_remote_origin_url(project_root)
    except GitRemoteUnreadableError:
        remote = None  # an unreadable remote names no identity, as before
    parts = _remote_url_parts(remote or "")
    if parts is not None:
        host, segments = parts
        return "/".join([host, *segments]).lower()
    try:
        from apm_cli.core.scope import manifest_file
        from apm_cli.models.apm_package import APMPackage

        return f"apm.yml:{APMPackage.from_apm_yml(manifest_file(Path(project_root))).name}"
    except Exception:
        return "apm.yml:"


def project_marketplace_name(
    project_root: Path, recorded: str | None, catalog_name: str | None
) -> str:
    """Project-scope marketplace name, stable across clones and unique per project.

    The name the committed lock (or, without one, the committed APM catalog)
    already records wins, so a fork or a renamed remote keeps its binding;
    a first activation derives it from :func:`project_identity`.
    """
    for name in (recorded, catalog_name):
        if name and name.startswith(_PROJECT_PREFIX):
            return name
    digest = hashlib.sha256(project_identity(project_root).encode("utf-8")).hexdigest()
    return f"{_PROJECT_PREFIX}{digest[:8]}"


def committed_catalog_name(plugins_root: Path) -> str | None:
    """The marketplace name of an APM-generated catalog already in the profile root."""
    from .layout import CATALOG_OWNER, CATALOG_RELATIVE

    catalog = plugins_root / CATALOG_RELATIVE
    if catalog.is_symlink() or not catalog.is_file():
        return None
    try:
        data = json.loads(catalog.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("owner") != {"name": CATALOG_OWNER}:
        return None
    name = data.get("name")
    return name if isinstance(name, str) else None
