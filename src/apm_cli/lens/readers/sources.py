"""Resolve reader-record templates and parse documented harness files, generically.

Nothing here names a harness: every decision comes from a ``ReaderSource`` row.
Values from settings and MCP files are never kept: only key names, entry names,
counts, and the scheme/host/port origin of a remote MCP URL.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .records import ITEM_KEYS, ITEM_KIND, PROVENANCE_KEYSETS, READERS, ReaderSource
from .walk import WalkStatus, probe, read_file, read_frontmatter_block, walk

MAX_NAME = 256
MAX_DESCRIPTION = 1024
MAX_SELF_REPORTED = 256
MAX_KEYS = 64
MAX_ANCESTORS = 64

_WINDOWS_DEFAULTS = {
    "ProgramData": "C:\\ProgramData",
    "ProgramFiles": "C:\\Program Files",
}
_ENV_PREFIX = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*):-([^}]*)\}")
_WIN_PREFIX = re.compile(r"^%([A-Za-z_][A-Za-z0-9_]*)%")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def platform_name(value: str | None = None) -> str:
    """Map ``sys.platform`` onto the contract OS words: ``linux``, ``macos``, ``windows``.

    The one mapping point; contract words pass through unchanged.
    """
    value = value or sys.platform
    if value in ("macos", "windows", "linux"):
        return value
    if value.startswith("win") or value.startswith("cygwin"):
        return "windows"
    if value.startswith("darwin"):
        return "macos"
    return "linux"


@dataclass(frozen=True)
class ScanContext:
    """What the scanner needs from the command context (see ``from_ctx``)."""

    cwd: str | None
    home: str
    scopes: tuple[str, ...]
    env: Mapping[str, str]
    platform: str
    harnesses: tuple[str, ...]
    frontmatter: bool = True

    @classmethod
    def from_ctx(cls, ctx: Mapping[str, Any] | Any) -> ScanContext:
        get = (
            ctx.get
            if isinstance(ctx, Mapping)
            else (lambda key, default=None: getattr(ctx, key, default))
        )
        cwd = get("cwd")
        home = get("home") or os.path.expanduser("~")
        scopes = tuple(get("scopes") or ("project", "user", "system"))
        harnesses = get("harnesses")
        # An explicit empty selection (nothing detected) reads nothing.
        names = tuple(sorted(READERS)) if harnesses is None else tuple(harnesses)
        return cls(
            cwd=os.path.abspath(cwd) if cwd else None,
            home=os.path.abspath(home),
            scopes=scopes,
            env=get("env") if get("env") is not None else os.environ,
            platform=platform_name(get("platform")),
            harnesses=tuple(name for name in names if name in READERS),
            frontmatter=bool(get("frontmatter", True)),
        )


@dataclass(frozen=True)
class Root:
    """One resolved physical location of a source row."""

    path: str
    where: str


@dataclass
class Observation:
    """A native item found in a documented location (converted to ``model.Item``)."""

    kind: str
    name: str
    scope: str
    path: str
    entry: str | None
    layer: str
    where: str
    harness_record: str | None = None
    record_kind: str | None = None
    plugin_id: str | None = None
    package: str | None = None
    description: str | None = None
    self_reported: dict[str, str] | None = None
    mcp: dict[str, Any] | None = None
    configured: str | None = None
    evidence_source: str | None = None
    reason: str | None = None
    present: str = "yes"
    declaration: bool = False
    declared_scope: str | None = None


@dataclass
class SourceRead:
    """The outcome of reading one physical location once."""

    status: WalkStatus | str
    reason: str = ""
    observations: list[Observation] = field(default_factory=list)


# -- template resolution ---------------------------------------------------------


def _expand_prefix(template: str, ctx: ScanContext) -> str | None:
    match = _ENV_PREFIX.match(template)
    if match:
        value = ctx.env.get(match.group(1), "")
        base = value if value and os.path.isabs(value) else match.group(2)
        template = base + template[match.end() :]
    match = _WIN_PREFIX.match(template)
    if match:
        value = ctx.env.get(match.group(1), "") or _WINDOWS_DEFAULTS.get(match.group(1), "")
        if not value:
            return None
        template = value + template[match.end() :]
    if template == "~" or template.startswith("~/"):
        template = ctx.home + template[1:]
    return template


def _posix(path: str) -> str:
    return "/".join(path.split(os.sep))


def _native(path: str) -> str:
    return os.sep.join(path.split("/"))


def _display_user(path: str, ctx: ScanContext) -> str:
    home = ctx.home
    if path == home:
        return "~"
    if path.startswith(home + os.sep) or path.startswith(home + "/"):
        return "~/" + _posix(path[len(home) + 1 :])
    return path


def repo_root(cwd: str) -> str | None:
    """The nearest ancestor (or *cwd*) holding ``.git``, by bounded ``lstat`` probes."""
    current = cwd
    for _ in range(MAX_ANCESTORS):
        if probe(os.path.join(current, ".git")) is not None:
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return None
        current = parent
    return None


def _ancestors(cwd: str, top: str | None) -> list[str]:
    if top is None:
        return [cwd]
    chain = [cwd]
    current = cwd
    while current != top and len(chain) < MAX_ANCESTORS:
        parent = os.path.dirname(current)
        if parent == current:
            break
        chain.append(parent)
        current = parent
    return chain if current == top else [cwd]


def resolve(
    source: ReaderSource, ctx: ScanContext, *, repo: str | None = None
) -> list[Root] | None:
    """Physical roots of *source* for this context; ``None`` when not resolvable here."""
    if source.scope == "project":
        if ctx.cwd is None or source.anchor == "workspace":
            return None
        relative = _native(source.path_template)
        if source.anchor == "repo":
            return [Root(os.path.join(repo, relative), source.path_template)] if repo else None
        bases = _ancestors(ctx.cwd, repo) if source.walk_up else [ctx.cwd]
        roots = []
        for base in bases:
            path = os.path.join(base, relative)
            where = _posix(os.path.relpath(path, ctx.cwd))
            roots.append(Root(path, where))
        return roots
    if ctx.platform not in source.os:
        return None
    expanded = _expand_prefix(source.path_template, ctx)
    if expanded is None or not os.path.isabs(expanded):
        return None
    path = os.path.normpath(expanded)
    where = _display_user(path, ctx) if source.scope == "user" else path
    return [Root(path, where)]


# -- parsing --------------------------------------------------------------------


def _clean(text: Any, limit: int) -> str | None:
    if not isinstance(text, str):
        return None
    text = _CONTROL.sub(" ", text).strip()
    return text[:limit] if text else None


def _strip_jsonc(text: str) -> str:
    """Remove ``//`` and ``/* */`` comments and trailing commas outside strings."""
    out: list[str] = []
    index, length, in_string = 0, len(text), False
    while index < length:
        char = text[index]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < length:
                out.append(text[index + 1])
                index += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            out.append(char)
        elif text.startswith("//", index):
            newline = text.find("\n", index)
            index = length if newline < 0 else newline
            continue
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            index = length if end < 0 else end + 2
            continue
        else:
            out.append(char)
        index += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _yaml_load(text: str) -> Any:
    """Parse YAML through APM's shared bounded loader, scanned by libyaml (#5994).

    A document over the loader's limits raises like any malformed one, so the
    reader reports that file unreadable and the listing goes on.
    """
    from apm_cli.utils.yaml_io import load_machine_yaml_str

    return load_machine_yaml_str(text)


