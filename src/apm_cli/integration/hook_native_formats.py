"""Native hook schema adapters around the vendor-neutral hook IR."""

from __future__ import annotations

import copy
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from apm_cli.hook_contract import (
    HOOK_COMMAND_KEYS,
    HookContractError,
    HookDocument,
    HookHandler,
    _entries_to_ir,
    _handler_to_ir,
    _thaw,
    hook_handlers,
)
from apm_cli.utils.diagnostics import printable_ascii_text

_ANTIGRAVITY_NESTED_EVENTS: frozenset[str] = frozenset({"PreToolUse", "PostToolUse"})

# https://antigravity.google/docs/hooks ("Supported tools"): matcher targets.
# Its Matcher note (checked 2026-12-10): "Hook matchers compare against the
# active tool name verbatim (read_file, write_file, edit_file) and do not
# rewrite retired legacy names (view_file, write_to_file, replace_file_content)."
# The retired names are never admitted or written (#5922).
ANTIGRAVITY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "multi_replace_file_content",
        "list_dir",
        "find_by_name",
        "grep_search",
        "search_web",
        "read_url_content",
        "run_command",
        "manage_task",
        "schedule",
        "list_permissions",
        "ask_permission",
        "invoke_subagent",
        "define_subagent",
        "send_message",
        "manage_subagents",
        "ask_question",
        "generate_image",
    }
)

# Claude tool names mapped by APM to tools whose semantics the same doc documents.
_ANTIGRAVITY_CLAUDE_TOOLS: dict[str, tuple[str, ...]] = {
    "Bash": ("run_command",),
    "Read": ("read_file",),
    "Write": ("write_file",),
    "Edit": ("edit_file",),
    "MultiEdit": ("edit_file",),
    "LS": ("list_dir",),
    "Grep": ("grep_search",),
    "WebFetch": ("read_url_content",),
    "WebSearch": ("search_web",),
    "Task": ("invoke_subagent",),
}


# Regex matchers the hooks doc itself shows as valid ("Match any tool starting with browser_").
_ANTIGRAVITY_DOCUMENTED_PATTERNS: frozenset[str] = frozenset({"browser_.*"})

ANTIGRAVITY_TARGETS_DOC = (
    "https://microsoft.github.io/apm/reference/targets-matrix/#antigravity-hooks"
)


def _antigravity_matcher(matcher: object) -> str | None:
    """Translate tool-name alternatives to Antigravity names (#5551).

    Raises HookContractError for a matcher with no documented Antigravity
    equivalent; the renderer skips that one entry (R63), never the install.
    """
    if matcher is not None and not isinstance(matcher, str):
        raise HookContractError("Antigravity matcher must be a string")
    if matcher in (None, "", "*", ".*"):
        return matcher
    names: list[str] = []
    for name in matcher.split("|"):
        if name in ANTIGRAVITY_TOOL_NAMES or name in _ANTIGRAVITY_DOCUMENTED_PATTERNS:
            names.append(name)
        elif name in _ANTIGRAVITY_CLAUDE_TOOLS:
            names.extend(_ANTIGRAVITY_CLAUDE_TOOLS[name])
        else:
            raise HookContractError(f"no documented Antigravity tool for {name!r}")
    return "|".join(dict.fromkeys(names))


def antigravity_refuses_every_entry(documents: list[object], event_map: dict[str, str]) -> bool:
    """True when the hook documents hold entries and Antigravity renders none of them (R63).

    This is the refusal fact a caller may act on; an entry skipped for any other
    reason (a user-owned file, a collision) never makes this True.
    """
    seen = False
    for document in documents:
        hooks = document.get("hooks") if isinstance(document, dict) else None
        kept, _ = representable_hooks(document, "antigravity", event_map)
        for event, entries in (hooks or {}).items() if isinstance(hooks, dict) else ():
            if not isinstance(entries, list) or not entries:
                continue
            seen = True
            if _to_antigravity_hook_entries(kept.get(event, []), event_map.get(event, event)):
                return False
    return seen


def warn_skipped_antigravity_entry(
    package: str, hook_file: str, event: str, matcher: object
) -> None:
    """Announce one refused Antigravity hook entry; the install continues (R63)."""
    from apm_cli.utils.console import _rich_warning

    _rich_warning(
        f"Hook entry not supported by Antigravity: package '{printable_ascii_text(package)}' "
        f"({printable_ascii_text(hook_file)}) {printable_ascii_text(event)} matcher "
        f"{printable_ascii_text(str(matcher))!r} names no documented Antigravity tool, so "
        "this entry was not added to .agents/hooks.json. Other entries and targets are "
        f"unaffected. See {ANTIGRAVITY_TARGETS_DOC}",
        symbol="warning",
    )


# https://docs.devin.ai/cli/extensibility/hooks/lifecycle-hooks#tool-names-you-can-match
DEVIN_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "read",
        "write",
        "edit",
        "apply_patch",
        "notebook_read",
        "notebook_edit",
        "grep",
        "glob",
        "exec",
        "get_output",
        "write_to_process",
        "kill_shell",
        "webfetch",
        "ask_user_question",
        "todo_write",
        "exit_plan_mode",
        "skill",
        "run_subagent",
        "read_subagent",
        "request_scope",
        "mcp_list_servers",
        "mcp_list_tools",
        "mcp_call_tool",
        "mcp_read_resource",
    }
)

# Faithful Claude Code -> Devin tool matcher equivalents.
_DEVIN_CLAUDE_TOOLS: dict[str, tuple[str, ...]] = {
    "Bash": ("exec",),
    "Read": ("read",),
    "Write": ("write",),
    "Edit": ("edit",),
    "MultiEdit": ("edit",),
    "NotebookRead": ("notebook_read",),
    "NotebookEdit": ("notebook_edit",),
    "Grep": ("grep",),
    "Glob": ("glob",),
    "WebFetch": ("webfetch",),
    "AskUserQuestion": ("ask_user_question",),
    "TodoWrite": ("todo_write",),
    "ExitPlanMode": ("exit_plan_mode",),
    "Skill": ("skill",),
    "Task": ("run_subagent",),
    "Agent": ("run_subagent",),
}

