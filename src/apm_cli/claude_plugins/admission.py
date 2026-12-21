"""Admission of intact Claude-format plugins to the harnesses' native loaders.

At user scope Claude Code loads them; at project scope Claude Code and GitHub
Copilot both load the committed profile root (#3921). Which of those harnesses
a plugin is declared to follows its effective targets.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apm_cli.core.remediation import (
    CLAUDE_PLUGIN_BIN_UNTRUSTED,
    NATIVE_PLUGIN_CARRIED_DISALLOWED,
    kept_note,
)
from apm_cli.core.scope import is_user_scope
from apm_cli.deps.plugin_parser import (
    claude_native_mcp_servers,
    has_normalized_plugin_skill_sources_receipt,
    parse_plugin_manifest,
)
from apm_cli.models.apm_package import PackageInfo, PackageType
from apm_cli.models.dependency.server_names import is_reserved_server_name
from apm_cli.models.dependency.subsets import has_skill_selection
from apm_cli.native_plugins.record import is_safe_plugin_name
from apm_cli.native_plugins.scopes import CLAUDE, COPILOT, plugin_harnesses, record_harnesses
from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
from apm_cli.utils.content_hash import compute_native_plugin_hash
from apm_cli.utils.path_security import PathTraversalError, has_symlink_component


class ClaudeNativePluginError(RuntimeError):
    """Native registration cannot safely honor the requested package."""


# The one install-summary notice for a dependency installed through the native
# plugin route (#4998). Extend this owner, never add a second notice.
NATIVE_ROUTE_NOTICE = (
    "installed as a native plugin. Native plugins are reported not to load in "
    "git worktrees, in non-interactive claude -p runs (including "
    "claude-code-action) and in Copilot CLI 1.0.106."
)
# Only a Claude-format plugin at project scope deploys loose under a skills:
# selection; at user scope it parks, and an Agent Plugin stays native.
_LOOSE_ROUTE_HINT = (
    ' To deploy its skills loose instead, set skills: ["*"] on this dependency in apm.yml.'
)


def native_route_notice(*, loose_route: bool) -> str:
    """The native-route notice, with the loose-route hint where that route exists."""
    return NATIVE_ROUTE_NOTICE + _LOOSE_ROUTE_HINT if loose_route else NATIVE_ROUTE_NOTICE


@dataclass(frozen=True, slots=True)
class ClaudeNativePlugin:
    """An admitted dependency, not a claim of native activation or execution.

    A *parked* plugin stays out of loose Claude projection but is not declared
    to Claude either; ``parked`` carries the one diagnostic shown to the user.
    ``warning`` reports an org MCP policy violation under ``enforcement: warn``.
    ``approved_pin`` is the whole-plugin approval that admitted it; the
    deployed copy must carry exactly that pin.
    ``harnesses`` are the targets that load the plugin natively; they get no
    loose projection of it.
    """

    dependency_key: str
    name: str
    source_root: Path
    bundle_hash: str
    parked: str | None = None
    warning: str | None = None
    approved_pin: str | None = None
    harnesses: frozenset[str] = frozenset({CLAUDE})
    # Admitted as an Agent Plugin (always native), not a Claude-format plugin.
    agent_plugin: bool = False
    # The lock status a park records (#6825 review): denied for an org policy
    # block, pending approval otherwise; None when not parked.
    parked_status: str | None = None
    # Parked, but its previously deployed copy stays as the lock records it (#6825).
    held: bool = False
    # Kept without --trust-bin: the registrar writes nothing, bin/ included, and a
    # copy changed before its write refuses with this remedy (#6825).
    keep_only: str | None = None


def has_loose_route(plugin: ClaudeNativePlugin, *, user_scope: bool) -> bool:
    """Whether ``skills: ["*"]`` would deploy *plugin*'s skills loose instead.

    Only a Claude-format plugin at project scope deploys loose under a skills:
    selection (an Agent Plugin stays native; at user scope it parks), and only
    a plugin with selectable skills: otherwise the selection matches nothing.
    """
    if user_scope or plugin.agent_plugin:
        return False
    from types import SimpleNamespace

    from apm_cli.integration.skill_integrator import SkillIntegrator

    available = SkillIntegrator.available_skill_names(
        SimpleNamespace(
            install_path=plugin.source_root, package_type=PackageType.MARKETPLACE_PLUGIN
        )
    )
    return bool(available)


def fingerprint_native_claude_source(root: Path, *, portable: bool = False) -> str:
    """Translate canonical native fingerprint failures at the Claude boundary.

    *portable* selects the path-and-bytes digest recorded for a committed
    project-scope root, the same value as the approval pin: a teammate's
    checkout without the exec bit (Windows, ``core.fileMode=false``) must
    still match. The per-machine digest, exec bit included, still compares a
    deployed copy with its local source.
    """
    try:
        if portable:
            return native_plugin_fingerprint(root)
        return compute_native_plugin_hash(root)
    except (OSError, PathTraversalError) as exc:
        raise ClaudeNativePluginError(
            f"Cannot fingerprint native Claude source {root}: unreadable data, unsafe path or "
            "symlink. Restore the intact package before retrying."
        ) from exc


def pin_native_claude_source(root: Path) -> str:
    """The trust owner's whole-plugin approval pin of *root*."""
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint

    try:
        return native_plugin_fingerprint(root)
    except (OSError, PathTraversalError) as exc:
        raise ClaudeNativePluginError(
            f"Cannot compute the approval pin of native Claude source {root}: unreadable data, "
            "unsafe path or symlink. Restore the intact package before retrying."
        ) from exc


