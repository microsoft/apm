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

At project scope a registry argument variable whose value comes from the
environment renders as a declared secret does: the harness's reference, or the
server is skipped where the harness holds none (:func:`project_argument_view`).

Values authored in the root ``apm.yml`` keep their bytes.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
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
    resolves_argument_references: bool = False
    """An env reference in a launcher argument is resolved when APM writes the config
    (the harness expands none there); one that cannot be resolved refuses the write."""
    skips_argument_references: bool = False
    """A server whose launcher argument references the environment is skipped: the
    file must never hold a resolved value (a project file, often committed)."""
    refuses_argument_variables: bool = False
    """At project scope, a server with a secret registry argument variable (or one read
    from the environment) is skipped: the harness expands no reference in args."""
    warns_unexpanded_arguments: bool = False
    """A reference left in a launcher argument is written unchanged with one warning:
    the harness may not expand references in args."""
    prompts_for_inputs: bool = False
    """The harness declares and prompts for ``${input:...}`` itself (VS Code)."""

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
_RESOLVES_EVERYWHERE = EnvReference(EnvKind.RESOLVES_AT_INSTALL, resolves_argument_references=True)
_RESOLVES_WARNING = EnvReference(EnvKind.RESOLVES_AT_INSTALL, warns_unexpanded_arguments=True)


def _interpolate(
    template: str, fields: tuple[str, ...], *, keep_literals: bool, warns: bool = False
) -> EnvReference:
    return EnvReference(
        EnvKind.INTERPOLATE,
        template,
        fields,
        keep_literals=keep_literals,
        warns_unexpanded_arguments=warns,
    )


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
        "kiro": _both(
            _interpolate("${{{name}}}", ("env", "headers"), keep_literals=False, warns=True)
        ),
        "pi": _both(
            EnvReference(
                EnvKind.INTERPOLATE,
                "${{{name}}}",
                ("env", "headers"),
                keep_literals=False,
                exec_prefix="!",
                literal_dollar="$$",
                name_pattern=r"[A-Za-z0-9_-]+",
                warns_unexpanded_arguments=True,
                refuses_argument_variables=True,
            )
        ),
        "intellij": _both(
            _interpolate("${{env:{name}}}", ("env", "headers"), keep_literals=False, warns=True)
        ),
        # Codex has no interpolation (developers.openai.com/codex/mcp): env is
        # forwarded by name through env_vars, and a header through
        # env_http_headers / bearer_token_env_var. Other fields (command, args,
        # url) expand nothing: authored values are copied, never resolved.
        # Its launcher args expand nothing either: the private user file gets the
        # resolved value; the project file, often committed, never does (#5881).
        "codex": {
            "project": EnvReference(
                EnvKind.FORWARD_BY_NAME,
                fields=("env", "headers"),
                skips_argument_references=True,
                refuses_argument_variables=True,
            ),
            "user": EnvReference(
                EnvKind.FORWARD_BY_NAME,
                fields=("env", "headers"),
                resolves_argument_references=True,
            ),
        },
        # Antigravity documents no environment reference syntax for the
        # workspace .agents/mcp_config.json (antigravity.google/docs/mcp,
        # checked 2026-12-07: env and headers are static values; the
        # ${VARIABLE_NAME} of antigravity.google/docs/build-plugins is a
        # plugin's user-prompted variable, not the environment). A project
        # file never receives a value resolved from the environment.
        # Its user file expands no reference in any field either, so an argument
        # reference is resolved like an env value, never written as text (req-mf-013).
        "antigravity": {"project": _NO_REFERENCES, "user": _RESOLVES_EVERYWHERE},
        "hermes": _both(_RESOLVES_WARNING),
        "windsurf": _both(_RESOLVES_WARNING),
        # VS Code's adapter writes ${env:VAR} itself and never uses the shared
        # resolver, so its output is unchanged; the row keeps the flag off. It is
        # no install target (only the retired .vscode/mcp.json recogniser renders
        # through it), and VS Code prompts for ${input:...} natively.
        "vscode": _both(EnvReference(EnvKind.RESOLVES_AT_INSTALL, prompts_for_inputs=True)),
    }.items()
    for scope, row in rows.items()
}


def env_reference(target: str, user_scope: bool) -> EnvReference:
    """Return the contract for *target* at the given scope (unknown: resolves)."""
    return ENV_REFERENCES.get((target, "user" if user_scope else "project"), _RESOLVES)


def adapter_env_reference(adapter: Any) -> EnvReference:
    return env_reference(getattr(adapter, "target_name", ""), _is_user_scope(adapter))


class UnresolvedArgumentReference(ValueError):
    """A launcher argument references a variable this render has no value for."""

    def __init__(self, names: str, *, host_environment: bool) -> None:
        super().__init__(f"Unresolved environment reference in MCP launcher argument: {names}")
        self.names = names
        self.host_environment = host_environment