def parse_document(data: bytes, fmt: str) -> Any:
    """Parse a settings document; raises ``ValueError`` on any malformed input."""
    try:
        text = data.removeprefix(b"\xef\xbb\xbf").decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("not UTF-8") from exc
    try:
        if fmt in ("json", "plugin-json"):
            return json.loads(text)
        if fmt == "jsonc":
            return json.loads(_strip_jsonc(text))
        if fmt == "toml":
            import tomllib

            return tomllib.loads(text)
        if fmt == "yaml":
            return _yaml_load(text)
    except Exception as exc:
        raise ValueError(f"invalid {fmt.upper() if fmt != 'plugin-json' else 'JSON'}") from exc
    raise ValueError(f"unsupported format {fmt}")


def _lookup(document: Any, dotted: str) -> Any:
    current = document
    for part in dotted.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def _key_names(value: Any) -> list[str]:
    if not isinstance(value, dict):
        return []
    return sorted(name for name in (_clean(key, MAX_NAME) for key in value) if name)[:MAX_KEYS]


_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
_HOST = re.compile(r"[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\]")


def url_origin(value: Any) -> str | None:
    """``scheme://host[:port]`` of a URL (never user info, path or query), or ``None``.

    Parsed by hand from the scheme and authority only: the rest of the URL is
    never looked at, so nothing past the host can leak into the output.
    """
    if not isinstance(value, str):
        return None
    scheme, separator, rest = value.strip().partition("://")
    if not separator or not _SCHEME.fullmatch(scheme):
        return None
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0].rpartition("@")[2]
    host, port = authority, ""
    if authority.startswith("["):
        close = authority.find("]")
        host, tail = authority[: close + 1], authority[close + 1 :]
        if tail and not tail.startswith(":"):
            return None
        port = tail[1:]
    elif ":" in authority:
        host, _, port = authority.rpartition(":")
    if (
        not host
        or not _HOST.fullmatch(host)
        or (port and not (port.isdigit() and int(port) < 65536))
    ):
        return None
    origin = f"{scheme.lower()}://{host.lower()}"
    return f"{origin}:{int(port)}" if port else origin


