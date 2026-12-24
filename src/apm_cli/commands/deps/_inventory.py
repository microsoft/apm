"""Read-only per-package inventory for ``apm deps list``.

Reports two facts per installed package without mutating anything:

* **Targets** -- the deployment targets the lockfile's deployment ledger
  records for the package in the listed scope.
* **MCPs** -- the number of MCP servers the package declares.

Targets come from recorded lock state only: the deployment ledger rows and, for
a package installed whole as a native plugin, the harnesses its ``native_plugin``
record says APM enabled it in. They are never inferred from the configured target
list or from directory names. Package contents (MCPs) and recorded deployment
(targets) are reported separately and say nothing about live runtime health.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from ...core.scope import manifest_file
from ...models.apm_package import APMPackage
from ...models.manifest_io import load_manifest

if TYPE_CHECKING:
    from ...agent_plugins.ir import AgentPlugin
    from ...core.deployment_state import DeploymentRecord

# Service locators store the client destination in the runtime field.
_SERVICE_TARGETS = frozenset({"mcp", "lsp"})

# Why a Targets cell is marked ``*``. These are the ``TargetsResult.notes`` values.
NOTE_LEGACY = "legacy"
NOTE_LSP_SCOPE = "unattributed LSP"
NOTE_MCP_SCOPE = "unattributed MCP"
NOTE_MCP_UNREADABLE = "unreadable MCP"
NOTE_UNRECORDED = "unrecorded"

# Legend wording per cause, in the order causes are listed.
_CAUSE_TEXT = {
    NOTE_LEGACY: "legacy records",
    NOTE_LSP_SCOPE: "LSP destinations lack package attribution",
    NOTE_MCP_SCOPE: "MCP servers recorded for the whole scope",
    NOTE_MCP_UNREADABLE: "MCP definitions couldn't be read",
}
# Why an ``unknown`` row's targets cannot be resolved, one cause per note.
_UNKNOWN_TEXT = {
    NOTE_UNRECORDED: "apm.lock.yaml records no deployment for it",
    NOTE_MCP_SCOPE: "no deployment record names its MCP servers",
    NOTE_LSP_SCOPE: "no deployment record names its LSP servers",
    NOTE_MCP_UNREADABLE: "its MCP definitions couldn't be read",
}
_AMBIGUOUS_TEXT = "ambiguous: only legacy records, which name no target, are recorded"

# Inspection failures: the package or its manifest cannot be read or is invalid.
# ``ValueError`` covers ``UnicodeDecodeError``, ``AgentPluginError`` and
# ``PathTraversalError``; ``OSError`` covers permission and missing-path errors.
# Anything else is a programming error and must propagate.
_INSPECTION_FAILURES = (OSError, ValueError, yaml.YAMLError)

# Plugin MCP diagnostics that mean the whole MCP document was disabled (as
# opposed to one invalid server being dropped): the count cannot be trusted.
_MCP_DOCUMENT_UNREADABLE_CODES = frozenset(
    {
        "assets.package.invalid",
        "mcp.location.ambiguous",
        "mcp.location.invalid",
        "mcp.document.invalid",
    }
)


class TargetEvidence(str, Enum):
    """How much the recorded deployment state says about a package's targets."""

    KNOWN = "known"
    """Every recorded row for the package names a concrete target."""

    UNAVAILABLE = "unavailable"
    """No attributable record: no canonical ledger, or content with no row."""

    AMBIGUOUS = "ambiguous"
    """Rows exist but none names a concrete target (all unattributed)."""

    PARTIAL = "partial"
    """Some rows name a concrete target; others are unattributed."""


@dataclass(frozen=True)
class TargetsResult:
    """Recorded deployment targets for one package in one scope."""

    evidence: TargetEvidence
    targets: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    """Why a ``PARTIAL`` or ``UNAVAILABLE`` result is not fully known (``NOTE_*``)."""


@dataclass(frozen=True)
class McpResult:
    """MCP servers declared by a package manifest.

    ``count`` is ``None`` when the package could not be inspected, which is
    different from a successfully inspected package that declares ``0``.
    """

    count: int | None
    has_other_content: bool = False
    has_lsp: bool = False


def _service_destination(runtime: str | None) -> str | None:
    from ...core.target_catalog import get_target_capability

    if runtime is None:
        return None
    try:
        return get_target_capability(runtime).name
    except KeyError:
        return None