def resolve_argument_references(
    value: str,
    resolved_env: Mapping[str, str] | None,
    adapter: Any,
    *,
    host_environment: bool = False,
) -> str:
    """Resolve each env reference in a launcher argument for a harness that expands none.

    A name resolves from the server's own declared env; only a server authored in
    the root ``apm.yml`` (*host_environment*) may also read the host environment,
    so a dependency never pulls an undeclared variable into its arguments. A
    reference that cannot be resolved is never written as text: the write is
    refused (req-mf-013): :func:`render_guarded` names the server and the variable,
    and a comparison render, which writes nothing, names nothing.
    """
    missing: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        resolved = (resolved_env or {}).get(name)
        if resolved and _SAME_NAME_RE.search(resolved):
            resolved = None  # an env value left as a reference is not a value
        if not resolved and host_environment:
            resolved = os.environ.get(name)
        if resolved:
            return resolved
        missing.append(name)
        return match.group(0)

    processed = _SAME_NAME_RE.sub(_replace, value)
    if missing:
        raise UnresolvedArgumentReference(
            ", ".join(sorted(set(missing))), host_environment=host_environment
        )
    return processed


_LEGACY_ANGLE_RE = re.compile(r"<([A-Z_][A-Z0-9_]*)>")
_TEMPLATE_RE = re.compile(r"(?<!\$)\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def resolve_launcher_argument(
    adapter: Any,
    value: str,
    resolved_env: Mapping[str, str] | None,
    runtime_vars: Mapping[str, Any] | None = None,
    host_environment: bool = False,
) -> str:
    """A launcher argument's references for a harness that interpolates none.

    The adapter's row decides. One that resolves argument references fills
    ``{name}`` templates first and then resolves each env reference once, so a
    value either step inserts is never read again; any other resolves only the
    legacy ``<VAR>`` form from the server's resolved env, then the templates, and
    keeps newer syntaxes verbatim, as before.
    """
    if adapter_env_reference(adapter).resolves_argument_references:
        return resolve_argument_references(
            _fill_templates(value, runtime_vars),
            resolved_env,
            adapter,
            host_environment=host_environment,
        )
    return fill_legacy_placeholders(value, resolved_env, runtime_vars)


def fill_legacy_placeholders(
    value: str, resolved_env: Mapping[str, str] | None, runtime_vars: Mapping[str, Any] | None
) -> str:
    """Resolve only the legacy ``<VAR>`` form, then the templates; keep newer syntaxes.

    For a value the harness reads by name (a Codex header forwarded through
    ``env_http_headers``), never resolved like a launcher argument.
    """
    env = resolved_env or {}
    legacy = _LEGACY_ANGLE_RE.sub(lambda match: env.get(match.group(1), match.group(0)), value)
    return _fill_templates(legacy, runtime_vars)


def _fill_templates(value: str, runtime_vars: Mapping[str, Any] | None) -> str:
    """Fill APM ``{name}`` templates, never the brace of a ``${VAR}`` reference."""
    if not runtime_vars:
        return value
    return _TEMPLATE_RE.sub(lambda match: runtime_vars.get(match.group(1), match.group(0)), value)


_PLACEHOLDER_RE = re.compile(
    r"(?<!\$)\{[A-Za-z_][A-Za-z0-9_]*\}|\$\{(?:env:)?[A-Za-z_][A-Za-z0-9_]*\}|<[A-Z_][A-Z0-9_]*>"
)


def retired_placeholders(
    native: Mapping[str, Any], current: Mapping[str, Any], info: Mapping[str, Any] | None
) -> bool:
    """Whether *native* is *current* as an earlier release wrote it, placeholders as text.

    An earlier release wrote an unset ``{name}`` or an unexpanded reference as
    text (#5881). *native* qualifies only when its other fields equal *current*'s
    and each differing ``args`` or ``env`` value is its current value with the
    placeholders the declaration (*info*) spells still in place: an unrelated
    edit, or braces inside a resolved value, never qualify.
    """
    declared = _declared_spellings(info)
    fields = ("args", "env")
    if not declared or {k: v for k, v in native.items() if k not in fields} != {
        k: v for k, v in current.items() if k not in fields
    }:
        return False
    old_args, new_args = native.get("args") or [], current.get("args") or []
    old_env, new_env = native.get("env") or {}, current.get("env") or {}
    if len(old_args) != len(new_args) or set(old_env) != set(new_env):
        return False
    pairs = [*zip(old_args, new_args, strict=True), *((old_env[k], new_env[k]) for k in old_env)]
    changed = [(old, new) for old, new in pairs if old != new]
    return bool(changed) and all(
        isinstance(old, str) and isinstance(new, str) and _as_written(old, declared, new)
        for old, new in changed
    )


_HARNESS_REFERENCE_RE = re.compile(
    r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}|\{env:([A-Za-z_][A-Za-z0-9_]*)\}"
)


