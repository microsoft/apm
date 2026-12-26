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

import contextlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

from apm_cli.utils.console import _rich_warning
from apm_cli.utils.json_config import UTF8_BOM

if TYPE_CHECKING:
    from apm_cli.core.command_logger import CommandLogger


class UnparseableUserConfigError(ValueError):
    """A user-owned config exists but is not valid JSON or TOML.

    The message names the file and the parse position and says that APM
    left the file unchanged. It subclasses ``ValueError`` so every existing
    merge and cleanup boundary that reports a malformed config already
    catches it and keeps the file.
    """

    def __init__(
        self, shown: str, kind: str, position: str, detail: str, *, expected: str = ""
    ) -> None:
        from apm_cli.utils.diagnostics import printable_ascii_text

        self.shown = printable_ascii_text(shown)
        self.position = position
        self.decode_error: Exception | None = None
        super().__init__(
            f"Refusing to change {self.shown}: it is not {expected or 'valid ' + kind} ({position}: "
            f"{printable_ascii_text(detail)}). APM left the file unchanged. "
            f"Fix or remove {self.shown}, then re-run."
        )


class UserJsonDocument(dict):
    """A parsed JSON object that remembers whether its file began with a BOM."""

    bom: str = ""


def display_path(path: Path, root: Path | None = None, *, user_scope: bool = False) -> str:
    """The path shown in a refusal: relative to *root* when below it; ``~/`` at user scope."""
    if root is None and user_scope:
        root, prefix = Path.home(), "~/"
        try:
            return prefix + Path(path).relative_to(root).as_posix()
        except ValueError:
            root = None
    if root is not None:
        from apm_cli.utils.paths import portable_relpath

        try:
            return portable_relpath(path, root)
        except ValueError:
            pass
    return str(path)


def parse_user_json(
    text: str,
    path: Path,
    *,
    shown: str | None = None,
    require_object: bool = False,
    **json_options: Any,
) -> Any:
    """Parse the text of a user-owned JSON config, or refuse it by name.

    A leading BOM is stripped before parsing; when the document is an
    object it is returned as a :class:`UserJsonDocument` carrying the BOM.
    With *require_object* a valid document whose root is not an object (for
    example ``[]``) is refused by name too: merging would replace it.
    *json_options* (``object_pairs_hook``, ``parse_constant``) reach
    :func:`json.loads` for strict readers.
    """
    bom = UTF8_BOM if text.startswith(UTF8_BOM) else ""
    try:
        data = json.loads(text[len(bom) :], **json_options)
    except json.JSONDecodeError as exc:
        error = UnparseableUserConfigError(
            shown or str(path), "JSON", f"line {exc.lineno} column {exc.colno}", exc.msg
        )
        error.decode_error = exc  # a caller with its own wording can quote the parser
        raise error from None
    if isinstance(data, dict):
        document = UserJsonDocument(data)
        document.bom = bom
        return document
    if require_object:
        raise UnparseableUserConfigError(
            shown or str(path), "JSON", "root", _found(data), expected="a JSON object"
        )
    return data


def _found(value: Any) -> str:
    kinds = {list: "an array", str: "a string", bool: "a boolean", type(None): "null"}
    return f"found {kinds.get(type(value), 'a number')}"


def require_object_member(data: dict[str, Any], key: str, shown: str) -> None:
    """Refuse by name a hook config whose *key* container is not an object or holds a non-text
    ``_apm_source`` (not APM's, so never removed); the one shape owner of cleanup."""
    if key in data and not isinstance(data[key], dict):
        raise UnparseableUserConfigError(
            shown, "JSON", f"'{key}'", _found(data[key]), expected="a JSON object"
        )
    if (event := non_string_marker(data.get(key))) is not None:  # never APM's, so never retired
        raise UnparseableUserConfigError(
            shown,
            "JSON",
            f"'{event}'",
            "found a non-text _apm_source",
            expected="a valid hook config",
        )


def non_string_marker(*documents: Any) -> str | None:
    """The first event whose entry carries a non-text ``_apm_source`` (never APM's)."""
    for document in documents:
        for event, entries in document.items() if isinstance(document, dict) else ():
            if isinstance(entries, list) and any(
                isinstance(entry, dict)
                and "_apm_source" in entry
                and not isinstance(entry["_apm_source"], str)
                for entry in entries
            ):
                return str(event)
    return None


REFUSED = object()
_NAMED: set[str] = set()
_QUIET = [0]


@contextlib.contextmanager
def unnamed_view_reads():
    """Read-only views inside a refusing preflight do not name a config themselves.

    The preflight names an unparseable config once in its own refusal (#5653);
    a view read on the way (legacy ownership adoption) would name it twice (I9).
    A config the preflight does not refuse is still named by the next view read.
    """
    _QUIET[0] += 1
    try:
        yield
    finally:
        _QUIET[0] -= 1


