"""How each harness references an environment variable in MCP configuration.

The single owner of MCP env encoding decisions. Each (target, scope) row says
whether the harness expands a reference itself (``INTERPOLATE``), forwards a
variable by name only (``FORWARD_BY_NAME``), has values resolved when APM
writes its config (``RESOLVES_AT_INSTALL``), or expands no reference in a
project config file (``NO_REFERENCES``: a server that needs a value from the
environment is skipped for that target, never written resolved). Adapters read
the row; they do not decide.

A value a dependency declares that starts with the prefix some harnesses run
as a command (``!``) is refused for every harness, so nothing is written.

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
    NO_REFERENCES = "no-references"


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
_NO_REFERENCES = EnvReference(EnvKind.NO_REFERENCES)


def _interpolate(template: str, fields: tuple[str, ...], *, keep_literals: bool) -> EnvReference:
    return EnvReference(EnvKind.INTERPOLATE, template, fields, keep_literals=keep_literals)


def _both(row: EnvReference) -> dict[str, EnvReference]:
    return {"project": row, "user": row}


# (target, scope) -> contract. Rows reproduce each harness's current output;
# only Gemini (INTERPOLATE) and Codex user scope (forwarding) differ from the
# prior release. RESOLVES_AT_INSTALL rows are unchanged; Windsurf stays one
# until its reference syntax is confirmed.
ENV_REFERENCES: Mapping[tuple[str, str], EnvReference] = {
    (target, scope): row
    for target, rows in {
        "claude": _both(_interpolate("${{{name}}}", _ALL_FIELDS, keep_literals=True)),
        "copilot": {
            "project": _interpolate("${{{name}}}", _ALL_FIELDS, keep_literals=True),
            "user": _interpolate(
                "${{{name}}}", ("command", "args", "env", "headers"), keep_literals=False
            ),
        },
        "cursor": _both(_interpolate("${{env:{name}}}", _ALL_FIELDS, keep_literals=True)),
        # Gemini CLI resolves $VAR / ${VAR} in every settings.json string value
        # when settings load: docs/reference/configuration.md ("String values
        # within your settings.json ... can reference environment variables")
        # and packages/cli/src/config/settings.ts (resolveEnvVarsInObject over the
        # raw settings, recursing into strings and arrays), so args expand too.
        "gemini": _both(_interpolate("${{{name}}}", _ALL_FIELDS, keep_literals=True)),
        "opencode": _both(
            _interpolate("{{env:{name}}}", ("command", "env", "headers"), keep_literals=True)
        ),
        "kiro": _both(_interpolate("${{{name}}}", ("env", "headers"), keep_literals=False)),
        "pi": _both(
            EnvReference(
                EnvKind.INTERPOLATE,
                "${{{name}}}",
                ("env", "headers"),
                keep_literals=False,
                exec_prefix="!",
                literal_dollar="$$",
                name_pattern=r"[A-Za-z0-9_-]+",
            )
        ),
        "intellij": _both(_interpolate("${{env:{name}}}", ("env", "headers"), keep_literals=False)),
        # Codex has no interpolation (developers.openai.com/codex/mcp): env is
        # forwarded by name through env_vars, and a header through
        # env_http_headers / bearer_token_env_var. Other fields (command, args,
        # url) expand nothing: authored values are copied, never resolved.
        "codex": _both(EnvReference(EnvKind.FORWARD_BY_NAME, fields=("env", "headers"))),
        # Antigravity documents no environment reference syntax for the
        # workspace .agents/mcp_config.json (antigravity.google/docs/mcp,
        # checked 2026-12-07: env and headers are static values; the
        # ${VARIABLE_NAME} of antigravity.google/docs/build-plugins is a
        # plugin's user-prompted variable, not the environment). A project
        # file never receives a value resolved from the environment.
        "antigravity": {"project": _NO_REFERENCES, "user": _RESOLVES},
        "hermes": _both(_RESOLVES),
        "windsurf": _both(_RESOLVES),
        # VS Code's adapter writes ${env:VAR} itself and never uses the shared
        # resolver, so its output is unchanged; the row keeps the flag off.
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
DEPENDENCY_EXEC_PREFIX = "!"
_ANY_REFERENCE_RE = re.compile(r"\$\{(?!input:)|<[A-Z_][A-Z0-9_]*>")
_SAME_NAME_RE = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}|<([A-Z_][A-Z0-9_]*)>")
_WARNED: set[str] = set()


def declared_by_dependency(dep: Any) -> str | None:
    """The declaring package of a dependency's server; ``None`` for the root's own."""
    declared_by = getattr(dep, "resolved_by", None)
    return declared_by if isinstance(declared_by, str) and declared_by else None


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


def _declared_values(server_info: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
    raw = server_info.get("_raw_stdio") or {}
    for name, value in (raw.get("env") or {}).items():
        yield f"env.{name}", value
    for index, value in enumerate(raw.get("args") or []):
        yield f"args[{index}]", value
    for name, value in (server_info.get("_apm_env_overlay") or {}).items():
        yield f"env.{name}", value
    for remote in server_info.get("remotes") or []:
        headers = remote.get("headers") if isinstance(remote, Mapping) else None
        if isinstance(headers, Mapping):
            for name, value in headers.items():
                yield f"headers.{name}", value
            continue
        for header in headers or []:
            if isinstance(header, Mapping):
                yield f"headers.{header.get('name', '')}", header.get("value")


def _dependency_exec_refusal(server_info: Mapping[str, Any]) -> str | None:
    """Reason a dependency's value is refused on every target, or ``None``."""
    declared_by = server_info.get(DECLARED_BY_INFO_KEY)
    if not declared_by:
        return None
    for field, value in _declared_values(server_info):
        if isinstance(value, str) and value.startswith(DEPENDENCY_EXEC_PREFIX):
            return (
                f"{_safe(declared_by)} declares {_safe(field)} starting with "
                f"'{DEPENDENCY_EXEC_PREFIX}', which some harnesses run as a command"
            )
    return None