def mcp_shape(entry: Any) -> dict[str, Any]:
    """Structure of one MCP server entry: transport, counts and key names only."""
    if not isinstance(entry, dict):
        return {"transport": "unknown"}
    url = next((entry[key] for key in ("url", "httpUrl", "serverUrl") if key in entry), None)
    command = entry.get("command")
    declared = entry.get("type") or entry.get("transport")
    declared = declared if isinstance(declared, str) else None
    if url is not None or declared in (
        "http",
        "sse",
        "streamable-http",
        "streamableHttp",
        "remote",
    ):
        transport = declared if declared and declared not in ("remote",) else "http"
        headers = entry.get("headers", entry.get("http_headers"))
        return {
            "transport": _clean(transport, 32) or "http",
            "url_origin": url_origin(url),
            "header_keys": _key_names(headers),
        }
    args = entry.get("args")
    arg_count = len(args) if isinstance(args, list) else 0
    if isinstance(command, list):
        arg_count += max(len(command) - 1, 0)
    env = entry.get("env", entry.get("environment"))
    return {"transport": "stdio", "arg_count": arg_count, "env_keys": _key_names(env)}


def _configured(entry: Any) -> str:
    if isinstance(entry, dict) and (entry.get("disabled") is True or entry.get("enabled") is False):
        return "disabled"
    return "declared"


def _settings_observations(
    document: Any, source: ReaderSource, root: Root, layer: str, harness: str
) -> list[Observation]:
    observations: list[Observation] = []
    for key in source.keys:
        item_kind = ITEM_KEYS.get(key)
        table = _lookup(document, key)
        if key == "mcp" and isinstance(table, dict) and isinstance(table.get("servers"), dict):
            table, key = table["servers"], "mcp.servers"
        if item_kind is None or not isinstance(table, dict):
            continue
        for raw_name, value in list(table.items())[:2000]:
            name = _clean(raw_name, MAX_NAME)
            if not name:
                continue
            obs = Observation(
                kind=item_kind,
                name=name,
                scope=source.scope,
                path=root.path,
                entry=f"{key}.{name}",
                layer=layer,
                where=root.where,
                evidence_source=root.where,
            )
            if item_kind == "mcp":
                obs.mcp = mcp_shape(value)
                obs.configured = _configured(value)
            else:
                # A plugin activation entry: evidence for the matching install
                # record (joined in scan), never an item of its own.
                obs.configured = (
                    ("enabled" if value else "disabled") if isinstance(value, bool) else "unknown"
                )
                obs.declaration = True
                obs.present = "no"
                obs.name = name.split("@", 1)[0] or name
                obs.plugin_id = name
                if layer == "unrecorded":
                    obs.layer = "harness-plugin"
                obs.harness_record = harness
                obs.record_kind = f"{harness} plugin"
            observations.append(obs)
    return observations