INERT, COMPONENT, CAPABILITY = "inert", "component", "capability"
# Every Claude plugin.json field this route knows, by what it can do (#5701).
# inert: a field Claude Code documents and runs nothing from; it validates
# inert paths (icon, types) itself. component: a path inside the plugin root,
# vetted for containment. capability: a key that makes Claude Code run or
# change something org policy must control, so the plugin parks (#5732).
# A key outside the registry parks too.
MANIFEST_FIELD_CLASSES: dict[str, str] = {
    "$schema": INERT,  # a JSON Schema annotation Claude ignores
    "name": INERT,
    "version": INERT,
    "description": INERT,
    "author": INERT,
    "homepage": INERT,
    "repository": INERT,
    "license": INERT,
    "keywords": INERT,
    "displayName": INERT,
    "documentationUrl": INERT,
    "supportUrl": INERT,
    "privacyPolicyUrl": INERT,
    "termsOfServiceUrl": INERT,
    "icon": INERT,
    "types": INERT,
    "metadata": INERT,
    "engines": INERT,
    "network": INERT,
    "defaultEnabled": INERT,
    "commands": COMPONENT,
    "agents": COMPONENT,
    "skills": COMPONENT,
    "hooks": COMPONENT,
    "mcpServers": COMPONENT,
    "lspServers": COMPONENT,
    "dependencies": CAPABILITY,
    "outputStyles": CAPABILITY,
    "settings": CAPABILITY,
    "monitors": CAPABILITY,
    "workflows": CAPABILITY,
    "userConfig": CAPABILITY,
    "channels": CAPABILITY,
    "experimental": CAPABILITY,  # carries monitors
}
# Inert fields Claude reads only as text: any other JSON type parks.
_STRING_ONLY_FIELDS = (
    "displayName",
    "documentationUrl",
    "supportUrl",
    "privacyPolicyUrl",
    "termsOfServiceUrl",
)
_COMPONENT_PATH_FIELDS = ("commands", "agents", "skills", "hooks", "mcpServers", "lspServers")
# Plugin-root entries Claude loads as a capability that this route does not
# model, so APM can neither vet nor pin their effect: park the plugin. A full
# allow-list of root entries would refuse the inert data directories
# (scripts/, resources/) that hooks and commands reference, which the
# whole-plugin pin already covers. monitors/ and workflows/ run commands
# (also gated as executables by security.trust.native_root_exec_types).
# bin/ is supported: it deploys inside the plugin root under the whole-plugin
# approval, the org bin_deploy policy and the --trust-bin posture.
_UNSUPPORTED_ROOTS = (
    ".apm/bin",
    ".apm/canvas",
    "settings.json",
    "output-styles",
    "rules",
    "monitors",
    "workflows",
)
_EXCLUDE_CLAUDE = "or exclude Claude from this dependency's targets"
# A local bundle has no dependency entry: its remedy names the reinstall (#6826, QL).
_EXCLUDE_CLAUDE_LOCAL_BUNDLE = "or reinstall with --target listing your harnesses without claude"


def _escaping_component_path(root: Path, manifest: dict[str, Any]) -> str | None:
    """Name a manifest path outside the plugin directory (req-na-002), else ``None``."""
    resolved = root.resolve()
    for field in _COMPONENT_PATH_FIELDS:
        value = manifest.get(field)
        for entry in value if isinstance(value, list) else [value]:
            if isinstance(entry, str) and not (root / entry).resolve().is_relative_to(resolved):
                return f"manifest field '{field}' points outside the plugin ({entry})"
    return None


def _mcp_policy_violation(
    root: Path, manifest: dict[str, Any], policy: Any, *, transitive: bool = False
) -> str | None:
    """Name the first MCP server org MCP policy rejects, else ``None``.

    Claude loads the plugin's servers itself, so the checks the install gate
    runs on loose servers (``policy_checks.mcp_policy_checks``) run here on
    every server Claude's loader would start (``claude_native_mcp_servers``).
    An entry APM cannot read never passes a policy that restricts anything.
    A *transitive* plugin (lock depth > 1) declares transitive servers, which
    org ``mcp.trust_transitive`` judges (req-sc-016).
    LSP servers have no org policy schema beyond ``executables``; the
    whole-plugin trust verdict is their policy.
    """
    if getattr(policy, "mcp", None) is None or getattr(policy, "enforcement", "warn") == "off":
        return None
    servers, unmodeled = claude_native_mcp_servers(root, manifest)
    if not servers and not unmodeled:
        return None
    from apm_cli.models.dependency.mcp import MCPDependency
    from apm_cli.policy.policy_checks import mcp_policy_checks, mcp_policy_restricts

    # A transitive plugin's unreadable server cannot show it is in mcp.allow either.
    restricts_transitive = transitive and not policy.mcp.trust_transitive
    if unmodeled and (mcp_policy_restricts(policy) or restricts_transitive):
        return f"MCP {unmodeled[0]} cannot be checked against org MCP policy (APM cannot read it)"
    subjects = [
        MCPDependency(
            name=server["name"],
            transport=server["transport"],
            registry=False,
            url=server["url"],
            command=server["command"],
            resolved_by=root.name if transitive else None,
            declared_depth=2 if transitive else 0,
        )
        for server in servers
    ]
    for check in mcp_policy_checks(subjects, policy):
        if not check.passed:
            subject = check.violation_subjects()[0]
            return f"MCP server '{subject.ref}' violates org policy {check.name} ({subject.reason})"
    return None


@dataclass(frozen=True)
class _Ineligible:
    """Why Claude cannot load a plugin intact, and the one next step."""

    why: str
    step: str
    name: str = ""


def native_policy_violation(root: Path, policy: Any, *, transitive: bool = False) -> str | None:
    """The org MCP policy rejection that parks a native Claude plugin, else ``None``.

    Only ``enforcement: block`` parks; install and gate retirement share it.
    """
    if getattr(policy, "enforcement", None) != "block":
        return None
    return native_policy_finding(root, policy, transitive=transitive)


