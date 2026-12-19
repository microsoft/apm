"""Generate apm.yml from a plugin, and plugin.json from an apm.yml.

Moved out of ``deps/plugin_parser.py`` unchanged to keep that module within its
line budget; ``plugin_parser`` imports them back.
"""

from pathlib import Path
from typing import Any

import yaml


def _generate_apm_yml(
    manifest: dict[str, Any],
    existing_manifest: dict[str, Any] | None = None,
) -> str:
    """Generate apm.yml content from plugin metadata.

    When *existing_manifest* is provided (from a pre-existing ``apm.yml``),
    resolution-critical blocks are preserved so transitive dependency
    resolution is not broken for dual-format packages (#1666).

    Args:
        manifest: Plugin metadata dict.
        existing_manifest: Pre-existing ``apm.yml`` data, or ``None``.

    Returns:
        str: YAML content for apm.yml.
    """
    apm_package: dict[str, Any] = {
        "name": manifest.get("name") or (existing_manifest or {}).get("name"),
        "version": manifest.get("version") or (existing_manifest or {}).get("version", "0.0.0"),
        "description": manifest.get("description")
        or (existing_manifest or {}).get("description", ""),
    }

    # author: spec defines it as {name, email, url} object; accept string too
    if "author" in manifest:
        author = manifest["author"]
        if isinstance(author, dict):
            apm_package["author"] = author.get("name", "")
        else:
            apm_package["author"] = str(author)
    elif existing_manifest and "author" in existing_manifest:
        apm_package["author"] = existing_manifest["author"]

    for field in ("license", "repository", "homepage", "tags"):
        value = manifest.get(field) or (existing_manifest or {}).get(field)
        if value is not None:
            apm_package[field] = value

    # --- Dependency merging (#1666) ---
    # Start from the existing manifest's dependencies so they are not
    # discarded, then layer in any plugin-derived dependencies.
    merged_deps: dict[str, Any] = {}
    if existing_manifest:
        existing_deps = existing_manifest.get("dependencies")
        if isinstance(existing_deps, dict):
            for key, val in existing_deps.items():
                if isinstance(val, list):
                    merged_deps[key] = list(val)

    plugin_deps = manifest.get("dependencies")
    if plugin_deps:
        if isinstance(plugin_deps, list):
            _union_dep_list(merged_deps, "apm", plugin_deps)
        else:
            # Plugin.json may declare deps as a dict (name -> version).
            # Preserve the original shape under dependencies.apm.
            merged_deps.setdefault("apm", plugin_deps)

    # Inject MCP deps extracted from plugin mcpServers / .mcp.json
    mcp_deps = manifest.get("_mcp_deps")
    if mcp_deps:
        _union_dep_list(merged_deps, "mcp", mcp_deps)

    # Inject LSP deps extracted from plugin lspServers / .lsp.json
    lsp_deps = manifest.get("_lsp_deps")
    if lsp_deps:
        _union_dep_list(merged_deps, "lsp", lsp_deps)

    if merged_deps:
        apm_package["dependencies"] = merged_deps

    # Preserve other resolution-critical blocks from the existing manifest
    # so registries, targets, scripts, devDependencies and includes are
    # not silently discarded (#1666).
    if existing_manifest:
        for key in (
            "devDependencies",
            "registries",
            "target",
            "targets",
            "includes",
            "scripts",
        ):
            if key in existing_manifest and key not in apm_package:
                apm_package[key] = existing_manifest[key]

    # Install behavior is driven by file presence (SKILL.md, etc.), not this
    # field.  Default to hybrid so the standard pipeline handles all components.
    apm_package["type"] = "hybrid"

    from ..utils.yaml_io import yaml_to_str

    return yaml_to_str(apm_package)


def _union_dep_list(
    merged: dict[str, list[Any]],
    key: str,
    new_entries: list[Any],
) -> None:
    """Append *new_entries* into ``merged[key]`` without duplicates.

    Both string entries and nested mapping entries are handled. A hashable
    structural key keeps merging linear while preserving equality semantics.
    """
    existing = merged.setdefault(key, [])
    seen = {_dependency_entry_key(entry) for entry in existing}
    for entry in new_entries:
        entry_key = _dependency_entry_key(entry)
        if entry_key in seen:
            continue
        existing.append(entry)
        seen.add(entry_key)


def _dependency_entry_key(value: Any) -> Any:
    """Return a hashable structural key for a manifest dependency entry."""
    if isinstance(value, dict):
        return (
            "dict",
            frozenset((key, _dependency_entry_key(item)) for key, item in value.items()),
        )
    if isinstance(value, list):
        return ("list", tuple(_dependency_entry_key(item) for item in value))
    if isinstance(value, tuple):
        return ("tuple", tuple(_dependency_entry_key(item) for item in value))
    try:
        hash(value)
    except TypeError:
        return ("repr", repr(value))
    return ("scalar", type(value).__qualname__, value)


def synthesize_plugin_json_from_apm_yml(apm_yml_path: Path) -> dict:
    """Create a minimal ``plugin.json`` dict from ``apm.yml`` identity fields.

    Reads ``apm.yml`` and extracts ``name``, ``displayName``, ``version``,
    ``description``, ``author``, ``license``, ``homepage``, ``repository``,
    and ``keywords``.

    The ``author`` field accepts either a plain string or a structured object
    with ``name``, ``email``, and ``url`` keys.  A plain string is mapped to
    ``{"name": author}``; a dict passes through its recognized keys.

    Args:
        apm_yml_path: Path to the ``apm.yml`` file.

    Returns:
        dict suitable for writing as ``plugin.json``.

    Raises:
        ValueError: If ``name`` is missing from ``apm.yml``.
        FileNotFoundError: If the file does not exist.
    """
    if not apm_yml_path.exists():
        raise FileNotFoundError(f"apm.yml not found: {apm_yml_path}")

    try:
        from ..utils.yaml_io import load_yaml

        data = load_yaml(apm_yml_path)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in {apm_yml_path}: {exc}") from exc

    if not isinstance(data, dict) or not data.get("name"):
        raise ValueError("apm.yml must contain at least a 'name' field to synthesize plugin.json")

    result: dict[str, Any] = {"name": data["name"]}

    display_name = data.get("displayName")
    if isinstance(display_name, str) and display_name.strip():
        result["displayName"] = display_name.strip()
    if data.get("version"):
        result["version"] = data["version"]
    if data.get("description"):
        result["description"] = data["description"]
    if data.get("author"):
        author = data["author"]
        if isinstance(author, dict):
            # name is required for the structured path; drop the author field if absent
            if author.get("name"):
                author_obj: dict[str, str] = {"name": str(author["name"])}
                if author.get("email"):
                    author_obj["email"] = str(author["email"])
                if author.get("url"):
                    author_obj["url"] = str(author["url"])
                result["author"] = author_obj
        else:
            result["author"] = {"name": str(author)}
    if data.get("license"):
        result["license"] = data["license"]
    if data.get("homepage"):
        result["homepage"] = str(data["homepage"])
    if data.get("repository"):
        result["repository"] = str(data["repository"])
    if data.get("keywords"):
        raw_kw = data["keywords"]
        result["keywords"] = [str(raw_kw)] if isinstance(raw_kw, str) else [str(k) for k in raw_kw]

    return result
