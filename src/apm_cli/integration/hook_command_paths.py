"""Canonical parsing for plugin-root paths in hook commands, and the copied script layout."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.integration.targets import UserHookHomeReference

PLUGIN_ROOT_NAMES = (
    "CLAUDE_PLUGIN_ROOT",
    "CURSOR_PLUGIN_ROOT",
    "KIRO_PLUGIN_ROOT",
    "PLUGIN_ROOT",
)

_PLUGIN_ROOT_TOKEN = rf"\$\{{(?:{'|'.join(map(re.escape, PLUGIN_ROOT_NAMES))})\}}"
_PLUGIN_ROOT_PATH = r"[\\/](?:\\[ \t;&|<>()]|[^\s\"';&|<>()])+"
_QUOTED_PLUGIN_ROOT_SPLIT = re.compile(
    rf"(?P<quote>[\"'])(?P<var>{_PLUGIN_ROOT_TOKEN})"
    rf"(?P=quote)(?P<path>{_PLUGIN_ROOT_PATH})"
)
_PLUGIN_ROOT_PATH_REFERENCE = re.compile(rf"{_PLUGIN_ROOT_TOKEN}({_PLUGIN_ROOT_PATH})")
_PLUGIN_ROOT_TOKEN_REFERENCE = re.compile(_PLUGIN_ROOT_TOKEN)
_QUOTED_PLUGIN_ROOT_PATH_REFERENCES = {
    quote: re.compile(rf"{_PLUGIN_ROOT_TOKEN}([\\/](?:\\.|[^{quote}\\])+)(?={quote})")
    for quote in "\"'"
}
_PLUGIN_ROOT_REFERENCE = re.compile(rf"{_PLUGIN_ROOT_TOKEN}[^\s\"']*")
_RELATIVE_SCRIPT_PATH = re.compile(r"(?<![.$])(\.[\\/][^\s\"']+)")


def normalize_quoted_plugin_root(command: str) -> str:
    """Move a split closing quote after its plugin-relative path."""

    def normalize(match: re.Match[str]) -> str:
        path = re.sub(r"\\([ \t;&|<>()])", r"\1", match["path"])
        return f'"{match["var"]}{path}"'

    return _QUOTED_PLUGIN_ROOT_SPLIT.sub(normalize, command)


def iter_plugin_root_paths(command: str) -> Iterator[re.Match[str]]:
    """Yield supported plugin-root references that include a path."""
    end = 0
    for token in _PLUGIN_ROOT_TOKEN_REFERENCE.finditer(command):
        if token.start() < end:
            continue
        quote = command[token.start() - 1] if token.start() else ""
        pattern = _QUOTED_PLUGIN_ROOT_PATH_REFERENCES.get(quote, _PLUGIN_ROOT_PATH_REFERENCE)
        match = pattern.match(command, token.start())
        if match is not None:
            end = match.end()
            yield match


def plugin_root_relative_path(path: str) -> str:
    """Decode shell-escaped separators and spaces into a package-relative path."""
    unescaped = re.sub(r"\\([ \t;&|<>()])", r"\1", path)
    return unescaped.replace("\\", "/").lstrip("/")


def relocated_plugin_root_reference(match: re.Match[str], relative_path: str) -> str:
    """Keep the authored variable and shell escapes when relocating its path."""
    original_path = match.group(1)
    quoted = match.start() > 0 and match.string[match.start() - 1] in "\"'"
    if not quoted:
        for character in " \t;&|<>()":
            if f"\\{character}" in original_path:
                relative_path = relative_path.replace(character, f"\\{character}")
    variable = match.group(0)[: -len(original_path)]
    return f"{variable}/{relative_path}"


def unresolved_plugin_root_references(command: str) -> tuple[str, ...]:
    """Return residual supported references once each, preserving command order.

    Detection is diagnostic only; containment enforcement remains with the caller.
    """
    return tuple(dict.fromkeys(_PLUGIN_ROOT_REFERENCE.findall(command)))


def residual_plugin_root_has_path(command: str, reference: str) -> bool:
    """Return whether a residual is followed by a direct or split-quoted path."""
    suffix = rf"{re.escape(reference)}(?:[\\/]|[\"'][\\/])"
    return re.search(suffix, command) is not None


def iter_relative_script_paths(
    command: str, rewritten: Iterable[tuple[int, int, str]] = ()
) -> Iterator[re.Match[str]]:
    """Yield relative script references without re-matching plugin-root paths.

    *rewritten* holds the edits that produced *command* (``splice_references``
    input). Text those edits inserted is APM output, such as Antigravity's
    ``./hooks/<pkg>/...``, never an authored reference. It is blanked before
    matching, keeping offsets, so an authored path that directly follows it
    (``...x.sh;./scripts/a.sh``) is still found on its own.
    """
    masked = command
    offset = 0
    for start, end, replacement in sorted(rewritten):
        low = start + offset
        masked = masked[:low] + " " * len(replacement) + masked[low + len(replacement) :]
        offset += len(replacement) - (end - start)
    return iter(_RELATIVE_SCRIPT_PATH.finditer(masked))


# Hook targets whose runners use only shells where single quotes keep ``$`` and
# backticks literal: bash or POSIX sh on Linux and macOS, PowerShell on Windows
# (#5613; vendor evidence in PR #5600). Copilot renders as "vscode".
SINGLE_QUOTE_SAFE_HOOK_TARGETS = frozenset({"vscode", "copilot", "cursor", "gemini", "windsurf"})


def shell_literal_path(path: str) -> str:
    """Single-quote a rendered script path a shell would expand (``$`` or a backtick)."""
    if any(char in path for char in "$`") and "'" not in path:
        return f"'{path}'"
    return path


def plugin_root_script_reference(relative_path: str, quote: str) -> str:
    """Anchor a packed script path on ``${CLAUDE_PLUGIN_ROOT}`` within *quote*.

    *quote* is the quote wrapping the original reference (``wrapping_quote``).
    A single-quoted reference is reopened so the variable still expands.
    """
    if any(character in relative_path for character in "$`\"'\\\n\r\t"):
        raise ValueError(
            f"Hook resource path cannot be anchored safely: {relative_path}. "
            "Rename it without quotes, '$', backticks, backslashes or control characters and pack again."
        )
    root = f"${{{PLUGIN_ROOT_NAMES[0]}}}"
    if quote == '"':
        return f"{root}/{relative_path}"
    if quote == "'":
        return f"'\"{root}\"'/{relative_path}"
    return f'"{root}/{relative_path}"'


def wrapping_quote(command: str, match: re.Match[str]) -> str:
    """Return the quote character wrapping a reference, or "" when it has none."""
    if match.start() > 0 and match.end() < len(command):
        quote = command[match.start() - 1]
        if quote in "\"'" and command[match.end()] == quote:
            return quote
    return ""


def splice_references(text: str, edits: list[tuple[int, int, str]]) -> str:
    """Replace each matched span on its own so repeated references keep their quoting."""
    parts: list[str] = []
    position = 0
    for start, end, replacement in sorted(edits):
        if start < position:
            raise ValueError(f"overlapping hook command edits at {start} (cursor {position})")
        parts.extend((text[position:start], replacement))
        position = end
    parts.append(text[position:])
    return "".join(parts)


# Copilot (rewritten as "vscode") copies a package's hook scripts to
# hooks/scripts/<package>/; every other hook target copies them to hooks/<package>/.
SCRIPTS_SUBDIR_HOOK_TARGETS = frozenset({"vscode", "copilot"})


def hook_scripts_parent(target: str, root_dir: str) -> str:
    """Return the directory holding each package's copied hook scripts for *target*."""
    if target in SCRIPTS_SUBDIR_HOOK_TARGETS:
        return f"{root_dir}/hooks/scripts/"
    return f"{root_dir}/hooks/"


