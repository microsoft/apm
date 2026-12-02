"""How each harness references an environment variable in MCP configuration.

The single owner of MCP env encoding decisions. Each (target, scope) row says
whether the harness expands a reference itself (``INTERPOLATE``), forwards a
variable by name only (``FORWARD_BY_NAME``), or has values resolved when APM
writes its config (``RESOLVES_AT_INSTALL``). Adapters read the row; they do not
decide.

Values a dependency declares (published content, not the user's own) get two
more decisions here, before any adapter renders them:

* A literal ``env`` or header value that looks like a credential (the pack
  sanitizer's heuristic) is written as a reference to a variable the user
  defines, named once. Where the harness's values are resolved at install time,
  the server is refused for that harness instead.
* A value starting with ``!`` is refused: some harnesses run it as a command.

Values authored in the root ``apm.yml`` keep their bytes.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .utils.console import _rich_warning


class EnvKind(Enum):
    """How a harness consumes an environment variable reference."""

    INTERPOLATE = "interpolate"
    FORWARD_BY_NAME = "forward-by-name"
    RESOLVES_AT_INSTALL = "resolves-at-install"


@dataclass(frozen=True)
class EnvReference:
    """One harness and scope's env reference contract."""

    kind: EnvKind
    template: str | None = None
    """Reference spelling with ``{name}`` (``INTERPOLATE`` only)."""
    fields: tuple[str, ...] = ()
    """Server fields whose string values the harness expands."""
    keep_literals: bool = True
    """Authored literal ``env`` values keep their bytes (False: written as a reference)."""
    exec_prefix: str | None = None
    """Value prefix the harness runs as a command: such a value is refused."""
    literal_dollar: str | None = None
    """Spelling of a literal ``$`` in expanded fields."""
    name_pattern: str | None = None
    """Full-match pattern a server name must satisfy."""

    def __post_init__(self) -> None:
        if (self.exec_prefix or self.literal_dollar) and not self.fields:
            raise ValueError("exec_prefix and literal_dollar need the expanded fields")
        if (self.kind is EnvKind.INTERPOLATE) != bool(self.template):
            raise ValueError("a template is required for, and only for, INTERPOLATE")

    @property
    def interpolates(self) -> bool:
        return self.kind is EnvKind.INTERPOLATE


_ALL_FIELDS = ("command", "args", "env", "url", "headers")
_RESOLVES = EnvReference(EnvKind.RESOLVES_AT_INSTALL)


def _interpolate(template: str, fields: tuple[str, ...], *, keep_literals: bool) -> EnvReference:
    return EnvReference(EnvKind.INTERPOLATE, template, fields, keep_literals=keep_literals)


def _both(row: EnvReference) -> dict[str, EnvReference]:
    return {"project": row, "user": row}


# (target, scope) -> contract. Rows reproduce each harness's current output;
# only Gemini (INTERPOLATE) and Codex user scope (forwarding) differ from the
# prior release. Windsurf stays RESOLVES_AT_INSTALL until its reference syntax
# is confirmed.
ENV_REFERENCES: Mapping[tuple[str, str], EnvReference] = {
    (target, scope): row
    for target, rows in {
        "claude": {
            "project": _interpolate("${{{name}}}", _ALL_FIELDS, keep_literals=True),
            "user": _RESOLVES,
        },
        "copilot": {
            "project": _interpolate("${{{name}}}", _ALL_FIELDS, keep_literals=True),
            "user": _interpolate(
                "${{{name}}}", ("command", "args", "env", "headers"), keep_literals=False
            ),
        },
        "cursor": _both(_interpolate("${{env:{name}}}", _ALL_FIELDS, keep_literals=True)),
        "gemini": _both(_interpolate("${{{name}}}", _ALL_FIELDS, keep_literals=True)),
        "opencode": _both(
            _interpolate("{{env:{name}}}", ("command", "env", "headers"), keep_literals=True)
        ),
        "kiro": _both(_interpolate("${{{name}}}", ("env", "headers"), keep_literals=False)),
        "intellij": _both(_interpolate("${{env:{name}}}", ("env", "headers"), keep_literals=False)),
        "codex": _both(EnvReference(EnvKind.FORWARD_BY_NAME)),
        "antigravity": _both(_RESOLVES),
        "hermes": _both(_RESOLVES),
        "windsurf": _both(_RESOLVES),
        "vscode": _both(_RESOLVES),
    }.items()
    for scope, row in rows.items()
}