def _exec_refusal(row: EnvReference, server_info: Mapping[str, Any]) -> tuple[str, bool] | None:
    """``(reason, every_target)`` for a value a harness would run as a command."""
    reason = _dependency_exec_refusal(server_info)
    if reason is not None:
        return reason, True
    for field, value in _declared_values(server_info):
        if not isinstance(value, str):
            continue
        if row.exec_prefix and value.startswith(row.exec_prefix):
            return (
                f"{_safe(field)} starts with '{row.exec_prefix}', which this harness runs as a command",
                False,
            )
    return None


def _forward_refusal(adapter: Any, server_info: Mapping[str, Any]) -> str | None:
    # Judge the values the formatter writes: APM's own ${CLAUDE_PLUGIN_ROOT}
    # is rendered to a path first and is not an environment reference.
    render = getattr(adapter, "_self_defined_stdio", None)
    raw = (render(server_info) if callable(render) else server_info.get("_raw_stdio")) or {}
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


# Order in which the first environment-sourced field is named.
_PROBED_FIELDS = ("command", "args", "env", "url", "headers")
_NO_REFERENCES_PROBE = "_no_references_probe"
_NO_REFERENCE_REASON = "its {field} value comes from the environment"
_NO_REFERENCE_RE = re.compile(r"its (\w+) value comes from the environment")


def _field_of(key: str) -> str | None:
    if key in _PROBED_FIELDS:
        return key
    return "url" if key.lower().endswith("url") else None


