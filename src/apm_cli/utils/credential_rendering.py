"""Canonical owner of how credential values are rendered in command output.

One decision lives here: "what does a credential-bearing value look like
when APM prints, logs, or exports it?". Every output path (``apm config``
reads, diagnostics, debug logs, script logs, SBOM export, error messages)
routes through these helpers instead of growing its own redaction:

* :func:`render_credential_value` -- a stored secret (registry token, PAT)
  renders as a fixed mask; presence is still reported.
* :func:`render_config_value` -- one configuration value, masked when its
  key names a credential, otherwise with URL userinfo and labelled secrets
  removed.
* :func:`redact_url_userinfo` -- strip ``user:password@`` from a URL.
* :func:`redact_embedded_urls` -- the same for every URL inside free text.
* :func:`redact_command_line` -- a shell command for display, its structure kept.
* :func:`redact_secrets` -- replace credential-shaped substrings in free text,
  including the value of credential flags such as ``--api-key VALUE``.
* :func:`mask_known_values` -- replace known secret values in free text.

The values themselves are never transformed for use; only their displayed
form is.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

CREDENTIAL_MASK = "********"
CREDENTIAL_PRESENT = f"{CREDENTIAL_MASK} (set)"
NOT_SET = "Not set"
REDACTED = "[REDACTED]"
INVALID_URL_PLACEHOLDER = "<redacted-url>"

# Keyword + ``:``/``=`` separator redacts any value (optionally after an auth
# scheme word). Keyword + whitespace only redacts token-shaped values (>= 16
# chars) so prose such as "bearer token acquisition failed" stays readable.
# Values already rendered as a mask are left as they are. URL userinfo is
# redacted when it carries a password (which may itself contain ``:``) or a
# token-shaped username.
SECRET_RE = re.compile(
    r"(?:"
    r"(?:token|password|secret|authorization|api[_-]?key)\s*[:=]\s*"
    r"(?:(?:bearer|basic|token)\s+)?"
    r"(?!\[REDACTED\]|\*{8})"
    r"[\w.~!*\'();:@&=+$,/?#\[\]\-]{4,}"
    r"|"
    r"(?:token|password|secret|bearer|basic|api[_-]?key)\s+"
    r"(?!\[REDACTED\])"
    r"[\w.~!*\'();:@&=+$,/?#\[\]\-]{16,}"
    r"|"
    r"://[^@/\s]*:[^@/\s]*@"
    r"|"
    r"://[^:@/\s]{16,}@"
    r"|"
    r"\b(?:github_pat_[A-Za-z0-9_]{20,}|gh[psour]_[A-Za-z0-9_]{20,})\b"
    r"|"
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"
    r")",
    re.IGNORECASE,
)

# A command-line flag whose name marks its value as a credential, such as
# ``--api-key VALUE``, ``--token=VALUE`` or ``--client-secret VALUE``. The
# flag name stays readable; only the value is replaced.
_SECRET_FLAG_RE = re.compile(
    r"(?<![\w-])(--?(?:[A-Za-z0-9]+[-_])*"
    r"(?:token|password|passwd|secret|auth|authorization|api[-_]?key|apikey|credentials?|pat)"
    r"(?:[-_][A-Za-z0-9]+)*)"
    r"(=|\s+)(?!-|\[REDACTED\])"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s'\"]+)",
    re.IGNORECASE,
)

# A URL embedded anywhere in free text, e.g. ``--endpoint=https://...``.
_EMBEDDED_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]+")

# Last dotted segment of a configuration key that names a stored secret.
_CREDENTIAL_KEY_SEGMENTS = frozenset({"token", "password", "secret", "pat", "api-key", "apikey"})
_CREDENTIAL_KEY_SUFFIXES = ("-token", "_token", "-password", "_password", "-secret", "_secret")


def redact_secrets(text: str) -> str:
    """Replace credential-shaped substrings in *text* with ``[REDACTED]``."""
    flagged = _SECRET_FLAG_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}{REDACTED}", text)
    return SECRET_RE.sub(REDACTED, flagged)


def redact_embedded_urls(text: str, *, drop_query: bool = False) -> str:
    """Apply :func:`redact_url_userinfo` to every URL embedded in free *text*."""
    return _EMBEDDED_URL_RE.sub(
        lambda match: redact_url_userinfo(match.group(0), drop_query=drop_query), text
    )


# A single-line shell command for display: the value of every ``NAME=VALUE``
# shell assignment wherever it stands (the name stays), the value of a user
# flag (``-u VALUE``, ``--user=VALUE``, ``-uVALUE``), and inline ``user:pass@``.
_ASSIGNMENT_RE = re.compile(
    r"(?<![\w./-])([A-Za-z_][A-Za-z0-9_]*)="
    r"(\$'[^']*'|`[^`]*`|\$\([^)]*\)|\"[^\"]*\"|'[^']*'|[^\s;&|'\"]+)"
)
# Curl-style header and user options, read word by word with shell quoting:
# ``-H``/``--header``/``--proxy-header`` (``=``, joined, or clustered as in
# ``-sSLH``) keep the header name and mask its value; a clustered user option
# (``-su``) masks its value. A value runs to the end of its shell word.
_HEADER_LONG_FLAGS = ("--header", "--proxy-header")
_HEADER_CLUSTER_RE = re.compile(r"^(-[A-Za-z]*H)(.*)$")
_USER_CLUSTER_RE = re.compile(r"^(-[A-Za-z]*u)(.*)$")
_USER_FLAGS = frozenset({"-u", "-U", "--user", "--proxy-user"})
_GLUED_USER_FLAG_RE = re.compile(r"^-[uU][^=\s]")
_INLINE_USERINFO_RE = re.compile(r"(^|[=/'\"])[^\s=/@'\"]+:[^\s@'\"]*@")


def _quoted_part(text: str, start: int, end_mark: str, escapes: bool) -> tuple[str, int]:
    """Decode one quoted part from *start* (just inside the quote); unterminated runs to the end."""
    out: list[str] = []
    index = start
    while index < len(text) and text[index] != end_mark:
        if escapes and text[index] == "\\" and index + 1 < len(text):
            index += 1
        out.append(text[index])
        index += 1
    return "".join(out), index + 1


def _shell_words(text: str) -> list[tuple[int, int, str]]:
    """``(start, end, decoded value)`` of each shell word of a single-line *text*."""
    words: list[tuple[int, int, str]] = []
    index, size = 0, len(text)
    while index < size:
        if text[index].isspace():
            index += 1
            continue
        start, value = index, []
        while index < size and not text[index].isspace():
            char = text[index]
            if char == "'":
                part, index = _quoted_part(text, index + 1, "'", escapes=False)
            elif char == '"' or text.startswith("$'", index):
                skip = 2 if char == "$" else 1
                part, index = _quoted_part(text, index + skip, text[index + skip - 1], True)
            elif char == "\\" and index + 1 < size:
                part, index = text[index + 1], index + 2
            else:
                part, index = char, index + 1
            value.append(part)
        words.append((start, min(index, size), "".join(value)))
    return words


def _masked_header_value(raw: str, decoded: str) -> str:
    """A header argument shown as its name and a masked value; a value-less one as written."""
    name, colon, _value = decoded.partition(":")
    if not colon:
        return raw
    mark = "'" if raw.startswith(("'", "$'")) else '"' if raw.startswith('"') else ""
    return f"{mark}{name.strip()}: {REDACTED}{mark}" if mark else f"{name}:{REDACTED}"


def _option_rewrite(raw: str, decoded: str) -> tuple[str, str | None]:
    """How one word shows, and what the next word carries (``header``/``user``) if anything."""
    for flag in _HEADER_LONG_FLAGS:
        if raw == flag:
            return raw, "header"
        if raw.startswith(f"{flag}="):
            size = len(flag) + 1
            return raw[:size] + _masked_header_value(raw[size:], decoded[size:]), None
    header = _HEADER_CLUSTER_RE.match(raw)
    if header:
        size = len(header.group(1))
        if size == len(raw):
            return raw, "header"
        return raw[:size] + _masked_header_value(raw[size:], decoded[size:]), None
    user = _USER_CLUSTER_RE.match(raw)
    if user:
        size = len(user.group(1))
        return (raw, "user") if size == len(raw) else (raw[:size] + REDACTED, None)
    return raw, None


def _mask_header_and_user_options(text: str) -> str:
    shown: list[str] = []
    cursor, carried = 0, None
    for start, end, decoded in _shell_words(text):
        raw = text[start:end]
        if carried == "header":
            word, carried = _masked_header_value(raw, decoded), None
        elif carried == "user":
            word, carried = REDACTED, None
        else:
            word, carried = _option_rewrite(raw, decoded)
        shown.append(text[cursor:start] + word)
        cursor = end
    return "".join(shown) + text[cursor:]


def redact_command_line(text: str) -> str:
    """Return a single-line shell command for display with its secret carriers masked.

    The command's structure (program, pipes, script paths, flag names and
    assignment names) stays readable.
    """
    text = _mask_header_and_user_options(text)
    text = _ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}={REDACTED}", text)
    shown: list[str] = []
    user_value = False
    for word in text.split(" "):
        flag, equals, _value = word.partition("=")
        if user_value:
            word, user_value = REDACTED, False
        elif word in _USER_FLAGS:
            user_value = True
        elif equals and flag in _USER_FLAGS:
            word = f"{flag}={REDACTED}"
        elif _GLUED_USER_FLAG_RE.match(word):
            word = f"{word[:2]}{REDACTED}"
        else:
            word = _INLINE_USERINFO_RE.sub(lambda match: f"{match.group(1)}{REDACTED}@", word)
        shown.append(word)
    return " ".join(shown)


def mask_known_values(text: str, values: Iterable[str]) -> str:
    """Replace every occurrence of each known secret value with ``[REDACTED]``.

    Values are replaced longest-first so a shorter secret that is a substring
    of a longer one cannot split it and leave its tail in cleartext.
    """
    if not text:
        return text
    redacted = text
    for value in sorted({v for v in values if v}, key=len, reverse=True):
        redacted = redacted.replace(value, REDACTED)
    return redacted


def _mask_parameters(text: str) -> str:
    """Mask every value of a ``name=value&...`` string (or the whole string)."""
    if "=" not in text:
        return CREDENTIAL_MASK
    return "&".join(
        f"{name}={CREDENTIAL_MASK}" if sep else name
        for name, sep, _value in (pair.partition("=") for pair in text.split("&"))
    )


# Scheme-less userinfo: ``user:secret@`` always (a colon before ``@`` is never
# SCP or ``name@marketplace`` syntax), and a bare ``token@`` before a dotted
# host with an optional numeric port and then ``/`` or the end.
_SCHEMELESS_USERINFO_RE = re.compile(
    r"^(?:[^/@\s:]+:[^/@\s]+@|[^/@\s:]+@(?=[^/:@\s]*\.[^/:@\s]*(?::\d+)?(?:/|$)))"
)


def redact_url_userinfo(url: str, *, drop_query: bool = False) -> str:
    """Return *url* for display without credentials.

    Removes ``user:password@`` userinfo and masks every query value (and
    ``key=value`` fragment values), since query parameters such as
    ``?token=`` or ``?sig=`` can carry credentials under any name or
    encoding. With ``drop_query`` the query is removed instead. A URL with
    nothing to remove is returned unchanged; a malformed URL that carries
    userinfo renders as a placeholder.
    """
    if not url:
        return url
    if "://" not in url:
        # Scheme-less userinfo has no netloc for urlsplit; SCP-style
        # ``git@host:path`` is left as written. The query and fragment are
        # still masked below.
        url = _SCHEMELESS_USERINFO_RE.sub("", url, count=1)
    try:
        parts = urlsplit(url)
        has_userinfo = "@" in (parts.netloc or "")
        has_fragment_values = "=" in parts.fragment
        if not (has_userinfo or parts.query or has_fragment_values):
            return url
        netloc = parts.netloc
        if has_userinfo:
            host = parts.hostname or ""
            if not host:
                return INVALID_URL_PLACEHOLDER
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port = parts.port
            netloc = f"{host}:{port}" if port is not None else host
        query = "" if drop_query or not parts.query else _mask_parameters(parts.query)
        fragment = _mask_parameters(parts.fragment) if has_fragment_values else parts.fragment
        return urlunsplit((parts.scheme, netloc, parts.path, query, fragment))
    except (TypeError, ValueError):
        return INVALID_URL_PLACEHOLDER


# A credential value shorter than this is masked only where it appears as a
# component (``key=value``, ``user:value@``), never as a bare substring.
_MIN_BARE_VALUE = 6


# Percent-decoding passes used to detect an encoded credential (QL ruling):
# decode until stable, at most this many times. Masking applies to raw text.
_MAX_DECODE_PASSES = 3


def _decodings(text: str) -> list[str]:
    """*text* and each successive percent-decoding until stable (bounded)."""
    forms = [text]
    for _ in range(_MAX_DECODE_PASSES):
        decoded = unquote(forms[-1])
        if decoded == forms[-1]:
            break
        forms.append(decoded)
    return forms


def is_hostile_encoding(text: str) -> bool:
    """Whether *text* still changes after ``_MAX_DECODE_PASSES`` percent-decodings.

    Detection stops at the bound, so a deeper encoding could hide a
    credential from it; such text is treated as hostile (fail closed).
    """
    last = _decodings(text)[-1]
    return unquote(last) != last


def _encodings(value: str) -> set[str]:
    """Every spelling of *value* a message may carry: decoded and re-encoded forms."""
    forms = set(_decodings(value))
    for form in list(forms):
        once = quote(form, safe="")
        every = ["".join(f"%{ord(ch):{case}}" for ch in form) for case in ("02X", "02x")]
        for encoded in (once, *every):
            forms.update({encoded, encoded.replace("%", "%25")})
    return forms - {""}


def _credential_components(source: str) -> list[tuple[str, str]]:
    """``(prefix, value)`` of each credential-bearing part of *source*.

    Userinfo (user and password) and every query or ``key=value`` fragment
    value. The source is also read percent-decoded (until stable, at most
    ``_MAX_DECODE_PASSES`` times), so an encoded ``%3Ftoken%3D`` is found;
    decoding serves detection only.
    """
    found: list[tuple[str, str]] = []
    for text in _decodings(source.strip()):
        userinfo = ""
        if "://" in text:
            netloc = text.split("://", 1)[1].split("/", 1)[0]
            userinfo = netloc.rpartition("@")[0]
        elif match := _SCHEMELESS_USERINFO_RE.match(text):
            userinfo = match.group(0)[:-1]
        user, _, password = userinfo.partition(":")
        found += [("", part) for part in (user, password) if part]
        try:
            parts = urlsplit(text)
        except ValueError:
            continue
        pieces = parts.query.split("&") if parts.query else []
        pieces += parts.fragment.split("&") if "=" in parts.fragment else []
        for piece in pieces:
            key, sep, value = piece.partition("=")
            if sep and value:
                found.append((f"{key}=", value))
            elif not sep and piece:
                found.append(("", piece))
    return found


def _spelled_pairs(components: Iterable[tuple[str, str]]) -> list[tuple[str, str]]:
    """Every ``(prefix spelling, value spelling)`` pair, longest first."""
    pairs: set[tuple[str, str]] = set()
    for prefix, value in components:
        prefixes = _encodings(prefix) if prefix else {""}
        pairs.update((spelled, form) for spelled in prefixes for form in _encodings(value))
    return sorted(pairs, key=lambda item: -len(item[0]) - len(item[1]))


def _mask_pairs(text: str, pairs: list[tuple[str, str]]) -> str:
    """*text* with each spelled component masked.

    A ``key=`` prefix spelling followed by a value spelling is masked at any
    value length; a value of ``_MIN_BARE_VALUE`` characters or more is also
    masked bare.
    """
    for prefix, form in pairs:
        if prefix:
            text = re.sub(
                re.escape(prefix) + re.escape(form),
                lambda match, size=len(prefix): f"{match.group(0)[:size]}{CREDENTIAL_MASK}",  # noqa: B008
                text,
                flags=re.I,
            )
        elif len(form) < _MIN_BARE_VALUE:
            text = text.replace(f"{form}@", "")
    for form in sorted({form for _, form in pairs}, key=len, reverse=True):
        if len(form) >= _MIN_BARE_VALUE:
            text = text.replace(form, CREDENTIAL_MASK)
    return text


def _mask_hostile(text: str, source: str) -> str:
    for form in sorted(set(_decodings(source)), key=len, reverse=True):
        text = text.replace(form, CREDENTIAL_MASK)
    return text


def _mask_components(text: str, source: str) -> str:
    """*text* with every credential-bearing component of *source* masked.

    A hostile (too deeply encoded) source is masked whole.
    """
    source = source.strip()
    if is_hostile_encoding(source):
        return _mask_hostile(text, source)
    return _mask_pairs(text, _spelled_pairs(_credential_components(source)))


def redact_source_echo(text: str, source: str) -> str:
    """*text* (a message about dependency *source*) with no credential of *source* in it.

    Parser messages repeat the source whole or in part. Every credential-bearing
    component of the source (userinfo, query and fragment values, in each
    spelling) is masked wherever it occurs, then any other credential-shaped
    substring is masked too.
    """
    if not text or not source:
        return redact_secrets(text) if text else text
    if source in text and not is_hostile_encoding(source.strip()):
        text = text.replace(source, redact_url_userinfo(source))
    return redact_secrets(_mask_components(text, source))


# Credential components of the sources and ``key=value`` refs declared in this
# run. Process output masks them as a backstop; the primary guarantee is
# ``redact_source_echo`` at each echo site. Files keep the declared ref. Git allows ``=`` in a ref, so such
# a ref installs.
_PARAMETER_REF_RE = re.compile(r"^([A-Za-z_][\w.-]*)=(.+)$")
_declared_components: set[tuple[str, str]] = set()
_declared_hostile: set[str] = set()
_declared_pairs: list[tuple[str, str]] = []


def _declare(components: Iterable[tuple[str, str]]) -> None:
    before = len(_declared_components)
    _declared_components.update(components)
    if len(_declared_components) != before:
        _declared_pairs[:] = _spelled_pairs(_declared_components)


def note_declared_source(source: str | None, *, structural: frozenset[str] = frozenset()) -> None:
    """Record the credential components of *source* for output masking.

    Userinfo and every query value are recorded, except the values of the
    *structural* keys the source form defines (Azure Repos ``path``,
    ``version``; GitLab ``ref_type``), which name a folder or ref and stay
    readable. The ``#`` fragment is the ref, recorded by ``note_declared_ref``
    only when it is secret-shaped: a resolved ref prints as written.
    """
    source = (source or "").strip()
    if source and is_hostile_encoding(source):
        _declared_hostile.add(source)
        return
    _declare(
        (prefix, value)
        for prefix, value in _credential_components(source.partition("#")[0])
        if prefix[:-1].lower() not in structural
    )


def note_declared_ref(ref: str | None) -> None:
    """Record a ``key=value`` *ref* whose value must not reach the output.

    The value is masked when its key names a credential or it is at least
    ``_MIN_BARE_VALUE`` characters long; ``release=2`` prints as written.
    """
    match = _PARAMETER_REF_RE.match(ref or "")
    if not match:
        return
    key, value = match.groups()
    if len(value) >= _MIN_BARE_VALUE or redact_secrets(f"{key}={value}") != f"{key}={value}":
        _declare([(f"{key}=", value)])


def mask_declared_values(text: str) -> str:
    """*text* with every recorded credential component masked (output backstop)."""
    if not (_declared_pairs or _declared_hostile) or not isinstance(text, str) or not text:
        return text
    for source in sorted(_declared_hostile, key=len, reverse=True):
        text = _mask_hostile(text, source)
    return _mask_pairs(text, _declared_pairs)


def forget_declared_values() -> None:
    """Clear the recorded components (one CLI run is one process)."""
    _declared_components.clear()
    _declared_hostile.clear()
    _declared_pairs.clear()


class _MaskingStream:
    """A text stream that masks recorded credential components on write."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def write(self, text: Any) -> Any:
        return self._stream.write(mask_declared_values(text))

    def writelines(self, lines: Iterable[Any]) -> None:
        self._stream.writelines(mask_declared_values(line) for line in lines)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def mask_process_output() -> None:
    """Route ``sys.stdout`` and ``sys.stderr`` through the declared-value masker.

    A backstop behind ``redact_source_echo`` at each echo site. It cannot see
    a value split across writes (for example by line wrapping), the output of
    a child process such as git, or a stream a library rebuilds around the
    underlying buffer (an ASCII stream encoding, the Windows console). Costs
    one check per write while nothing is recorded.
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and not isinstance(stream, _MaskingStream):
            setattr(sys, name, _MaskingStream(stream))


def is_credential_key(key: str) -> bool:
    """Return whether configuration *key* names a stored credential value."""
    last = key.rsplit(".", 1)[-1].strip().lower()
    return last in _CREDENTIAL_KEY_SEGMENTS or last.endswith(_CREDENTIAL_KEY_SUFFIXES)


def render_credential_value(value: object) -> str:
    """Render a stored credential: a fixed mask when present, ``Not set`` otherwise."""
    if value is None or value == "":
        return NOT_SET
    return CREDENTIAL_PRESENT


def render_config_value(key: str, value: object) -> str:
    """Render one configuration value for command output.

    Credential keys render through :func:`render_credential_value`. Any other
    value renders as text with URL userinfo and labelled secrets removed.
    """
    if is_credential_key(key):
        return render_credential_value(value)
    if value is None:
        return NOT_SET
    if isinstance(value, bool):
        return "true" if value else "false"
    text = _EMBEDDED_URL_RE.sub(lambda match: redact_url_userinfo(match.group(0)), str(value))
    return redact_secrets(text)


__all__ = [
    "CREDENTIAL_MASK",
    "CREDENTIAL_PRESENT",
    "NOT_SET",
    "REDACTED",
    "SECRET_RE",
    "is_credential_key",
    "mask_known_values",
    "redact_secrets",
    "redact_url_userinfo",
    "render_config_value",
    "render_credential_value",
]
