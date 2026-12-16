"""Plugins and MCP servers that harness settings declare, read as ``apm list`` reads them (#5478).

Discovery walks the same lens reader records ``apm list`` uses: each harness's
``settings`` sources (enabled plugins with their known marketplaces) and
``mcp`` sources, resolved and parsed by the lens readers. It reads those files
only and never edits them. A plugin resolves through the marketplace its own
settings file declares; anything APM cannot resolve is reported with a reason
and never recorded. MCP environment and header values are recorded by name only.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

from apm_cli.lens.readers.records import READERS
from apm_cli.lens.readers.sources import ScanContext, _lookup, parse_document, resolve
from apm_cli.lens.readers.walk import read_file
from apm_cli.native_plugins.settings import ENABLED_KEY, MARKETPLACES_KEY
from apm_cli.utils.credential_rendering import (
    note_declared_value,
    redact_secrets,
    redact_url_userinfo,
    url_holds_literal_credential,
)

# The harnesses whose settings declare marketplace plugins (record scope).
_PLUGIN_HARNESSES = frozenset({"claude", "copilot"})
_HTTP_TRANSPORTS = frozenset({"http", "sse", "streamable-http"})
_REFERENCE = re.compile(r"\$\{[^}]*\}")


def _args_carry_credential(args: list[str]) -> bool:
    """Whether native *args* hold a literal credential (a ``--token`` value, a token shape).

    Each literal is recorded with the mask-by-value owner; ``${VAR}`` references are safe.
    """
    carried = any("://" in arg and url_holds_literal_credential(arg) for arg in args)
    words = [_REFERENCE.sub("", arg) for arg in args]
    for index, word in enumerate(words):
        if not word:
            continue
        flag = words[index - 1] if index else ""
        flagged = bool(flag) and redact_secrets(f"{flag} {word}") != f"{flag} {word}"
        if redact_secrets(word) != word or (flagged and redact_secrets(flag) == flag):
            carried = True
            note_declared_value(word.partition("=")[2] or word)
    return carried


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()


def _documents(root: Path, *, user_scope: bool) -> Iterator[tuple[str, Any, Path, Any]]:
    """Each readable settings or MCP document a harness reads at this scope."""
    scope = "user" if user_scope else "project"
    ctx = ScanContext.from_ctx(
        {
            "cwd": None if user_scope else str(root),
            "home": str(root if user_scope else Path.home()),
            "scopes": (scope,),
        }
    )
    for harness in sorted(READERS):
        for source in READERS[harness].sources:
            if source.scope != scope or source.kind not in ("settings", "mcp"):
                continue
            for found in resolve(source, ctx) or ():
                path = Path(found.path)
                result = read_file(
                    found.path,
                    source.max_bytes,
                    follow_user_link=user_scope,
                    root_owned=source.root_owned,
                )
                if result.status != "read" or result.data is None:
                    continue
                try:
                    document = parse_document(result.data, source.format)
                except (ValueError, TypeError):
                    continue
                if isinstance(document, Mapping):
                    yield harness, source, path, document


def _marketplace(entry: Any) -> tuple[str, str | None] | None:
    """The ``(source, ref)`` a known-marketplace settings entry names, or None."""
    spec = entry.get("source") if isinstance(entry, Mapping) else None
    if not isinstance(spec, Mapping):
        return None
    kind = spec.get("source")
    location = spec.get("repo") if kind == "github" else spec.get("url")
    if kind not in ("github", "git", "url") or not isinstance(location, str) or not location:
        return None
    ref = spec.get("ref")
    return location, ref if isinstance(ref, str) and ref else None


def _plugin_finding(
    plugin_id: str, value: Any, markets: Any, harness: str, where: str
) -> dict[str, Any]:
    name, _, market = plugin_id.partition("@")
    finding: dict[str, Any] = {
        "kind": "plugin",
        "name": name or plugin_id,
        "harness": harness,
        "path": where,
        "source": None,
        "ref": None,
        "status": "unresolvable",
        "reason": "",
        "dependency": None,
    }
    if value is not True:
        finding.update(
            status="unsupported",
            reason=f"Not enabled in {where}; only enabled plugins are adopted.",
        )
        return finding
    resolved = (
        _marketplace(markets.get(market)) if market and isinstance(markets, Mapping) else None
    )
    if resolved is None:
        finding["reason"] = (
            f"Marketplace '{market or '(none)'}' is not declared with a git source in {where} "
            f"{MARKETPLACES_KEY}; the plugin is not recorded."
        )
        return finding
    location, ref = resolved
    if url_holds_literal_credential(location):
        finding.update(
            status="unsupported",
            source=f"{market} ({redact_url_userinfo(location)})",
            reason=(
                f"Marketplace '{market}' source in {where} carries a credential; the plugin "
                "is not recorded. Use a source URL without one."
            ),
        )
        return finding
    finding.update(
        source=f"{market} ({location})",
        ref=ref,
        status="supported",
        reason=f"Enabled plugin from marketplace '{market}'; it will be recorded as {plugin_id}.",
        dependency={"name": name, "marketplace": market},
        marketplace={"name": market, "source": location, **({"ref": ref} if ref else {})},
    )
    return finding


def _names_only(value: Any) -> dict[str, str]:
    """Secret-bearing maps by name only: a literal value becomes a ``${NAME}`` reference.

    A value that already holds a ``${VAR}`` reference (``Bearer ${TOKEN}``) is kept
    as written; a literal is recorded with the mask-by-value owner and never copied.
    """
    if not isinstance(value, Mapping):
        return {}
    named: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            continue
        if isinstance(item, str) and _REFERENCE.search(item):
            literal = _REFERENCE.sub("", item)
            if redact_secrets(literal) == literal:
                named[key] = item
                continue
        if isinstance(item, str):
            note_declared_value(item)
        named[key] = f"${{{key}}}"
    return named


def _mcp_dependency(name: str, entry: Any) -> dict[str, Any] | None:
    """A self-defined ``dependencies.mcp`` entry for *entry*, or None when it has no target."""
    if not isinstance(entry, Mapping):
        return None
    command = entry.get("command")
    url = next(
        (entry[key] for key in ("url", "httpUrl", "serverUrl") if isinstance(entry.get(key), str)),
        None,
    )
    if isinstance(command, str) and command:
        dependency: dict[str, Any] = {
            "name": name,
            "registry": False,
            "transport": "stdio",
            "command": command,
        }
        args = entry.get("args")
        if isinstance(args, list) and all(isinstance(arg, str) for arg in args) and args:
            dependency["args"] = list(args)
        env = _names_only(entry.get("env", entry.get("environment")))
    elif url:
        declared = entry.get("type") or entry.get("transport")
        transport = declared if declared in _HTTP_TRANSPORTS else "http"
        dependency = {"name": name, "registry": False, "transport": transport, "url": url}
        env = {}
        headers = _names_only(entry.get("headers", entry.get("http_headers")))
        if headers:
            dependency["headers"] = headers
    else:
        return None
    if env:
        dependency["env"] = env
    return dependency


def _credential_field(entry: Any) -> str | None:
    """The field of a native MCP *entry* that holds a literal credential, if any."""
    if not isinstance(entry, Mapping):
        return None
    for key in ("url", "httpUrl", "serverUrl"):
        if isinstance(entry.get(key), str) and url_holds_literal_credential(entry[key]):
            return key
    args = entry.get("args")
    if isinstance(args, list) and _args_carry_credential([str(arg) for arg in args]):
        return "args"
    return None


def _mcp_finding(name: str, entry: Any, harness: str, where: str) -> dict[str, Any]:
    field = _credential_field(entry)
    if field is not None:
        return {
            "kind": "mcp",
            "name": name,
            "harness": harness,
            "path": where,
            "source": where,
            "ref": None,
            "status": "unsupported",
            "reason": (
                f"MCP server '{name}' in {where} holds a literal credential in {field}; "
                "it is not recorded. Replace the value with a ${VAR} reference."
            ),
            "dependency": None,
        }
    dependency = _mcp_dependency(name, entry)
    return {
        "kind": "mcp",
        "name": name,
        "harness": harness,
        "path": where,
        "source": where,
        "ref": None,
        "status": "supported" if dependency else "unresolvable",
        "reason": (
            "Configured MCP server; it will be recorded as a self-defined dependency "
            "(secrets by name only)."
            if dependency
            else f"MCP server '{name}' in {where} has no command or URL APM can record."
        ),
        "dependency": dependency,
    }


def _declared(data: Any) -> tuple[set[str], set[str], set[str]]:
    """``name@marketplace`` plugin references, MCP names and marketplace names already declared."""
    dependencies = data.get("dependencies") if isinstance(data, Mapping) else None
    dependencies = dependencies if isinstance(dependencies, Mapping) else {}
    apm = {
        f"{entry.get('name')}@{entry.get('marketplace')}"
        for entry in dependencies.get("apm") or ()
        if isinstance(entry, Mapping) and entry.get("marketplace")
    }
    mcp = {
        str(entry.get("name") if isinstance(entry, Mapping) else entry)
        for entry in dependencies.get("mcp") or ()
    }
    markets = data.get("marketplaces") if isinstance(data, Mapping) else None
    names = {str(entry.get("name")) for entry in markets or () if isinstance(entry, Mapping)}
    return apm, mcp, names


def harness_findings(root: Path, data: Any, *, user_scope: bool) -> list[dict[str, Any]]:
    """Plugin and MCP findings for the harness settings under *root*, one per declaration."""
    apm, mcp, _ = _declared(data)
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for harness, source, path, document in _documents(root, user_scope=user_scope):
        where = _relative(path, root)
        if source.kind == "settings":
            enabled = document.get(ENABLED_KEY)
            if harness not in _PLUGIN_HARNESSES or not isinstance(enabled, Mapping):
                continue
            for plugin_id, value in enabled.items():
                if not isinstance(plugin_id, str) or ("plugin", where, plugin_id) in seen:
                    continue
                seen.add(("plugin", where, plugin_id))
                finding = _plugin_finding(
                    plugin_id, value, document.get(MARKETPLACES_KEY), harness, where
                )
                if finding["status"] == "supported" and plugin_id in apm:
                    finding.update(
                        status="already-declared", reason="Already a dependency in apm.yml."
                    )
                findings.append(finding)
            continue
        for key in source.keys:
            table = _lookup(document, key)
            if not isinstance(table, Mapping):
                continue
            for name, entry in table.items():
                if not isinstance(name, str) or ("mcp", where, name) in seen:
                    continue
                seen.add(("mcp", where, name))
                finding = _mcp_finding(name, entry, harness, where)
                if finding["status"] == "supported" and name in mcp:
                    finding.update(
                        status="already-declared", reason="Already an MCP dependency in apm.yml."
                    )
                findings.append(finding)
    return findings


def harness_additions(findings: list[dict[str, Any]], data: Any) -> dict[str, list[Any]]:
    """The manifest entries the supported harness findings add, each named once."""
    _, _, markets = _declared(data)
    plugins: list[dict[str, str]] = []
    servers: list[dict[str, Any]] = []
    marketplaces: list[dict[str, str]] = []
    for finding in findings:
        if finding.get("kind") not in ("plugin", "mcp") or finding["status"] != "supported":
            continue
        if finding["kind"] == "mcp":
            if all(server["name"] != finding["name"] for server in servers):
                servers.append(finding["dependency"])
            continue
        if finding["dependency"] not in plugins:
            plugins.append(finding["dependency"])
        market = finding["marketplace"]
        if market["name"] not in markets:
            markets.add(market["name"])
            marketplaces.append(market)
    return {"plugins": plugins, "mcp": servers, "marketplaces": marketplaces}
