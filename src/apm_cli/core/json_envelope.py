"""The one owner of the versioned JSON envelope that ``--format json`` emits.

Every machine document starts with the same fields ``apm list -f json``
established: ``schema_version``, ``command``, ``apm_version`` and ``ok``.
A constructed report carries its typed payload under ``data``; a handled
failure lists ``errors`` (``code`` and a sanitized ``message``). Exactly one
document is written to stdout per handled outcome, success or failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from collections.abc import Iterable, Iterator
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
# The start of an absolute local path (POSIX, home-relative, drive or UNC).
_ABSOLUTE_START_RE = re.compile(r"""(?:~[/\\]|/|[A-Za-z]:[\\/]|\\\\)""")
_LOCAL_KEY_PREFIX = "local:"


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
    """*prefix* with the exception class, a click option name, and file name and line only.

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
    opts = getattr(getattr(exc, "param", None), "opts", None)
    option = f" for {opts[0]}" if opts and isinstance(opts[0], str) else ""
    return f"{prefix} ({type(exc).__name__}{option}{where})"


def safe_text(value: object, *, known: Iterable[object] = ()) -> str | None:
    """Printable ASCII with credentials, URL userinfo/queries and local paths removed.

    *known* lists the path-valued fields (local paths, dependency keys) this
    text may embed: each absolute one is replaced whole first, spaces and all,
    so the shape regexes below are only a backstop for unknown paths.
    Redaction runs on the original text, before ASCII conversion can break a
    credential apart (a non-ASCII password would otherwise survive as a
    prefix), and again afterwards so conversion cannot create a new shape.
    """
    if value is None:
        return None
    from ..utils.diagnostics import printable_ascii_text

    text = _replace_known(str(value), known)
    return _redact(printable_ascii_text(_redact(text)))


def _is_local_absolute(path: str) -> bool:
    """An absolute local path (POSIX, drive or UNC) or any ``~`` home path."""
    return path.startswith("~") or _ABSOLUTE_START_RE.match(path) is not None


def local_path_field(path: object, *, mode: str = "json") -> str | None:
    """The one form of a local path APM prints (#6357, #6518).

    ``mode="json"``: a path-valued field; an absolute local path is replaced
    whole by ``[local-path]``. ``mode="text"``: human-readable output. In CI,
    where logs are shared, an absolute local path is shown as ``[local-path]``,
    its folder name and the first six hex digits of the SHA-256 of its
    project-relative or ``~/``-relative path (:func:`_digest_preimage`), so two
    local sources stay two lines (even with one folder name) and each stays
    recognisable; the home folder and its parents are never named.
    Outside CI, and for any other text, it is shown as written.
    """
    if path is None:
        return None
    text = str(path)
    if mode == "json":
        return LOCAL_PATH_PLACEHOLDER if _is_local_absolute(text) else safe_text(text)
    if mode != "text":
        raise ValueError(f"unknown local path mode {mode!r}")
    from ..lens.ci_scope import is_ci

    if not (_is_local_absolute(text) and is_ci()):
        return text
    parts = [part for part in re.split(r"[/\\]", text) if part]
    name = parts[-1] if parts else ""
    home = os.path.normcase(os.path.normpath(os.path.expanduser("~")))
    where = os.path.normcase(os.path.normpath(os.path.expanduser(text)))
    # The home folder or one of its parents would name the user: label only.
    if not name or name == "~" or home == where or home.startswith(os.path.join(where, "")):
        return LOCAL_PATH_PLACEHOLDER
    # Two folders with one name stay two lines: a short, one-way digest of the path
    # with no user-specific prefix, so it cannot confirm a guessed user name.
    digest = hashlib.sha256(_digest_preimage(where, home).encode("utf-8", "surrogateescape"))
    return f"{LOCAL_PATH_PLACEHOLDER} {name} #{digest.hexdigest()[:6]}"


def _digest_preimage(where: str, home: str) -> str:
    """The text a CI path label digests: project-relative inside the project (the
    working directory), ``~/<rest>`` under HOME, else the full path; ``/``-separated."""
    try:
        project: str | None = os.path.normcase(os.path.normpath(os.getcwd()))
    except OSError:  # the working directory was removed: no project prefix
        project = None
    for base, prefix in ((project, ""), (home, "~/")):
        if base is not None and where.startswith(os.path.join(base, "")):
            return prefix + where[len(os.path.join(base, "")) :].replace(os.sep, "/")
    return where.replace(os.sep, "/")


def dependency_key_field(key: object) -> str | None:
    """A dependency key: one that is, or holds after ``local:``, an absolute local path
    (a locked local dependency is keyed by its bare path) is replaced whole."""
    if key is None:
        return None
    text = str(key)
    if text.startswith(_LOCAL_KEY_PREFIX):
        if _is_local_absolute(text[len(_LOCAL_KEY_PREFIX) :]):
            return f"{_LOCAL_KEY_PREFIX}{LOCAL_PATH_PLACEHOLDER}"
        return safe_text(text)
    return local_path_field(text)


def _replace_known(text: str, known: Iterable[object]) -> str:
    """*text* with each absolute path-valued field in *known* replaced whole."""
    whole: dict[str, str] = {}
    for raw in known:
        if not raw:
            continue
        raw = str(raw)
        path = raw[len(_LOCAL_KEY_PREFIX) :] if raw.startswith(_LOCAL_KEY_PREFIX) else raw
        if _is_local_absolute(path):
            whole[path] = LOCAL_PATH_PLACEHOLDER
            if path != raw:
                whole[raw] = f"{_LOCAL_KEY_PREFIX}{LOCAL_PATH_PLACEHOLDER}"
    for raw in sorted(whole, key=len, reverse=True):
        text = text.replace(raw, whole[raw])
    return text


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
    from apm_cli.utils.env_prompt import pinned_stdout_terminal

    with pinned_stdout_terminal():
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
    from ..utils.credential_rendering import (
        _MIN_REDACT_LEN,
        credential_env_values,
        mask_json_leaves,
    )

    # Masked leaf by leaf with the stream's full set (no syntax rewrite), then
    # written through the masking stream like every other output. A short value
    # is a JSON token here (a key such as ``status``), so the stream's floor applies.
    known = tuple(credential_env_values(os.environ, min_len=_MIN_REDACT_LEN))
    text = json.dumps(mask_json_leaves(doc, known), indent=2, ensure_ascii=True)
    click.echo(text)