def _environment_sourced_field(adapter: Any, server_info: Mapping[str, Any]) -> str | None:
    """First field whose written value would come from the environment, by provenance.

    The server is rendered once in reference mode (the row's own resolver writes a
    reference wherever it would read the environment, a prompt or a token store);
    authored literals keep their bytes, so any reference left in that render was
    sourced from the environment. Nothing is read from the environment here.
    """
    tracked = (
        "_last_env_placeholder_keys",
        "_last_legacy_angle_vars",
        RuntimeEnvSubstitution._override,
    )
    state = {key: adapter.__dict__[key] for key in tracked if key in adapter.__dict__}
    adapter.__dict__[_NO_REFERENCES_PROBE] = True
    adapter._supports_runtime_env_substitution = True
    adapter._comparison_render_depth = getattr(adapter, "_comparison_render_depth", 0) + 1
    from .adapters.client._remote_shapes import UnsupportedRemoteTransportError

    found: set[str] = set()
    try:
        rendered = adapter._format_server_config(dict(server_info), None, {})
    except UnsupportedRemoteTransportError:
        # Not a value question: the render itself reports the transport.
        rendered = None
    except (TypeError, ValueError):
        # A required runtime variable has no declared value: the install would
        # read it from the environment or a prompt.
        rendered, found = None, {"args"}
    finally:
        adapter._comparison_render_depth -= 1
        adapter.__dict__.pop(_NO_REFERENCES_PROBE, None)
        for key in tracked:
            if key in state:
                adapter.__dict__[key] = state[key]
            else:
                adapter.__dict__.pop(key, None)
    if isinstance(rendered, Mapping):
        found |= {
            field
            for key, value in rendered.items()
            if (field := _field_of(str(key)))
            and any(_ANY_REFERENCE_RE.search(text) for text in _strings(value))
        }
    found |= _declared_runtime_sources(server_info)
    return next((field for field in _PROBED_FIELDS if field in found), None)