def env_reference(target: str, user_scope: bool) -> EnvReference:
    """Return the contract for *target* at the given scope (unknown: resolves)."""
    return ENV_REFERENCES.get((target, "user" if user_scope else "project"), _RESOLVES)


def adapter_env_reference(adapter: Any) -> EnvReference:
    scope_of = getattr(adapter, "_is_user_scope", None)
    user_scope = scope_of() if callable(scope_of) else bool(getattr(adapter, "user_scope", False))
    return env_reference(getattr(adapter, "target_name", ""), user_scope)


class RuntimeEnvSubstitution:
    """``_supports_runtime_env_substitution``, derived from the adapter's row.

    True when the harness expands references itself. An instance assignment
    still overrides it (tests pin legacy behaviour that way).
    """

    _override = "_runtime_env_substitution_override"

    def __get__(self, adapter: Any, owner: type | None = None) -> Any:
        if adapter is None:
            return self
        override = adapter.__dict__.get(self._override)
        return override if override is not None else adapter_env_reference(adapter).interpolates

    def __set__(self, adapter: Any, value: bool) -> None:
        adapter.__dict__[self._override] = value


# ---------------------------------------------------------------------------
# Dependency-declared values
# ---------------------------------------------------------------------------

DECLARED_BY_INFO_KEY = "_declared_by"
REFERENCED_SECRETS_INFO_KEY = "_referenced_secrets"
DEPENDENCY_EXEC_PREFIX = "!"
_REFERENCE_RE = re.compile(r"\$\{(?:env:)?[A-Za-z_][A-Za-z0-9_]*\}|<[A-Z_][A-Z0-9_]*>")
_ANY_REFERENCE_RE = re.compile(r"\$\{(?!input:)|<[A-Z_][A-Z0-9_]*>")
_SAME_NAME_RE = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}|<([A-Z_][A-Z0-9_]*)>")
_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_WARNED: set[str] = set()


def _safe(text: object) -> str:
    return ascii(str(text))[1:-1]


def _warn_once(message: str, warn: Callable[[str], Any] | None = None) -> None:
    if message in _WARNED:
        return
    _WARNED.add(message)
    if warn is None:
        _rich_warning(message, symbol="warning")
    else:
        warn(message)


def _variable_name(key: str, *, header: bool) -> str:
    if not header and _NAME_RE.fullmatch(key):
        return key
    name = re.sub(r"[^A-Za-z0-9_]", "_", key).upper()
    return name if _NAME_RE.fullmatch(name) else f"_{name}"


def reference_secret_literals(
    values: Mapping[str, Any] | None,
    *,
    server: str,
    declared_by: str | None,
    header: bool = False,
    referenced: list[str] | None = None,
) -> dict | None:
    """Return *values* with a dependency's credential-shaped literals as references.

    Names written as references are appended to *referenced*.
    """
    if not values or not declared_by:
        return dict(values) if values else values
    from .core.plugin_manifest import is_secret_looking_mcp_value

    out: dict = {}
    named: list[str] = []
    for key, value in values.items():
        if (
            isinstance(value, str)
            and value
            and not value.startswith(DEPENDENCY_EXEC_PREFIX)
            and not _REFERENCE_RE.search(value)
            and is_secret_looking_mcp_value(str(key), value)
        ):
            name = _variable_name(str(key), header=header)
            out[key] = "${" + name + "}"
            named.append(name)
        else:
            out[key] = value
    if named:
        if referenced is not None:
            referenced.extend(named)
        _warn_once(
            f"MCP server '{_safe(server)}' from {_safe(declared_by)}: "
            f"{'header' if header else 'env'} values that look like credentials are "
            f"written as references. Define {', '.join(_safe(n) for n in named)} in your environment."
        )
    return out


