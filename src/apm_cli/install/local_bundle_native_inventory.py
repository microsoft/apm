"""The executable inventory of a native local bundle (#6823): the owner of what it declares.

What hooks, MCP servers, LSP servers, canvas extensions and ``bin/`` executables a
Claude plugin bundle declares, and which bundle files carry them: read only, never
written. ``local_bundle_native`` plans, projects and withholds from this inventory;
nothing else decides it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_HOOKS = "hooks"
_MCP = "mcp"
_LSP = "lsp"
_CANVAS = "canvas"  # security.executables.EXEC_TYPE_CANVAS: the canvas grant
_BIN = "bin"  # security.executables.EXEC_TYPE_BIN: the declared route's binary admission


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))  # sealed-source-exempt: probe only
    except (OSError, ValueError):
        return None


def _hook_files(files: dict[str, str], manifest: dict) -> list[str]:
    """Every hook configuration Claude loads from the plugin (#6847 :651, :292).

    The default ``hooks/hooks.json`` (and a root ``hooks.json``) load beside any
    manifest ``hooks`` path, given as a string or a list of strings; each one in
    the bundle's sealed file set is listed once.
    """
    declared = manifest.get("hooks")
    paths = [declared] if isinstance(declared, str) else declared
    found = [candidate for candidate in ("hooks/hooks.json", "hooks.json") if candidate in files]
    for path in paths if isinstance(paths, list) else ():
        relative = path.removeprefix("./") if isinstance(path, str) else None
        if relative in files and relative not in found:
            found.append(relative)
    return found


def _executables(source: Path, files: dict[str, str], manifest: dict) -> dict[str, Any]:
    """The executable declarations present: ``{"hooks": doc, "mcp": servers, "lsp": ...}``.

    Hooks include any Markdown primitive whose frontmatter declares ``hooks``:
    the plugin would run them as hooks too.
    """
    present: dict[str, Any] = {}
    inline = manifest.get("hooks") if isinstance(manifest.get("hooks"), dict) else None
    documents = ([inline] if inline else []) + [
        _json(source / relative) for relative in _hook_files(files, manifest)
    ]  # an empty inline map declares nothing
    if documents:
        present[_HOOKS] = documents[0] if len(documents) == 1 else documents
    if _HOOKS not in present and _markdown_hooks(source, files):
        present[_HOOKS] = {}
    servers, unmodeled = _native_servers(source, manifest)
    if servers or unmodeled:
        present[_MCP] = {name: server["spec"] for name, server in servers.items()}
    lsp: dict[str, Any] = {}
    if isinstance(manifest.get("lspServers"), (dict, str)):
        from apm_cli.deps.plugin_parser import _extract_lsp_servers

        lsp.update(_extract_lsp_servers(source, manifest))  # a str is a file path (#6847)
    if ".lsp.json" in files:
        document = _json(source / ".lsp.json")
        if isinstance(document, dict):
            lsp.update(document.get("lspServers", document) if isinstance(document, dict) else {})
    if lsp:
        present[_LSP] = lsp
    canvas = _canvas_files(files)
    if canvas:  # #6826: canvas extensions are the canvas grant's, as on the loose route
        present[_CANVAS] = sorted(canvas)
    binaries = _bin_files(files)
    if binaries:  # #6826 GSPrA: Claude puts bin/ on PATH; the binary grant admits it
        present[_BIN] = sorted(binaries)
    return present


def _bin_files(files: dict[str, str]) -> set[str]:
    """The bundle's ``bin/`` executables, which Claude Code adds to its PATH.

    The first segment matches case-folded: on a case-insensitive filesystem a
    ``Bin/`` or ``BIN/`` folder is the ``bin/`` Claude looks up (#6826 GSPrA).
    """
    return {
        relative
        for relative in files
        if "/" in relative and relative.split("/", 1)[0].casefold() == "bin"
    }


def _canvas_files(files: dict[str, str]) -> set[str]:
    """The bundle's canvas extension files, by the loose route's own classifier."""
    from apm_cli.integration.canvas_integrator import is_canvas_bundle_path

    return {relative for relative in files if is_canvas_bundle_path(relative)}


def _native_servers(source: Path, manifest: dict) -> tuple[dict[str, dict], list[str]]:
    """Every MCP server Claude would start from this plugin, and what APM cannot model.

    The declared route's inventory (``claude_native_mcp_servers``): the root
    ``.mcp.json`` (wrapped or flat) and every manifest ``mcpServers`` form.
    """
    from apm_cli.deps.plugin_parser import claude_native_mcp_servers

    servers, unmodeled = claude_native_mcp_servers(source, manifest)
    return {server["name"]: server for server in servers}, unmodeled


def _markdown_hooks(source: Path, files: dict[str, str]) -> frozenset[str]:
    """Bundle Markdown files whose frontmatter declares ``hooks`` (the loose route's test)."""
    from apm_cli.install.local_bundle_paths import markdown_declares_hooks

    return frozenset(
        relative
        for relative in files
        if relative.endswith(".md") and markdown_declares_hooks(source / relative)
    )


def _scripts(document: Any, files: dict[str, str]) -> set[str]:
    """Bundle files only the withheld hooks run: absent with them."""
    from apm_cli.install.hook_script_refs import executed_script_words, hook_commands

    found: set[str] = set()
    for command in hook_commands(document):
        for path in executed_script_words(command):
            relative = str(path).replace("${CLAUDE_PLUGIN_ROOT}/", "").removeprefix("./")
            if relative in files:
                found.add(relative)
    return found


def _unshared(script: str, retained: str) -> bool:
    """Whether no retained declaration (an approved server) runs *script*: withhold it."""
    return script not in retained