_DEVIN_TOOL_EVENTS: frozenset[str] = frozenset({"PreToolUse", "PostToolUse", "PermissionRequest"})

DEVIN_HOOKS_DOC = "https://docs.devin.ai/cli/extensibility/hooks/lifecycle-hooks#using-the-matcher"


_DEVIN_BARE_TOOL_LIST_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\|[A-Za-z_][A-Za-z0-9_]*)*$")


def _devin_matcher(matcher: object) -> str | None:
    """Translate portable Claude tool names to Devin names while preserving native regexes.

    Only bare tool names or simple ``|``-alternations of bare tool names are
    translated or refused. Regexes containing grouping, anchors, character
    classes, escapes, or quantifiers (such as ``(?i:read|EXEC)`` or
    ``^mcp__github__.*``) are preserved verbatim.
    """
    if matcher is not None and not isinstance(matcher, str):
        raise HookContractError("Devin matcher must be a string")
    if matcher in (None, "", "*", ".*"):
        return matcher
    if not _DEVIN_BARE_TOOL_LIST_RE.fullmatch(matcher):
        return matcher
    parts = matcher.split("|")
    translated: list[str] = []
    for part in parts:
        if part in _DEVIN_CLAUDE_TOOLS:
            translated.extend(_DEVIN_CLAUDE_TOOLS[part])
        elif part in DEVIN_TOOL_NAMES or part.startswith("mcp__"):
            translated.append(part)
        else:
            raise HookContractError(f"no documented Devin tool for {part!r}")
    return "|".join(dict.fromkeys(translated))


def warn_skipped_devin_entry(package: str, hook_file: str, event: str, matcher: object) -> None:
    """Announce one refused Devin hook entry whose foreign tool matcher cannot be mapped."""
    from apm_cli.utils.console import _rich_warning

    _rich_warning(
        f"Hook entry not supported by Devin: package '{printable_ascii_text(package)}' "
        f"({printable_ascii_text(hook_file)}) {printable_ascii_text(event)} matcher "
        f"{printable_ascii_text(str(matcher))!r} names no documented Devin tool, so "
        "this entry was not added to .devin/config.json. Other entries and targets are "
        f"unaffected. See {DEVIN_HOOKS_DOC}",
        symbol="warning",
    )


# https://cursor.com/docs/hooks (native events, not case-derived aliases).
CURSOR_NATIVE_EVENTS = frozenset(
    {
        "sessionStart",
        "sessionEnd",
        "preToolUse",
        "postToolUse",
        "postToolUseFailure",
        "subagentStart",
        "subagentStop",
        "beforeShellExecution",
        "afterShellExecution",
        "beforeMCPExecution",
        "afterMCPExecution",
        "beforeReadFile",
        "afterFileEdit",
        "beforeSubmitPrompt",
        "preCompact",
        "stop",
        "afterAgentResponse",
        "afterAgentThought",
        "beforeTabFileRead",
        "afterTabFileEdit",
        "workspaceOpen",
    }
)

# https://cursor.com/docs/hooks - the only keys Cursor's loader recognizes.
CURSOR_CONFIG_TOP_LEVEL_KEYS = frozenset({"version", "hooks"})

# Node.js module types a hook bundle's package.json may declare.
NODE_MODULE_TYPES: tuple[str, ...] = ("commonjs", "module")


def node_module_type(value: object) -> str:
    """Return the Node module type *value* declares, defaulting to CommonJS."""
    return value if isinstance(value, str) and value in NODE_MODULE_TYPES else NODE_MODULE_TYPES[0]


def hook_module_type_metadata(module_type: str) -> dict[str, str]:
    """Return the package.json document that sets a hook bundle's Node module type."""
    return {"type": node_module_type(module_type)}


def is_hook_module_type_metadata(document: object) -> bool:
    """Return True when *document* holds only a Node module type, so defines no hooks."""
    return any(
        document == hook_module_type_metadata(module_type) for module_type in NODE_MODULE_TYPES
    )


# Matchers that select every tool or event, so a target without matchers can drop them.
MATCH_ALL_MATCHERS = (None, "", "*", ".*")


# Copilot's documented Claude tool names and the runtime tools each one stands
# for: https://docs.github.com/en/copilot/reference/hooks-reference, section
# "Claude-format matchers (PascalCase PreToolUse)". A Claude name maps to every
# runtime tool the table lists, so a guard is never narrowed (#6530).
COPILOT_TOOLS_FOR_CLAUDE: dict[str, tuple[str, ...]] = {
    "Bash": ("bash", "powershell"),
    "Read": ("view",),
    "Write": ("create",),
    "Edit": ("edit", "str_replace_editor", "apply_patch"),
    "Grep": ("grep", "rg"),
    "Glob": ("glob",),
    "WebFetch": ("web_fetch",),
    "WebSearch": ("web_search",),
    "AskUserQuestion": ("ask_user",),
    "TodoWrite": ("update_todo",),
    "Agent": ("task",),
    "Task": ("task",),
}
# Copilot events whose per-entry ``matcher`` is tested against ``toolName``.
_COPILOT_TOOL_EVENTS = frozenset({"pretooluse", "posttooluse", "permissionrequest"})
_PLAIN_TOOL_LIST = re.compile(r"[A-Za-z_]+(?:\|[A-Za-z_]+)*")


def copilot_tool_matcher(matcher: str, event: str) -> tuple[str | None, tuple[str, ...]]:
    """The Copilot ``matcher`` for a Claude tool-name *matcher* on *event* (#6530).

    The one Claude-to-Copilot tool-name mapping. Only a plain name or a ``|``
    list of plain names on ``preToolUse``, ``postToolUse`` or
    ``permissionRequest`` whose every name is in :data:`COPILOT_TOOLS_FOR_CLAUDE`
    translates, to the escaped runtime names joined by ``|``. Anything else
    returns ``(None, unknown names)`` and the group is skipped, never widened.
    """
    if event.lower() not in _COPILOT_TOOL_EVENTS or not isinstance(matcher, str):
        return None, ()
    if not _PLAIN_TOOL_LIST.fullmatch(matcher):
        return None, ()
    names = matcher.split("|")
    unknown = tuple(name for name in names if name not in COPILOT_TOOLS_FOR_CLAUDE)
    if unknown:
        return None, unknown
    tools = dict.fromkeys(tool for name in names for tool in COPILOT_TOOLS_FOR_CLAUDE[name])
    return "|".join(re.escape(tool) for tool in tools), ()


