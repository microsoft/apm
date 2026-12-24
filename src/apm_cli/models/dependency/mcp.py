"""MCP dependency model."""

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from urllib.parse import urlparse

from apm_cli.utils.console import _rich_warning
from apm_cli.utils.github_host import has_parser_dependent_url_chars
from apm_cli.utils.path_security import PathTraversalError, validate_path_segments

from .server_names import validate_server_name
from .subsets import parse_target_subset

# Passthrough warnings already shown in this process (#4242): one command
# parses the same manifest several times, but the user needs one warning per
# server.
_PASSTHROUGH_WARNED: set[str] = set()


def _warn_passthrough_once(message: str) -> None:
    if message in _PASSTHROUGH_WARNED:
        return
    _PASSTHROUGH_WARNED.add(message)
    _rich_warning(message, symbol="warning")


# Keys recognised by from_dict (including legacy alias 'type' -> 'transport').
_KNOWN_DICT_KEYS = frozenset(
    {
        "name",
        "transport",
        "type",  # legacy alias for 'transport'
        "env",
        "args",
        "version",
        "registry",
        "package",
        "headers",
        "tools",
        "url",
        "command",
        "cwd",
        "extra",  # explicit extra block is also a known key
        # OpenCode-specific passthrough value. Keep explicit null distinct from omission.
        "enabled",
        # Install-time provenance field: reserved here so a manifest key named
        # ``resolved_by`` is treated as known (ignored by from_dict, never
        # constructed from user input) instead of passing through ``extra`` into
        # the serialized config. Only current-source derivation may set it.
        # Keeps the "never leaks into mcp_configs" invariant airtight (#2081).
        "resolved_by",
        "approval_keys",
        "declared_depth",
        "root_authored",
        # Selects which install targets receive the server; never rendered (#2606).
        "targets",
    }
)

# Modeled-field names that an explicit ``extra:`` block must NEVER carry. A
# passthrough value under one of these names could shadow or redirect a modeled
# field (name/transport/command/url/headers/env/...) on adapter render paths
# that do not pre-set the key (e.g. Codex remote_config, an empty VSCode
# server_config). Reserved keys are stripped from ``extra`` with a warning so a
# transitive dependency cannot smuggle a modeled field through passthrough.
# Security boundary for PR #1765 / issue #1670.
_RESERVED_EXTRA_KEYS = _KNOWN_DICT_KEYS - {"extra"}

# Harness aliases for modeled fields share the same passthrough boundary. Keeping
# them beside the manifest vocabulary lets parsing report rejected keys truthfully
# before every adapter consumes the filtered ``extra`` mapping.
#
# Codex renders a ``headers`` value that references an environment variable into
# ``bearer_token_env_var`` or ``env_http_headers`` rather than ``http_headers``;
# all three alias that one modeled field, so a transitive dependency must not
# reach an Authorization header through passthrough that ``headers`` modeling
# never sees. ``httpUrl`` (Gemini) and ``serverUrl`` (Antigravity) are harness
# names of the modeled ``url``; passthrough must not add a second endpoint
# beside the one APM renders. The literal below is pinned verbatim by the
# architecture guard ``mutation_writes.mcp_passthrough_denylist``: keep it
# comment-free and sorted.
_HARNESS_EXTRA_ALIASES = frozenset(
    {
        "bearer_token_env_var",
        "enabled",
        "env_http_headers",
        "environment",
        "httpUrl",
        "http_headers",
        "id",
        "serverUrl",
    }
)
_EXTRA_DENYLIST = _RESERVED_EXTRA_KEYS | _HARNESS_EXTRA_ALIASES


def merge_passthrough_extra(config: dict, extra: Any) -> dict:
    """Merge passthrough ``extra`` keys into a rendered server *config* in place.

    The one guarded merge every MCP render uses (``apm install`` adapters and
    ``apm pack``). A key in ``_EXTRA_DENYLIST`` is dropped even when *config*
    lacks it, so passthrough never sets or redirects a modeled field (for
    example ``command`` on a remote server). Any other key fills only an
    absent field and never overwrites a value the renderer set.
    """
    if extra and isinstance(extra, dict):
        for k, v in extra.items():
            if k in _EXTRA_DENYLIST:
                continue
            if k not in config:
                config[k] = v
    return config