def _plugin_record_observations(
    document: Any, source: ReaderSource, root: Root, harness: str
) -> list[Observation]:
    table = document.get("plugins") if isinstance(document, dict) else None
    if not isinstance(table, dict):
        raise ValueError("no plugins object")
    observations = []
    for raw_name in list(table)[:2000]:
        name = _clean(raw_name, MAX_NAME)
        if name:
            observations.append(
                Observation(
                    kind="plugin",
                    name=name.split("@", 1)[0] or name,
                    scope=source.scope,
                    path=root.path,
                    entry=f"plugins.{name}",
                    layer="harness-plugin",
                    where=root.where,
                    harness_record=harness,
                    record_kind=f"{harness} {source.record_kind}",
                    plugin_id=name,
                    evidence_source=root.where,
                )
            )
    return observations


def _record_dir_id(rel: str) -> str:
    """``<market>/<plugin>`` -> ``plugin@market``; a direct or one-level record is its name."""
    market, _, plugin = rel.rpartition("/")
    if not market or market.startswith("_"):
        return plugin
    return f"{plugin}@{market}"


def _self_reported(block: Any) -> tuple[dict[str, str] | None, str | None, str | None]:
    """``(values, package, local_path)`` from a registered provenance key set."""
    if not isinstance(block, dict):
        return None, None, None
    for keyset in PROVENANCE_KEYSETS:
        container = block.get(keyset.container)
        if not isinstance(container, dict):
            continue
        values = {
            key: cleaned
            for key in keyset.keys
            if (cleaned := _clean(container.get(key), MAX_SELF_REPORTED)) is not None
        }
        if not values:
            continue
        package = None
        identity = values.get(keyset.id_key)
        if identity:
            match = re.fullmatch(keyset.id_pattern, identity)
            package = match.group(1) if match else None
        local = values.get(keyset.local_key) if keyset.local_key and not identity else None
        return values, package, local
    return None, None, None


def _skill_metadata(
    skill_md: str,
) -> tuple[str | None, dict[str, str] | None, str | None, str | None]:
    block = read_frontmatter_block(skill_md)
    if block is None:
        return None, None, None, None
    try:
        parsed = _yaml_load(block)
    except Exception:
        return None, None, None, None
    if not isinstance(parsed, dict):
        return None, None, None, None
    values, package, local = _self_reported(parsed)
    return _clean(parsed.get("description"), MAX_DESCRIPTION), values, package, local


def _strip_suffix(name: str, suffixes: Iterable[str]) -> str | None:
    for suffix in sorted(suffixes, key=len, reverse=True):
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)]
    return None


def _is_skill_dir(path: str) -> bool:
    found = probe(os.path.join(path, "SKILL.md"))
    return found is not None


def read_source(source: ReaderSource, root: Root, harness: str, ctx: ScanContext) -> SourceRead:
    """Read one physical location of *source* (never raises)."""
    try:
        return _read_source(source, root, harness, ctx)
    except Exception as exc:  # hostile input must never abort the run
        return SourceRead("unreadable", type(exc).__name__)


def _layer(source: ReaderSource) -> str:
    return "org-file" if source.scope == "system" else "unrecorded"