def native_plugin_targets(lockfile: object) -> dict[str, tuple[str, ...]]:
    """Return ``{dependency_key: targets}`` for packages installed whole as native plugins.

    The targets are the harnesses the lock's ``native_plugin`` record says APM
    enabled the plugin in (``registrar.native_ownership``, the decision install
    records). A native plugin carries no ``deployments`` rows: the harness loads
    the whole plugin, its MCP and LSP servers included.
    """
    from ...claude_plugins.registrar import native_ownership

    return {key: tuple(sorted(own.enabled)) for key, own in native_ownership(lockfile).items()}


def scope_mcp_targets(
    lockfile: Any, owner_index: dict[str, tuple[DeploymentRecord, ...]] | None
) -> dict[str, tuple[tuple[str, ...], int]]:
    """Return ``{dependency_key: (targets, servers)}`` for scope-level MCP rows.

    MCP servers are recorded for the whole scope (owner ``.``), one row per
    server and runtime. ``mcp_config_provenance`` records the package that
    declared each server as ``mcp_package_owner`` spells it (a package can never
    claim the local-bundle namespace); the row is credited to that package when
    exactly one locked dependency carries that token, otherwise it stays
    unattributed.
    """
    from ...integration.mcp_config_view import mcp_package_owner

    if owner_index is None:
        return {}
    written: dict[str, set[str]] = {}
    for record in owner_index.get(".", ()):
        destination = (
            _service_destination(record.locator.runtime) if record.locator.target == "mcp" else None
        )
        if destination is not None:
            written.setdefault(record.locator.value, set()).add(destination)
    keys_by_name: dict[str, list[str]] = {}
    for key, dependency in lockfile.dependencies.items():
        if key != ".":
            token = mcp_package_owner(dependency.name, package_dir=Path(key))
            keys_by_name.setdefault(token, []).append(key)
    credited: dict[str, tuple[set[str], set[str]]] = {}
    for server, declarers in (lockfile.mcp_config_provenance or {}).items():
        if server not in written:
            continue
        for declarer in [declarers] if isinstance(declarers, str) else declarers:
            keys = keys_by_name.get(declarer, [])
            if len(keys) == 1:
                targets, servers = credited.setdefault(keys[0], (set(), set()))
                targets.update(written[server])
                servers.add(server)
    return {key: (tuple(sorted(t)), len(s)) for key, (t, s) in credited.items()}


def package_targets(
    records: tuple[DeploymentRecord, ...] | None,
    *,
    mcp_count: int | None = 0,
    has_primitives: bool = False,
    has_lsp: bool = False,
    native_targets: tuple[str, ...] = (),
    scope_mcp: tuple[tuple[str, ...], int] = ((), 0),
) -> TargetsResult:
    """Return the recorded deployment targets a package's own rows support.

    A pure function of the package's already-resolved ledger rows.

    Args:
        records: The rows the package holds in the listed scope, from
            ``DeploymentLedgerCodec.recorded_owner_index``; ``()`` when the
            ledger is recorded and the package holds none. ``None`` when there
            is nothing to read: no recorded deployment evidence (a ledger
            synthesized from legacy ``deployed_files`` is none), no lockfile, or
            a package that is not in the lockfile.
        mcp_count: MCP servers the package declares (``None`` if they could
            not be read, which keeps MCP deployments from being ruled out).
        has_primitives: Whether the package ships deployable file content.
        has_lsp: Whether the package declares LSP services.
        native_targets: The harnesses the package is enabled in as a native
            plugin (``native_plugin_targets``). The plugin carries its own MCP
            and LSP servers, so those are attributed to these targets.
        scope_mcp: The targets the package's scope-level MCP rows were written
            for and how many of its servers they cover (``scope_mcp_targets``).
            When they cover every declared server, its MCP part is attributed.

    A record counts for every package in its ``owners``; the index applies that
    and the canonical scope test before this function sees the rows.

    Shared roots: several targets can deploy into one directory (for example
    ``.agents/skills`` for Codex, agent-skills and Antigravity; see
    ``integration/targets.py``). A row is credited only to the target recorded
    on that row. The directory is never used to infer a target: a shared-root
    row recorded under ``legacy`` stays unattributed.

    MCP deployments are recorded per scope and runtime under the root owner,
    so they identify a package's targets when a row names the package as an
    owner, or when ``mcp_config_provenance`` names it (``scope_mcp``). A package
    that declares MCP servers without either has an unattributed MCP part: ``unknown`` when nothing else is attributable,
    otherwise partial. An unreadable MCP count is treated the same way: it is
    reported as its own cause. ``-`` (known, empty) is returned only when the
    package has nothing to deploy and nothing recorded.

    Returns:
        The evidence level, the concrete targets credited to the package and,
        for a partial result, the causes (``NOTE_*``) behind the ``*`` marker.
    """
    from ...core.deployment_ledger import UNATTRIBUTED_TARGET
    from ...integration.targets import KNOWN_TARGETS

    if records is None and not native_targets:
        return TargetsResult(TargetEvidence.UNAVAILABLE, notes=(NOTE_UNRECORDED,))

    named: set[str] = {target for target in native_targets if target in KNOWN_TARGETS}
    unattributed = False
    attributed_services: set[str] = set(_SERVICE_TARGETS) if named else set()
    scope_mcp_names, scope_mcp_servers = scope_mcp
    # Already-canonical destinations, MCP-only ones (intellij) included.
    named.update(scope_mcp_names)
    if mcp_count and scope_mcp_servers >= mcp_count:
        attributed_services.add("mcp")
    for record in records or ():
        locator = record.locator
        if locator.target == UNATTRIBUTED_TARGET:
            unattributed = True
        elif locator.target in KNOWN_TARGETS:
            named.add(locator.target)
        elif locator.target in _SERVICE_TARGETS:
            destination = _service_destination(locator.runtime)
            if destination is not None:
                named.add(destination)
                attributed_services.add(locator.target)
    targets = tuple(sorted(named))
    mcp_unattributed = bool(mcp_count) and "mcp" not in attributed_services
    # With the MCP count unreadable, MCP deployments cannot be ruled out.
    mcp_unreadable = mcp_count is None and "mcp" not in attributed_services
    notes = tuple(
        note
        for note, applies in (
            (NOTE_LEGACY, unattributed),
            (NOTE_MCP_SCOPE, mcp_unattributed),
            (NOTE_LSP_SCOPE, has_lsp and "lsp" not in attributed_services),
            (NOTE_MCP_UNREADABLE, mcp_unreadable),
        )
        if applies
    )
    if unattributed and not targets:
        return TargetsResult(TargetEvidence.AMBIGUOUS)
    if notes and targets:
        return TargetsResult(TargetEvidence.PARTIAL, targets, notes)
    if not targets and (notes or has_primitives):
        # Something is (or may be) deployable but nothing is attributable.
        return TargetsResult(TargetEvidence.UNAVAILABLE, notes=notes or (NOTE_UNRECORDED,))
    return TargetsResult(TargetEvidence.KNOWN, targets)