def _cursor_matcher(matcher: str | None, event: str, *, foreign: bool) -> str | None:
    """Translate only explicitly representable Claude tool-name alternatives."""
    if matcher is not None and not isinstance(matcher, str):
        raise HookContractError("Cursor matcher must be a string")
    if not foreign or matcher in MATCH_ALL_MATCHERS:
        return matcher
    if event not in {"preToolUse", "postToolUse"}:
        raise HookContractError("Claude event matcher has no verified Cursor equivalent")
    names = matcher.split("|")
    mapping = {
        "Bash": "Shell",
        "Read": "Read",
        "Edit": "Write",
        "Write": "Write",
        "Grep": "Grep",
        "Task": "Task",
        "WebFetch": "WebFetch",
        "WebSearch": "WebSearch",
    }
    if any(name not in mapping for name in names):
        if all(name.strip() in mapping for name in names):
            raise HookContractError(
                "Claude matcher alternatives contain whitespace; use literal alternatives "
                "such as 'Bash|Read' instead of 'Bash | Read'"
            )
        raise HookContractError(
            "Cursor cannot preserve this Claude matcher; regex, Glob and server-qualified "
            "MCP translations are not supported"
        )
    # Cursor combines file creation and editing under Write. Mapping either
    # Claude tool alone would broaden the original restriction.
    if set(names) & {"Edit", "Write"} and not {"Edit", "Write"} <= set(names):
        raise HookContractError("Cursor Write requires both Claude Edit and Write alternatives")
    return "|".join(dict.fromkeys(mapping[name] for name in names))


def _check_cursor_field_types(entry: dict[str, Any]) -> None:
    """Keep source and rendered field predicates identical across IR conversion."""
    if "matcher" in entry and not isinstance(entry["matcher"], str):
        raise HookContractError("Cursor matcher must be a string")
    for key in ("timeout", "timeoutSec"):
        if key in entry and (
            type(entry[key]) not in (int, float) or not math.isfinite(entry[key]) or entry[key] <= 0
        ):
            raise HookContractError("Cursor timeout must be a finite positive number of seconds")
    if "failClosed" in entry and type(entry["failClosed"]) is not bool:
        raise HookContractError("Cursor failClosed must be a boolean")


def _validate_cursor_handler(entry: dict[str, Any], event: str) -> None:
    """Validate native output; source-only checks live in _to_cursor_hook_entries."""
    allowed = {
        "type",
        "command",
        "prompt",
        "model",
        "timeout",
        "matcher",
        "loop_limit",
        "failClosed",
        "_apm_source",
    }
    if entry.keys() - allowed:
        raise HookContractError(
            f"unsupported Cursor handler fields {sorted(entry.keys() - allowed)!r}; "
            "no fields were discarded"
        )
    _check_cursor_field_types(entry)
    if "_apm_source" in entry and not isinstance(entry["_apm_source"], str):
        raise HookContractError("invalid Cursor hook ownership metadata")
    kind = entry.get("type", "command")
    if not isinstance(kind, str) or kind not in {"command", "prompt"}:
        raise HookContractError("Cursor supports only command and prompt handlers")
    content_key = "prompt" if kind == "prompt" else "command"
    incompatible = {"command"} if kind == "prompt" else {"prompt", "model"}
    if incompatible & entry.keys() or not isinstance(entry.get(content_key), str):
        raise HookContractError(f"Cursor {kind} handler requires a string {content_key}")
    if "model" in entry and not isinstance(entry["model"], str):
        raise HookContractError("Cursor prompt model must be a string")
    if "loop_limit" in entry:
        limit = entry["loop_limit"]
        if event not in {"stop", "subagentStop"} or (
            limit is not None and (type(limit) is not int or limit < 0)
        ):
            raise HookContractError(
                "Cursor loop_limit requires stop/subagentStop and integer or null"
            )


def _to_cursor_hook_entries(
    entries: list, event_name: str, *, foreign: bool = False
) -> list[dict[str, Any]]:
    """Render the neutral IR as strict native Cursor flat handlers.

    Claude import mappings are documented at
    https://cursor.com/docs/reference/third-party-hooks. The bounded adapter
    rejects mappings that lose restrictions instead of imitating lossy import.
    Check source-only restrictions before IR normalization loses them, then
    validate rendered output through _validate_cursor_handler.
    """
    if event_name not in CURSOR_NATIVE_EVENTS:
        raise HookContractError(f"unsupported Cursor event {event_name!r}")
    for declaration in hook_handlers({"hooks": {event_name: entries}}):
        raw = declaration.value
        _check_cursor_field_types(raw)
        if "timeout" in raw and "timeoutSec" in raw:
            raise HookContractError("Cursor handler must declare only one timeout")
        if (
            foreign
            and "/hooks/" in declaration.json_pointer.removeprefix("/hooks/")
            and "matcher" in raw
        ):
            raise HookContractError(
                "Claude handler-level matcher has no verified Cursor equivalent"
            )
    result: list[dict[str, Any]] = []
    for binding in _entries_to_ir(entries, event_name).bindings:
        if binding.metadata:
            raise HookContractError(
                f"unsupported Cursor matcher-group fields {sorted(binding.metadata)!r}"
            )
        matcher = _cursor_matcher(binding.matcher, event_name, foreign=foreign)
        for handler in binding.handlers:
            if handler.platform != "all":
                raise HookContractError(
                    "Cursor cannot preserve platform-specific command restrictions"
                )
            rendered = _handler_from_ir(handler, timeout_milliseconds=False)
            if matcher is not None:
                if "matcher" in rendered:
                    raise HookContractError("Cursor cannot combine nested and outer matchers")
                rendered["matcher"] = matcher
            if foreign and event_name in {"stop", "subagentStop"}:
                rendered.setdefault("loop_limit", None)
            _validate_cursor_handler(rendered, event_name)
            result.append(rendered)
    return result


