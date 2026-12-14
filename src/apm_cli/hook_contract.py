"""Canonical vendor-neutral hook source grammar and executable intent."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

HOOK_COMMAND_KEYS: tuple[str, ...] = (
    "command",
    "bash",
    "powershell",
    "windows",
    "linux",
    "osx",
)


class HookContractError(ValueError):
    """Raised when a hook source document does not match the neutral grammar."""


def _freeze(value: Any) -> Any:
    """Recursively snapshot portable metadata."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item) for item in value)
    if isinstance(value, set):
        return frozenset(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    """Recursively copy frozen metadata into independent JSON-compatible values."""
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(item) for item in value]
    return value


@dataclass(frozen=True)
class HookHandler:
    """One portable command handler."""

    command: str | None
    platform: str = "all"
    timeout_seconds: float | None = None
    provenance: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", _freeze(self.metadata))


@dataclass(frozen=True)
class HookBinding:
    """Handlers bound to one event and optional matcher."""

    event: str
    handlers: tuple[HookHandler, ...]
    matcher: str | None = None
    provenance: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", _freeze(self.metadata))


@dataclass(frozen=True)
class HookDocument:
    """Portable hook bindings translated only by native edge adapters."""

    bindings: tuple[HookBinding, ...]


@dataclass(frozen=True)
class HookCommandDeclaration:
    """One command field located in a validated hook source document."""

    event: str
    key: str
    command: str
    json_pointer: str


@dataclass(frozen=True)
class HookSourceDocument:
    """Validated hook source shape and its executable declarations."""

    commands: tuple[HookCommandDeclaration, ...]


@dataclass(frozen=True)
class HookHandlerDeclaration:
    """One handler in the canonical flat or nested hook grammar."""

    event: str
    value: Mapping[str, Any]
    json_pointer: str


def hook_handlers(document: object) -> tuple[HookHandlerDeclaration, ...]:
    """Validate the source grammar and expose handlers without executing them."""
    return _walk_hook_handlers(document, strict=True)


def parse_hook_source(document: object) -> HookSourceDocument:
    """Validate wrapped or naked hook event maps and locate command fields."""
    return HookSourceDocument(commands=_walk_hook_commands(document, strict=True))


def walk_hook_commands(document: object) -> tuple[HookCommandDeclaration, ...]:
    """Locate valid commands while tolerating unrelated malformed legacy entries."""
    return _walk_hook_commands(document, strict=False)


def _walk_hook_commands(
    document: object,
    *,
    strict: bool,
) -> tuple[HookCommandDeclaration, ...]:
    """Walk one hook source through the canonical strict or tolerant grammar."""
    return tuple(
        command
        for handler in _walk_hook_handlers(document, strict=strict)
        for command in _command_declarations(
            handler.event, dict(handler.value), handler.json_pointer, strict=strict
        )
    )


def _walk_hook_handlers(
    document: object,
    *,
    strict: bool,
) -> tuple[HookHandlerDeclaration, ...]:
    """Locate handlers once for executable intent and native content readers."""
    if not isinstance(document, dict):
        if strict:
            raise HookContractError("document must be a JSON object")
        return ()
    if "hooks" in document:
        hooks = document["hooks"]
        pointer_prefix = "/hooks"
    elif all(isinstance(value, list) for value in document.values()):
        hooks = document
        pointer_prefix = ""
    else:
        if strict:
            raise HookContractError("document must be a wrapped or naked hook event mapping")
        return ()
    if not isinstance(hooks, dict):
        if strict:
            raise HookContractError("hooks must be a JSON object")
        return ()

    handlers: list[HookHandlerDeclaration] = []
    for event, entries in hooks.items():
        if not isinstance(event, str) or not isinstance(entries, list):
            if strict:
                raise HookContractError("every hook event must have a string name and array value")
            continue
        escaped_event = _escape_json_pointer(event)
        event_pointer = f"{pointer_prefix}/{escaped_event}"
        for entry_index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                if strict:
                    raise HookContractError(f"hook event {event!r} entries must be objects")
                continue
            entry_pointer = f"{event_pointer}/{entry_index}"
            handlers.append(HookHandlerDeclaration(event, entry, entry_pointer))
            nested = entry.get("hooks")
            if nested is None:
                continue
            if not isinstance(nested, list):
                if strict:
                    raise HookContractError(
                        f"hook event {event!r} nested handlers must be an array"
                    )
                continue
            for handler_index, handler in enumerate(nested):
                if not isinstance(handler, dict):
                    if strict:
                        raise HookContractError(
                            f"hook event {event!r} nested handlers must be objects"
                        )
                    continue
                handlers.append(
                    HookHandlerDeclaration(event, handler, f"{entry_pointer}/hooks/{handler_index}")
                )
    return tuple(handlers)