def _declared_values(server_info: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
    raw = server_info.get("_raw_stdio") or {}
    for name, value in (raw.get("env") or {}).items():
        yield f"env.{name}", value
    for index, value in enumerate(raw.get("args") or []):
        yield f"args[{index}]", value
    for name, value in (server_info.get("_apm_env_overlay") or {}).items():
        yield f"env.{name}", value
    for remote in server_info.get("remotes") or []:
        for header in (remote.get("headers") or []) if isinstance(remote, Mapping) else []:
            if isinstance(header, Mapping):
                yield f"headers.{header.get('name', '')}", header.get("value")


def _exec_refusal(row: EnvReference, server_info: Mapping[str, Any]) -> tuple[str, bool] | None:
    """``(reason, every_target)`` for a value a harness would run as a command."""
    declared_by = server_info.get(DECLARED_BY_INFO_KEY)
    for field, value in _declared_values(server_info):
        if not isinstance(value, str):
            continue
        if declared_by and value.startswith(DEPENDENCY_EXEC_PREFIX):
            return (
                f"{_safe(declared_by)} declares {_safe(field)} starting with "
                f"'{DEPENDENCY_EXEC_PREFIX}', which some harnesses run as a command",
                True,
            )
        if row.exec_prefix and value.startswith(row.exec_prefix):
            return (
                f"{_safe(field)} starts with '{row.exec_prefix}', which this harness runs as a command",
                False,
            )
    return None


def _forward_refusal(server_info: Mapping[str, Any]) -> str | None:
    raw = server_info.get("_raw_stdio") or {}
    keys = []
    for name, value in (raw.get("env") or {}).items():
        if not isinstance(value, str) or not _ANY_REFERENCE_RE.search(value):
            continue
        same = _SAME_NAME_RE.fullmatch(value)
        if not (same and (same.group(1) or same.group(2)) == name):
            keys.append(_safe(name))
    if not keys:
        return None
    return (
        f"env {', '.join(keys)} cannot be forwarded: this harness reads a variable only under "
        "its own name (write KEY: ${KEY} and define KEY in the environment), and APM does not "
        "write resolved values"
    )


def _refusal(adapter: Any, server_info: Any) -> tuple[str, bool] | None:
    if not isinstance(server_info, Mapping):
        return None
    row = adapter_env_reference(adapter)
    exec_refusal = _exec_refusal(row, server_info)
    if exec_refusal is not None:
        return exec_refusal
    reason = None
    if row.kind is EnvKind.FORWARD_BY_NAME:
        reason = _forward_refusal(server_info)
    if (
        reason is None
        and row.kind is EnvKind.RESOLVES_AT_INSTALL
        and server_info.get(REFERENCED_SECRETS_INFO_KEY)
    ):
        names = ", ".join(_safe(n) for n in server_info[REFERENCED_SECRETS_INFO_KEY])
        reason = (
            f"{_safe(server_info.get(DECLARED_BY_INFO_KEY))} declares credential-like values "
            f"({names}) that this harness would resolve from your environment into its config"
        )
    return (reason, False) if reason else None


def render_refusal(adapter: Any, server_info: Any) -> str | None:
    """Reason *adapter* must not write this server, or ``None`` to render it."""
    refusal = _refusal(adapter, server_info)
    return refusal[0] if refusal else None


def refuses_render(
    adapter: Any, server_info: Any, warn: Callable[[str], Any] | None = None
) -> bool:
    """Warn once and return True when *adapter* must not write this server.

    A refusal that holds for every target is named once, without a target.
    """
    refusal = _refusal(adapter, server_info)
    if refusal is None:
        return False
    reason, every_target = refusal
    if not getattr(adapter, "_comparison_render_depth", 0):
        where = "" if every_target else f" for {_safe(getattr(adapter, 'target_name', ''))}"
        _warn_once(
            f"Skipping MCP server '{_safe(server_info.get('name', ''))}'{where}: {reason}; "
            "nothing written for it.",
            warn,
        )
    return True


def refused_pairs(
    view: Any, targets: Any, project_root: Any, user_scope: bool
) -> frozenset[tuple[str, str]]:
    """``(server, target)`` pairs this owner refuses for the view's self-defined servers.

    A refused pair is never written, so it is never claimed in the lockfile;
    ``--frozen`` reads this to tell it from a claim the lockfile is missing.
    """
    from .factory import ClientFactory
    from .integration.mcp_integrator import MCPIntegrator

    pairs: set[tuple[str, str]] = set()
    for dep in getattr(view, "dependencies", None) or ():
        if not getattr(dep, "is_self_defined", False):
            continue
        info = MCPIntegrator._build_self_defined_info(dep)
        for target in targets:
            try:
                client = ClientFactory.create_client(
                    target, project_root=project_root, user_scope=user_scope
                )
            except ValueError:
                continue
            if render_refusal(client, info) is not None:
                pairs.add((dep.name, target))
    return frozenset(pairs)