def validate_cursor_config(document: object) -> None:
    """Reject a native file that Cursor would not load, without repairing user data."""
    if not isinstance(document, dict) or not isinstance(document.get("hooks"), dict):
        raise HookContractError("Cursor config requires a hooks object")
    unknown_keys = document.keys() - CURSOR_CONFIG_TOP_LEVEL_KEYS
    if unknown_keys:
        raise HookContractError(
            f"Cursor config has unsupported top-level keys {sorted(unknown_keys)!r}"
        )
    if type(document.get("version")) is not int or document["version"] != 1:
        raise HookContractError("Cursor config requires version 1")
    for event, entries in document["hooks"].items():
        if event not in CURSOR_NATIVE_EVENTS or not isinstance(entries, list):
            raise HookContractError(f"unsupported Cursor event {event!r} or non-array entries")
        for entry in entries:
            if not isinstance(entry, dict):
                raise HookContractError("Cursor native handlers must be objects")
            _validate_cursor_handler(entry, event)


# Copilot documents prompt handlers only on sessionStart; other events fail closed.
# Ref: https://docs.github.com/en/copilot/reference/hooks-reference#prompt-hooks
_EVENT_PROMPT_TYPES: dict[str, dict[str, tuple[str, ...]]] = {
    "github_hooks": {"sessionStart": ("prompt",)},
}


@dataclass(frozen=True)
class HookContentEntry:
    """Discovered native hook content, independent of ownership and safety."""

    pointer: str
    prompt: str | None = None
    error: str | None = None


def _inspect_handler(
    value: dict[str, Any],
    pointer: str,
    prompt_types: tuple[str, ...],
    command_keys: tuple[str, ...] = ("command",),
) -> HookContentEntry:
    """Classify one documented handler without inspecting command text."""
    kind = value.get("type", "command")
    if kind in prompt_types:
        prompt = value.get("prompt")
        if isinstance(prompt, str):
            return HookContentEntry(f"{pointer}/prompt", prompt=prompt)
        return HookContentEntry(pointer, error="prompt handler requires a string prompt")
    if kind == "command":
        commands = [value[key] for key in command_keys if key in value]
        if commands and all(isinstance(command, str) for command in commands):
            return HookContentEntry(pointer)
        return HookContentEntry(pointer, error="command handler requires string command fields")
    return HookContentEntry(pointer, error="unsupported native hook handler type")


def inspect_native_hooks(
    document: object,
    format_id: str,
    *,
    container: str = "hooks",
    prompt_types: tuple[str, ...] = (),
    named_containers: bool = False,
    shared: bool = False,
    nested_handlers: bool | None = None,
) -> tuple[HookContentEntry, ...]:
    """Read only documented native hook containers and prompt-bearing fields."""
    if not isinstance(document, dict):
        return (HookContentEntry("", error="hook document must be an object"),)
    if format_id == "kiro_hooks":
        if document.get("version") != "v1" or not isinstance(document.get("hooks"), list):
            return (HookContentEntry("", error="unsupported Kiro hook document"),)
        result = []
        for index, hook in enumerate(document["hooks"]):
            pointer = f"/hooks/{index}"
            if (
                not isinstance(hook, dict)
                or not isinstance(hook.get("trigger"), str)
                or not isinstance(hook.get("action"), dict)
            ):
                result.append(HookContentEntry(pointer, error="invalid Kiro hook action"))
            else:
                result.append(_inspect_handler(hook["action"], f"{pointer}/action", ("agent",)))
        return tuple(result)
    if format_id not in {
        "github_hooks",
        "claude_hooks",
        "cursor_hooks",
        "codex_hooks",
        "devin_hooks",
        "gemini_hooks",
        "antigravity_hooks",
        "windsurf_hooks",
    }:
        return (HookContentEntry("", error="unsupported native hook format"),)
    if format_id in {"github_hooks", "cursor_hooks"}:
        version = document.get("version", 1)
        if type(version) is not int or version != 1:
            return (HookContentEntry("", error="unsupported native hook version"),)
    if named_containers:
        containers = [
            (f"/{name.replace('~', '~0').replace('/', '~1')}", value)
            for name, value in document.items()
            if name != "version"
        ]
    elif container in document:
        containers = [(f"/{container}", document[container])]
    elif shared:
        return ()
    else:
        return (HookContentEntry("", error="missing native hook container"),)
    event_prompt_types = _EVENT_PROMPT_TYPES.get(format_id, {})
    result: list[HookContentEntry] = []
    for prefix, events in containers:
        try:
            handlers = hook_handlers({"hooks": events})
        except HookContractError as exc:
            # Shape errors can include user-controlled event names. The diagnostic
            # identifies the container instead of echoing its contents.
            result.append(
                HookContentEntry(prefix, error=f"invalid hook container ({type(exc).__name__})")
            )
            continue
        for handler in handlers:
            nested = (
                handler.event in _ANTIGRAVITY_NESTED_EVENTS if named_containers else nested_handlers
            )
            is_child = "/hooks/" in handler.json_pointer.removeprefix("/hooks/")
            if not is_child and nested is True and not isinstance(handler.value.get("hooks"), list):
                result.append(
                    HookContentEntry(
                        prefix + handler.json_pointer.removeprefix("/hooks"),
                        error="native hook event requires nested handlers",
                    )
                )
                continue
            if not is_child and nested is False and "hooks" in handler.value:
                result.append(
                    HookContentEntry(
                        prefix + handler.json_pointer.removeprefix("/hooks"),
                        error="native hook event requires flat handlers",
                    )
                )
                continue
            if is_child and nested is False:
                continue
            if is_child and "hooks" in handler.value:
                result.append(
                    HookContentEntry(
                        prefix + handler.json_pointer.removeprefix("/hooks"),
                        error="unsupported additional hook nesting",
                    )
                )
                continue
            if isinstance(handler.value.get("hooks"), list):
                continue
            pointer = prefix + handler.json_pointer.removeprefix("/hooks")
            event_types = () if is_child else event_prompt_types.get(handler.event, ())
            result.append(
                _inspect_handler(
                    dict(handler.value),
                    pointer,
                    prompt_types + event_types,
                    HOOK_COMMAND_KEYS if format_id == "github_hooks" else ("command",),
                )
            )
    return tuple(result)


