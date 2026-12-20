"""Canonical parsing for plugin-root paths in hook commands, and the copied script layout."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path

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


# Every supported name ends in the shortest one, so its bytes find any of them.
_ROOT_SUFFIX = min(PLUGIN_ROOT_NAMES, key=len).encode()


class PluginRootScan:
    """Whether any hook input among a plugin's files could hold a supported
    plugin-root reference once parsed, judged one file at a time (no bytes kept).

    Every supported name ends in ``PLUGIN_ROOT``; a JSON escape needs a backslash
    and a NUL byte marks a wide encoding, so a ``.json`` file with either may. Only a
    plugin manifest's ``hooks`` value can make another file a hook input, so such a
    file's escapes count only when a manifest mentions ``hooks``.
    """

    def __init__(self) -> None:
        from ..utils.helpers import plugin_json_candidates

        self._found = self._escaped = self._manifest_hooks = False
        # Every manifest location the plugin loader reads (the owner of their names).
        self._manifests = frozenset(
            path.as_posix() for path in plugin_json_candidates(Path(), include_codex=True)
        )

    def add(self, rel: str, data: bytes) -> None:
        if self._found:
            return
        unread = b"\\" in data or b"\x00" in data
        self._found = _ROOT_SUFFIX in data or (unread and rel.endswith(".json"))
        self._escaped = self._escaped or unread
        self._manifest_hooks = self._manifest_hooks or (rel in self._manifests and b"hooks" in data)

    @property
    def may_name_root(self) -> bool:
        return self._found or (self._escaped and self._manifest_hooks)


def staged_hooks_may_name_plugin_root(files: dict[str, bytes]) -> bool:
    """:class:`PluginRootScan` over *files* (path -> bytes)."""
    scan = PluginRootScan()
    for rel, data in files.items():
        scan.add(rel, data)
    return scan.may_name_root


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