def _holds_value_for_reference(was: str, now: str) -> bool:
    """Whether *was* is *now* with each harness reference replaced by literal text.

    The literals around each reference in the current render anchor *was*; the text
    in each reference's place must be non-empty and hold no reference itself. The
    pattern is built from the current render, never from the file's content.
    """
    literals = _HARNESS_REFERENCE_RE.split(now)[::3]
    if len(literals) < 2:
        return False
    pattern = "(.+?)".join(re.escape(literal) for literal in literals)
    match = re.fullmatch(pattern, was, flags=re.DOTALL)
    return bool(match) and not any(
        _HARNESS_REFERENCE_RE.search(group) or _TEMPLATE_RE.search(group)
        for group in match.groups()
    )


def resolved_argument_values(native: Mapping[str, Any], current: Mapping[str, Any]) -> str:
    """Whether *native* is *current* as an earlier release wrote it: argument values resolved.

    An earlier release wrote a registry argument variable as its value. *native*
    qualifies only when every field equals *current*'s except launcher arguments
    (``args``, or OpenCode's ``command`` list), and each differing argument is the
    current one with literal text where it holds a reference, whatever that text is
    (a rotated, unset or prompted value counts the same), or empty where the variable
    is now unset and written empty. Any other difference never qualifies; the caller
    requires the recorded fingerprint as proof. Returns ``"reference"``, ``"cleared"``
    (every rewritten value is now empty) or ``""``.
    """
    if set(native) != set(current):
        return ""
    kinds: set[str] = set()
    for key, new in current.items():
        old = native[key]
        if old == new:
            continue
        if key not in ("args", "command") or not isinstance(old, list) or not isinstance(new, list):
            return ""
        if len(old) != len(new):
            return ""
        for was, now in zip(old, new, strict=True):
            if was == now:
                continue
            if not (isinstance(was, str) and isinstance(now, str)):
                return ""
            if _holds_value_for_reference(was, now):
                kinds.add("reference")
            elif _cleared(was, now):
                kinds.add("cleared")
            else:
                return ""
    return "reference" if "reference" in kinds else "cleared" if kinds else ""


def _cleared(was: str, now: str) -> bool:
    """*was* is literal text where the current render writes an unset variable empty."""
    return now == "" and not (_HARNESS_REFERENCE_RE.search(was) or _TEMPLATE_RE.search(was))


# (config file, server) -> unset argument variables; and the servers already named.
_UNSET_ARGUMENTS: dict[tuple[str, str], list[str]] = {}
_NAMED_SERVERS: set[tuple[str, str]] = set()


def _argument_line(adapter: Any, server: str, *, rewritten: str) -> tuple[tuple[str, str], str]:
    """The one line naming *server*'s config file, an earlier value and unset variables."""
    from .adapters.client._remote_shapes import harness_label
    from .utils.paths import portable_relpath

    path = Path(adapter.get_config_path())
    slot = (str(path), server)
    config = _safe(portable_relpath(path, adapter.project_root))
    parts = []
    if rewritten == "reference":
        parts.append(
            "an argument value an earlier release wrote there is rewritten to its reference"
        )
    elif rewritten:
        parts.append(
            "an argument value an earlier release wrote there is removed (its variable is unset)"
        )
    unset = _UNSET_ARGUMENTS.get(slot)
    if unset:
        names = _safe(", ".join(unset))
        label = harness_label(_safe(getattr(adapter, "target_name", "")))
        verb = "is" if len(unset) == 1 else "are"
        parts.append(
            f"its argument variable {names} {verb} not set, so its reference is written: "
            f"set {names} in the environment before starting {label}"
        )
    return slot, f"MCP server '{_safe(server)}' in {config}: {'; '.join(parts)}."


def _note_unset_arguments(adapter: Any, server: str, unset: list[str]) -> None:
    """Record unset argument variables; a write (not a comparison) names them once."""
    slot, _ = _argument_line(adapter, server, rewritten="")
    _UNSET_ARGUMENTS[slot] = unset
    if getattr(adapter, "_comparison_render_depth", 0) or slot in _NAMED_SERVERS:
        return
    _NAMED_SERVERS.add(slot)
    _warn_once(_argument_line(adapter, server, rewritten="")[1])


def note_rewritten_arguments(client: Any, key: str, server: str = "", kind: str = "") -> None:
    """Name, once, an entry whose earlier argument value is rewritten."""
    slot, message = _argument_line(client, server or key, rewritten=kind or "reference")
    if slot in _NAMED_SERVERS:
        return
    _NAMED_SERVERS.add(slot)
    _warn_once(message)


def _declared_spellings(info: Mapping[str, Any] | None) -> set[str]:
    """The placeholders the declaration spells; a variable counts in any reference form."""
    sources = [(info or {}).get(key) for key in ("_raw_stdio", "packages", "_apm_env_overlay")]
    spelled = set(_PLACEHOLDER_RE.findall(json.dumps(sources, default=str)))
    names = {
        match.group(1) or match.group(2) for match in map(_SAME_NAME_RE.match, spelled) if match
    }
    return spelled | {
        form.format(name) for name in names for form in ("${{{}}}", "${{env:{}}}", "<{}>")
    }