def _handler_from_ir(handler: HookHandler, *, timeout_milliseconds: bool) -> dict[str, Any]:
    """Render a portable handler into one native command object."""
    result = _thaw(handler.metadata)
    if handler.command is not None:
        result["command"] = handler.command
    if handler.timeout_seconds is not None:
        result["timeout"] = (
            handler.timeout_seconds * 1000 if timeout_milliseconds else handler.timeout_seconds
        )
    if handler.provenance:
        result["_apm_source"] = handler.provenance
    return result


def _render_nested_document(
    document: HookDocument,
    *,
    timeout_milliseconds: bool,
    default_matcher: str | None = None,
) -> list:
    """Render neutral bindings into a matcher plus nested-handlers schema."""
    result: list = []
    for binding in document.bindings:
        if "raw_entry" in binding.metadata:
            result.append(_thaw(binding.metadata["raw_entry"]))
            continue
        outer = _thaw(binding.metadata)
        if binding.matcher is not None or default_matcher is not None:
            outer["matcher"] = binding.matcher or default_matcher
        outer["hooks"] = [
            _handler_from_ir(handler, timeout_milliseconds=timeout_milliseconds)
            for handler in binding.handlers
        ]
        provenance = binding.provenance or next(
            (handler.provenance for handler in binding.handlers if handler.provenance is not None),
            None,
        )
        if provenance:
            outer["_apm_source"] = provenance
            for handler in outer["hooks"]:
                handler.pop("_apm_source", None)
        result.append(outer)
    return result


def _copilot_keys_to_gemini(hook: dict) -> None:
    """Compatibility edge helper backed by the neutral handler model."""
    rendered = _handler_from_ir(
        _handler_to_ir(hook, None),
        timeout_milliseconds=True,
    )
    hook.clear()
    hook.update(rendered)


def _to_gemini_hook_entries(entries: list) -> list:
    """Render portable bindings in Gemini's nested millisecond schema."""
    return _render_nested_document(
        _entries_to_ir(entries),
        timeout_milliseconds=True,
    )


def _legacy_hook_entries(entries: list, target: str, event: str = "") -> list:
    """Render old native shapes for ownership matching, never for deployment."""
    if target == "antigravity" and event in _ANTIGRAVITY_NESTED_EVENTS:
        # v0.39.2 nested the entries with their untranslated Claude matchers (#5551).
        return _render_nested_document(
            _entries_to_ir(entries, event), timeout_milliseconds=False, default_matcher="*"
        )
    if target == "claude":
        return _to_claude_hook_entries(entries, default_handler_type=False)
    if target == "codex":
        # Codex installs wrote the original flat entries before native nesting,
        # then nested them without typing untyped flat command entries.
        return [*entries, *_to_codex_hook_entries(entries, default_handler_type=False)]
    return []


def _with_default_command_type(entry: object) -> object:
    """Supply the required ``type`` for an untyped flat command entry.

    Only flat entries that the neutral grammar reads as a command handler are
    defaulted; explicit types, nested groups, and non-command entries pass
    through unchanged.
    """
    if not isinstance(entry, dict) or "type" in entry or isinstance(entry.get("hooks"), list):
        return entry
    if not isinstance(_handler_to_ir(entry, None).command, str):
        return entry
    return {"type": "command", **entry}


def _to_claude_hook_entries(entries: list, *, default_handler_type: bool = True) -> list:
    """Render portable bindings in Claude's nested matcher schema.

    ``default_handler_type=False`` reproduces the output of installs before
    untyped flat command entries were typed, so owned entries they wrote can
    still be matched on reinstall.
    """
    if default_handler_type:
        entries = [_with_default_command_type(entry) for entry in entries]
    return _render_nested_document(
        _entries_to_ir(entries),
        timeout_milliseconds=False,
        default_matcher="*",
    )


def require_claude_native_events(
    hook_files: list[Path],
    parse_hook_json: Callable[[Path], dict | None],
    event_maps: dict[str, dict[str, str]],
    package_label: str = "",
) -> None:
    """Refuse Claude output whose events Claude Code rejects (#3226).

    Every documented Claude Code event is PascalCase, and Claude Code rejects
    unknown events. Copilot names with a documented Claude pair are renamed by
    the event map; any other lower-case name has no faithful Claude rendering,
    so fail before settings are replaced instead of writing an invalid event
    or silently dropping a protective hook.
    """
    claude_map = event_maps.get("claude", {})
    invalid: dict[str, set[str]] = {}
    for hook_file in hook_files:
        data = parse_hook_json(hook_file)
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if not isinstance(hooks, dict):
            continue
        for event in hooks:
            native = claude_map.get(event, event)
            # A malformed name (control bytes, punctuation) is refused here, before
            # any retire or write; a well-formed unknown one is skipped (#5584).
            if (
                not isinstance(native, str)
                or not native[:1].isupper()
                or not _EVENT_NAME.fullmatch(native)
            ):
                invalid.setdefault(hook_file.name, set()).add(str(event))
    if not invalid:
        return
    details = "; ".join(
        f"{printable_ascii_text(name)}: {', '.join(sorted(printable_ascii_text(e) for e in events))}"
        for name, events in sorted(invalid.items())
    )
    prefix = f"{printable_ascii_text(package_label)}: " if package_label else ""
    raise HookContractError(
        f"{prefix}hook events have no documented Claude Code name ({details}). "
        "Claude settings were not changed. Rename them to Claude events such as "
        "PreToolUse, or limit this package to targets that support them with "
        "'target:' in its apm.yml or dependency 'targets:' in yours"
    )