def _manifest_mcp_count(manifest_path: Path) -> McpResult:
    """Count the servers declared by an installed ``apm.yml``."""
    from ...integration.mcp_config_view import authored_mcp_declarations
    from ...integration.skill_integrator import SkillIntegrator
    from ...models.validation import detect_package_type

    manifest = load_manifest(manifest_path)
    if manifest is not None and not isinstance(manifest, dict):
        return McpResult(None)
    try:
        count = len(authored_mcp_declarations(manifest or {}))
    except (TypeError, AttributeError) as exc:
        # The canonical MCP model rejects most bad input with ``ValueError`` but
        # lets a wrongly typed field (``name: 5``, ``headers: 3``) surface as
        # ``TypeError`` / ``AttributeError``. That is malformed content, so it is
        # an inspection failure, and only the parser call is guarded this way.
        raise ValueError(f"invalid MCP declaration in {manifest_path}") from exc

    root = manifest_path.parent
    has_skills = False
    if (root / "skills").is_dir():
        package_type, _ = detect_package_type(root)
        has_skills = bool(SkillIntegrator.skill_source_paths(root, package_type))

    dependencies = (manifest or {}).get("dependencies") or {}
    if not dependencies.get("lsp"):
        return McpResult(count, has_other_content=has_skills)
    try:
        package = APMPackage.from_mapping(
            manifest,
            package_path=manifest_path.parent,
            create_config=False,
            warning_handler=None,
            warn_deprecated=False,
        )
    except (ValueError, TypeError, AttributeError):
        # A declared service whose manifest cannot be interpreted is not known empty.
        return McpResult(count, has_other_content=has_skills, has_lsp=True)
    return McpResult(
        count, has_other_content=has_skills, has_lsp=bool(package.get_lsp_dependencies())
    )


def _plugin_mcp_count(plugin: AgentPlugin) -> McpResult:
    """Count the servers of a native Agent Plugin through its canonical loader."""
    if any(item.code in _MCP_DOCUMENT_UNREADABLE_CODES for item in plugin.diagnostics):
        return McpResult(None)
    return McpResult(
        len(plugin.components.mcp_servers), has_other_content=bool(plugin.components.skills)
    )


