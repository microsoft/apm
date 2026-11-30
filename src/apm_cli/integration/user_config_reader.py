"""Read a user-owned config APM merges into, or refuse it by name (#5596).

APM merges hook entries and MCP servers into files the user also edits
(``.claude/settings.json``, ``.cursor/hooks.json``, ``.vscode/mcp.json``,
Codex ``config.toml``, ...). A file that exists but cannot be parsed is never
treated as empty: rewriting it would drop every user key. This module is the
one owner of that decision. A parse error raises
:class:`UnparseableUserConfigError`, which names the file and the parse
position; callers stop before any write so the bytes stay unchanged.

A leading UTF-8 byte order mark on a JSON config is accepted. The parsed
object remembers it (:class:`UserJsonDocument`) and :func:`render_user_json`
writes it back, so the file keeps its encoding signature.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apm_cli.utils.json_config import UTF8_BOM


class UnparseableUserConfigError(ValueError):
    """A user-owned config exists but is not valid JSON or TOML.

    The message names the file and the parse position and says that APM
    left the file unchanged. It subclasses ``ValueError`` so every existing
    merge and cleanup boundary that reports a malformed config already
    catches it and keeps the file.
    """

    def __init__(self, shown: str, kind: str, position: str, detail: str) -> None:
        from apm_cli.utils.diagnostics import printable_ascii_text

        self.shown = printable_ascii_text(shown)
        self.position = position
        super().__init__(
            f"Refusing to change {self.shown}: it is not valid {kind} ({position}: "
            f"{printable_ascii_text(detail)}). APM left the file unchanged. "
            "Fix the file, then run the command again."
        )


class UserJsonDocument(dict):
    """A parsed JSON object that remembers whether its file began with a BOM."""

    bom: str = ""


def display_path(path: Path, root: Path | None = None) -> str:
    """The path shown in a refusal: relative to *root* when below it."""
    if root is not None:
        from apm_cli.utils.paths import portable_relpath

        try:
            return portable_relpath(path, root)
        except ValueError:
            pass
    return Path(path).as_posix()


def parse_user_json(text: str, path: Path, *, shown: str | None = None) -> Any:
    """Parse the text of a user-owned JSON config, or refuse it by name.

    A leading BOM is stripped before parsing; when the document is an
    object it is returned as a :class:`UserJsonDocument` carrying the BOM.
    """
    bom = UTF8_BOM if text.startswith(UTF8_BOM) else ""
    try:
        data = json.loads(text[len(bom) :])
    except json.JSONDecodeError as exc:
        raise UnparseableUserConfigError(
            shown or Path(path).as_posix(),
            "JSON",
            f"line {exc.lineno} column {exc.colno}",
            exc.msg,
        ) from None
    if isinstance(data, dict):
        document = UserJsonDocument(data)
        document.bom = bom
        return document
    return data


REFUSED = object()


def parse_mcp_json_or_warn(text: str, path: Path, root: Path | None) -> Any:
    """Parse an MCP JSON config for a merge, or warn by name and return :data:`REFUSED`.

    The adapter then skips the write, so the file keeps its bytes and the
    install reports the server as failed (non-zero exit).
    """
    try:
        # A leading BOM is valid input; the JSON config writer keeps it (#5596).
        return parse_user_json(text, path, shown=display_path(path, root))
    except UnparseableUserConfigError as exc:
        from apm_cli.core.command_logger import library_logger

        library_logger().warning(
            f"{exc} Skipping the config write to avoid data loss; fix the file "
            "or add this server manually",
            symbol="warning",
        )
        return REFUSED


def decode_user_config(raw: bytes, path: Path, *, kind: str, shown: str | None = None) -> str:
    """Decode a user-owned config as UTF-8, refusing undecodable bytes by name."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnparseableUserConfigError(
            shown or Path(path).as_posix(), kind, f"byte {exc.start}", "not UTF-8 text"
        ) from None


def read_user_json(path: Path, *, shown: str | None = None) -> Any:
    """Read and parse a user-owned JSON config that exists, or refuse it by name.

    ``FileNotFoundError`` and other ``OSError`` propagate unchanged: an
    unreadable file is the caller's refusal, never an empty document.
    """
    raw = Path(path).read_bytes()
    return parse_user_json(
        decode_user_config(raw, path, kind="JSON", shown=shown), path, shown=shown
    )


def render_user_json(data: Any, *, indent: int | None = 2, trailing_newline: bool = True) -> str:
    """Serialize *data* for a user-owned JSON config, keeping a parsed BOM."""
    rendered = json.dumps(data, indent=indent)
    if trailing_newline:
        rendered += "\n"
    return getattr(data, "bom", "") + rendered


def parse_user_toml(text: str, path: Path, *, shown: str | None = None):
    """Parse the text of a user-owned TOML config, or refuse it by name."""
    import tomlkit
    from tomlkit.exceptions import ParseError

    try:
        return tomlkit.parse(text)
    except ParseError as exc:
        raise UnparseableUserConfigError(
            shown or Path(path).as_posix(),
            "TOML",
            f"line {exc.line} column {exc.col}",
            str(exc).split(" at line ", 1)[0],
        ) from None