# https://code.claude.com/docs/en/hooks ("Hook lifecycle" event table). Update this
# one list when the reference documents a new event (#5584).
CLAUDE_HOOK_EVENTS: frozenset[str] = frozenset(
    {
        "SessionStart",
        "Setup",
        "UserPromptSubmit",
        "UserPromptExpansion",
        "PreSkillShellCommand",
        "PreToolUse",
        "PermissionRequest",
        "PermissionDenied",
        "PostToolUse",
        "PostToolUseFailure",
        "PostToolBatch",
        "Notification",
        "MessageDisplay",
        "SubagentStart",
        "SubagentStop",
        "TaskCreated",
        "TaskCompleted",
        "Stop",
        "StopFailure",
        "TeammateIdle",
        "InstructionsLoaded",
        "ConfigChange",
        "CwdChanged",
        "DirectoryAdded",
        "FileChanged",
        "WorktreeCreate",
        "WorktreeRemove",
        "PreCompact",
        "PostCompact",
        "PreModelSwitch",
        "PostModelSwitch",
        "Elicitation",
        "ElicitationResult",
        "SessionEnd",
    }
)
CLAUDE_HOOKS_DOC = "https://code.claude.com/docs/en/hooks"
# https://geminicli.com/docs/hooks/ (the event table in Gemini CLI's docs/hooks/index.md).
# Update this one list when Gemini CLI documents a new event (#6644). The Gemini entry of
# _HOOK_EVENT_MAP follows Gemini CLI's own Claude migration (EVENT_MAPPING in
# packages/cli/src/commands/hooks/migrate.ts): Claude's per-turn Stop is AfterAgent, not
# the once-per-session SessionEnd. Any other event is skipped (representable_hooks).
GEMINI_HOOK_EVENTS: frozenset[str] = frozenset(
    {
        "SessionStart",
        "SessionEnd",
        "BeforeAgent",
        "AfterAgent",
        "BeforeModel",
        "AfterModel",
        "BeforeToolSelection",
        "BeforeTool",
        "AfterTool",
        "PreCompress",
        "Notification",
    }
)
GEMINI_HOOKS_DOC = "https://geminicli.com/docs/hooks/"
# https://docs.github.com/en/copilot/reference/hooks-reference: the hook types table
# and each event's VS Code compatible PascalCase name ("sessionStart / SessionStart").
COPILOT_HOOK_EVENTS: frozenset[str] = frozenset(
    {
        "sessionStart",
        "sessionEnd",
        "userPromptSubmitted",
        "preToolUse",
        "postToolUse",
        "postToolUseFailure",
        "permissionRequest",
        "errorOccurred",
        "agentStop",
        "subagentStart",
        "subagentStop",
        "preCompact",
        "notification",
        "SessionStart",
        "SessionEnd",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "ErrorOccurred",
        "Stop",
        "SubagentStop",
        "PreCompact",
        "PermissionRequest",  # "Claude-format matchers (PascalCase PermissionRequest)"
    }
)
# https://developers.openai.com/codex/hooks (events; project file .codex/hooks.json).
CODEX_HOOK_EVENTS: frozenset[str] = frozenset(
    {
        "SessionStart",
        "SessionEnd",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PermissionRequest",
        "PreCompact",
        "PostCompact",
        "PreModelRequest",
        "PostModelRequest",
        "SubagentStart",
        "SubagentStop",
        "Stop",
    }
)
# Kiro trigger ids: https://kiro.dev/docs/hooks/types/ and /docs/hooks/actions/
# (PreTaskExec), with PostFileSave from the hook file schema at /docs/hooks/ and
# PostFileCreate, PostFileDelete and PostTaskExec from the .kiro/hooks/*.json v1
# "Available triggers" table at /docs/ide/whats-new-v1/hooks/.
KIRO_HOOK_EVENTS: frozenset[str] = frozenset(
    {
        "UserPromptSubmit",
        "Stop",
        "SubagentStop",
        "SessionStart",
        "SessionEnd",
        "AgentSpawn",
        "PreCompact",
        "PostCompact",
        "PreToolUse",
        "PostToolUse",
        "PermissionRequest",
        "PostFileSave",
        "PreTaskExec",
        "PostTaskExec",
        "PostFileCreate",
        "PostFileDelete",
    }
)
# https://antigravity.google/docs/hooks ("Supported events"; .agents/hooks.json).
ANTIGRAVITY_HOOK_EVENTS: frozenset[str] = frozenset(
    {"SessionStart", "PreToolUse", "PostToolUse", "PreInvocation", "PostInvocation", "Stop"}
)
# https://docs.devin.ai/cli/extensibility/hooks/overview ("Hook Events").
DEVIN_HOOK_EVENTS: frozenset[str] = frozenset(
    {
        "PreToolUse",
        "PostToolUse",
        "PermissionRequest",
        "UserPromptSubmit",
        "Stop",
        "PreCompact",
        "PostCompaction",
        "SessionStart",
        "SessionTitle",
        "SessionEnd",
    }
)
# Harnesses whose written events are limited to their documented list (the 1.0 hook
# event contract, #6644): any other event is skipped, with one notice per event per
# install, instead of written as a key the harness never runs. Claude and Cursor
# refuse instead (their own fail-closed paths).
DOCUMENTED_HOOK_EVENTS: dict[str, tuple[frozenset[str], str]] = {
    "gemini": (GEMINI_HOOK_EVENTS, GEMINI_HOOKS_DOC),
    "copilot": (
        COPILOT_HOOK_EVENTS,
        "https://docs.github.com/en/copilot/reference/hooks-reference",
    ),
    "codex": (CODEX_HOOK_EVENTS, "https://developers.openai.com/codex/hooks"),
    "devin": (DEVIN_HOOK_EVENTS, "https://docs.devin.ai/cli/extensibility/hooks/overview"),
    "kiro": (KIRO_HOOK_EVENTS, "https://kiro.dev/docs/hooks/types/"),
    "antigravity": (ANTIGRAVITY_HOOK_EVENTS, "https://antigravity.google/docs/hooks"),
}


def retired_hook_target(name: str) -> bool:
    """A merge-hook target whose registry profile carries hooks at no scope (Windsurf, #6694).

    Judged on the unscoped profile: a scope that merely lacks hooks (Antigravity
    at user scope) is an ordinary unsupported primitive, not a retired target.
    """
    from apm_cli.integration.hook_integrator import _RETIRED_HOOK_TARGETS
    from apm_cli.integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS.get(name)
    return (
        name in _RETIRED_HOOK_TARGETS and profile is not None and "hooks" not in profile.primitives
    )


def _first_notice(target: str, event: str) -> bool:
    """Whether this install has not yet named *event* for *target* (always, outside one)."""
    from apm_cli.core.invocation_memo import invocation_memo

    seen = invocation_memo("undocumented-hook-event-notices")
    if seen is None:
        return True
    if (target, event) in seen:
        return False
    seen[(target, event)] = True
    return True