def _as_written(old: str, spellings: set[str], new: str) -> bool:
    """Whether *old* is *new* with declared placeholders written as text in its place.

    Each placeholder in *old* stands for any text, matched in linear time with no
    pattern built from *old* (a config file's content): the first and last
    literals anchor *new*, and each middle literal is found leftmost, in order,
    between them.
    """
    literals = _split_on(old, spellings)
    if len(literals) == 1:
        return False
    head, *middle, tail = literals
    if len(new) < len(head) + len(tail) or not new.startswith(head) or not new.endswith(tail):
        return False
    cursor, end = len(head), len(new) - len(tail)
    for literal in middle:
        found = new.find(literal, cursor, end)
        if found < 0:
            return False
        cursor = found + len(literal)
    return True


_CLOSERS = {"{": "}", "$": "}", "<": ">"}


def _split_on(value: str, spellings: set[str]) -> list[str]:
    """*value*'s literals around each declared spelling, in one pass.

    A spelling ends at its only closer (``}`` or ``>``), so the one candidate at
    each opener is the text up to the next closer, at most the longest spelling
    long: one bounded find and one set lookup per opener.
    """
    longest = max(map(len, spellings), default=0)
    literals: list[str] = []
    start = index = 0
    while index < len(value):
        closer = _CLOSERS.get(value[index])
        end = value.find(closer, index, index + longest) if closer else -1
        if end < 0 or value[index : end + 1] not in spellings:
            index += 1
            continue
        literals.append(value[start:index])
        index = end + 1
        start = index
    literals.append(value[start:])
    return literals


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
# Set only on a server the root manifest declares; absent means no host environment.
ROOT_AUTHORED_INFO_KEY = "_root_authored"
DEPENDENCY_EXEC_PREFIX = "!"
_ANY_REFERENCE_RE = re.compile(r"\$\{(?!input:)|<[A-Z_][A-Z0-9_]*>")
_SAME_NAME_RE = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}|<([A-Z_][A-Z0-9_]*)>")
# Placeholders APM itself renders (project root, plugin root), never the environment.
_APM_PLACEHOLDERS = frozenset(
    {"workspaceFolder", "projectRoot", "workspaceRoot", "CLAUDE_PLUGIN_ROOT"}
)


def _environment_references(value: Any) -> list[str]:
    """Each env reference spelled in *value*, minus the placeholders APM renders."""
    if not isinstance(value, str):
        return []
    return [
        match.group(0)
        for match in _SAME_NAME_RE.finditer(value)
        if (match.group(1) or match.group(2)) not in _APM_PLACEHOLDERS
    ]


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
_ARGUMENT_REASON = "its argument variable {names} is secret or read from the environment"
_ARGUMENT_RE = re.compile(r"its argument variable (.+) is secret or read from the environment")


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


def _declared_runtime_sources(server_info: Mapping[str, Any]) -> set[str]:
    """Fields a registry package fills at install from a variable with no declared value.

    A secret argument variable, or one with neither a value nor a default, is read
    from the environment or a prompt (an APM ``{name}`` runtime variable the probe
    leaves unresolved); declared environment variables are read the same way.
    """
    fields: set[str] = set()
    if server_info.get("is_self_defined") or server_info.get("_raw_stdio"):
        return fields  # its authored values are judged by the reference-mode render
    for package in server_info.get("packages") or []:
        if not isinstance(package, Mapping):
            continue
        if package.get("environment_variables"):
            fields.add("env")
        for field_name in ("runtime_arguments", "package_arguments"):
            for argument in package.get(field_name) or []:
                variables = argument.get("variables") if isinstance(argument, Mapping) else None
                for metadata in (variables or {}).values():
                    if not isinstance(metadata, Mapping):
                        continue
                    secret = metadata.get("isSecret", metadata.get("is_secret", False)) is True
                    if secret or not metadata.get("value", metadata.get("default")):
                        fields.add("args")
        declared = dict(_argument_variables({"packages": [package]}))
        if _template_names(package) - set(declared):
            fields.add("args")  # an undeclared template is never filled from another server
    return fields


_ARGUMENT_KEYS = ("runtime_arguments", "runtimeArguments", "package_arguments", "packageArguments")


def _secret(metadata: Mapping[str, Any]) -> bool:
    return bool(metadata.get("isSecret")) or bool(metadata.get("is_secret"))


def _argument_variables(server_info: Mapping[str, Any]) -> Iterator[tuple[str, Mapping]]:
    """``(name, metadata)`` for each variable a registry package argument declares."""
    for package in server_info.get("packages") or ():
        for key in _ARGUMENT_KEYS if isinstance(package, Mapping) else ():
            for argument in package.get(key) or ():
                variables = argument.get("variables") if isinstance(argument, Mapping) else None
                for name, metadata in (variables if isinstance(variables, Mapping) else {}).items():
                    if isinstance(name, str) and isinstance(metadata, Mapping):
                        yield name, metadata


def _marked_argument(argument: Any) -> Any:
    variables = argument.get("variables") if isinstance(argument, Mapping) else None
    if not isinstance(variables, Mapping):
        return argument
    marks = {
        name: {**metadata, "isSecret": True}
        for name, metadata in variables.items()
        if isinstance(name, str)
        and isinstance(metadata, Mapping)
        and not _secret(metadata)
        and os.environ.get(name)
    }
    return {**argument, "variables": {**variables, **marks}} if marks else argument