def _command_declarations(
    event: str,
    candidate: dict[str, Any],
    pointer: str,
    *,
    strict: bool,
) -> list[HookCommandDeclaration]:
    """Validate and return command fields from one hook handler object."""
    declarations: list[HookCommandDeclaration] = []
    for key in HOOK_COMMAND_KEYS:
        if key not in candidate:
            continue
        command = candidate[key]
        if not isinstance(command, str):
            if strict:
                raise HookContractError(f"hook event {event!r} {key} command must be a string")
            continue
        declarations.append(
            HookCommandDeclaration(
                event=event,
                key=key,
                command=command,
                json_pointer=f"{pointer}/{_escape_json_pointer(key)}",
            )
        )
    return declarations


def _handler_to_ir(raw: dict[str, Any], inherited_source: str | None) -> HookHandler:
    """Translate one accepted source handler into portable intent."""
    data = dict(raw)
    command = data.pop("command", None)
    platform = "all"
    if command is None:
        for key, candidate_platform in (
            ("bash", "posix"),
            ("powershell", "windows"),
            ("windows", "windows"),
        ):
            if key in data:
                command = data.pop(key)
                platform = candidate_platform
                break
    timeout_seconds = data.pop("timeoutSec", None)
    if timeout_seconds is None and "timeout" in data:
        timeout_seconds = data.pop("timeout")
    provenance = data.pop("_apm_source", None) or inherited_source
    return HookHandler(
        command=command,
        platform=platform,
        timeout_seconds=timeout_seconds,
        provenance=provenance,
        metadata=data,
    )


def _entries_to_ir(entries: list, event: str = "") -> HookDocument:
    """Translate accepted source entries into neutral bindings."""
    bindings: list[HookBinding] = []
    for entry in entries:
        if not isinstance(entry, dict):
            bindings.append(
                HookBinding(
                    event=event,
                    handlers=(),
                    metadata={"raw_entry": entry},
                )
            )
            continue
        data = dict(entry)
        nested = data.pop("hooks", None)
        matcher = data.pop("matcher", None)
        provenance = data.pop("_apm_source", None)
        if isinstance(nested, list):
            handlers = tuple(
                _handler_to_ir(handler, provenance)
                for handler in nested
                if isinstance(handler, dict)
            )
            bindings.append(
                HookBinding(
                    event=event,
                    handlers=handlers,
                    matcher=matcher,
                    provenance=provenance,
                    metadata=data,
                )
            )
            continue
        bindings.append(
            HookBinding(
                event=event,
                handlers=(_handler_to_ir(data, provenance),),
                matcher=matcher,
                provenance=provenance,
            )
        )
    return HookDocument(bindings=tuple(bindings))


def _escape_json_pointer(value: str) -> str:
    """Escape one RFC 6901 JSON pointer segment."""
    return value.replace("~", "~0").replace("/", "~1")


def display_hook_command(text: str) -> str:
    """How APM prints a hook command: the one display owner (#5990).

    One line, shaped by the shared redaction owner
    (``utils/credential_rendering.shape_command_line``: its structure, every
    value masked), then printable ASCII. Every printed hook
    command goes through here.
    """
    from apm_cli.utils.credential_rendering import (
        COMMAND_DISPLAY_CAP,
        redact_embedded_urls,
        redact_secrets,
        shape_command_line,
    )
    from apm_cli.utils.diagnostics import printable_ascii_text

    # Only a bounded prefix is ever read; a cut command still reads as cut.
    bound = 2 * COMMAND_DISPLAY_CAP
    line = " ".join(text[:bound].split())
    if len(text) > bound:
        line = line.ljust(COMMAND_DISPLAY_CAP + 1)
    # Shaped first: its bounded, linear pass is all the later steps ever read.
    shaped = shape_command_line(line)
    return printable_ascii_text(redact_secrets(redact_embedded_urls(shaped, drop_query=True)))