# A well-formed event name; anything else (control bytes, punctuation) fails closed.
_EVENT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]*")


# Hook targets whose documented formats hold only objects under an event (#5577).
_OBJECT_ENTRY_TARGETS: dict[str, str] = {
    "claude": "Claude Code",
    "codex": "Codex",
    "devin": "Devin",
    "gemini": "Gemini CLI",
    "antigravity": "Antigravity",
    "windsurf": "Windsurf",
    "cursor": "Cursor",
    "copilot": "GitHub Copilot",
    "kiro": "Kiro",
}


def _warn_unrepresentable(target: str, warn_for: tuple[str, Path], what: str) -> None:
    from apm_cli.utils.console import _rich_warning

    package, hook_file = printable_ascii_text(warn_for[0]), printable_ascii_text(warn_for[1].name)
    _rich_warning(
        f"Hook entry not supported by {_OBJECT_ENTRY_TARGETS[target]}: package '{package}' "
        f"({hook_file}) {what}, so it was not added to the {_OBJECT_ENTRY_TARGETS[target]} "
        "hook configuration. Other entries and targets are unaffected.",
        symbol="warning",
    )


def representable_hooks(
    document: object,
    target: str,
    event_map: dict[str, str],
    warn_for: tuple[str, Path] | None = None,
    keep_events: set[str] | None = None,
) -> tuple[dict, str]:
    """Return *document*'s hooks without entries *target* cannot represent, and whether any.

    A non-object entry (#5577) and, for Claude, an event the Claude Code hooks
    reference does not document (#5584) are skipped for this target only, with
    one warning each when *warn_for* = (package, hook file path) is given. A refused
    Claude event is added to *keep_events*, so entries the package already owns
    under that name are never retired because of the refusal. The second value
    is "" (nothing dropped), "entries" or "events": a refused event's earlier
    entries may still run the file's scripts, so the caller keeps deploying them.
    A malformed event name is left in place for the caller to refuse.
    """
    hooks = document.get("hooks", {}) if isinstance(document, dict) else {}
    if not isinstance(hooks, dict) or target not in _OBJECT_ENTRY_TARGETS:
        return (hooks if isinstance(hooks, dict) else {}), ""
    result: dict = {}
    dropped = ""
    for raw_event, entries in hooks.items():
        event = event_map.get(raw_event, raw_event)
        safe_event = printable_ascii_text(str(raw_event))
        if (
            target == "claude"
            and isinstance(event, str)
            and event[:1].isupper()
            and _EVENT_NAME.fullmatch(event)
            and event not in CLAUDE_HOOK_EVENTS
        ):
            dropped = "events"
            if keep_events is not None:
                keep_events.add(event)
            if warn_for is not None:
                _warn_unrepresentable(
                    target,
                    warn_for,
                    f"event '{safe_event}' is not a documented Claude Code hook event "
                    f"(see {CLAUDE_HOOKS_DOC})",
                )
            continue
        documented = DOCUMENTED_HOOK_EVENTS.get(target)
        if documented is not None and event not in documented[0]:
            # The harness ignores any other key (a malformed one included), so writing it
            # would leave a dead hook (#6644). Not kept: the next install retires an entry
            # an older APM wrote under it, as for any event no longer produced.
            dropped = "events"
            if warn_for is not None and _first_notice(target, event):
                name = _OBJECT_ENTRY_TARGETS[target]
                article = "an" if name[0] in "AEIOU" else "a"
                _warn_unrepresentable(
                    target,
                    warn_for,
                    f"event '{safe_event}' is not {article} {name} hook event (see {documented[1]})",
                )
            continue
        if not isinstance(entries, list):
            result[raw_event] = entries
            continue
        kept = [entry for entry in entries if isinstance(entry, dict)]
        if len(kept) != len(entries):
            dropped = dropped or "entries"
            if warn_for is not None:
                for entry in entries:
                    if not isinstance(entry, dict):
                        shown = printable_ascii_text(json.dumps(entry))[:120]
                        _warn_unrepresentable(
                            target,
                            warn_for,
                            f"{safe_event} entry {shown} is not a hook object",
                        )
        if kept or not entries:
            result[raw_event] = kept
    return result, dropped


def copilot_events(
    hooks: dict, event_map: dict[str, str], skipped: list[tuple[str, str, int]]
) -> dict:
    """Rename events for Copilot and flatten their groups; *skipped* collects the rest."""
    renamed: dict = {}
    for raw_event_name, entries in hooks.items():
        event_name = event_map.get(raw_event_name, raw_event_name)
        if isinstance(entries, list) and entries:
            entries = to_copilot_hook_entries(entries, raw_event_name, skipped)
            if not entries:
                continue
        if event_name in renamed and isinstance(renamed[event_name], list):
            if isinstance(entries, list):
                renamed[event_name].extend(entries)
                continue
        renamed[event_name] = entries
    return renamed


def announce_copilot_skips(
    package_info: Any,
    package: str,
    hook_file: str,
    skipped: list[tuple[str, str, int]],
    *,
    written: bool | None,
    retiring: bool = False,
) -> None:
    """Warn about skipped Copilot groups when the skipped set can have changed (#6261).

    A (re)written or retired Copilot file announces it (#6061). So does a package
    whose content differs from its apm.lock.yaml row: the skipped set follows the
    package source, so an unchanged package settles. *written* is ``None`` when
    every group was skipped and no file is written; the root project (no lock
    row to compare) then announces every time rather than skip silently.
    """
    if not skipped:
        return
    matches = getattr(package_info, "matches_lock_row", None)
    if written or retiring or matches is False or (written is None and matches is None):
        warn_skipped_copilot_groups(package, hook_file, skipped)