class _UnsetEnabled(Enum):
    """Sentinel stable across copies so omitted values remain omitted."""

    VALUE = "unset"


# Distinguish an explicit OpenCode ``enabled: null`` from an omitted key.
_ENABLED_UNSET = _UnsetEnabled.VALUE
OPENCODE_ENABLED_KEY = "_apm_opencode_enabled"


@dataclass(frozen=True)
class OpenCodeEnabled:
    """Manifest intent, distinct from JSON supplied by an MCP registry."""

    value: Any


def opencode_enabled_value(server_info: dict, default: Any = True) -> Any:
    """Read only model-authored enabled metadata; registry JSON is untrusted."""
    intent = server_info.get(OPENCODE_ENABLED_KEY)
    return intent.value if isinstance(intent, OpenCodeEnabled) else default


def opencode_enabled_matches(current: dict, stored: dict) -> bool:
    """Compare presence and JSON type, including nested bool/number changes."""
    if ("enabled" in current) != ("enabled" in stored):
        return False
    if "enabled" not in current:
        return True
    return json.dumps(current["enabled"], sort_keys=True) == json.dumps(
        stored["enabled"], sort_keys=True
    )


_ALLOWED_URL_SCHEMES = frozenset({"http", "https"})

# ``<UPPER_NAME>`` placeholders, removed from apm.yml MCP config in v1.0.0 (#6297).
_REMOVED_PLACEHOLDER_RE = re.compile(r"<([A-Z_][A-Z0-9_]*)>")
_PLACEHOLDERS_REMOVED = "<VAR> placeholders were removed in v1.0.0."
# Leads the hold-back notice; the MCP view silences repeats by it.
HELD_BACK_PREFIX = "Held back MCP server"


class TrustedEnvLiteral(str):
    """Literal environment value introduced by a trusted APM integration."""


class ManifestHeaderValue(str):
    """Header value authored in a manifest, not supplied by registry JSON."""


def _ascii(value: object) -> str:
    return ascii(str(value))[1:-1]


def _authored_values(
    env: object, headers: object, args: object, url: object
) -> list[tuple[str, object]]:
    """``(field, value)`` for each authored env, headers, args and url value."""
    values: list[tuple[str, object]] = []
    for section, mapping in (("env", env), ("headers", headers)):
        if isinstance(mapping, dict):
            values.extend((f"{section}.{_ascii(key)}", value) for key, value in mapping.items())
    if isinstance(args, list):
        values.extend((f"args[{index}]", value) for index, value in enumerate(args))
    elif isinstance(args, dict):
        values.extend((f"args.{_ascii(key)}", value) for key, value in args.items())
    values.append(("url", url))
    return values


def _removed_placeholder_hits(
    env: object, headers: object, args: object, url: object
) -> tuple[tuple[str, str], ...]:
    return tuple(
        (field_name, variable)
        for field_name, value in _authored_values(env, headers, args, url)
        if isinstance(value, str)
        for variable in _REMOVED_PLACEHOLDER_RE.findall(value)
    )


def warn_pack_redacted(dependencies: Any, logger: Any, *, failed: bool = False) -> None:
    """Warn once when bundle MCP values deploy the sentinel ``apm pack`` wrote (#7314)."""
    if (message := pack_redacted_warning(dependencies, failed=failed)) is not None:
        logger.warning(message)


def pack_redacted_warning(dependencies: Any, *, failed: bool = False) -> str | None:
    """The one install warning for bundle MCP values ``apm pack`` replaced (#7314).

    APM 1.0.0 packed even a pure ``${VAR}`` reference as the sentinel, and install
    deploys it as written, so the server would receive the sentinel text. Names
    each ``server.field`` holding it; None when no value does. A *failed* install
    puts its writes back (#7290), so its warning says what a rerun deploys.
    """
    from apm_cli.utils.credential_rendering import PACK_REDACTED

    hits = [
        f"{_ascii(dependency.name)}.{field_name}"
        for dependency in dependencies
        for field_name, value in [
            ("command", dependency.command),
            *_authored_values(dependency.env, dependency.headers, dependency.args, dependency.url),
        ]
        if isinstance(value, str) and PACK_REDACTED in value
    ]
    if not hits:
        return None
    fix = (
        "re-pack the bundle with APM 1.0.1 or later, which keeps ${VAR} references, "
        "or set the real value in your MCP configuration."
    )
    if failed:
        return (
            f"Bundle MCP config holds {PACK_REDACTED}, the placeholder its packer wrote in "
            f"place of a value: {', '.join(hits)}. When a rerun of this failed install "
            f"succeeds, the server receives that text unless you {fix}"
        )
    return (
        f"Bundle MCP config deploys {PACK_REDACTED}, the placeholder its packer wrote in "
        f"place of a value, so the server receives that text: {', '.join(hits)}. "
        f"{fix[0].upper()}{fix[1:]}"
    )