def _base(
    source: ReaderSource, root: Root, kind: str, name: str, path: str, **extra: Any
) -> Observation:
    return Observation(
        kind=kind,
        name=name,
        scope=source.scope,
        path=path,
        entry=None,
        layer=_layer(source),
        where=root.where,
        **extra,
    )


def _read_source(source: ReaderSource, root: Root, harness: str, ctx: ScanContext) -> SourceRead:
    follow = source.scope == "user"
    kind = ITEM_KIND.get(source.kind, source.kind)
    fmt = source.format
    if fmt in ("json", "jsonc", "toml", "yaml", "plugin-json"):
        result = read_file(
            root.path, source.max_bytes, follow_user_link=follow, root_owned=source.root_owned
        )
        if result.status != "read" or result.data is None:
            return SourceRead(result.status, result.reason)
        try:
            document = parse_document(result.data, fmt)
            if fmt == "plugin-json":
                observations = _plugin_record_observations(document, source, root, harness)
            else:
                observations = _settings_observations(
                    document, source, root, _layer(source), harness
                )
        except ValueError as exc:
            return SourceRead("unreadable", str(exc))
        return SourceRead("read", "", observations)
    if fmt == "file":
        found = probe(root.path)
        if found is None:
            return SourceRead("absent")
        import stat as _stat

        if _stat.S_ISLNK(found.st_mode):
            reason = "link not followed"
        elif _stat.S_ISREG(found.st_mode):
            reason = None
        else:
            return SourceRead("unreadable", "not a regular file")
        name = os.path.basename(root.path)
        return SourceRead("read", "", [_base(source, root, kind, name, root.path, reason=reason)])
    leaf = _is_skill_dir if fmt == "skill-dirs" else None
    walked = walk(root.path, source.depth, follow_user_link=follow, leaf=leaf)
    observations: list[Observation] = []
    for entry in walked.entries:
        if entry.name in source.exclude or entry.name.startswith("."):
            continue
        path = os.path.join(root.path, _native(entry.rel))
        if fmt == "skill-dirs":
            observations.extend(_skill_observation(source, root, entry, path, ctx))
        elif fmt == "record-dirs":
            if (entry.is_dir or entry.is_link) and entry.rel.count("/") == source.depth - 1:
                observations.append(
                    Observation(
                        kind="plugin",
                        name=_clean(entry.name, MAX_NAME) or "?",
                        scope=source.scope,
                        path=path,
                        entry=None,
                        layer="harness-plugin",
                        where=root.where,
                        harness_record=harness,
                        record_kind=f"{harness} {source.record_kind}",
                        plugin_id=_record_dir_id(entry.rel),
                        reason="link not followed" if entry.is_link else None,
                    )
                )
        else:
            wanted = (".json",) if fmt == "json-files" else source.suffixes
            if not (entry.is_file or entry.is_link):
                continue
            name = _strip_suffix(entry.name, wanted)
            if name:
                reason = "link not followed" if entry.is_link else None
                observations.append(
                    _base(source, root, kind, _clean(name, MAX_NAME) or "?", path, reason=reason)
                )
    return SourceRead(walked.status, walked.reason, observations)


def _skill_observation(
    source: ReaderSource, root: Root, entry: Any, path: str, ctx: ScanContext
) -> list[Observation]:
    name = _clean(entry.name, MAX_NAME)
    if not name:
        return []
    if entry.is_link:
        return [_base(source, root, "skill", name, path, reason="link not followed")]
    if not entry.is_dir:
        return []
    skill_md = os.path.join(path, "SKILL.md")
    if probe(skill_md) is None:
        return []
    obs = _base(source, root, "skill", name, path)
    if ctx.frontmatter:
        description, values, package, local = _skill_metadata(skill_md)
        obs.description = description
        if values:
            obs.self_reported = values
            if obs.layer == "unrecorded":
                obs.layer = "self-reported"
                obs.package = package
                obs.where = f"local: {local}" if local else root.where
    return [obs]