def display_script_command(text: str) -> str:
    """How ``apm run --list`` prints an apm.yml script: its own text (#6100).

    The script listing only: recognized credentials and URL userinfo
    redacted over the whole text, then one line, then control characters as
    visible ``\\xNN`` escapes within the same display cap as
    :func:`display_hook_command`. No shape masking:
    previews, run panels, hooks and MCP print through
    :func:`display_hook_command`.
    """
    from apm_cli.utils.credential_rendering import (
        COMMAND_DISPLAY_CAP,
        COMMAND_TRUNCATED,
        redact_embedded_urls,
        redact_secrets,
    )
    from apm_cli.utils.diagnostics import terminal_safe_text

    # The whole text is redacted before any cut, so a cut (or the shrinkage
    # of earlier redactions) can never expose part of a credential.
    redacted = redact_secrets(redact_embedded_urls(text, drop_query=True))
    # One display line, as display_hook_command prints; the file holds the text.
    line = " ".join(redacted.split())
    # Capped on the escaped text, one escape at a time: the cap holds after
    # escaping and never splits an escape.
    shown: list[str] = []
    size = 0
    for char in line:
        piece = terminal_safe_text(char)
        if size + len(piece) > COMMAND_DISPLAY_CAP:
            return f"{''.join(shown)} {COMMAND_TRUNCATED}"
        shown.append(piece)
        size += len(piece)
    return "".join(shown)


# Mappings whose values APM never prints as written, and a value that is only a
# reference to one held elsewhere (shown as written).
_MASKED_MAPPINGS = frozenset({"env", "environment", "headers", "header"})
_PURE_REFERENCE_RE = re.compile(
    r"^(?:\$\{\{\s*[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_-]*)*\s*\}\}"
    r"|\$\{env:[A-Za-z_][A-Za-z0-9_]*\}|\$\{[A-Za-z_][A-Za-z0-9_]*\}"
    r"|\$[A-Za-z_][A-Za-z0-9_]*)$"
)


def display_hook_document(document: object) -> str:
    """A hook document as APM prints it (``--verbose``): a display-only JSON copy.

    Every string goes through :func:`display_hook_command`, and each value of an
    ``env`` or ``headers`` mapping is masked unless it only references another
    value. The document written to disk is never changed.
    """
    import json

    from apm_cli.utils.credential_rendering import REDACTED

    def shown(value: object, masked: bool = False) -> object:
        if isinstance(value, Mapping):
            return {
                key: shown(item, masked or str(key).lower() in _MASKED_MAPPINGS)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            if not masked and value and all(isinstance(item, str) for item in value):
                return argument_words(value)
            return [shown(item, masked) for item in value]
        if not isinstance(value, str):
            return REDACTED if masked and value is not None else value
        if masked:  # a pure reference names another value; it is shown as written
            return value.strip() if _PURE_REFERENCE_RE.match(value.strip()) else REDACTED
        return display_hook_command(value)

    def argument_words(words: list | tuple) -> list[str]:
        # An argument list: each element judged whole in its flag's context, never
        # re-lexed, and no element is a program word (#5990).
        from apm_cli.utils.credential_rendering import redact_secrets, shape_argv
        from apm_cli.utils.diagnostics import printable_ascii_text

        line = printable_ascii_text(redact_secrets(shape_argv(words, program=False)))
        split = line.split(" ")
        whole = len(split) == len(words) and not any(" " in w or not w for w in words)
        return split if whole else [line]

    if isinstance(document, str):
        try:
            document = json.loads(document)
        except ValueError:
            return display_hook_command(document)
    return json.dumps(shown(document), indent=2, sort_keys=True)


def summarize_hook_command(entry: dict) -> str:
    """Return a human-readable summary for a single hook command entry."""
    command = ""
    for key in HOOK_COMMAND_KEYS:
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            command = value.strip()
            break
    if not command:
        return "runs hook command"
    # The whole command's outline (one line), so `curl ... | sh` keeps both ends.
    return f"runs {display_hook_command(command)}"