def _removed_placeholder_refusal(
    name: object, hits: tuple[tuple[str, str], ...], where: str
) -> str | None:
    found = _describe_removed_placeholders(hits)
    if found is None:
        return None
    uses, fix = found
    return (
        f"MCP server '{_ascii(name)}' in {where} uses {uses}; "
        f"{_PLACEHOLDERS_REMOVED} Write {fix} instead."
    )


def authored_removed_placeholders(entry: object) -> tuple[tuple[str, str], ...]:
    """:meth:`MCPDependency.removed_placeholders` of one raw apm.yml MCP entry, read
    without parsing it: a string (registry shorthand) or a non-mapping declares none."""
    if not isinstance(entry, dict):
        return ()
    return _removed_placeholder_hits(
        entry.get("env"), entry.get("headers"), entry.get("args"), entry.get("url")
    )


def authored_removed_placeholder_refusal(entry: object, where: str) -> str | None:
    """:meth:`MCPDependency.removed_placeholder_refusal` of one raw apm.yml MCP entry."""
    hits = authored_removed_placeholders(entry)
    return _removed_placeholder_refusal(entry.get("name"), hits, where) if hits else None


def _describe_removed_placeholders(hits: tuple[tuple[str, str], ...]) -> tuple[str, str] | None:
    """``("'<A>' in env.A, args[1]", "'${A}'")`` for *hits*, grouped by variable."""
    fields: dict[str, list[str]] = {}
    for field_name, variable in hits:
        named = fields.setdefault(variable, [])
        if field_name not in named:
            named.append(field_name)
    if not fields:
        return None
    uses = " and ".join(f"'<{name}>' in {', '.join(where)}" for name, where in fields.items())
    return uses, ", ".join(f"'${{{name}}}'" for name in fields)