def _references_project_arguments(adapter: Any) -> bool:
    """Whether an argument variable is written as a reference: project scope, a row
    that does not resolve values at install."""
    return (
        not _is_user_scope(adapter)
        and adapter_env_reference(adapter).kind is not EnvKind.RESOLVES_AT_INSTALL
    )


def _selected_package(adapter: Any, server_info: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The registry package the adapter renders (``None`` for a remote, none, or a server
    authored in ``apm.yml``, whose own values are judged as written)."""
    if server_info.get("is_self_defined") or server_info.get("_raw_stdio"):
        return None
    select = getattr(adapter, "_select_best_package", None)
    packages = [p for p in server_info.get("packages") or () if isinstance(p, Mapping)]
    remote = getattr(adapter, "selected_remote", None)
    if not packages or not callable(select) or (callable(remote) and remote(dict(server_info))):
        return None
    package = select(packages)
    return package if isinstance(package, Mapping) else None


def _template_names(package: Mapping[str, Any]) -> set[str]:
    """Each APM ``{name}`` template a package's launcher arguments spell."""
    names: set[str] = set()
    for key in _ARGUMENT_KEYS:
        for argument in package.get(key) or ():
            values = (
                [argument.get(field) for field in ("value", "default", "value_hint")]
                if isinstance(argument, Mapping)
                else [argument]
            )
            for value in values:
                if isinstance(value, str):
                    names.update(_TEMPLATE_RE.findall(value))
    return names


def _unreferenceable_arguments(
    package: Mapping[str, Any], runtime_vars: Mapping[str, Any] | None
) -> list[str]:
    """Template names the launcher uses whose value must not be written as text.

    A secret one, and one the package never declares when the run holds a value
    for it (collected for another server).
    """
    declared = dict(_argument_variables({"packages": [package]}))
    return sorted(
        name
        for name in _template_names(package)
        if (name in declared and _secret(declared[name]))
        or (name not in declared and (runtime_vars or {}).get(name))
    )


def _unset_required(package: Mapping[str, Any], runtime_vars: Mapping[str, Any]) -> list[str]:
    """Required variables a required argument uses that have no value or default."""
    from .mcp_required_marker import registry_field_is_required, registry_required_marker

    names: set[str] = set()
    for key in _ARGUMENT_KEYS:
        for argument in package.get(key) or ():
            if not isinstance(argument, Mapping):
                continue
            marker = registry_required_marker(argument)
            variables = argument.get("variables")
            if marker is False or not isinstance(variables, Mapping):
                continue
            for name, data in variables.items():
                if (
                    isinstance(name, str)
                    and isinstance(data, Mapping)
                    and not runtime_vars.get(name)
                    and not data.get("value", data.get("default"))
                    and registry_field_is_required(data)
                ):
                    names.add(name)
    return sorted(names)


def referenced_runtime_vars(
    adapter: Any, server_info: Any, runtime_vars: Mapping[str, Any] | None
) -> Mapping[str, Any] | None:
    """The runtime values one server's render may substitute.

    Values are collected once per run for every server, so at every scope only the
    variables the rendered package declares are passed on: another server's value
    never fills a template (one authored in ``apm.yml``, or a remote, declares
    none), and an undeclared template stays unresolved. At project scope a secret
    variable (or one read from the environment), an undeclared template and an
    unset required variable are given the harness reference instead, so no argument
    processor writes a value; a harness that expands no reference refuses the server
    (:func:`_refusal`). A server's own declared values otherwise render as before.
    """
    if not isinstance(server_info, Mapping):
        return runtime_vars
    package = _selected_package(adapter, server_info)
    declared = dict(_argument_variables({"packages": [package]})) if package else {}
    values = {name: value for name, value in (runtime_vars or {}).items() if name in declared}
    if (
        package is not None
        and _references_project_arguments(adapter)
        and adapter._supports_runtime_env_substitution
    ):
        reference = adapter._format_runtime_env_placeholder
        # A value that is secret, read from the environment, or another server's is
        # written as the reference; an empty one keeps the rendering it had.
        referenced = {
            name
            for name in _unreferenceable_arguments(package, runtime_vars)
            if (runtime_vars or {}).get(name)
        }
        referenced |= {
            name for name, value in values.items() if value and os.environ.get(name) == str(value)
        }
        values.update({name: reference(name) for name in referenced})
        # A required variable with no value is read by the harness when it starts,
        # except where an unset variable is written empty (#5938, req-mf-023).
        unset = (
            _unset_required(package, values)
            if runtime_vars is not None
            and not getattr(adapter, "writes_unset_variables_empty", False)
            else []
        )
        values.update({name: reference(name) for name in unset})
        if unset:
            _note_unset_arguments(adapter, server_info.get("name", ""), unset)
    return values if values or runtime_vars else runtime_vars


def project_argument_view(adapter: Any, server_info: Any) -> Any:
    """*server_info* with each argument variable read from the environment marked secret.

    Read by the refusal (and the probes it runs); formatters receive the declaration
    as published and the per-server runtime values (:func:`referenced_runtime_vars`).

    The registry collector fills an argument variable from the environment variable
    of the same name before any default or prompt. A project file, often committed,
    holds the harness's reference for such a value, never the value: at project scope
    the variable renders as a declared secret does (a reference, or the server is
    skipped where the harness has none). User scope, and rows that resolve values at
    install, are returned unchanged.
    """
    if (
        not isinstance(server_info, Mapping)
        or not _references_project_arguments(adapter)
        or not any(
            not _secret(metadata) and os.environ.get(name)
            for name, metadata in _argument_variables(server_info)
        )
    ):
        return server_info
    packages = [
        {
            **package,
            **{
                key: [_marked_argument(argument) for argument in package.get(key) or ()]
                for key in _ARGUMENT_KEYS
                if isinstance(package.get(key), list)
            },
        }
        if isinstance(package, Mapping)
        else package
        for package in server_info.get("packages") or ()
    ]
    return {**server_info, "packages": packages}


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)