def _needs_user_scope_quoting(rendered: str, *, powershell: bool) -> bool:
    """Return whether an unquoted raw user-scope path needs shell quoting."""
    special = "()&;$`',{}" if powershell else "()&^,;="
    return any(char.isspace() or char in special for char in rendered)


def quote_user_scope_command_path(
    rendered: str,
    *,
    command: str,
    target: str,
    source_key: str | None,
    path_quote: str,
    match_start: int | None,
    home_reference: UserHookHomeReference | None = None,
) -> str:
    """Quote an unquoted raw user-scope hook path so spaces stay one shell word."""
    from apm_cli.integration.hook_source_selection import _command_word

    if os.name != "nt" or path_quote:
        return rendered
    if home_reference is not None and not home_reference.leaves_path_raw(source_key):
        return rendered
    # The outer shell parses the path before powershell.exe sees its arguments.
    # Cursor, Gemini and Copilot (vscode) also run plain command fields in PowerShell.
    powershell = target != "codex" and (
        source_key == "powershell"
        or (source_key != "bash" and target in ("cursor", "gemini", "vscode"))
    )
    if not _needs_user_scope_quoting(rendered, powershell=powershell):
        return rendered
    if powershell:
        is_cmd_word, has_call_op = (
            _command_word(command, match_start) if match_start is not None else (False, False)
        )
        escaped = rendered.replace("'", "''")
        quoted = f"'{escaped}'"
        if is_cmd_word and not has_call_op:
            return f"& {quoted}"
        return quoted
    if '"' not in rendered:
        return f'"{rendered}"'
    return rendered