def warn_unparseable_once(exc: UnparseableUserConfigError, path: Path, next_step: str) -> None:
    """Print one ``[!]`` naming an unparseable config, once per file per run."""
    key = str(path)
    if key in _NAMED or _QUIET[0]:
        return
    _NAMED.add(key)
    from apm_cli.core.command_logger import library_logger

    library_logger().warning(f"{exc} {next_step}", symbol="warning", soft_wrap=True)


def parse_mcp_json_or_warn(text: str, path: Path, root: Path | None) -> Any:
    """Parse an MCP JSON config for a merge, or warn by name and return :data:`REFUSED`.

    The adapter then skips the write, so the file keeps its bytes and the
    install reports the server as failed (non-zero exit).
    """
    try:
        # A leading BOM is valid input; the JSON config writer keeps it (#5596).
        return parse_user_json(text, path, shown=display_path(path, root), require_object=True)
    except UnparseableUserConfigError as exc:
        next_step = "Skipping the config write to avoid data loss; fix the file or add this server manually."
        warn_unparseable_once(exc, path, next_step)
        return REFUSED


def read_user_json_view(
    path: Path, root: Path | None, on_error: Callable[[Exception], None] | None = None
) -> Any:
    """A read-only view of a user-owned JSON config: ``{}`` when absent or unusable.

    Callers only list or compare entries, so an unparseable file reads as
    holding none, but it is named once per run instead of silently (#5596).
    *on_error* sees a read error (an adapter's own log); a parse refusal is named
    here only, so no second line repeats it (I9).
    """
    try:
        return read_user_json(
            path, shown=display_path(path, root), require_object=True, blank_as_empty=True
        )
    except FileNotFoundError:
        return {}
    except UnparseableUserConfigError as exc:
        next_step = "Until you fix the file, APM reads it as holding no MCP servers."
        warn_unparseable_once(exc, path, next_step)
    except OSError as exc:
        if on_error is not None:
            on_error(exc)
    return {}


def config_view_from_text(client: Any, text: str, path: Path, shown: str | None = None) -> Any:
    """*client*'s view of config *text* it did not read itself (#5649, #4792).

    The adapter's ``config_from_text`` for a non-JSON format or layout, else the
    BOM-aware JSON parse; blank text holds no servers.
    """
    parse = getattr(client, "config_from_text", None)
    if parse is not None:
        return parse(text, path)
    if not text.lstrip(UTF8_BOM).strip():
        return {}
    return parse_user_json(text, path, shown=shown, require_object=True)


def mcp_cleanup_refusal(client: Any, path: Path, shown: str) -> str | None:
    """Why MCP cleanup could not rewrite *client*'s config at *path*, or ``None`` (#5593).

    Judged before any uninstall change: an unparseable config is refused by
    name and position, and a server table that is not an object
    (``object_server_table``) cannot say which servers it holds. A missing or
    non-regular file is left to the cleanup's own checks.
    """
    from apm_cli.core.conflict_detector import object_server_table
    from apm_cli.utils.path_security import open_regular_file

    try:
        with open_regular_file(path, follow_links=True) as handle:
            raw = handle.read()
    except OSError:
        return None
    try:
        text = decode_user_config(raw, path, kind="config", shown=shown)
        data = config_view_from_text(client, text, path, shown=shown)
    except UnparseableUserConfigError as exc:
        return str(exc)
    except Exception as exc:  # an adapter's own parser: name the type, never the content
        return f"Preserved MCP config {shown}: it cannot be parsed ({type(exc).__name__})."
    key = client.mcp_servers_key
    if object_server_table(data, key) is None:
        return f"Preserved MCP config {shown}: its '{key}' table is not an object."
    return None


