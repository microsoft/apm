"""The one owner of the versioned JSON envelope that ``--format json`` emits.

Every machine document starts with the same fields ``apm list -f json``
established: ``schema_version``, ``command``, ``apm_version`` and ``ok``.
A constructed report carries its typed payload under ``data``; a handled
failure lists ``errors`` (``code`` and a sanitized ``message``). Exactly one
document is written to stdout per handled outcome, success or failure.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stdout, suppress
from pathlib import PurePath

import click

SCHEMA_VERSION = 1

# An absolute local path (POSIX, home-relative, drive or UNC) embedded in text.
_ABSOLUTE_PATH_RE = re.compile(
    r"""(?<![\w.:/\\~-])(?:~[/\\]|/|[A-Za-z]:[\\/]|\\\\)[^\s'"()<>,;]+"""
)
LOCAL_PATH_PLACEHOLDER = "[local-path]"
# A canonical local dependency key holding an absolute path (local:/..., local:C:/...).
_LOCAL_KEY_RE = re.compile(r"""\blocal:(?:~[/\\]|/|[A-Za-z]:[\\/]|\\\\)[^\s'"()<>,;]*""")
# A file: URI, whatever follows the scheme.
_FILE_URI_RE = re.compile(r"""\bfile:[^\s'"<>]*""", re.IGNORECASE)
# A whole quoted absolute path, spaces included (POSIX, home-relative, drive or UNC).
_QUOTED_PATH_RE = re.compile(r"""(['"])(?:~[/\\]|/|[A-Za-z]:[\\/]|\\\\)[^'"\r\n]*\1""")


def envelope(
    command: str,
    *,
    ok: bool,
    schema_version: int = SCHEMA_VERSION,
    apm_version: str | None = None,
) -> dict:
    """The common header of every machine document, in its canonical key order."""
    if apm_version is None:
        from ..version import get_version

        apm_version = get_version()
    return {
        "schema_version": schema_version,
        "command": command,
        "apm_version": apm_version,
        "ok": ok,
    }


def error_entry(code: str, message: str, **fields: str | None) -> dict:
    """One ``errors`` item: a stable code and a sanitized human message."""
    entry: dict = {"code": code, "message": safe_text(message) or code}
    for key, value in fields.items():
        entry[key] = safe_text(value)
    return entry


def report(
    command: str,
    *,
    ok: bool,
    data: object | None = None,
    errors: list[dict] | None = None,
    schema_version: int = SCHEMA_VERSION,
) -> dict:
    """A complete document: the envelope, then ``data`` and/or ``errors``."""
    doc = envelope(command, ok=ok, schema_version=schema_version)
    if data is not None:
        doc["data"] = data
    if errors:
        doc["errors"] = errors
    return doc


def source_free_message(prefix: str, exc: BaseException) -> str:
    """*prefix* with the exception class and, when known, file name and line only.

    The one way a handled ``--format json`` failure names its exception:
    exception text (a parser excerpt, a URL, a value) is never repeated, since
    it may hold MCP environment values or credentials.
    """
    where = ""
    seen: BaseException | None = exc
    while seen is not None and not where:
        mark = getattr(seen, "problem_mark", None) or getattr(seen, "context_mark", None)
        if mark is not None and getattr(mark, "line", None) is not None:
            raw = str(getattr(mark, "name", "") or "")
            # A mark from parsed text is named "<unicode string>"; the file is apm.yml.
            name = "apm.yml" if not raw or raw.startswith("<") else PurePath(raw).name
            where = f" at {name}:{mark.line + 1}"
        seen = seen.__cause__ or seen.__context__
    return f"{prefix} ({type(exc).__name__}{where})"


def safe_text(value: object) -> str | None:
    """Printable ASCII with credentials, URL userinfo/queries and local paths removed.

    Redaction runs on the original text, before ASCII conversion can break a
    credential apart (a non-ASCII password would otherwise survive as a
    prefix), and again afterwards so conversion cannot create a new shape.
    """
    if value is None:
        return None
    from ..utils.diagnostics import printable_ascii_text

    return _redact(printable_ascii_text(_redact(str(value))))


def _redact(text: str) -> str:
    """Remove every credential and local-path shape, each through its owner."""
    from ..utils.credential_rendering import redact_embedded_urls, redact_secrets
    from ..utils.git_env import redact_git_diagnostic

    # URL userinfo, query secrets, auth headers and tokens: the diagnostic owner.
    text = redact_git_diagnostic(text)
    # Reports drop every query string, not only secret-looking ones.
    text = redact_secrets(redact_embedded_urls(text, drop_query=True))
    text = _LOCAL_KEY_RE.sub(f"local:{LOCAL_PATH_PLACEHOLDER}", text)
    text = _FILE_URI_RE.sub(LOCAL_PATH_PLACEHOLDER, text)
    text = _QUOTED_PATH_RE.sub(lambda m: f"{m.group(1)}{LOCAL_PATH_PLACEHOLDER}{m.group(1)}", text)
    return _ABSOLUTE_PATH_RE.sub(LOCAL_PATH_PLACEHOLDER, text)


@contextmanager
def reserved_stdout() -> Iterator[None]:
    """Send everything written to stdout inside the block to stderr instead.

    Wrap report construction so a stray notice can never precede or corrupt
    the one JSON document written afterwards with :func:`emit`. File
    descriptor 1 is pointed at stderr too, so a child process that inherits
    stdout cannot write into the document either.
    """
    saved_fd = _point_stdout_fd_at_stderr()
    try:
        with redirect_stdout(sys.stderr):
            yield
    finally:
        if saved_fd is not None:
            with suppress(OSError):
                sys.stderr.flush()
            os.dup2(saved_fd, 1)
            os.close(saved_fd)


def _point_stdout_fd_at_stderr() -> int | None:
    try:
        sys.stdout.flush()
        saved = os.dup(1)
    except (AttributeError, OSError, ValueError):
        return None
    try:
        os.dup2(2, 1)
    except OSError:
        os.close(saved)
        return None
    return saved


def emit(doc: dict) -> None:
    """Write *doc* to stdout as one ASCII-only JSON document."""
    click.echo(json.dumps(doc, indent=2, ensure_ascii=True))