def _unmanifested_mcp_count(package_dir: Path) -> McpResult:
    """Count servers for a package that is neither a plugin nor has an ``apm.yml``."""
    from ...models.validation import PackageType, detect_package_type

    package_type, _ = detect_package_type(package_dir)
    if package_type is PackageType.SKILL_BUNDLE:
        from ...integration.skill_integrator import SkillIntegrator

        return McpResult(
            0, has_other_content=bool(SkillIntegrator.skill_source_paths(package_dir, package_type))
        )
    if package_type in {
        PackageType.CLAUDE_SKILL,
        PackageType.HOOK_PACKAGE,
    }:
        return McpResult(0)
    return McpResult(None)


def package_mcp_count(package_dir: Path) -> McpResult:
    """Count MCP servers declared by the installed package at *package_dir*.

    Follows the same package interpretation install uses, read-only:

    * A native Agent Plugin -- the servers its canonical loader models, via
      ``route_agent_plugin_package``, which applies install's format
      precedence: an apm.yml that is only metadata does not outrank the
      plugin, while one that declares dependencies does. A plugin whose whole
      MCP document was disabled counts as unreadable; one invalid server is
      simply not admitted.
    * ``apm.yml`` -- parsed through the canonical authored-MCP declarations.
      Claude and marketplace plugins are covered here: install folds their
      ``mcpServers`` / ``.mcp.json`` into the manifest it writes under
      ``apm_modules`` (``deps/plugin_parser.py``).
    * A package type that may legitimately have no ``apm.yml`` (skill bundle,
      Claude skill, hook package) declares none: ``0``.

    Never fetches a registry, connects to a server, or executes package
    content.

    Args:
        package_dir: The installed package directory.

    Returns:
        The server count, or ``McpResult(None)`` when the package cannot be
        inspected (unreadable or malformed manifest, invalid plugin metadata),
        so "inspected, none declared" (``0``) stays distinct. Only inspection
        failures are caught; other exceptions are programming errors and
        propagate.
    """
    from ...bundle.local_bundle import route_agent_plugin_package

    manifest_path = manifest_file(package_dir)
    try:
        detection = route_agent_plugin_package(package_dir)
        if detection is not None and detection.plugin is not None:
            return _plugin_mcp_count(detection.plugin)
        if manifest_path.is_file():
            return _manifest_mcp_count(manifest_path)
        return _unmanifested_mcp_count(package_dir)
    except _INSPECTION_FAILURES:
        return McpResult(None)


def format_targets(result: TargetsResult | None) -> str:
    """Render a targets cell, kept short.

    ``claude, codex`` (every record attributed), ``claude, codex*`` (some
    records are not), ``ambiguous``, ``unknown``, or ``-`` (nothing to deploy,
    nothing recorded). ``None`` (a record built without inventory data)
    renders as ``unknown``.
    """
    if result is None or result.evidence is TargetEvidence.UNAVAILABLE:
        return "unknown"
    if result.evidence is TargetEvidence.AMBIGUOUS:
        return "ambiguous"
    names = ", ".join(result.targets)
    if result.evidence is TargetEvidence.PARTIAL:
        return f"{names}*"
    return names or "-"


def format_mcps(result: McpResult | None) -> str:
    """Render an MCPs cell: a count (including ``0``) or an unavailable marker."""
    return "?" if result is None or result.count is None else str(result.count)


def targets_legend(rows: Iterable[tuple[str, TargetsResult | None]]) -> tuple[str, ...]:
    """Return the key lines for the Targets cells in this listing, empty when none.

    *rows* are ``(package name, targets)`` pairs. One line names the causes
    behind every ``*`` cell; each ``unknown`` or ``ambiguous`` row then gets its
    own line saying why its targets cannot be resolved.
    """
    rows = list(rows)
    causes: set[str] = set()
    for _name, result in rows:
        if result is not None and result.evidence is TargetEvidence.PARTIAL:
            causes.update(result.notes)
    lines = []
    if causes:
        listed = ", ".join(text for note, text in _CAUSE_TEXT.items() if note in causes)
        lines.append(f"Targets: * some deployments can't be attributed to a target: {listed}.")
    for name, result in rows:
        if result is not None and result.evidence is TargetEvidence.AMBIGUOUS:
            lines.append(f"Targets for {name} are {_AMBIGUOUS_TEXT}.")
        elif result is None or result.evidence is TargetEvidence.UNAVAILABLE:
            notes = result.notes if result is not None and result.notes else (NOTE_UNRECORDED,)
            why = ", ".join(text for note, text in _UNKNOWN_TEXT.items() if note in notes)
            lines.append(f"Targets for {name} are unknown: {why}.")
    return tuple(lines)