def decode_user_config(raw: bytes, path: Path, *, kind: str, shown: str | None = None) -> str:
    """Decode a user-owned config as UTF-8, refusing undecodable bytes by name."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnparseableUserConfigError(
            shown or str(path), kind, f"byte {exc.start}", "not UTF-8 text"
        ) from None


def read_user_json(
    path: Path,
    *,
    shown: str | None = None,
    require_object: bool = False,
    blank_as_empty: bool = False,
) -> Any:
    """Read and parse a user-owned JSON config that exists, or refuse it by name.

    ``FileNotFoundError`` and other ``OSError`` propagate unchanged: an
    unreadable file is the caller's refusal, never an empty document. With
    *blank_as_empty* an empty, whitespace-only or BOM-only file reads as
    ``{}``, the MCP merge parser's policy for the same file.
    """
    raw = Path(path).read_bytes()
    text = decode_user_config(raw, path, kind="JSON", shown=shown)
    if blank_as_empty and not text.lstrip(UTF8_BOM).strip():
        return {}
    return parse_user_json(text, path, shown=shown, require_object=require_object)


def render_user_json(data: Any, *, indent: int | None = 2, trailing_newline: bool = True) -> str:
    """Serialize *data* for a user-owned JSON config, keeping a parsed BOM."""
    rendered = json.dumps(data, indent=indent)
    if trailing_newline:
        rendered += "\n"
    return getattr(data, "bom", "") + rendered


def parse_user_toml(
    text: str, path: Path, *, shown: str | None = None, tables: tuple[str, ...] = ()
):
    """Parse the text of a user-owned TOML config, or refuse it by name.

    Each key in *tables* that is present must hold a table: merging into a
    scalar would fail with an internal error instead of naming the file.
    """
    from collections.abc import MutableMapping

    import tomlkit
    from tomlkit.exceptions import ParseError

    try:
        document = tomlkit.parse(text)
    except ParseError as exc:
        raise UnparseableUserConfigError(
            shown or str(path),
            "TOML",
            f"line {exc.line} column {exc.col}",
            str(exc).split(" at line ", 1)[0],
        ) from None
    for key in tables:
        value = document.get(key)
        if value is not None and not isinstance(value, MutableMapping):
            kind = {bool: "a boolean", str: "a string", int: "a number", float: "a number"}
            found = next((v for t, v in kind.items() if isinstance(value, t)), "an array")
            raise UnparseableUserConfigError(
                shown or str(path),
                "TOML",
                f"key {key}",
                f"must be a table, found {found}",
                expected="a usable config",
            )
    return document


def parse_hook_document(raw: bytes, path: Path, shown: str | None = None) -> dict[str, Any]:
    """Decode and parse a user-owned merged hook config that must be a JSON object."""
    text = decode_user_config(raw, path, kind="JSON", shown=shown)
    return parse_user_json(text, path, shown=shown, require_object=True)


def parse_strict_json(raw: bytes, path: Path = Path("<config>"), **json_options: Any) -> Any:
    """Decode and parse a user-owned config for a strict reader (BOM accepted)."""
    text = decode_user_config(raw, path, kind="JSON")
    return parse_user_json(text, path, **json_options)


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A strict reader's ``object_pairs_hook``: a repeated key is refused, never merged."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def reject_non_json_constant(constant: str) -> NoReturn:
    """A strict reader's ``parse_constant``: ``NaN`` and ``Infinity`` are not JSON."""
    raise ValueError(f"invalid JSON constant: {constant}")


def apm_record(read: Callable[..., Any], path: Path) -> Any:
    """Read APM's own record with *read*: a corrupt one is a kept file, not a user refusal."""
    try:
        return read(path, regular_only=True)
    except UnparseableUserConfigError as exc:
        raise ValueError(str(exc)) from None


def note_cleanup_failure(stats: dict, exc: Exception, json_path: Path | None = None) -> None:
    """Count a hook config cleanup kept unchanged; keep a parse refusal's message (#5596).

    Cleanup never rewrites a config it cannot parse. The refusal names the
    file and the parse position; callers print it once as a warning, since
    housekeeping never changes the command's exit code.
    """
    stats["errors"] += 1
    if getattr(exc, "sidecar", None) is not None:  # APM's own record, kept and named (R-kept)
        stats["kept_records"] = stats.get("kept_records", 0) + 1
    if json_path is not None:
        stats.setdefault("failed_paths", []).append(json_path.as_posix())
    if isinstance(exc, UnparseableUserConfigError):
        stats.setdefault("refusals", []).append(str(exc))


def warn_refusals(stats: dict, diagnostics: Any, package: str) -> bool:
    """Print each cleanup parse refusal once as a named [!]; return whether any (#5596).

    A hook record (``apm-hooks.json``) another line already named this command
    is not named again (1b, I9).
    """
    refusals = stats.get("refusals", [])
    for refusal in refusals:
        if not named_record(_record_in(refusal), True):
            diagnostics.warn(refusal, package=package)
    return bool(refusals)


def _record_in(text: str) -> str | None:
    """The ``<root>/apm-hooks.json`` a refusal line names, if any."""
    import re

    found = re.search(r"([\w.~/-]*apm-hooks\.json)", text)
    return found.group(1).removeprefix("~/") if found else None


def named_record(shown: str | None, naming: bool) -> bool:
    """Whether hook record *shown* was already named this command; *naming* claims it (1b)."""
    from apm_cli.core.invocation_memo import invocation_memo

    named = invocation_memo("hook-named-records")
    if not shown or not naming or named is None:
        return False
    if shown in named:
        return True
    named[shown] = True
    return False


def cleanup_mark(stats: dict) -> tuple[int, int]:
    """A point in cleanup *stats*: (errors, parse refusals) recorded so far."""
    return stats["errors"], len(stats.get("refusals", []))