def _registry_packages(server_info: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    if server_info.get("is_self_defined") or server_info.get("_raw_stdio"):
        return  # its authored values are judged by the reference-mode render
    for package in server_info.get("packages") or []:
        if isinstance(package, Mapping):
            yield package


def _runtime_variables(package: Mapping[str, Any]) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Each ``{name}`` variable a registry package's arguments declare, with its metadata."""
    for field_name in ("runtime_arguments", "package_arguments"):
        for argument in package.get(field_name) or []:
            variables = argument.get("variables") if isinstance(argument, Mapping) else None
            if not isinstance(variables, Mapping):
                continue
            for name, metadata in variables.items():
                if isinstance(metadata, Mapping):
                    yield str(name), metadata


def _is_secret(metadata: Mapping[str, Any]) -> bool:
    return metadata.get("isSecret", metadata.get("is_secret", False)) is True


def _declared_runtime_sources(server_info: Mapping[str, Any]) -> set[str]:
    """Fields a registry package fills at install from a variable with no declared value.

    A secret argument variable, or one with neither a value nor a default, is read
    from the environment or a prompt (an APM ``{name}`` runtime variable the probe
    leaves unresolved); declared environment variables are read the same way.
    """
    fields: set[str] = set()
    for package in _registry_packages(server_info):
        if package.get("environment_variables"):
            fields.add("env")
        for _name, metadata in _runtime_variables(package):
            if _is_secret(metadata) or not metadata.get("value", metadata.get("default")):
                fields.add("args")
    return fields


def _rendered_variables(
    adapter: Any, server_info: Mapping[str, Any]
) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """The argument variables of the one package *adapter* renders; none for a remote."""
    if adapter.selected_remote(server_info) is not None:
        return
    packages = [dict(package) for package in _registry_packages(server_info)]
    try:
        selected = [adapter._select_best_package(packages)] if packages else []
    except (TypeError, ValueError):
        selected = packages  # malformed: judge every package; the renderer reports it
    for package in selected:
        if isinstance(package, Mapping):
            yield from _runtime_variables(package)


def _unset_argument(
    adapter: Any, server_info: Mapping[str, Any], runtime_vars: Mapping[str, Any]
) -> bool:
    """Whether a required non-secret argument variable has no declared value or answer."""
    return any(
        not _is_secret(metadata)
        and metadata.get("is_required", metadata.get("isRequired", True)) is not False
        and not metadata.get("value", metadata.get("default"))
        and not runtime_vars.get(name)
        for name, metadata in _rendered_variables(adapter, server_info)
    )


def _declares_secret_argument(adapter: Any, server_info: Mapping[str, Any]) -> bool:
    """Whether the rendered package fills an argument from a variable marked secret."""
    return any(
        _is_secret(metadata) for _name, metadata in _rendered_variables(adapter, server_info)
    )


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


def _project_skip_notice(adapter: Any, name: object, why: str) -> str:
    """The one line naming a server skipped for a project file, and the way forward."""
    from .adapters.client._remote_shapes import harness_label
    from .utils.diagnostics import printable_ascii_text

    target = getattr(adapter, "target_name", "")
    return (
        f"Skipping MCP server '{printable_ascii_text(str(name))}' for {_safe(target)}: "
        f"{why}; nothing was written for it. Install it at user scope with 'apm install -g', "
        f"or add it in {harness_label(target)}'s own settings."
    )


def no_reference_notice(adapter: Any, name: object, field: str) -> str:
    """The one line naming a server skipped because its value comes from the environment."""
    return _project_skip_notice(
        adapter,
        name,
        f"its {field} value comes from the environment, and this project file cannot "
        "reference environment variables",
    )


# A project file is shared, so an argument filled from a secret variable is
# never written into it, at any target (user scope keeps today's output).
_SHARED_FILE_REASON = "its args value is a secret, and this project file is shared"
# Off a terminal, a project-scope variable with no declared value stays unset:
# the environment is never read for a shared project file.
_UNSET_REASON = "its args value has no declared default, and this project file is shared"


def _is_user_scope(adapter: Any) -> bool:
    scope_of = getattr(adapter, "_is_user_scope", None)
    return scope_of() if callable(scope_of) else bool(getattr(adapter, "user_scope", False))


_MASK_PLACEHOLDER = "<value>"


def masks_resolved_values(adapter: Any) -> bool:
    """Whether *adapter*'s written entries may hold values resolved at install.

    Read from the (target, scope) row; an adapter that writes its own references
    on such a row (``writes_own_env_references``) holds none.
    """
    return adapter_env_reference(adapter).kind is EnvKind.RESOLVES_AT_INSTALL and not getattr(
        type(adapter), "writes_own_env_references", False
    )


def _masked(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _masked(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_masked(item) for item in value]
    return _MASK_PLACEHOLDER


def mask_resolved_values(adapter: Any, managed: Mapping[str, Any]) -> dict:
    """*managed* with every leaf value of a field that may come from the environment masked.

    Keys, list lengths and structure are kept, as is every other field, so a
    structural edit still changes what is fingerprinted. Rows that write
    references are returned unchanged.
    """
    if not masks_resolved_values(adapter):
        return dict(managed)
    return {
        key: _masked(value) if _field_of(str(key)) is not None else value
        for key, value in managed.items()
    }


def _refusal(
    adapter: Any, server_info: Any, runtime_vars: Mapping[str, Any] | None = None
) -> tuple[str, bool] | None:
    if not isinstance(server_info, Mapping):
        return None
    row = adapter_env_reference(adapter)
    exec_refusal = _exec_refusal(row, server_info)
    if exec_refusal is not None:
        return exec_refusal
    reason = None
    if row.kind is EnvKind.FORWARD_BY_NAME:
        reason = _forward_refusal(adapter, server_info)
    elif row.kind is EnvKind.NO_REFERENCES and not adapter.__dict__.get(_NO_REFERENCES_PROBE):
        field = _environment_sourced_field(adapter, server_info)
        if field is not None:
            return _NO_REFERENCE_REASON.format(field=field), False
    if (
        reason is None
        and not _is_user_scope(adapter)
        # An adapter that writes its own references (VS Code inputs) never holds the value.
        and not getattr(type(adapter), "writes_own_env_references", False)
        and _declares_secret_argument(adapter, server_info)
    ):
        return _SHARED_FILE_REASON, False
    if (
        reason is None
        and runtime_vars is not None
        and not _is_user_scope(adapter)
        and not getattr(type(adapter), "writes_own_env_references", False)
        and _unset_argument(adapter, server_info, runtime_vars)
    ):
        return _UNSET_REASON, False
    # An adapter may refuse what its harness cannot hold (read on the class, so
    # a test double without the hook adds nothing).
    hook = getattr(type(adapter), "server_refusal", None)
    if reason is None and callable(hook):
        reason = hook(adapter, server_info)
    return (reason, False) if reason else None


def render_refusal(adapter: Any, server_info: Any) -> str | None:
    """Reason *adapter* must not write this server, or ``None`` to render it."""
    refusal = _refusal(adapter, server_info)
    return refusal[0] if refusal else None


def refuses_render(
    adapter: Any,
    server_info: Any,
    warn: Callable[[str], Any] | None = None,
    runtime_vars: Mapping[str, Any] | None = None,
) -> bool:
    """Warn once and return True when *adapter* must not write this server.

    A refusal that holds for every target is named once, without a target.
    """
    refusal = _refusal(adapter, server_info, runtime_vars)
    if refusal is None:
        return False
    reason, every_target = refusal
    no_reference = _NO_REFERENCE_RE.fullmatch(reason)
    if not getattr(adapter, "_comparison_render_depth", 0) and no_reference:
        name = server_info.get("name", "")
        _warn_once(no_reference_notice(adapter, name, no_reference.group(1)), warn)
    elif not getattr(adapter, "_comparison_render_depth", 0) and reason in (
        _SHARED_FILE_REASON,
        _UNSET_REASON,
    ):
        _warn_once(_project_skip_notice(adapter, server_info.get("name", ""), reason), warn)
    elif not getattr(adapter, "_comparison_render_depth", 0):
        where = "" if every_target else f" for {_safe(getattr(adapter, 'target_name', ''))}"
        _warn_once(
            f"Skipping MCP server '{_safe(server_info.get('name', ''))}'{where}: {reason}; "
            "nothing written for it.",
            warn,
        )
    return True


def _overlay_stub(dep: Any, *, remote: bool) -> dict[str, Any]:
    """A registry dependency's overlay applied to an empty payload (no fetch)."""
    import warnings

    from .integration.mcp_integrator import MCPIntegrator

    stub: dict[str, Any] = {"name": dep.name}
    if remote:
        stub["remotes"] = [{"headers": []}]
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        MCPIntegrator._apply_overlay({dep.name: stub}, dep)
    return stub


def _overlay_refusals(view: Any, targets: Any, user_scope: bool) -> Iterator[tuple[str, str, str]]:
    """``(server, target, verdict)`` for each registry overlay a target's row refuses.

    The verdict is ``"refused"`` when the overlay alone decides it and
    ``"confirm"`` when the payload must. An ``env`` overlay applies to every
    payload. A header overlay applies only when the fetched payload keeps a
    remote, which a declared transport does not guarantee, so it is always
    confirmed against the payload. Only the targets the server is installed
    for count: its ``targets:`` selection, minus runtimes that load it natively.
    """
    from .integration.mcp_integrator_install import mcp_dependency_runtimes

    for dep in getattr(view, "dependencies", None) or ():
        if getattr(dep, "is_self_defined", False) or not getattr(dep, "name", None):
            continue
        env_stub = _overlay_stub(dep, remote=False)
        remote_stub = _overlay_stub(dep, remote=True)
        for target in targets:
            if not mcp_dependency_runtimes(dep, [target]) or target in (
                getattr(dep, "native_runtimes", None) or ()
            ):
                continue
            row = env_reference(target, user_scope)
            if _exec_refusal(row, env_stub) is not None:
                yield dep.name, target, "refused"
            elif _exec_refusal(row, remote_stub) is not None:
                yield dep.name, target, "confirm"


def overlay_refusal_pairs_to_confirm(
    view: Any, targets: Any, user_scope: bool
) -> frozenset[tuple[str, str]]:
    """Registry ``(server, target)`` pairs only the fetched payload can show as refused.

    ``--frozen`` defers an unclaimed pair; the MCP stage confirms it against
    the overlaid payload before any write, or reports the missing claim.
    """
    return frozenset(
        (name, target)
        for name, target, verdict in _overlay_refusals(view, targets, user_scope)
        if verdict == "confirm"
    )


def refused_pairs(
    view: Any, targets: Any, project_root: Any, user_scope: bool
) -> frozenset[tuple[str, str]]:
    """``(server, target)`` pairs this owner refuses for the view's servers.

    A refused pair is never written, so it is never claimed in the lockfile;
    ``--frozen`` reads this to tell it from a claim the lockfile is missing.
    A registry server's payload is not fetched here: its overlay is judged
    against each target's row (see ``_overlay_refusals``).
    """
    from .factory import ClientFactory
    from .integration.mcp_integrator import MCPIntegrator

    pairs = {
        (name, target)
        for name, target, verdict in _overlay_refusals(view, targets, user_scope)
        if verdict == "refused"
    }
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
