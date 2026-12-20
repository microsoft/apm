"""Canonical declaration-first primitive classification."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from apm_cli.agent_plugins.constants import PLUGIN_SCHEMA_ID
from apm_cli.agent_plugins.errors import AgentPluginManifestError
from apm_cli.core.remediation import (
    AGENT_SOURCE_ASSET_SKIPPED,
    AGENT_SOURCE_NOT_UTF8,
    AGENT_SOURCE_UNREADABLE,
)
from apm_cli.utils.diagnostics import printable_ascii_text
from apm_cli.utils.paths import portable_relpath
from apm_cli.utils.yaml_io import loads_frontmatter


class PluginSchemaRoute(Enum):
    """Plugin manifest route selected by declaration before structure fallback."""

    LEGACY = "legacy"
    AGENT_PLUGIN = "agent_plugin"


class PrimitiveKind(Enum):
    """Deployable primitive kind selected by the canonical resolver."""

    AGENT = "agent"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class PluginManifestClassification:
    """Declaration-first classification of one plugin manifest."""

    route: PluginSchemaRoute
    schema_id: str | None = None
    warning: str | None = None


@dataclass(frozen=True)
class AgentSourceClassification:
    """Classification result for a file found below an agent source root."""

    kind: PrimitiveKind
    warning: str | None = None


_AGENT_DECLARATION_FIELDS = frozenset(
    {
        "allowed-tools",
        "argument-hint",
        "color",
        "description",
        "input",
        "mcp_servers",
        "model",
        "name",
        "tools",
    }
)
_DOCUMENT_DECLARATION_FIELDS = frozenset(
    {
        "draft",
        "sidebar",
        "sidebar_position",
        "tags",
        "title",
    }
)


def classify_plugin_manifest(document: Mapping[str, Any]) -> PluginManifestClassification:
    """Classify a plugin manifest by declaration, then allow structure fallback.

    Unknown ``$schema`` values are identification misses, not validation
    rejections. Callers should fall back to structural Claude plugin handling and
    surface ``warning`` to the user when present.
    """
    if "$schema" not in document:
        return PluginManifestClassification(PluginSchemaRoute.LEGACY)

    schema_id = document["$schema"]
    if not isinstance(schema_id, str):
        raise AgentPluginManifestError("Invalid root plugin.json: $schema must be a string")
    if schema_id == PLUGIN_SCHEMA_ID:
        return PluginManifestClassification(
            PluginSchemaRoute.AGENT_PLUGIN,
            schema_id=schema_id,
        )
    return PluginManifestClassification(
        PluginSchemaRoute.LEGACY,
        schema_id=schema_id,
        warning=(
            f"Unrecognized plugin manifest $schema: {printable_ascii_text(schema_id)}. "
            "APM classified the plugin by structure instead. Action: keep the "
            "legacy plugin fields valid for the target harness, or update APM when "
            "native support exists."
        ),
    )


def classify_plugin_manifest_schema(document: Mapping[str, Any]) -> PluginSchemaRoute:
    """Return only the route for callers that do not render diagnostics."""
    return classify_plugin_manifest(document).route


def plugin_manifest_schema_warning(document: Mapping[str, Any]) -> str | None:
    """Return the non-fatal warning for an unrecognized schema declaration."""
    return classify_plugin_manifest(document).warning


def warn_unrecognized_plugin_schema(diagnostics, package_key: str, install_path: Path) -> None:
    """Surface non-fatal plugin schema identification misses."""
    if diagnostics is None:
        return

    from apm_cli.agent_plugins.io import decode_json_document, read_json_document
    from apm_cli.utils.sealed_probe import loaded_sealed_files

    registry = loaded_sealed_files()  # loaded only by install
    plugin_json_path = _plugin_json(install_path, registry)
    # A sealed image's manifest is judged in its verified bytes, even once deleted (#5838).
    verified = None if plugin_json_path is None else _sealed_bytes(registry, plugin_json_path)
    if verified is None and (plugin_json_path is None or not plugin_json_path.is_file()):
        return
    try:
        document = (
            read_json_document(plugin_json_path)
            if verified is None
            else decode_json_document(verified, path=plugin_json_path)
        )
    except (OSError, ValueError):
        return
    if not isinstance(document, dict):
        return
    warning = plugin_manifest_schema_warning(document)
    if warning:
        diagnostics.warn(warning, package=package_key)


def _plugin_json(install_path: Path, registry) -> Path | None:
    """The manifest :func:`find_plugin_json` finds, or a sealed one that was deleted (#5838)."""
    from apm_cli.utils.helpers import find_plugin_json, plugin_json_candidates

    if registry is None:
        return find_plugin_json(install_path)
    return next(
        (
            path
            for path in plugin_json_candidates(install_path)
            if registry.member_digest(path) or path.exists()
        ),
        None,
    )


def _sealed_bytes(registry, path: Path) -> bytes | None:
    from apm_cli.utils.sealed_probe import verified_bytes

    return None if registry is None else verified_bytes(path)


def classify_agent_source_file(
    source: Path, source_root: Path, *, display_root: Path | None = None
) -> AgentSourceClassification:
    """Classify one source-tree file as an agent or a non-deployable miss.

    Precedence is declaration first, then Markdown structure, then the caller's
    source-location and extension signal. The final fallback preserves legacy
    ``.apm/agents/*.md`` behavior only when the file has no contrary
    declaration.
    """
    if not source.is_file():
        return AgentSourceClassification(PrimitiveKind.UNKNOWN)
    if not _is_markdown(source):
        return AgentSourceClassification(
            PrimitiveKind.UNKNOWN,
            warning=_skipped_asset_warning(source, source_root),
        )

    from apm_cli.utils.sealed_probe import read_package_text

    try:
        # A sealed member's verified bytes (#6704): one changed after its seal raises
        # the refusal here instead of being skipped below.
        content = read_package_text(source)
    except UnicodeDecodeError:
        # Skipped with its own reason and remedy; it never aborts discovery of the
        # package's other primitives, and this is the one line that names it (I9).
        return AgentSourceClassification(
            PrimitiveKind.UNKNOWN,
            warning=(
                f"Skipped agent source {_display_path(source, display_root or source_root)}: "
                "it is not "
                f"valid UTF-8. Action: {AGENT_SOURCE_NOT_UTF8.clause()}."
            ),
        )
    except OSError:
        return AgentSourceClassification(
            PrimitiveKind.UNKNOWN,
            warning=_skipped_markdown_warning(
                source,
                source_root,
                "could not be read",
                AGENT_SOURCE_UNREADABLE.clause(),
            ),
        )

    try:
        post = loads_frontmatter(content)
    except yaml.YAMLError:
        return AgentSourceClassification(PrimitiveKind.AGENT)

    metadata = getattr(post, "metadata", None)
    if isinstance(metadata, dict) and metadata:
        schema = metadata.get("$schema")
        schema_warning = None
        if "$schema" in metadata:
            if not isinstance(schema, str):
                return AgentSourceClassification(
                    PrimitiveKind.UNKNOWN,
                    warning=_skipped_markdown_warning(
                        source,
                        source_root,
                        "declares a non-string $schema",
                        "use a string $schema or move the file outside the agents source tree",
                    ),
                )
            schema_warning = _unknown_agent_schema_warning(source, source_root, schema)

        keys = frozenset(str(key) for key in metadata)
        if keys & _AGENT_DECLARATION_FIELDS:
            return AgentSourceClassification(PrimitiveKind.AGENT, warning=schema_warning)
        if keys & _DOCUMENT_DECLARATION_FIELDS:
            return AgentSourceClassification(
                PrimitiveKind.UNKNOWN,
                warning=_skipped_markdown_warning(
                    source,
                    source_root,
                    "declares document frontmatter but no agent fields",
                    "move documentation outside the agents source tree or add agent "
                    "description frontmatter if this file is an agent",
                ),
            )
        return AgentSourceClassification(
            PrimitiveKind.UNKNOWN,
            warning=_skipped_markdown_warning(
                source,
                source_root,
                "declares frontmatter but no recognized agent fields",
                "add description/name frontmatter or move the file outside the agents source tree",
            ),
        )

    return AgentSourceClassification(PrimitiveKind.AGENT)


def _is_markdown(path: Path) -> bool:
    return path.name.endswith(".agent.md") or path.suffix == ".md"


def _display_path(path: Path, source_root: Path) -> str:
    try:
        return printable_ascii_text(portable_relpath(path, source_root))
    except ValueError:
        return printable_ascii_text(path.name)


def _skipped_asset_warning(source: Path, source_root: Path) -> str:
    return (
        f"Skipped non-agent asset in agents source tree: {_display_path(source, source_root)}. "
        "APM deploys agent sources as flat Markdown files for this target, so sibling "
        f"assets would not be readable at runtime. Action: {AGENT_SOURCE_ASSET_SKIPPED.clause()}."
    )


def _skipped_markdown_warning(source: Path, source_root: Path, reason: str, action: str) -> str:
    return (
        f"Skipped non-agent Markdown in agents source tree: {_display_path(source, source_root)} "
        f"{reason}. Action: {action}."
    )


def _unknown_agent_schema_warning(source: Path, source_root: Path, schema: str) -> str:
    return (
        f"Unrecognized agent source $schema in {_display_path(source, source_root)}: "
        f"{printable_ascii_text(schema)}. APM classified the file by structure instead."
    )


def runs_as_hook_script(rel_path: str, source: Path | None) -> bool:
    """Whether bundle file *rel_path* is a script the bundle's hooks run (#7308).

    The one decision of which non-primitive bundle files deploy anyway: the hook
    integrator copies every file a hook command names, resolved by the same
    resolvers it uses, so the file router never reports such a file as skipped.
    """
    parts = Path(rel_path).parts
    if source is None or not parts or len(parts) > len(source.parents):
        return False
    return rel_path.replace("\\", "/") in packed_hook_scripts(source.parents[len(parts) - 1])


def packed_hook_scripts(bundle_root: Path) -> frozenset[str]:
    """Bundle-relative files the bundle's hook commands run, read once per command."""
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo("packed-hook-scripts")
    key = str(bundle_root)
    if memo is not None and key in memo:
        return memo[key]
    found = frozenset(_hook_script_files(bundle_root))
    if memo is not None:
        memo[key] = found
    return found


def _hook_script_files(bundle_root: Path):
    import json

    from apm_cli.integration.hook_command_paths import (
        iter_plugin_root_paths,
        iter_relative_script_paths,
        normalize_quoted_plugin_root,
        plugin_root_relative_path,
    )
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_source_selection import (
        resolve_plugin_root_hook_script,
        resolve_relative_hook_script,
    )
    from apm_cli.utils.path_security import PathTraversalError

    for hook_file in HookIntegrator().find_hook_files(bundle_root):
        try:
            data = json.loads(hook_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for command in _hook_commands(data, HookIntegrator.HOOK_COMMAND_KEYS):
            command = normalize_quoted_plugin_root(command)
            for match in iter_plugin_root_paths(command):
                try:
                    rel = plugin_root_relative_path(match.group(1))
                    source = resolve_plugin_root_hook_script(bundle_root, rel)
                except PathTraversalError:
                    continue
                if source.is_file():
                    yield portable_relpath(source, bundle_root)
            for match in iter_relative_script_paths(command):
                rel = match.group(1)[2:].replace("\\", "/")
                source = resolve_relative_hook_script(bundle_root, hook_file.parent, rel)
                if source is not None and source.is_file():
                    yield portable_relpath(source, bundle_root)


def _hook_commands(data: Any, keys: tuple[str, ...]):
    """Every hook command string, flat (Copilot) or nested (Claude), as the integrator reads."""
    hooks = data.get("hooks", {}) if isinstance(data, dict) else {}
    for matchers in hooks.values() if isinstance(hooks, dict) else ():
        for matcher in matchers if isinstance(matchers, list) else ():
            if not isinstance(matcher, dict):
                continue
            for hook in [matcher, *(matcher.get("hooks") or [])]:
                if isinstance(hook, dict):
                    yield from (hook[k] for k in keys if isinstance(hook.get(k), str))