_CLAUDE_MANIFEST = ".claude-plugin/plugin.json"


def claude_manifest_path(root: Path, *, sealed_root: bool = True) -> Path | None:
    """The Claude plugin manifest under *root*, or ``None`` when it has none.

    ``.claude-plugin/plugin.json`` is the manifest. ``apm pack --format
    claude-plugin`` writes that file only when the plugin has hooks; a hook-less
    bundle carries its manifest as the root ``plugin.json`` (#7152). That file
    counts only when the bundle's own lock says APM packed it as a Claude plugin
    and sealed exactly these bytes; Claude loads such a plugin from its standard
    layout, since its manifest is optional.
    """
    root = Path(root)
    canonical = root / _CLAUDE_MANIFEST
    if canonical.is_file():
        return canonical
    if not sealed_root:
        return None  # a remote dependency keeps 1.0.0's manifest (QL 03:07)
    packed = root / "plugin.json"
    if not packed.is_file() or packed.is_symlink():
        return None
    import hashlib

    import yaml

    from apm_cli.deps.lockfile_regular import read_lockfile_text
    from apm_cli.utils.yaml_io import load_yaml_str

    try:
        lock = load_yaml_str(read_lockfile_text(root / "apm.lock.yaml")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return None
    pack = lock.get("pack") if isinstance(lock, dict) else None
    if not isinstance(pack, dict) or pack.get("format") != "claude-plugin":
        return None
    sealed = (pack.get("bundle_files") or {}).get("plugin.json")
    try:
        digest = hashlib.sha256(packed.read_bytes()).hexdigest()
    except OSError:
        return None
    return packed if isinstance(sealed, str) and sealed == digest else None


def native_policy_finding(root: Path, policy: Any, *, transitive: bool = False) -> str | None:
    """The org MCP policy finding on a native Claude plugin under any enforcement but
    ``off``: ``block`` parks it, ``warn`` admits it with a warning; else ``None``."""
    manifest_path = claude_manifest_path(Path(root))
    if manifest_path is None:
        return None
    try:
        manifest = parse_plugin_manifest(manifest_path)
    except (OSError, ValueError):
        return None
    return _mcp_policy_violation(Path(root), manifest, policy, transitive=transitive)


def _native_retire_reason(
    verdict: Any, root: Path, package_info: Any, policy: Any, *, transitive: bool = False
) -> str | None:
    """Why install would park this native plugin now, or ``None`` while it is admitted."""
    from apm_cli.install.exec_gate import bin_deploy_denial

    bin_rule = bin_deploy_denial(package_info, policy) if (root / "bin").exists() else None
    why = (
        (verdict.reason if not verdict.allowed else None)
        or native_policy_violation(root, policy, transitive=transitive)
        or (f"org policy {bin_rule} blocks its bin/ executables" if bin_rule else None)
    )
    return None if why is None else str(why)


def _judged_root(record: Any, install_path: Path, modules_dir: Path) -> tuple[Path | None, str]:
    """The root to judge: the ``apm_modules`` source, else the deployed copy it verified.

    Without its source, the deployed root is judged only while it still carries
    the lock record's fingerprint; a missing root has nothing to retire, and a
    root that differs fails closed (the returned reason).
    """
    from apm_cli.core.scope import InstallScope, get_deploy_root
    from apm_cli.native_plugins.layout import plugins_root
    from apm_cli.native_plugins.scopes import PROJECT_MARKETPLACE_PATH

    if install_path.is_dir():
        return install_path, ""
    user_scope = record.marketplace_path != PROJECT_MARKETPLACE_PATH
    deploy_root = get_deploy_root(InstallScope.USER) if user_scope else Path(modules_dir).parent
    deployed = plugins_root(deploy_root) / record.name
    if deployed.is_symlink() or not deployed.is_dir():
        return None, ""
    try:
        observed = fingerprint_native_claude_source(deployed, portable=not user_scope)
    except ClaudeNativePluginError:
        observed = None
    if observed != record.fingerprint:
        return None, (
            "its apm_modules source is missing and the deployed copy differs from "
            "apm.lock.yaml, so its approval cannot be checked"
        )
    return deployed, ""


def locked_native_retired(
    lockfile: Any, modules_dir: Path, trust_ctx: Callable[[], Any], policy: Any
) -> dict[str, str]:
    """Return lock key -> reason for each native plugin install would now park (#3921).

    Judged by install's own owners: the trust owner's whole-plugin admission
    (a deny, a revoked or changed pin, an MCP or bin/ grant now missing), the
    org MCP policy under ``enforcement: block`` and the org ``bin_deploy`` rule
    for a plugin that ships ``bin/``. Without its ``apm_modules`` source the
    verified deployed root is judged instead (:func:`_judged_root`). A package
    that cannot be read is left to install, which reports it.
    """
    from apm_cli.install.drift import _build_package_info
    from apm_cli.install.exec_gate import ExecPolicyUnavailable, resolve_package_key
    from apm_cli.security.trust import admit_native_plugin

    retired: dict[str, str] = {}
    for key, dep in (getattr(lockfile, "dependencies", None) or {}).items():
        if key == "." or dep.native_plugin is None:
            continue
        root, unverified = _judged_root(
            dep.native_plugin, dep.to_dependency_ref().get_install_path(modules_dir), modules_dir
        )
        if unverified:
            retired[key] = unverified
        if root is None:
            continue
        try:
            package_info = _build_package_info(dep, root, Path(modules_dir).parent)
            pkg_key = resolve_package_key(package_info, key)
            verdict = admit_native_plugin(
                trust_ctx(),
                tuple(dict.fromkeys((pkg_key, pkg_key.split("#", 1)[0]))),
                root,
                transitive=(dep.depth or 1) > 1,
            )
        except (ExecPolicyUnavailable, OSError, ValueError):
            continue
        why = _native_retire_reason(
            verdict, root, package_info, policy, transitive=(dep.depth or 1) > 1
        )
        if why is not None:
            retired[key] = why
    return retired


def locked_transitive_native_refusals(lockfile: Any, modules_dir: Path, policy: Any) -> list[str]:
    """Subjects of each locked transitive native plugin org ``mcp.trust_transitive`` withholds.

    The audit counterpart of the install park (:func:`_mcp_policy_violation`):
    a server ``mcp.allow`` does not list, and any MCP entry APM cannot read,
    for a policy applied after deployment (req-sc-016).
    """
    from apm_cli.security.trust import unlisted_transitive_servers, withholds_transitive

    if not withholds_transitive(policy):
        return []
    refused: list[str] = []
    for key, dep in (getattr(lockfile, "dependencies", None) or {}).items():
        if key == "." or dep.native_plugin is None or (dep.depth or 1) <= 1:
            continue
        root, unverified = _judged_root(
            dep.native_plugin, dep.to_dependency_ref().get_install_path(modules_dir), modules_dir
        )
        if root is None:
            refused.extend([f"{key}: MCP cannot be checked ({unverified})"] if unverified else [])
            continue
        try:
            manifest = parse_plugin_manifest(claude_manifest_path(root) or root / _CLAUDE_MANIFEST)
        except (OSError, ValueError):
            refused.append(f"{key}: MCP cannot be checked (plugin.json cannot be read)")
            continue
        servers, unmodeled = claude_native_mcp_servers(root, manifest)
        refused.extend(unlisted_transitive_servers([s["name"] for s in servers], policy))
        refused.extend(f"{key}: MCP {entry} (APM cannot read it)" for entry in unmodeled)
    return refused


def refuse_disallowed_carried_native(ctx: Any, dep_key: str, package_info: Any) -> None:
    """Refuse a run that would carry a native plugin the gates no longer admit (#3921).

    A run whose targets never reach a native plugin (``--target copilot`` on a
    Claude-only plugin) keeps its row whole. It may only while install's own
    verdict still admits the plugin; otherwise the run fails before any write.
    """
    from apm_cli.install.plan_admission import native_plugin_verdict
    from apm_cli.install.template import effective_allow_map

    verdict = native_plugin_verdict(dep_key, package_info, effective_allow_map(ctx), ctx=ctx)
    if verdict is None:
        return
    policy = getattr(getattr(ctx, "policy_fetch", None), "policy", None)
    from apm_cli.install.plan_admission import _is_transitive

    why = _native_retire_reason(
        verdict,
        Path(package_info.install_path),
        package_info,
        policy,
        transitive=_is_transitive(package_info, ctx),
    )
    if why is not None:
        command = "apm install --global" if is_user_scope(ctx.scope) else "apm install"
        raise ClaudeNativePluginError(
            f"Native plugin '{dep_key}' is no longer allowed ({why}), and this run's "
            "targets do not reach it, so it cannot keep it. "
            + NATIVE_PLUGIN_CARRIED_DISALLOWED.with_command(command).sentence()
        )


def _intact_source(
    root: Path,
    skill_subset: tuple[str, ...] | None,
    *,
    portable: bool = False,
    route: str = "declared",
    sealed_root: bool = True,
) -> _Ineligible | tuple[dict[str, Any], str, str]:
    """Return ``(manifest, name, fingerprint)``, or why the plugin cannot load intact.

    *route* picks the remedy's exclusion step, as in :func:`_unsupported_capability`.
    """
    exclude = _EXCLUDE_CLAUDE_LOCAL_BUNDLE if route == "local-bundle" else _EXCLUDE_CLAUDE
    manifest_path = claude_manifest_path(root, sealed_root=sealed_root)
    if manifest_path is None:
        return _Ineligible(
            "it has no .claude-plugin/plugin.json, so Claude cannot load it intact",
            f"Ask the publisher to add .claude-plugin/plugin.json, {exclude}",
        )
    if has_skill_selection(skill_subset):
        return _Ineligible(
            "Claude loads whole plugins, so its skills: selection cannot be honored",
            f"Remove the skills: selection to install the complete plugin, {exclude}",
        )
    if root.is_symlink() or has_symlink_component(root, manifest_path):
        return _Ineligible(
            "its .claude-plugin/plugin.json path contains a symlink",
            f"Ask the publisher to ship the manifest as a regular file, {exclude}",
        )
    try:
        manifest = parse_plugin_manifest(manifest_path)
    except (OSError, ValueError):
        return _Ineligible(
            "its .claude-plugin/plugin.json cannot be read as a JSON object",
            f"Ask the publisher to fix the manifest, {exclude}",
        )
    name = manifest.get("name")
    if not is_safe_plugin_name(name):
        return _Ineligible(
            f"its plugin name {name!r} is missing or unsafe (letters, digits, '-', '_' and inner '.')",
            f"Ask the publisher to fix 'name' in .claude-plugin/plugin.json, {exclude}",
        )
    try:
        fingerprint = fingerprint_native_claude_source(root, portable=portable)
    except ClaudeNativePluginError:
        return _Ineligible(
            "it contains a symlink or an unreadable file, which an intact copy cannot carry",
            f"Ask the publisher to replace symlinks with regular files, {exclude}",
            name,
        )
    return manifest, name, fingerprint


def _unsupported_capability(
    root: Path, manifest: dict[str, Any], *, route: str = "declared"
) -> _Ineligible | None:
    """Name a capability this route cannot resolve or vet, else ``None``.

    *route* picks the remedy's exclusion step: ``"local-bundle"`` names the reinstall.
    """
    exclude = _EXCLUDE_CLAUDE_LOCAL_BUNDLE if route == "local-bundle" else _EXCLUDE_CLAUDE
    if manifest.get("dependencies"):
        return _Ineligible(
            "it declares plugin dependencies, which APM cannot resolve yet",
            f"Install each required plugin as its own dependency, {exclude}",
        )
    unknown = [
        key
        for key in manifest
        if key != "dependencies" and MANIFEST_FIELD_CLASSES.get(key) not in (INERT, COMPONENT)
    ]
    unsupported = [entry for entry in _UNSUPPORTED_ROOTS if (root / entry).exists()]
    if unknown or unsupported:
        return _Ineligible(
            "it ships " + ", ".join(sorted(unknown) + unsupported) + ", which APM cannot vet "
            "for Claude (supported: commands, skills, agents, hooks, bin/, MCP and LSP servers)",
            f"Ask the publisher to drop them, {exclude}",
        )
    malformed = next(
        (f for f in _STRING_ONLY_FIELDS if not isinstance(manifest.get(f, ""), str)), None
    )
    escaping = (
        f"manifest field '{malformed}' must be a string"
        if malformed is not None
        else _escaping_component_path(root, manifest)
    )
    if escaping is not None:
        return _Ineligible(escaping, f"Ask the publisher to fix the manifest, {exclude}")
    reserved = _reserved_server_name(root, manifest)
    if reserved is not None:
        return _Ineligible(
            f"its server name '{reserved}' is a reserved object key "
            "(__proto__, constructor, prototype)",
            f"Ask the publisher to rename the server, {exclude}",
        )
    return None


def _reserved_server_name(root: Path, manifest: dict[str, Any]) -> str | None:
    """The first MCP or LSP server key Claude could load that is a reserved key.

    Reads raw keys from every source: all MCP declarations whatever their
    transport, the manifest's ``lspServers`` and every LSP file at the root.
    """
    import logging

    from apm_cli.deps.plugin_parser import _extract_lsp_servers, _read_lsp_file

    names: list[str] = []
    claude_native_mcp_servers(root, manifest, keys=names)
    names.extend(str(name) for name in _extract_lsp_servers(root, manifest))
    quiet = logging.getLogger("apm.native-admission")
    for candidate in ("com.microsoft.apm/lsp.json", "lsp.json", ".lsp.json"):
        if (root / candidate).is_file():
            names.extend(str(name) for name in _read_lsp_file(root, candidate, quiet))
    return next((name for name in names if is_reserved_server_name(name)), None)


def native_claude_harnesses(
    package_info: PackageInfo,
    *,
    targets: list[Any],
    scope: Any,
    skill_subset: tuple[str, ...] | None,
    personal: Collection[str] = (),
) -> set[str]:
    """The Claude harnesses that load *package_info* whole as a native plugin (empty: loose).

    The one decision of the native Claude route, read by the plan and by the
    install trust question, which must ask for the whole-plugin pin (#6802).
    *personal* are the developer's own harnesses: they never make a packed bundle
    native, so install and the audit replay (which has none) take one route.
    """
    user_scope = is_user_scope(scope)
    harnesses = plugin_harnesses(agent_plugin=False, user_scope=user_scope) & {
        t.name for t in targets
    }
    if not harnesses:
        return set()
    root = Path(package_info.install_path)
    package_type = package_info.package_type
    reference = package_info.dependency_ref
    normalized_virtual = (
        package_type is PackageType.SKILL_BUNDLE
        and reference is not None
        and reference.is_virtual
        and has_normalized_plugin_skill_sources_receipt(root)
    )
    if package_type is not PackageType.MARKETPLACE_PLUGIN and not normalized_virtual:
        return set()
    # At both scopes only a Claude plugin with a manifest goes native (an `apm pack`
    # bundle's sealed root plugin.json counts for a Claude target, D6 = B; with no
    # Claude target every bundle keeps 1.0.0's route, QL 07:18); any other plugin
    # deploys loose instead of parking and deploying nothing (#7152). A skills:
    # selection, which a whole-plugin load cannot honor, deploys loose at project
    # scope; at user scope it parks.
    sealed_root = is_local_source(package_info) and CLAUDE in harnesses - set(personal)
    manifest = claude_manifest_path(root, sealed_root=sealed_root)
    if manifest is None:
        return set()
    if user_scope:
        return harnesses
    if has_skill_selection(skill_subset):
        return set()
    if manifest == root / "plugin.json" and getattr(package_info, "replay_recorded_loose", False):
        # Audit judges the deployment the lock records (Regent A): a bundle 1.0.0
        # installed loose replays loose until the next install switches it.
        package_info.replay_route_switch = True
        return set()
    return harnesses


def note_marketplace_provenance(package_info: Any, provenance: Any, lockfile: Any) -> None:
    """Mark *package_info*'s reference as marketplace-resolved when this install's
    marketplace provenance or its lock row records the marketplace that chose it: a
    local catalog resolves to a plain local path (QL 03:07)."""
    reference = getattr(package_info, "dependency_ref", None)
    if reference is None or not getattr(reference, "is_local", False):
        return
    key = reference.get_unique_key()
    row = lockfile.get_dependency(key) if lockfile is not None else None
    if key in (provenance or {}) or getattr(row, "discovered_via", None):
        reference.marketplace_resolved = True


def is_local_source(package_info: PackageInfo) -> bool:
    """Whether *package_info* comes from a local path (``apm install <bundle>`` or a
    declared ``path:``): only there does an ``apm pack`` bundle's sealed root
    ``plugin.json`` count as its manifest (D6 = B, QL 03:07). A git or marketplace
    dependency keeps 1.0.0's route."""
    reference = getattr(package_info, "dependency_ref", None)
    if reference is None or not getattr(reference, "is_local", False):
        return False
    # A marketplace entry resolved to a local folder is still marketplace-declared.
    return not (
        getattr(reference, "is_marketplace", False)
        or getattr(reference, "marketplace_resolved", False)
        or getattr(reference, "marketplace_name", None)
    )


def loads_whole_at_project(root: Path) -> bool:
    """Whether a project install loads *root* whole: a Claude plugin with a manifest.

    The manifest is ``.claude-plugin/plugin.json``, or the root ``plugin.json`` an
    ``apm pack`` bundle seals (:func:`claude_manifest_path`); APM's copy of such a
    plugin carries the materialized ``.claude-plugin/plugin.json`` (D6 = B).
    """
    return claude_manifest_path(root) is not None


def materializes_manifest(root: Path) -> bool:
    """Whether APM's native copy of *root* gets ``.claude-plugin/plugin.json`` written:
    its manifest is the sealed root ``plugin.json`` of an ``apm pack`` bundle."""
    return claude_manifest_path(root) == Path(root) / "plugin.json"


def local_bundle_native_refusal(
    root: Path, *, bundle_format: str | None, targets: list[Any], scope: Any
) -> str | None:
    """Why the Claude plugin a ``--format claude-plugin`` bundle carries cannot load whole.

    The decision and admission are the declared route's (:func:`native_claude_harnesses`,
    :func:`_intact_source`, :func:`_unsupported_capability`); where a declared dependency
    parks with a warning, ``apm install <bundle>`` fails with this reason, because
    nothing the command named was installed. ``None``: no refusal.
    """
    from apm_cli.bundle.formats import BundleFormat

    user_scope = is_user_scope(scope)
    if bundle_format != BundleFormat.CLAUDE_PLUGIN.value:
        return None
    if not plugin_harnesses(agent_plugin=False, user_scope=user_scope) & {t.name for t in targets}:
        return None
    if claude_manifest_path(root) is None or (not user_scope and not loads_whole_at_project(root)):
        return None  # not a whole Claude plugin here: the loose route, as on 1.0.0
    intact = _intact_source(root, None, portable=not user_scope, route="local-bundle")
    if isinstance(intact, _Ineligible):
        return f"{intact.why}. {intact.step}."
    unsupported = _unsupported_capability(root, intact[0], route="local-bundle")
    return None if unsupported is None else f"{unsupported.why}. {unsupported.step}."


def loads_whole(target_names: Collection[str], harnesses: Collection[str]) -> bool:
    """THE native-vs-loose routing decision (#6825 review): a package loads whole when
    every target it deploys to loads it as a native plugin, so no loose target
    deploys separate files. Install routes by it; the exec-status replay re-derives
    the lock's verdict with it, from the lock's native record and the run's targets.
    """
    names = set(target_names)
    return bool(names) and names <= set(harnesses)


def plan_native_claude_plugin(
    package_info: PackageInfo,
    *,
    package_name: str,
    targets: list[Any],
    scope: Any,
    skill_subset: tuple[str, ...] | None,
    admit: Callable[[], Any],
    skip_bin: bool,
    policy: Any = None,
    deployed: Any = None,
    bin_denied: str | None = None,
    transitive: bool = False,
    personal: Collection[str] = (),
) -> ClaudeNativePlugin | None:
    """Admit a complete, approved plugin without altering native selection.

    *admit* returns the trust owner's whole-plugin verdict on this source
    (``security.trust.admit_native_plugin``), or ``None`` for local content.
    That verdict covers the plugin's MCP and LSP servers and its ``bin/``,
    including the default refusal of a transitive plugin's MCP servers with
    the gate off. *policy* is the org policy: a declared MCP server it rejects
    parks the whole plugin under ``enforcement: block`` (Claude cannot enable
    part of a plugin). *bin_denied* names the org ``bin_deploy`` rule that
    blocks this package's ``bin/``; *skip_bin* is the ``--trust-bin`` posture
    for this run. Either parks a plugin that ships ``bin/``. *deployed* is the copy
    the previous lock deployed (``native_plugins.carry.DeployedCopy``), given only
    under the run's default posture: a non-interactive run writes no ``bin/``
    without ``--trust-bin`` (OpenAPM req-sc-014), so a changed source keeps that
    copy as deployed unless a deny refuses the copy itself, and an unchanged one is
    kept only when keeping it stages nothing (``keep_only`` for the registrar).

    A plugin Claude cannot load intact is parked, never projected loose: the
    install continues and the warning names the package and the next step.

    Normalized virtual plugins in older locks can have SKILL_BUNDLE type.
    Only the parser-owned normalization receipt admits that compatibility
    case; an incidental Claude manifest never overrides APM package intent.
    """
    user_scope = is_user_scope(scope)
    harnesses = native_claude_harnesses(
        package_info,
        targets=targets,
        scope=scope,
        skill_subset=skill_subset,
        personal=personal,
    )
    if not harnesses:
        return None
    root = Path(package_info.install_path)
    from apm_cli.security.trust_fingerprint import seal_native_plugin

    # Judged, recorded and copied from one read of the plugin (#6802).
    seal_native_plugin(root)

    from apm_cli.security.executables import TRUST_DENIED, TRUST_GATED

    def park(
        why: str, step: str, name: str, fingerprint: str = "", status: str = TRUST_GATED
    ) -> ClaudeNativePlugin:
        return ClaudeNativePlugin(
            package_name,
            name,
            root.resolve(),
            fingerprint,
            parked=f"Parked native plugin {package_name}: {why}\n    {step}",
            harnesses=harnesses,
            parked_status=status,
        )

    intact = _intact_source(
        root, skill_subset, portable=not user_scope, sealed_root=is_local_source(package_info)
    )
    if isinstance(intact, _Ineligible):
        return park(intact.why, intact.step, intact.name or root.name)
    manifest, name, fingerprint = intact
    unsupported = _unsupported_capability(root, manifest)
    if unsupported is not None:
        return park(unsupported.why, unsupported.step, name, fingerprint)
    violation = _mcp_policy_violation(root, manifest, policy, transitive=transitive)
    if violation is not None and getattr(policy, "enforcement", None) == "block":
        return park(
            violation,
            "Ask your org policy owner to allow the server, or remove this dependency",
            name,
            fingerprint,
            TRUST_DENIED,
        )
    ships_bin = (root / "bin").exists()
    if ships_bin and bin_denied is not None:
        return park(
            f"org policy {bin_denied} blocks its bin/ executables",
            "Ask your org policy owner to allow it, or remove this dependency",
            name,
            fingerprint,
            TRUST_DENIED,
        )
    warning = None if violation is None else f"Native plugin {package_name}: {violation}"
    bin_step = (
        CLAUDE_PLUGIN_BIN_UNTRUSTED
        if user_scope
        else CLAUDE_PLUGIN_BIN_UNTRUSTED.with_command("apm install --trust-bin")
    ).sentence()
    verdict = admit()
    if (
        ships_bin
        and skip_bin
        and deployed is not None
        and deployed.fingerprint != fingerprint
        and _bin_consent_refusal(verdict)
        and not deployed.denied()  # the copy kept enabled must pass deny too (#6825)
    ):
        # A pin approves the plugin, never this run's bin/ opt-in (#6825 review, QL A').
        # Only a refusal about consent holds: a deny or a revoked pin parks (req-sc-009).
        why = "a non-interactive install writes its changed bin/ only with --trust-bin"
        note = kept_note(f"the deployed copy of native plugin '{name}'", why, bin_step)
        return ClaudeNativePlugin(
            package_name,
            name,
            root.resolve(),
            fingerprint,
            parked=note,
            harnesses=harnesses,
            held=True,
        )
    parked = None
    if verdict is not None and not verdict.allowed:
        from apm_cli.security.trust import parked_plugin_message

        parked = parked_plugin_message(
            package_name, str(verdict.reason), verdict.detail, user_scope=user_scope
        )
    elif (
        ships_bin
        and skip_bin
        and not (
            deployed is not None
            and getattr(verdict, "pin", None)
            and deployed.exact()  # keeping it re-stages nothing, bin/ included (#6825)
        )
    ):
        # Only an approved copy already deployed byte for byte stays: nothing is written.
        return park("its bin/ executables are not trusted in this run", bin_step, name, fingerprint)
    return ClaudeNativePlugin(
        package_name,
        name,
        root.resolve(),
        fingerprint,
        parked=parked,
        warning=warning,
        approved_pin=getattr(verdict, "pin", None) if parked is None else None,
        harnesses=harnesses,
        parked_status=None if parked is None else verdict.exec_status,
        keep_only=bin_step if parked is None and ships_bin and skip_bin else None,
    )


def _bin_consent_refusal(verdict: Any) -> bool:
    """Whether *verdict* admits the plugin or refuses it only for changed content."""
    from apm_cli.security.trust import REASON_DEFINITION_CHANGED

    return verdict is None or verdict.allowed or verdict.reason == REASON_DEFINITION_CHANGED


def native_service_runtimes(
    package_key: str, locked: Any, run_keys: Collection[str] = ()
) -> frozenset[str]:
    """Runtimes that load a dependency's MCP and LSP servers from its native plugin.

    A harness loads an admitted plugin's servers itself, so APM must not also
    write them into that harness's config; a parked plugin is not deployed, so
    its servers must not reach those harnesses loose either. The lock's
    ``native_plugin`` record names the scope, and so the harnesses; *run_keys*
    are plugins this install routed natively (admitted or parked) that have
    no record, whose servers stay out of every harness that could load them.
    """
    record = getattr(locked, "native_plugin", None)
    if record is not None:
        return record_harnesses(getattr(locked, "package_type", None), record.marketplace_path)
    if package_key in run_keys:
        return frozenset({CLAUDE, COPILOT})
    return frozenset()


def refuse_owned_bundle_servers(ctx: Any, package_info: Any) -> None:
    """Refuse an explicit local bundle's MCP or LSP servers another owner holds (#7232).

    The native route asks the loose route's owner decisions
    (:func:`refuse_mcp_owner_conflicts`, :func:`refuse_bundle_lsp_owner_conflicts`)
    before it declares anything. A bundle the lock does not record yet owns no
    server; a recorded one owns the servers it recorded under its own token.
    """
    install_path = getattr(package_info, "install_path", None)
    package = getattr(package_info, "package", None)
    lockfile = getattr(ctx, "existing_lockfile", None)
    if lockfile is None or package is None or install_path is None:
        return
    if not is_local_source(package_info):
        return
    from apm_cli.bundle.local_bundle import detect_local_bundle

    names = {dependency.name for dependency in package.get_mcp_dependencies()}
    lsp = list(package.get_lsp_dependencies())
    bundle = detect_local_bundle(Path(install_path)) if (names or lsp) else None
    if bundle is None:
        return
    key = package_info.dependency_ref.get_unique_key()
    refuse_bundle_server_owners(
        lockfile,
        mcp_names=names,
        lsp=lsp,
        recorded=[key] if lockfile.get_dependency(key) is not None else [],
        package_name=package.name,
        package_dir=Path(install_path),
        package_id=bundle.package_id,
    )


def refuse_bundle_server_owners(
    lockfile: Any,
    *,
    mcp_names: Any,
    lsp: list[Any],
    recorded: list[str],
    package_name: str,
    package_dir: Path,
    package_id: str,
    inventory: tuple[Path, Path] | None = None,
) -> None:
    """The one identity rule for a local bundle's MCP and LSP server names (#7232).

    A bundle the scope already declares (its *recorded* lock keys) owns the servers it
    recorded; any other is the bundle an earlier loose install recorded under the loose
    route's identity, its package id, so its own servers never conflict. *inventory*
    (modules dir, lock dir) also holds names another locked package declares while its
    servers are not yet live (QL 07:04).
    """
    from apm_cli.install.lsp.integration import (
        declared_lsp_owners,
        package_lsp_owner,
        refuse_bundle_lsp_owner_conflicts,
    )
    from apm_cli.install.mcp.ownership import refuse_mcp_owner_conflicts
    from apm_cli.integration.mcp_config_view import (
        bundle_mcp_owner_token,
        mcp_package_owner,
        recorded_declaration_fingerprints,
    )

    token = (
        mcp_package_owner(package_name, package_dir=package_dir)
        if recorded
        else bundle_mcp_owner_token(package_id)
    )
    if inventory is None:
        refuse_mcp_owner_conflicts(lockfile, mcp_names, token)
    else:
        own = recorded_declaration_fingerprints(lockfile, recorded, *inventory)
        refuse_mcp_owner_conflicts(lockfile, mcp_names, token, own_parked=own)
    owners = {package_lsp_owner(key) for key in recorded}
    rest = [dep for dep in lsp if lockfile.lsp_config_provenance.get(dep.name) not in owners]
    if inventory is None or not lsp:
        refuse_bundle_lsp_owner_conflicts(lockfile, rest, package_id)
        return
    from apm_cli.deps.lockfile import get_lockfile_path

    declared = declared_lsp_owners(inventory[0], get_lockfile_path(inventory[1]), recorded)
    refuse_bundle_lsp_owner_conflicts(lockfile, rest, package_id, declared=declared)


def queue_native_claude(
    ctx: Any, package_name: str, plugin: Any, diagnostics: Any, whole_package: Any = None
) -> None:
    """Hand an admitted plugin to native declaration; report a parked one.

    A parked plugin is neither projected loose nor declared to Claude
    (OpenAPM req-na-005): it is not deployed and the user sees why. Any
    pending-approval entry for it is marked native, so approving pins the
    whole plugin rather than per-file items its native route never reads.
    """
    if plugin is None or ctx is None:
        return
    refuse_owned_bundle_servers(ctx, whole_package)
    native_keys = getattr(ctx, "claude_native_keys", None)
    if native_keys is not None:
        native_keys.add(package_name)
    if plugin.warning and diagnostics is not None:
        diagnostics.warn(plugin.warning, package=package_name)
    if plugin.parked and plugin.held:
        # Deployed nothing: the lock keeps the previous row and records whole (#6825).
        carried = getattr(ctx, "native_carried_keys", None)
        if carried is not None:
            carried.add(package_name)
        blocked = getattr(ctx, "blocked_executables", None)
        if blocked:  # its one remedy is --trust-bin, never a pending approval (#6825)
            blocked[:] = [
                decl
                for decl in blocked
                if not (
                    decl.install_path and Path(decl.install_path).resolve() == plugin.source_root
                )
            ]
        if diagnostics is not None:
            diagnostics.warn(plugin.parked, package=package_name)
        return
    if whole_package is not None:  # parked or admitted, the native outcome owns the row
        _settle_whole_plugin(ctx, package_name, whole_package, plugin)
    if plugin.parked:
        from dataclasses import replace

        if "copilot" in plugin.harnesses:
            ctx.native_rejected_names.add(plugin.name)

        blocked = getattr(ctx, "blocked_executables", None)
        if blocked:
            blocked[:] = [
                replace(decl, native_plugin=True)
                if decl.install_path and Path(decl.install_path).resolve() == plugin.source_root
                else decl
                for decl in blocked
            ]
        if diagnostics is not None:
            diagnostics.warn(plugin.parked, package=package_name)
        return
    ctx.claude_native_plugins[package_name] = plugin


def _settle_whole_plugin(ctx: Any, package_name: str, package_info: Any, plugin: Any) -> None:
    """A package that loads whole (:func:`loads_whole`) records the gate's native
    verdict, the one ``--frozen`` and ``audit --ci`` replay (#6825 review): the split
    gate parked a type the whole-plugin pin admits, or passed hook pins while a stale
    whole-plugin pin parks the plugin (``denied`` stays distinct from pending).
    A park's outcome owns the row: the trust verdict only refines a deploy, and
    can make a park more severe, never ``deployed``. Deployed, it leaves the
    pending list.
    """
    from apm_cli.install.exec_gate import current_exec_decision
    from apm_cli.security.executables import (
        TRUST_DEPLOYED,
        TRUST_GATED,
        more_severe_exec_status,
    )

    trust = getattr(ctx, "exec_trust_ctx", None)
    statuses = getattr(ctx, "package_exec_status", None)
    if trust is None or statuses is None:
        return  # a whole decision makes its own row: the split gate may have none (#6825)
    root = getattr(ctx, "project_root", None)
    status, allowed = current_exec_decision(
        lambda: trust, package_info, package_name, whole=True, manifest_root=root
    )
    if status is None:
        return
    if plugin.parked:
        park = plugin.parked_status or TRUST_GATED
        status = park if status == TRUST_DEPLOYED else more_severe_exec_status(status, park)
        allowed = ()
    statuses[package_name] = status
    allowed_types = getattr(ctx, "package_exec_allowed_types", {})
    if allowed:
        allowed_types[package_name] = allowed
    else:
        allowed_types.pop(package_name, None)
    blocked = getattr(ctx, "blocked_executables", None)
    if blocked and status == TRUST_DEPLOYED:
        blocked[:] = [
            decl
            for decl in blocked
            if not (decl.install_path and Path(decl.install_path).resolve() == plugin.source_root)
        ]