def failed_since(stats: dict, mark: tuple[int, int]) -> bool:
    """Whether cleanup recorded an error after *mark*."""
    return stats["errors"] != mark[0]


def mark_refused_paths(stats: dict, mark: tuple[int, int], count: int) -> None:
    """Record the last *count* ``failed_paths`` as named by a refusal since *mark*.

    They go to ``refused_paths``; callers skip only those paths' generic kept
    warning, so a refusal never hides an unrelated cleanup failure (#5596).
    """
    if len(stats.get("refusals", [])) != mark[1]:
        stats.setdefault("refused_paths", []).extend(stats["failed_paths"][-count:])


def config_parses_as_object(
    config: str | None, *, jsonc: bool = False, servers_key: str | None = None
) -> bool:
    """Whether *config* is absent, empty or a well-formed object in its reader's dialect:
    a ``[]`` root is not, and JSON is JSONC only for an adapter that reads it (#4864).
    A TOML config also needs its *servers_key* table, when present, to be a table under
    the one object-server-table rule: Codex ``mcp_servers = 3`` is unusable (#6393)."""
    from apm_cli.utils.paths import lexists_or_unreadable

    if config is None:
        return True
    path = Path(config)
    try:
        if not path.is_file():  # a directory at the config path holds no entry APM wrote
            # Only a missing path is absent: a dangling or looping link, or one that
            # cannot be read, is unknown, never an empty config (#6265, #6472).
            return lexists_or_unreadable(path) is False
        # A leading BOM is valid input; a BOM-only file is blank, as the adapters read it (#5596).
        text = path.read_text(encoding="utf-8").removeprefix("\ufeff")
        if not text.strip():
            return True
        if path.suffix == ".toml":
            import tomllib

            from apm_cli.core.conflict_detector import object_server_table

            document = tomllib.loads(text)
            return not servers_key or object_server_table(document, servers_key) is not None
        elif path.suffix in {".yaml", ".yml"}:
            from apm_cli.utils.yaml_io import load_yaml_str

            return isinstance(load_yaml_str(text), dict | None)
        elif path.suffix == ".json":
            if jsonc:
                from apm_cli.adapters.client.intellij import (
                    _strip_jsonc_comments,
                    _strip_jsonc_trailing_commas,
                )

                text = _strip_jsonc_trailing_commas(_strip_jsonc_comments(text))
            return isinstance(json.loads(text), dict)
    except Exception:
        return False
    return True


def _reject_symlink_config(
    config_path: Path,
    label: str,
    logger: CommandLogger | None,
    *,
    fail_on_write_error: bool,
) -> bool:
    """Reject MCP cleanup through a symlink without reading its target."""
    if not symlinked_mcp_config(config_path):
        return False
    from apm_cli.integration.hook_ownership import named_link

    message = (
        f"Refusing to clean symlinked MCP config: {label} "
        f"({named_link(config_path, str(config_path))}). "
        "Replace the symlink with a regular file or directory, then retry."
    )
    if fail_on_write_error:
        from apm_cli.install.errors import RequiredIntegrationError

        raise RequiredIntegrationError(message)
    if logger is not None:
        logger.warning(message)
    else:
        _rich_warning(message, symbol="warning")
    return True


def symlinked_mcp_config(config_path: Path) -> bool:
    """Whether MCP cleanup refuses *config_path* as a link (the one owner, #6655).

    A link at the file, its folder, or below a protected folder (``.claude``,
    ``.config``, ``.cursor``, ``.vscode``) is refused, except one the user owns
    that a user-scope write keeps (#5578). Audit judges such a config unreadable.
    """
    protected_markers = {".claude", ".config", ".cursor", ".vscode"}
    symlink_candidates = {config_path, config_path.parent}
    parts = config_path.parts
    for index, part in enumerate(parts):
        if part in protected_markers:
            current = Path(*parts[: index + 1])
            symlink_candidates.add(current)
            for child in parts[index + 1 :]:
                current = current / child
                symlink_candidates.add(current)
            break
    from apm_cli.utils.path_security import followed_user_link

    try:
        # -g writes through a link the user owns (#5578); the writer keeps it.
        return any(
            path.is_symlink() and not followed_user_link(path) for path in symlink_candidates
        )
    except OSError:
        return True


def _shown(config_path: Path, label: str) -> str:
    """A refusal names the file: a descriptive label gives way to the full path (#5596)."""
    return str(config_path) if " " in label else label


def _cleanup_failure_message(label: str, exc: Exception) -> str:
    """Return an ASCII-safe cleanup failure with the underlying cause."""
    cause = str(exc) or exc.__class__.__name__
    ascii_cause = cause.encode("ascii", "backslashreplace").decode("ascii")
    return (
        f"MCP cleanup failed for {label}: {ascii_cause}. "
        "Check the config path and permissions, then retry."
    )