def warn_skipped_copilot_groups(
    package: str, hook_file: str, skipped: list[tuple[str, str, int]]
) -> None:
    """One warning per (event, matcher) that :func:`to_copilot_hook_entries` skipped.

    The integrator calls this only when it (re)writes the Copilot hook file, so a
    no-op install prints nothing and settles (#6061).
    """
    from apm_cli.utils.console import _rich_warning

    for event, matcher, groups in skipped:
        counted = f" ({groups} groups)" if groups > 1 else ""
        _, unknown = copilot_tool_matcher(matcher, event)
        if unknown:
            names = ", ".join(f"'{printable_ascii_text(name)}'" for name in unknown)
            reason = f"unknown tool name {names}"
        else:
            reason = "only plain tool names such as 'Bash' or 'Edit|Write' on tool events translate"
        _rich_warning(
            f"Hook group skipped for Copilot only: package '{printable_ascii_text(package)}' "
            f"({printable_ascii_text(hook_file)}) {printable_ascii_text(event)} matcher "
            f"'{printable_ascii_text(matcher)}'{counted} has no Copilot equivalent ({reason}). "
            "Claude and other targets keep it.",
            symbol="warning",
        )


def to_copilot_hook_entries(
    entries: list, event: str, skipped: list[tuple[str, str, int]] | None = None
) -> list:
    """Render one event's entries in Copilot's flat per-entry shape (#6061).

    Copilot CLI skips an entry that wraps its handlers in a ``hooks`` group.
    A group with no matcher or a match-all matcher becomes one flat entry per
    handler (``timeout`` -> ``timeoutSec``); a plain tool-name guard on a tool
    event keeps its translated per-entry ``matcher`` (:func:`copilot_tool_matcher`,
    #6530); a group with any other matcher is skipped for Copilot only and
    recorded in *skipped* as one ``(event, matcher, groups)`` row per distinct
    matcher, for :func:`warn_skipped_copilot_groups`. An entry that is already flat is
    kept as written.
    """
    flat: list = []
    counts: dict[str, int] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            flat.append(copy.deepcopy(entry))
            continue
        matcher = entry.get("matcher")
        translated = None
        if matcher not in MATCH_ALL_MATCHERS:
            translated, _ = copilot_tool_matcher(matcher, event)
            if translated is None:
                counts[str(matcher)] = counts.get(str(matcher), 0) + 1
                continue
        for handler in entry["hooks"]:
            rendered = copy.deepcopy(handler)
            if isinstance(rendered, dict):
                if "timeout" in rendered and "timeoutSec" not in rendered:
                    rendered["timeoutSec"] = rendered.pop("timeout")
                if "_apm_source" in entry:
                    rendered.setdefault("_apm_source", entry["_apm_source"])
                if translated is not None:
                    rendered["matcher"] = translated
            flat.append(rendered)
    if skipped is not None:
        skipped.extend((event, matcher, groups) for matcher, groups in counts.items())
    return flat


def validate_copilot_payload(payload: dict) -> list[str]:
    """Return native payload shape errors before any filesystem mutation."""
    errors: list[str] = []
    if payload.get("version") != 1:
        errors.append("top-level version must equal 1")
    hooks = payload.get("hooks")
    if not isinstance(hooks, dict):
        return [*errors, "top-level hooks must be an object"]
    for event, entries in hooks.items():
        if not isinstance(entries, list):
            errors.append(f"hook event {event!r} must contain a list")
            continue
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                errors.append(f"hook event {event!r} entry {index} must be an object")
                continue
            if "hooks" in entry:
                errors.append(
                    f"hook event {event!r} entry {index} must be a flat handler, not a hooks group"
                )
    return errors


def _to_devin_hook_entries(
    entries: list,
    event_name: str = "",
    warn_for: tuple[str, str] | None = None,
    *,
    default_handler_type: bool = True,
) -> list:
    """Render portable bindings in Devin's nested matcher schema.

    Translates documented portable Claude tool matchers (e.g. ``Bash`` -> ``exec``),
    preserves native Devin tool names and regexes, and skips foreign tool matchers
    that have no faithful Devin equivalent.
    """
    if default_handler_type:
        entries = [_with_default_command_type(entry) for entry in entries]
    document = _entries_to_ir(entries, event_name)
    kept: list = []
    translate_matcher = not event_name or event_name in _DEVIN_TOOL_EVENTS
    for binding in document.bindings:
        if "raw_entry" in binding.metadata or not translate_matcher:
            kept.append(binding)
            continue
        try:
            kept.append(replace(binding, matcher=_devin_matcher(binding.matcher)))
        except HookContractError:
            if warn_for is not None:
                warn_skipped_devin_entry(*warn_for, event_name, binding.matcher)
    return _render_nested_document(
        HookDocument(tuple(kept)),
        timeout_milliseconds=False,
    )


def _to_codex_hook_entries(entries: list, *, default_handler_type: bool = True) -> list:
    """Render portable bindings in Codex's nested hook schema.

    ``default_handler_type=False`` reproduces the output of installs before
    untyped flat command entries were typed, so owned entries they wrote can
    still be matched on reinstall.
    """
    if default_handler_type:
        entries = [_with_default_command_type(entry) for entry in entries]
    return _render_nested_document(
        _entries_to_ir(entries),
        timeout_milliseconds=False,
    )


def _to_antigravity_hook_entries(
    entries: list, event_name: str, warn_for: tuple[str, str] | None = None
) -> list:
    """Render portable bindings in Antigravity's event-dependent schema.

    A tool matcher Antigravity cannot express skips only its own entry (R63);
    *warn_for* = (package, hook file) announces each skip once.
    """
    document = _entries_to_ir(entries, event_name)
    if event_name in _ANTIGRAVITY_NESTED_EVENTS:
        kept: list = []
        for binding in document.bindings:
            if "raw_entry" in binding.metadata:
                kept.append(binding)
                continue
            try:
                kept.append(replace(binding, matcher=_antigravity_matcher(binding.matcher)))
            except HookContractError:
                if warn_for is not None:
                    warn_skipped_antigravity_entry(*warn_for, event_name, binding.matcher)
        return _render_nested_document(
            HookDocument(tuple(kept)),
            timeout_milliseconds=False,
            default_matcher="*",
        )

    flat: list[dict[str, Any]] = []
    for binding in document.bindings:
        if "raw_entry" in binding.metadata:
            flat.append(_thaw(binding.metadata["raw_entry"]))
            continue
        for handler in binding.handlers:
            rendered = _handler_from_ir(handler, timeout_milliseconds=False)
            if binding.provenance and "_apm_source" not in rendered:
                rendered["_apm_source"] = binding.provenance
            flat.append(rendered)
    return flat