@dataclass(frozen=True)
class UserScopeRemedy:
    """The user-scope step a skip notice prints; it installs the server as printed (#6673).

    *command* is shell-literal. *declare_in* names the user manifest when the
    declaration must be copied there first, because the command line cannot carry it.
    """

    command: str
    declare_in: str | None = None

    def text(self, variables: str = "") -> str:
        """``to install it at user scope, ... run:`` and the command on its own line."""
        steps = [f"set {variables} in the environment"] if variables else []
        if self.declare_in:
            steps.append(
                f"copy the server's declaration under dependencies.mcp into {self.declare_in}"
            )
        lead = f"{', '.join(steps)}, then " if steps else ""
        return f"to install it at user scope, {lead}run:\n    {self.command}"


# The declaration fields ``apm install --mcp`` carries as flags; any other field
# (package:, env:, args:, ...) survives only in a copied declaration.
_MCP_FLAGS = {"registry": "--registry", "transport": "--transport", "version": "--mcp-version"}
_TRANSPORTS = frozenset({"stdio", "http", "sse", "streamable-http"})


def _shell_literal(value: object) -> bool:
    return isinstance(value, str) and bool(value) and shlex.quote(value) == value


def user_scope_remedy(name: object, target: str, declaration: object = None) -> UserScopeRemedy:
    """The one owner of the user-scope remedy both skip notices print (#6673).

    A registry server whose name and declared flags are shell-literal installs with
    ``apm install -g --mcp`` (which also declares it in the user manifest); its
    ``registry:``, ``transport:`` and ``version:`` become flags. Any other server
    (``registry: false``, a setting no flag carries, or a value that is not a plain
    shell word) is declared in the user manifest first, then installed.
    """
    from .core import remediation
    from .core.scope import InstallScope, get_manifest_path
    from .registry.client import is_valid_mcp_server_name, redact_mcp_registry_url

    fields = declaration.to_dict() if hasattr(declaration, "to_dict") else declaration
    fields = dict(fields) if isinstance(fields, Mapping) else {}
    # architecture-authority-exempt: dependency-target-subset
    fields.pop("targets", None)  # the server's own subset; the remedy names its target
    target = _safe(target)
    flags = [f"--mcp {name}", f"--target {target}"]
    portable = (
        fields.pop("name", name) == name
        and is_valid_mcp_server_name(name)
        and _shell_literal(name)
        and _shell_literal(target)
    )
    for key, flag in _MCP_FLAGS.items():
        value = fields.pop(key, None)
        if value is None:
            continue
        portable = portable and _shell_literal(value)
        if key == "registry":
            portable = portable and redact_mcp_registry_url(str(value)) == value
        if key == "transport":
            portable = portable and value in _TRANSPORTS
        flags.append(f"{flag} {value}")
    if portable and not fields:
        entry = remediation.MCP_USER_SCOPE_INSTALL.bind(flags=" ".join(flags))
        return UserScopeRemedy(entry.command)
    manifest = _safe(get_manifest_path(InstallScope.USER).as_posix())
    entry = remediation.MCP_USER_SCOPE_DECLARED.bind(target=target, manifest=manifest)
    return UserScopeRemedy(entry.command, declare_in=manifest)


def no_reference_notice(adapter: Any, name: object, field: str, declaration: object = None) -> str:
    """The one line naming a server skipped because its value comes from the environment."""
    from .adapters.client._remote_shapes import harness_label
    from .utils.diagnostics import printable_ascii_text

    target = getattr(adapter, "target_name", "")
    server = printable_ascii_text(str(name))
    remedy = user_scope_remedy(name, target, declaration)
    return (
        f"Skipping MCP server '{server}' for {_safe(target)}: "
        f"its {field} value comes from the environment, and this project file cannot "
        "reference environment variables; nothing was written for it. Add it in "
        f"{harness_label(target)}'s own settings, or, {remedy.text()}"
    )


