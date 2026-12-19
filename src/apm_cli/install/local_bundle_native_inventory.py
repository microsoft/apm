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


# One verified copy per bundle (keyed by object id; removed when the bundle is).
_VERIFIED: dict[int, Path] = {}
_HELD: list[Any] = []  # a bundle object that takes no weak reference stays alive with its copy


def verified_source(bundle_info: Any, files: dict[str, str]) -> Path:
    """The bundle's packed files as verified bytes, in a private folder (#6826 GSPqf).

    Every native decision (eligibility, capability admission, the approved and
    withheld types, the policy subjects) and the projection read this one copy,
    each file checked against the ``pack.bundle_files`` digests the approval key
    binds, so what was decided is what ships. Made once per bundle. A file changed
    since packing raises the sealed-image refusal; a key that is not a plain
    contained path is never copied.
    cost: one verified read and one local write per bundle file, once per install.
    """
    cached = _VERIFIED.get(id(bundle_info))
    if cached is not None:
        return cached
    import shutil
    import tempfile
    import weakref

    from apm_cli.utils import sealed_files
    from apm_cli.utils.sealed_probe import verified_bytes

    source = Path(bundle_info.source_dir)
    if sealed_files.seal_identity(source) is not None:  # one seal per root: never drop another
        raise RuntimeError(f"{source} is already sealed; the verified copy is made first")
    copy = Path(tempfile.mkdtemp(prefix="apm-bundle-verified-"))
    sealed_files.seal_image(
        source, {}, dict(files), owner=source.name, key=f"verified:{id(bundle_info)}"
    )
    try:
        for relative in sorted(files):
            if _bundle_relative(relative) != relative:
                continue
            data = verified_bytes(source / relative)
            if data is None:
                raise sealed_files.changed_error(source / relative)
            target = copy / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if (source / relative).stat().st_mode & 0o100:
                target.chmod(0o700)
    except BaseException:
        shutil.rmtree(copy, ignore_errors=True)
        raise
    finally:
        sealed_files.unseal_image(source)
    try:
        weakref.finalize(bundle_info, _forget_verified, id(bundle_info), str(copy))
    except TypeError:  # not weak-referenceable: held, so its id is never reused
        import atexit

        _HELD.append(bundle_info)
        atexit.register(shutil.rmtree, str(copy), True)
    _VERIFIED[id(bundle_info)] = copy
    return copy


def discard_verified(bundle_info: Any) -> None:
    """Remove *bundle_info*'s verified copy now: a refused plan leaves no residue."""
    copy = _VERIFIED.get(id(bundle_info))
    if copy is not None:
        _forget_verified(id(bundle_info), str(copy))


def _forget_verified(key: int, copy: str) -> None:
    import shutil

    _VERIFIED.pop(key, None)
    shutil.rmtree(copy, ignore_errors=True)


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
        relative = _bundle_relative(path)
        if relative in files and relative not in found:
            found.append(relative)
    return found


def _bundle_relative(path: object) -> str | None:
    """*path* as the canonical bundle-relative key Claude resolves, or None outside it.

    ``./a/../b.json`` and ``a//b.json`` name the sealed file ``b.json`` / ``a/b.json``;
    an absolute path or one that leaves the plugin root names none (#6826).
    """
    import posixpath

    if not isinstance(path, str) or not path or path.startswith(("/", "\\")):
        return None
    relative = posixpath.normpath(path.replace("\\", "/"))
    return None if relative == "." or relative.startswith("../") or relative == ".." else relative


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
        servers = document.get("lspServers", document) if isinstance(document, dict) else None
        if isinstance(servers, dict):  # a malformed value declares nothing (#6826)
            lsp.update(servers)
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


# Descriptors Claude loads from a plugin root by default; the manifest can name more.
_DESCRIPTORS = (".claude-plugin/plugin.json", "hooks/hooks.json", "hooks.json", ".mcp.json")
_DESCRIPTOR_FIELDS = ("hooks", "mcpServers", "lspServers")


def case_ambiguous_descriptors(files: dict[str, str], manifest: dict) -> list[tuple[str, str]]:
    """``(packed file, descriptor)`` for each bundle file spelled like a descriptor Claude
    loads but in another case (#6826 :607).

    A case-insensitive volume opens such a file as the descriptor while every check here
    matches by exact spelling, so its hooks or servers would load unapproved. Judged on
    every volume: a case-ambiguous name is refused, never guessed.
    """
    wanted = set(_DESCRIPTORS)
    for field in _DESCRIPTOR_FIELDS:
        value = manifest.get(field) if isinstance(manifest, dict) else None
        for path in [value] if isinstance(value, str) else value if isinstance(value, list) else []:
            if (relative := _bundle_relative(path)) is not None:
                wanted.add(relative)
    by_fold: dict[str, list[str]] = {}
    for relative in files:
        by_fold.setdefault(relative.casefold(), []).append(relative)
    return sorted(
        (packed, descriptor)
        for descriptor in wanted
        for packed in by_fold.get(descriptor.casefold(), ())
        if packed != descriptor
    )