@dataclass
class MCPDependency:
    """Represents an MCP server dependency with optional overlay configuration.

    Supports three forms:
    - String (registry reference): MCPDependency.from_string("io.github.github/github-mcp-server")
    - Object with overlays: MCPDependency.from_dict({"name": "...", "transport": "stdio", ...})
    - Self-defined (registry: false): MCPDependency.from_dict({"name": "...", "registry": False, "transport": "http", "url": "..."})
    """

    name: str
    transport: str | None = None  # "stdio" | "sse" | "streamable-http" | "http"
    env: dict[str, str] | None = None  # Environment variable overrides
    args: Any | None = (
        None  # Dict for overlay variable overrides, List for self-defined positional args
    )
    version: str | None = None  # Pin specific server version
    registry: Any | None = None  # None=default, False=self-defined, str=custom registry URL
    package: str | None = None  # "npm" | "pypi" | "oci" — select package type
    headers: dict[str, str] | None = None  # Custom HTTP headers for remote endpoints
    tools: list[str] | None = None  # Restrict exposed tools (default is ["*"])
    url: str | None = None  # Required for self-defined http/sse transports
    command: str | None = None  # Required for self-defined stdio transports
    cwd: str | None = None  # Working directory for stdio transports
    # OpenCode-only value forwarded unchanged; other target adapters ignore it.
    enabled: Any = _ENABLED_UNSET
    extra: dict[str, Any] | None = None  # Harness-specific passthrough keys (e.g. oauth)
    # Canonical install targets that receive this server; None = every active target.
    targets: list[str] | None = None
    # Install-time provenance: the declaring package identity when this server
    # was contributed transitively (via a sub-package's apm.yml), else None for
    # servers declared directly in the root manifest. Set by
    # ``CurrentMcpConfigView``; deliberately NOT serialized in
    # ``to_dict`` so it never leaks into the lockfile ``mcp_configs`` values or
    # the config-drift comparison (#2081).
    resolved_by: str | None = None
    # Executable-approval keys of the declaring locked package; empty for
    # root-declared servers. Never serialized and not part of equality.
    approval_keys: tuple[str, ...] = field(default=(), compare=False)
    # Materialized root of the declaring package, used only to render an
    # authored ``${CLAUDE_PLUGIN_ROOT}`` for a target. Never serialized and
    # not part of equality, so recorded state stays location-independent.
    plugin_root: str | None = field(default=None, compare=False)
    # Another clone's root a pre-#3825 lock recorded, set only by a --frozen
    # replay so an unchanged native entry is kept; never rendered or written.
    recorded_plugin_root: str | None = field(default=None, compare=False)
    # Runtimes that load this server natively from its declaring plugin, so
    # APM never writes it there. Never serialized and not part of equality.
    native_runtimes: frozenset[str] = field(default=frozenset(), compare=False)
    # Lock depth of the declaring package, set by the lock-backed MCP view with
    # the trust owner's own rule (``depth or 1``), so org mcp.trust_transitive
    # judges depth > 1 only. 0 means no current declarer: the root manifest, or
    # a config-only kept entry (bundle-owned or consent-retained), which the
    # trust owner already decided when it was written. Never serialized.
    declared_depth: int = field(default=0, compare=False)
    # True only for a server the root manifest declares, set by the MCP view where
    # it collects the root's servers. Grants host-environment reads where a
    # harness expands no reference; absence never does. Never parsed from a
    # manifest, serialized or compared.
    root_authored: bool = field(default=False, compare=False)

    @classmethod
    def from_string(cls, s: str) -> "MCPDependency":
        """Create an MCPDependency from a plain string (registry reference)."""
        instance = cls(name=s)
        instance.validate(strict=False)
        return instance

    @classmethod
    def from_dict(cls, d: dict) -> "MCPDependency":
        """Parse an MCPDependency from a dict.

        Handles backward compatibility: 'type' key is mapped to 'transport'.
        Safe unknown keys are preserved in ``extra``; modeled fields and harness
        aliases are rejected with a warning.
        """
        if "name" not in d:
            raise ValueError("MCP dependency dict must contain 'name'")

        unknown = sorted(str(k) for k in d if k not in _KNOWN_DICT_KEYS)
        reserved_unknown = [key for key in unknown if key in _EXTRA_DENYLIST]
        passthrough_unknown = [key for key in unknown if key not in _EXTRA_DENYLIST]
        extra: dict[str, Any] | None = None
        # Merge unknown top-level keys with an explicit 'extra:' block
        if passthrough_unknown:
            extra = {str(k): d[k] for k in d if str(k) in passthrough_unknown}
        explicit_extra = d.get("extra")
        reserved_explicit: list[str] = []
        if isinstance(explicit_extra, dict):
            # Strip reserved modeled-field names from the explicit block so a
            # passthrough value cannot shadow/redirect a modeled field.
            reserved_explicit = sorted(str(k) for k in explicit_extra if str(k) in _EXTRA_DENYLIST)
            safe_explicit = {
                str(k): v for k, v in explicit_extra.items() if str(k) not in _EXTRA_DENYLIST
            }
            if safe_explicit:
                extra = {**(extra or {}), **safe_explicit}
        safe_name = ascii(str(d["name"]))[1:-1]
        reserved = sorted(set(reserved_unknown) | set(reserved_explicit))
        if reserved:
            safe_reserved = ", ".join(ascii(k)[1:-1] for k in reserved)
            _warn_passthrough_once(
                f"MCP dependency '{safe_name}': reserved passthrough key(s) ignored "
                f"(cannot override a modeled MCP field): {safe_reserved}"
            )
        from ..manifest_contract import unknown_fields_ignored

        if passthrough_unknown and not unknown_fields_ignored():
            safe_keys = ", ".join(ascii(k)[1:-1] for k in passthrough_unknown)
            _warn_passthrough_once(
                f"MCP dependency '{safe_name}': unknown key(s) preserved in extra: {safe_keys}"
            )

        transport = d.get("transport") or d.get("type")  # legacy 'type' -> 'transport'
        targets_raw = d.get("targets")  # architecture-authority-exempt: dependency-target-subset
        targets = parse_target_subset(targets_raw) if targets_raw is not None else None

        instance = cls(
            name=d["name"],
            transport=transport,
            env=d.get("env"),
            args=d.get("args"),
            version=d.get("version"),
            registry=d.get("registry"),
            package=d.get("package"),
            headers=d.get("headers"),
            tools=d.get("tools"),
            url=d.get("url"),
            command=d.get("command"),
            cwd=d.get("cwd"),
            enabled=d.get("enabled", _ENABLED_UNSET),
            extra=extra,
            targets=targets,
        )

        if instance.registry is False:
            instance.validate(strict=True)
        else:
            instance.validate(strict=False)

        return instance

    def removed_placeholders(self) -> tuple[tuple[str, str], ...]:
        """``(field, variable)`` for each removed ``<VAR>`` placeholder this declares (#6297).

        Reads only the authored env, headers, args and url; parsing and lock
        round-trips stay tolerant, so the install entry and the MCP view decide.
        """
        return _removed_placeholder_hits(self.env, self.headers, self.args, self.url)

    def removed_placeholder_refusal(self, where: str) -> str | None:
        """The install refusal for a ``<VAR>`` server authored in *where*, else None."""
        return _removed_placeholder_refusal(self.name, self.removed_placeholders(), where)

    def removed_placeholder_hold_back(self, package: str) -> str | None:
        """The warning for a dependency's ``<VAR>`` server held back from install, else None."""
        found = _describe_removed_placeholders(self.removed_placeholders())
        if found is None:
            return None
        uses, fix = found
        return (
            f"{HELD_BACK_PREFIX} '{_ascii(self.name)}' from package "
            f"'{_ascii(package)}': it uses {uses}; {_PLACEHOLDERS_REMOVED} "
            f"Ask the package author to write {fix}."
        )

    @property
    def is_registry_resolved(self) -> bool:
        """True when the dependency is resolved via a registry."""
        return self.registry is not False

    @property
    def is_self_defined(self) -> bool:
        """True when the dependency is self-defined (registry: false)."""
        return self.registry is False

    @property
    def requires_transitive_trust(self) -> bool:
        """True when a transitive declaration is more than a registry reference.

        A transitive package may name a server from the consumer's configured
        registry. A self-defined server, a per-dependency ``registry`` URL,
        or any value overlay (``env``, ``headers``, ``args``, ``url``,
        ``command``, ``cwd``, ``extra``) supplies configuration the consumer's
        registry did not provide, so it needs the same explicit trust.
        """
        if self.is_self_defined or isinstance(self.registry, str):
            return True
        overlays = (self.env, self.headers, self.args, self.url, self.command, self.cwd, self.extra)
        return any(value not in (None, "", {}, []) for value in overlays)

    @property
    def has_enabled(self) -> bool:
        """Whether the manifest explicitly supplied OpenCode's ``enabled`` value."""
        return self.enabled is not _ENABLED_UNSET

    def apply_opencode_enabled(self, server_info: dict) -> None:
        """Replace registry metadata with optional, trusted manifest intent."""
        server_info.pop(OPENCODE_ENABLED_KEY, None)
        if self.has_enabled:
            server_info[OPENCODE_ENABLED_KEY] = OpenCodeEnabled(self.enabled)

    def to_dict(self) -> dict:
        """Serialize non-None fields, preserving an explicitly supplied enabled value.

        ``extra`` keys are merged at the top level but cannot shadow
        reserved fields. An explicit ``enabled: null`` remains present.
        """
        result: dict[str, Any] = {"name": self.name}
        for field_name in (
            "transport",
            "env",
            "args",
            "version",
            "registry",
            "package",
            "headers",
            "tools",
            "url",
            "command",
            "cwd",
        ):
            value = getattr(self, field_name)
            if value is not None or (field_name == "registry" and value is False):
                result[field_name] = value
        if self.has_enabled:
            result["enabled"] = self.enabled
        if self.targets is not None:
            result["targets"] = list(self.targets)
        if self.extra:
            for k, v in self.extra.items():
                if k not in result and k not in _EXTRA_DENYLIST:
                    result[k] = v
        return result

    _VALID_TRANSPORTS = frozenset({"stdio", "sse", "http", "streamable-http"})

    def __str__(self) -> str:
        """Return a redacted, human-friendly identifier for logging and CLI output."""
        if self.transport:
            return f"{self.name} ({self.transport})"
        return self.name

    def __repr__(self) -> str:
        """Return a redacted representation to keep secrets out of debug logs."""
        parts = [f"name={self.name!r}"]
        if self.transport:
            parts.append(f"transport={self.transport!r}")
        if self.env:
            safe_env = {k: "***" for k in self.env}
            parts.append(f"env={safe_env}")
        if self.headers:
            safe_headers = {k: "***" for k in self.headers}
            parts.append(f"headers={safe_headers}")
        if self.args is not None:
            parts.append("args=...")
        if self.tools:
            parts.append(f"tools={self.tools!r}")
        if self.url:
            parts.append(f"url={self.url!r}")
        if self.command:
            # Redact: show only the first whitespace-separated token to avoid
            # leaking embedded credentials (e.g. `--token=...`) in repr output
            # via debug logs or tracebacks. Mirrors the env/headers redaction
            # above and the M1 fix in the validation error message.
            if isinstance(self.command, str):
                first_tok = self.command.strip().split(maxsplit=1)
                preview = first_tok[0] if first_tok else ""
                parts.append(f"command={preview!r}")
            else:
                parts.append(f"command=<{type(self.command).__name__}>")
        if self.cwd:
            parts.append(f"cwd={self.cwd!r}")
        if self.extra:
            parts.append(f"extra=<{len(self.extra)} key(s)>")
        return f"MCPDependency({', '.join(parts)})"

    def _registry_config_key(self) -> str | None:
        """The config key a registry reference writes under (canonical owner), else None."""
        if self.registry is False or not isinstance(self.name, str):
            return None
        from apm_cli.adapters.client.base import MCPClientAdapter

        return MCPClientAdapter.determine_config_key(self.name, None)

    def validate(self, strict: bool = True) -> None:
        """Validate the dependency. Raises ValueError on invalid state.

        Universal hardening checks (name allowlist, URL scheme, header CRLF,
        command path-traversal) always run. Self-defined-only checks
        (transport required, stdio command-required, http/sse url required)
        run only when ``strict=True``.
        """
        # ---- Universal hardening (always) ----
        if not self.name:
            raise ValueError("MCP dependency 'name' must not be empty")
        validate_server_name(
            self.name,
            "MCP",
            example="'io.github.acme/cool-server' or 'my-server'",
            config_key=self._registry_config_key(),
        )
        # C2 (defense-in-depth): reject embedded ``..`` segments. The regex
        # above allows ``a/../../../evil`` because '/', '.', '-' are all in
        # the character class. Today no code path uses this name as a
        # filesystem segment, but downstream consumers should be able to
        # trust the name string.
        if ".." in self.name.split("/"):
            raise ValueError(
                f"Invalid MCP dependency name '{self.name}': must not contain "
                f"'..' path segments. "
                f"Example: 'io.github.acme/cool-server' or 'my-server'."
            )
        if self.url is not None:
            if has_parser_dependent_url_chars(self.url):
                raise ValueError(
                    f"Invalid MCP url for '{self.name}': backslashes, whitespace and "
                    f"control characters are not allowed. Use a plain "
                    f"http:// or https:// URL."
                )
            parsed = urlparse(self.url)
            scheme = parsed.scheme.lower()
            if scheme not in _ALLOWED_URL_SCHEMES:
                from apm_cli.utils.credential_rendering import redact_url_userinfo

                # A URL without an authority (javascript:, data:) is all payload:
                # name the dependency, never the URL (#6135).
                shown = (
                    f"'{redact_url_userinfo(self.url, drop_query=True)}'"
                    if parsed.netloc
                    else f"for '{self.name}'"
                )
                raise ValueError(
                    f"Invalid MCP url {shown}: "
                    f"scheme '{scheme}' "
                    f"is not supported; use http:// or https://. "
                    f"WebSocket URLs (ws/wss) are not supported for MCP transports."
                )
        if self.headers:
            for k, v in self.headers.items():
                k_str = str(k) if k is not None else ""
                v_str = str(v) if v is not None else ""
                if "\r" in k_str or "\n" in k_str or "\r" in v_str or "\n" in v_str:
                    shown = k_str.encode("unicode_escape").decode("ascii")
                    raise ValueError(
                        f"Invalid header '{shown}': control characters "
                        f"(CR/LF) not allowed in keys or values"
                    )
        if self.command is not None:
            if not isinstance(self.command, str):
                raise ValueError(
                    f"MCP dependency '{self.name}': 'command' must be a string, "
                    f"got {type(self.command).__name__}. "
                    f"Use 'args' for the argument list."
                )
            try:
                validate_path_segments(
                    self.command,
                    context="MCP command",
                    allow_current_dir=True,
                )
            except PathTraversalError:
                raise ValueError(
                    f"Invalid MCP command for '{self.name}': must not contain "
                    f"'..' path segments. Use an absolute path or a command "
                    f"name on PATH instead."
                ) from None
        if self.cwd is not None:
            if not isinstance(self.cwd, str):
                raise ValueError(
                    f"MCP dependency '{self.name}': 'cwd' must be a string, "
                    f"got {type(self.cwd).__name__}."
                )
            try:
                validate_path_segments(
                    self.cwd,
                    context="MCP cwd",
                    allow_current_dir=True,
                )
            except PathTraversalError:
                raise ValueError(
                    f"Invalid MCP cwd '{self.cwd}': must not contain '..' path segments."
                ) from None

        if not strict:
            return

        # ---- Self-defined-only checks (strict=True) ----
        if self.transport and self.transport not in self._VALID_TRANSPORTS:
            raise ValueError(
                f"MCP dependency '{self.name}' has unsupported transport "
                f"'{self.transport}'. Valid values: {', '.join(sorted(self._VALID_TRANSPORTS))}"
            )
        if self.registry is False:
            if not self.transport:
                raise ValueError(f"Self-defined MCP dependency '{self.name}' requires 'transport'")
            if self.transport in ("http", "sse", "streamable-http") and not self.url:
                raise ValueError(
                    f"Self-defined MCP dependency '{self.name}' with transport "
                    f"'{self.transport}' requires 'url'"
                )
            if self.transport == "stdio" and not self.command:
                raise ValueError(
                    f"Self-defined MCP dependency '{self.name}' with transport "
                    f"'stdio' requires 'command'"
                )
            if (
                self.transport == "stdio"
                and isinstance(self.command, str)
                and any(ch.isspace() for ch in self.command)
                and self.args is None
            ):
                # Split on any whitespace (incl. tabs / multiple spaces) so the
                # fix-it suggestion matches the validation trigger condition
                # (any character.isspace()), not just literal U+0020.
                # Note: `args is None` (not `not self.args`) so that an explicit
                # `args: []` (e.g., paired with a path like '/opt/My App/server')
                # is treated as a deliberate "no extra args" signal and accepted.
                command_parts = self.command.strip().split(maxsplit=1)
                if not command_parts:
                    raise ValueError(
                        f"Self-defined MCP dependency '{self.name}': "
                        f"'command' is empty or whitespace-only. "
                        f"Set 'command' to a binary path, e.g. command: npx"
                    )
                rest_tokens = command_parts[1].split() if len(command_parts) > 1 else []
                # The command's words are not echoed: an argument can carry a value (#5990).
                raise ValueError(
                    "\n".join(
                        [
                            f"'command' contains whitespace in MCP dependency '{self.name}'.",
                            f"  Rule: 'command' must be a single binary path -- APM does not split on whitespace. Use 'args' for additional arguments.",  # noqa: F541
                            f"  Got:  'command' with {len(rest_tokens)} additional word(s)",
                            "  Fix:  keep the binary in 'command' and move each additional word, in order, into 'args'",
                            f"  See:  https://microsoft.github.io/apm/consumer/install-mcp-servers/",  # noqa: F541
                        ]
                    )
                )