_MASK_PLACEHOLDER = "<value>"


def argument_variable_notice(
    adapter: Any, name: object, names: str, declaration: object = None
) -> str:
    """The one line naming a server skipped because an argument variable has no reference."""
    from .adapters.client._remote_shapes import harness_label
    from .utils.diagnostics import printable_ascii_text
    from .utils.paths import portable_relpath

    target = _safe(getattr(adapter, "target_name", ""))
    config = portable_relpath(Path(adapter.get_config_path()), adapter.project_root)
    server = printable_ascii_text(str(name))
    remedy = user_scope_remedy(name, target, declaration)
    return (
        f"Skipping MCP server '{server}' for {target}: its argument "
        f"variable {names} is secret or read from the environment, and {harness_label(target)} "
        f"expands no reference in a project file's args; nothing was written for it, and any "
        f"entry APM wrote for it in {_safe(config)} is removed. Declare the server in apm.yml "
        f"with 'registry: false' and the argument as a literal, or, {remedy.text(names)}"
    )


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


_INPUT_RE = re.compile(r"\$\{input:([^}]+)\}")


def strip_mcp_references(text: str) -> str:
    """*text* without the references the MCP layer resolves, as written.

    ``${NAME}``, ``${env:NAME}``, the legacy ``<NAME>`` and VS Code's ``${input:id}``
    go; a defaulted ``${NAME:-x}`` or ``${input:id:-x}`` stays, since it carries a
    literal fallback.
    """
    without_names = _SAME_NAME_RE.sub("", text or "")
    return _INPUT_RE.sub(
        lambda match: match.group(0) if ":-" in match.group(1) else "", without_names
    )


def _argument_and_env_values(server_info: Mapping[str, Any]) -> Iterator[tuple[str, Any]]:
    """``(field, value)`` for each declared launcher argument, env and header value."""
    for key, value in _declared_values(server_info):
        yield key.split(".", 1)[0].split("[", 1)[0], value
    for package in server_info.get("packages") or ():
        if not isinstance(package, Mapping):
            continue
        for key in (
            "runtime_arguments",
            "runtimeArguments",
            "package_arguments",
            "packageArguments",
        ):
            for argument in package.get(key) or ():
                if isinstance(argument, Mapping):
                    yield "args", argument.get("value", argument.get("default"))
        for key in ("environment_variables", "environmentVariables"):
            for variable in package.get(key) or ():
                if isinstance(variable, Mapping):
                    yield "env", variable.get("value", variable.get("default"))


def _input_refusal(adapter: Any, server_info: Mapping[str, Any]) -> str | None:
    """No install target prompts for ``${input:...}`` in args or env: such a server is
    skipped (#5881). A header keeps its existing warning."""
    if adapter_env_reference(adapter).prompts_for_inputs:
        return None
    for field, value in _argument_and_env_values(server_info):
        if field not in ("args", "env"):
            continue
        found = _INPUT_RE.search(value) if isinstance(value, str) else None
        if found:
            verb = "use" if field == "args" else "uses"
            target = _safe(getattr(adapter, "target_name", ""))
            return f"its {field} {verb} ${{input:{_safe(found.group(1))}}}, which APM cannot resolve for {target}"
    return None


def _refusal(
    adapter: Any, server_info: Any, runtime_vars: Mapping[str, Any] | None = None
) -> tuple[str, bool] | None:
    if not isinstance(server_info, Mapping):
        return None
    server_info = project_argument_view(adapter, server_info)
    row = adapter_env_reference(adapter)
    exec_refusal = _exec_refusal(row, server_info)
    if exec_refusal is not None:
        return exec_refusal
    input_refusal = _input_refusal(adapter, server_info)
    if input_refusal is not None:
        return input_refusal, False
    if row.skips_argument_references and any(
        key.startswith("args[") and _environment_references(value)
        for key, value in _declared_values(server_info)
    ):
        return _NO_REFERENCE_REASON.format(field="args"), False
    # Marked secret above when read from the environment: no spelling the harness
    # can hold in this file's args.
    selected = _selected_package(adapter, server_info) if row.refuses_argument_variables else None
    secrets = _unreferenceable_arguments(selected, runtime_vars) if selected is not None else []
    if selected is not None and runtime_vars is not None:
        secrets = sorted({*secrets, *_unset_required(selected, runtime_vars)})
    if secrets and not _is_user_scope(adapter):
        return _ARGUMENT_REASON.format(names=_safe(", ".join(secrets))), False
    reason = None
    if row.kind is EnvKind.FORWARD_BY_NAME:
        reason = _forward_refusal(adapter, server_info)
    elif row.kind is EnvKind.NO_REFERENCES and not adapter.__dict__.get(_NO_REFERENCES_PROBE):
        field = _environment_sourced_field(adapter, server_info)
        if field is not None:
            return _NO_REFERENCE_REASON.format(field=field), False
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
    declaration: object = None,
) -> bool:
    """Warn once and return True when *adapter* must not write this server.

    A refusal that holds for every target is named once, without a target. With the
    run's collected *runtime_vars*, a required argument variable left unset counts.
    *declaration* is the server's dependency, which the printed remedy keeps.
    """
    refusal = _refusal(adapter, server_info, runtime_vars)
    if refusal is None:
        return False
    reason, every_target = refusal
    no_reference = _NO_REFERENCE_RE.fullmatch(reason)
    argument = _ARGUMENT_RE.fullmatch(reason)
    if not getattr(adapter, "_comparison_render_depth", 0) and argument:
        name = server_info.get("name", "")
        _warn_once(argument_variable_notice(adapter, name, argument.group(1), declaration), warn)
    elif not getattr(adapter, "_comparison_render_depth", 0) and no_reference:
        name = server_info.get("name", "")
        _warn_once(no_reference_notice(adapter, name, no_reference.group(1), declaration), warn)
    elif not getattr(adapter, "_comparison_render_depth", 0):
        where = "" if every_target else f" for {_safe(getattr(adapter, 'target_name', ''))}"
        found = _INPUT_RE.search(reason)
        hint = (
            f" Use an environment variable reference such as "
            f"${{{re.sub(r'[^A-Za-z0-9]', '_', found.group(1)).upper()}}} instead."
            if found
            else ""
        )
        _warn_once(
            f"Skipping MCP server '{_safe(server_info.get('name', ''))}'{where}: {reason}; "
            f"nothing written for it.{hint}",
            warn,
        )
    return True


_ARGUMENT_REFERENCE_RE = re.compile(
    r"\$\{(?:env:)?[A-Za-z_][A-Za-z0-9_]*\}|\{env:[A-Za-z_]\w*\}|<[A-Z_][A-Z0-9_]*>"
)
_REFERENCE_SPELLING = re.compile(r"^\$?\{(?:env:)?|\}$|^<|>$")


def render_guarded(adapter: Any, formatter: Callable[..., Any], args: tuple, kwargs: dict) -> Any:
    """Render one server for *adapter* through the env-reference owner (#5881).

    The adapter wrapper has already skipped a server the row refuses. An argument
    reference with no value refuses the write naming the server and the variable;
    on a row that writes argument references unchanged, one warning names them. A
    comparison render, which writes nothing, reports nothing.
    """
    server_info = args[0] if args else kwargs.get("server_info")
    if len(args) > 2:
        args = (*args[:2], referenced_runtime_vars(adapter, server_info, args[2]), *args[3:])
    elif "runtime_vars" in kwargs:
        runtime_vars = referenced_runtime_vars(adapter, server_info, kwargs["runtime_vars"])
        kwargs = {**kwargs, "runtime_vars": runtime_vars}
    comparing = bool(getattr(adapter, "_comparison_render_depth", 0))
    name = _safe(server_info.get("name", "")) if isinstance(server_info, Mapping) else ""
    target = _safe(getattr(adapter, "target_name", ""))
    try:
        rendered = formatter(adapter, *args, **kwargs)
    except UnresolvedArgumentReference as error:
        if not comparing:
            _report_unresolved(name, target, error, user_scope=_is_user_scope(adapter))
        raise
    entry = rendered[0] if isinstance(rendered, tuple) and rendered else rendered
    if (
        not comparing
        and isinstance(entry, Mapping)
        and adapter_env_reference(adapter).warns_unexpanded_arguments
    ):
        found = []
        for argument in entry.get("args") or ():
            for match in _ARGUMENT_REFERENCE_RE.findall(
                argument if isinstance(argument, str) else ""
            ):
                if (
                    match not in found
                    and _REFERENCE_SPELLING.sub("", match) not in _APM_PLACEHOLDERS
                ):
                    found.append(match)
        if found:
            _warn_once(
                f"MCP server '{name}' for {target}: args reference {', '.join(found)}, which APM "
                f"writes unchanged; {target} may not expand references in args. If the server can "
                "read it from the environment, move it to the server's env."
            )
    return rendered


def _is_user_scope(adapter: Any) -> bool:
    scope_of = getattr(adapter, "_is_user_scope", None)
    return scope_of() if callable(scope_of) else bool(getattr(adapter, "user_scope", False))


def _report_unresolved(
    name: str, target: str, error: UnresolvedArgumentReference, *, user_scope: bool
) -> None:
    from .core.command_logger import library_logger
    from .core.remediation import MCP_ENV_VARS_UNRESOLVED

    names = _safe(error.names)
    if error.host_environment:
        reason = (
            f"which is not set, and {target} expands no references in args. "
            + (
                MCP_ENV_VARS_UNRESOLVED.with_command("apm install -g")
                if user_scope
                else MCP_ENV_VARS_UNRESOLVED
            )
            .bind(names=names)
            .sentence()
        )
    else:
        reason = (
            "which the server does not declare with a value; APM reads no undeclared "
            "variable into the args of a harness that expands no references."
        )
    message = f"Cannot write MCP server '{name}' for {target}: its args reference {names}, {reason}"
    if message not in _WARNED:
        _WARNED.add(message)
        library_logger().error(message, symbol="error")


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
