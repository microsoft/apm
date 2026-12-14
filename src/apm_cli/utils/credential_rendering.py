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
* :func:`shape_command_line` / :func:`shape_argv` / :func:`shape_url` -- a shell
  command, argument vector or URL for display: its structure, values masked.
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


# How a hook command prints (#5990, AUD rule S-1 v2): an allowlist of its
# structure. Operators, the program word of each segment, leading NAME= names,
# flag names, no-argument short flags, header names, URL scheme and host,
# $VAR references and script paths are shown; every other word is the
# placeholder, so no value can leak whatever its quoting or shape. Accepted
# residuals (AUD): a bare program word that is itself a secret, a script path,
# a $NAME-shaped token and a URL host print verbatim.
COMMAND_PLACEHOLDER = REDACTED
_COMMAND_OPERATORS = ";&|<>()"
# Operators that start a new command; a redirection's next word is a file.
_COMMAND_SEGMENT_STARTS = frozenset({";", "|", "||", "&&", "&", "(", ")"})
# Short-flag letters that never take a value (curl/common CLIs): only a
# cluster of these prints whole, so a glued value (-pABC) never does.
_COMMAND_NOARG_LETTERS = frozenset("fsSLvkiIqxnNtTe")
_COMMAND_HEADER_FLAGS = frozenset({"-H", "--header", "--proxy-header"})
# PowerShell parameter NAMES (whole word, any case; AUD closed list): shown,
# their argument judged by the normal rules.
_COMMAND_POWERSHELL_NAMES = frozenset(
    {
        "-file",
        "-command",
        "-noprofile",
        "-noninteractive",
        "-nologo",
        "-executionpolicy",
        "-windowstyle",
        "-encodedcommand",
    }
)
_COMMAND_HEADER_NAME_RE = re.compile(r"^\s*([A-Za-z0-9-]+)\s*:")
_COMMAND_NAME_RE = re.compile(r"^[A-Za-z0-9_.+-]+$")
_COMMAND_ASSIGNMENT_RE = re.compile(r"^([A-Za-z_]\w*)=")
_COMMAND_URL_RE = re.compile(r"^([A-Za-z][\w+.-]*)://(?:[^/@?#]*@)?([^/?#:]+(?::\d+)?)(.*)$")
_COMMAND_REFERENCE_RE = re.compile(r"^\$\{?[A-Za-z_]\w*\}?$")
_COMMAND_SCRIPT_RE = re.compile(
    r"^(\$\{?\w+\}?|~|\.{1,2}|[A-Za-z]:)?[\\/]?([\w.@+-]+[\\/])*[\w.@+-]+"
    r"\.(sh|bash|zsh|py|js|mjs|cjs|ts|ps1|rb|pl)$"
)
_COMMAND_PROGRAM_MAX = 32
_COMMAND_CLUSTER_MAX = 5
# A printed command is one linear pass over at most this many characters; a
# longer one ends in "(truncated)" and its cut word never shows (#5990 v9).
COMMAND_DISPLAY_CAP = 4096
_COMMAND_TRUNCATED = "(truncated)"
# Stands for one masked $(...), `...` or $'...' span; never printed.
_COMMAND_SUBSTITUTION = "\x00"
# A plain `Name:value` argument (an httpie-style header): the name shows.
_COMMAND_PLAIN_HEADER_RE = re.compile(r"^([A-Za-z][A-Za-z0-9-]+):(?!//)")
# A Windows path (C:\\x or a\\b, outside quotes) lexes without
# POSIX escapes, so the path is read whole instead of losing its separators.
_COMMAND_QUOTED_RE = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
_COMMAND_WINDOWS_PATH_RE = re.compile(r"(?:[A-Za-z]:|\w)\\[A-Za-z0-9]")


def _command_program(word: str) -> bool:
    return bool(_COMMAND_NAME_RE.match(word)) and len(word) <= _COMMAND_PROGRAM_MAX


def _command_operator(word: str) -> bool:
    return bool(word) and set(word) <= set(_COMMAND_OPERATORS)


def _command_header(value: str) -> str:
    """A header argument: its name kept, its value masked."""
    name = _COMMAND_HEADER_NAME_RE.match(value)
    return f"'{name.group(1)}: {COMMAND_PLACEHOLDER}'" if name else COMMAND_PLACEHOLDER


def _command_header_cluster(word: str) -> bool:
    """``-sSLH``: no-argument letters ending in ``H``, so the next word is a header."""
    letters = word[1:]
    return (
        len(word) <= _COMMAND_CLUSTER_MAX
        and letters.endswith("H")
        and set(letters[:-1]) <= _COMMAND_NOARG_LETTERS
    )


def _command_short_flag(word: str) -> str:
    if len(word) == 2 or _command_header_cluster(word) or word.lower() in _COMMAND_POWERSHELL_NAMES:
        return word
    if word.startswith("-H"):
        return f"-H{_command_header(word[2:])}"
    if len(word) <= _COMMAND_CLUSTER_MAX and set(word[1:]) <= _COMMAND_NOARG_LETTERS:
        return word
    return f"{word[:2]}{COMMAND_PLACEHOLDER}"


def _substitution_end(text: str, start: int) -> int:
    """End of the ``$(...)``, backtick or ``$'...'`` span at *start*; the text end if open.

    Nesting, quotes and backslash escapes are followed, so the span never ends
    at an inner or escaped closer.
    """
    end = len(text)
    if text[start] == "`" or text.startswith("$'", start):
        closer = "`" if text[start] == "`" else "'"
        index = start + (1 if closer == "`" else 2)
        while index < end:
            if text[index] == "\\":
                index += 2
            elif text[index] == closer:
                return index + 1
            else:
                index += 1
        return end
    depth, index = 0, start + 1
    while index < end:
        char = text[index]
        if char == "\\":
            index += 2
        elif char in "'\"":
            index = _quoted_end(text, index)
        else:
            depth += (char == "(") - (char == ")")
            index += 1
            if depth == 0:
                return index
    return end


def _quoted_end(text: str, start: int) -> int:
    quote, index, end = text[start], start + 1, len(text)
    while index < end and text[index] != quote:
        index += 2 if quote == '"' and text[index] == "\\" else 1
    return min(index + 1, end)


def _mask_substitutions(text: str) -> str:
    """Replace every command substitution and ANSI-C string with one masked mark."""
    shown: list[str] = []
    index, end = 0, len(text)
    while index < end:
        if text.startswith(("$(", "$'"), index) or text[index] == "`":
            shown.append(_COMMAND_SUBSTITUTION)
            index = _substitution_end(text, index)
        else:
            shown.append(text[index])
            index += 1
    return "".join(shown)


def _command_masked(word: str, assignment: re.Match[str] | None, program: bool) -> str:
    """A word holding a masked substitution, or past the cap: only its name may show."""
    name, equals, _value = word.partition("=")
    if assignment and program:
        return f"{assignment.group(1)}={COMMAND_PLACEHOLDER}"
    if equals and name.startswith("--") and _COMMAND_NAME_RE.match(name[2:] or "-"):
        return f"{name}={COMMAND_PLACEHOLDER}"
    return COMMAND_PLACEHOLDER


def _command_long_flag(word: str) -> str:
    name, equals, value = word.partition("=")
    if not _COMMAND_NAME_RE.match(name[2:] or "-"):
        return COMMAND_PLACEHOLDER
    if not equals:
        return name
    shown = _command_header(value) if name in _COMMAND_HEADER_FLAGS else COMMAND_PLACEHOLDER
    return f"{name}={shown}"


def _command_bare(word: str, program: bool, after_flag: bool) -> str:
    """A word that is not an operator, flag or assignment."""
    url = shape_url(word)
    if url is not None:
        return url
    if _COMMAND_REFERENCE_RE.match(word) or _COMMAND_SCRIPT_RE.match(word):
        return word
    plain_header = _COMMAND_PLAIN_HEADER_RE.match(word)
    if plain_header and not program and not after_flag:
        return f"{plain_header.group(1)}:{COMMAND_PLACEHOLDER}"
    return word if program and _command_program(word) else COMMAND_PLACEHOLDER


def _command_word(word: str, program: bool, header: bool, after_flag: bool = False) -> str:
    if _command_operator(word):
        return word
    if header:
        return _command_header(word)
    assignment = _COMMAND_ASSIGNMENT_RE.match(word)
    if _COMMAND_SUBSTITUTION in word or len(word) > COMMAND_DISPLAY_CAP:
        return _command_masked(word, assignment, program)
    if assignment and program:
        return f"{assignment.group(1)}={COMMAND_PLACEHOLDER}"
    if word.startswith("--"):
        return _command_long_flag(word)
    if word.startswith("-") and len(word) > 1:
        return _command_short_flag(word)
    return _command_bare(word, program, after_flag)


def is_variable_reference(text: str) -> bool:
    """Whether *text* is only a ``$NAME`` or ``${NAME}`` reference (shown as written)."""
    return bool(_COMMAND_REFERENCE_RE.match(text.strip()))


def shape_url(text: str) -> str | None:
    """Return a URL as ``scheme://host[:port]``, plus the placeholder for any path or query.

    Userinfo, path, query and fragment are never shown. ``None`` when *text*
    is not a URL.
    """
    url = _COMMAND_URL_RE.match(text)
    if url is None:
        return None
    rest = "" if url.group(3) in ("", "/") else f"/{COMMAND_PLACEHOLDER}"
    return f"{url.group(1)}://{url.group(2)}{rest}"


def shape_argv(words: Iterable[str]) -> str:
    """Return an argument vector as its structure (the S-1 rules), every value masked.

    Each element is one word, never split again, so an argument holding spaces
    is judged whole. Adjacent placeholders print as one.
    """
    shown: list[str] = []
    program, header, after_flag = True, False, False
    for word in words:
        rendered = _command_word(word, program, header, after_flag)
        if not (rendered == COMMAND_PLACEHOLDER and shown and shown[-1] == rendered):
            shown.append(rendered)
        header = word in _COMMAND_HEADER_FLAGS or (
            word.startswith("-") and not word.startswith("--") and _command_header_cluster(word)
        )
        after_flag = word.startswith("-") and len(word) > 1
        if word in _COMMAND_SEGMENT_STARTS:
            program = True
        elif _command_operator(word):
            program = False  # a redirection: its next word is a file
        elif program and not _COMMAND_ASSIGNMENT_RE.match(word):
            program = False
    return " ".join(shown)


def shape_command_line(text: str) -> str:
    """Return a single-line shell command as its structure, every value a placeholder.

    Shown: operators, each segment's program word (a plain name of at most 32
    characters, or a script path), the names of leading ``NAME=`` assignments,
    ``--flag`` names, short flags of up to four letters, a URL's scheme and
    host, ``$VAR`` references and script paths. Every ``$(...)``, backtick and
    ``$'...'`` span is masked whole, to its real closer. At most
    :data:`COMMAND_DISPLAY_CAP` characters are read; a longer command ends in
    ``(truncated)`` and its cut word is masked. A command that does not lex
    shows its program word, if plain, and the placeholder.
    """
    import shlex

    truncated = len(text) > COMMAND_DISPLAY_CAP
    text = _mask_substitutions(text[:COMMAND_DISPLAY_CAP])
    windows = _COMMAND_WINDOWS_PATH_RE.search(_COMMAND_QUOTED_RE.sub("", text))
    try:
        lexer = shlex.shlex(text, posix=not windows, punctuation_chars=_COMMAND_OPERATORS)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        first = text.strip().split(" ", 1)[0]
        words = [first, _COMMAND_SUBSTITUTION] if _command_program(first) else []
        shown = shape_argv(words) or COMMAND_PLACEHOLDER
        return f"{shown} {_COMMAND_TRUNCATED}" if truncated else shown
    if truncated and words:
        words[-1] = _COMMAND_SUBSTITUTION  # the cut word never shows
    shown = shape_argv(words)
    return f"{shown} {_COMMAND_TRUNCATED}" if truncated else shown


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


def _access_shaped_ref(ref: str | None) -> tuple[str, str] | None:
    """``(key, value)`` when *ref* is a ``key=value`` ref whose value is a credential.

    The value counts when its key names a credential or it is at least
    ``_MIN_BARE_VALUE`` characters long; ``release=2`` does not.
    """
    match = _PARAMETER_REF_RE.match(ref or "")
    if not match:
        return None
    key, value = match.groups()
    if len(value) >= _MIN_BARE_VALUE or redact_secrets(f"{key}={value}") != f"{key}={value}":
        return key, value
    return None


def note_declared_ref(ref: str | None) -> None:
    """Record a ``key=value`` *ref* whose value must not reach the output.

    The value is masked when its key names a credential or it is at least
    ``_MIN_BARE_VALUE`` characters long; ``release=2`` prints as written.
    """
    shaped = _access_shaped_ref(ref)
    if shaped is not None:
        key, value = shaped
        _declare([(f"{key}=", value)])


def display_ref(ref: str | None) -> str:
    """*ref* for display, with the value of a credential-shaped ``key=value`` ref masked.

    Display-only: a branch, tag or commit prints as written, and the
    lockfile keeps the exact ref.
    """
    shaped = _access_shaped_ref(ref)
    if shaped is None:
        return ref or ""
    return f"{shaped[0]}={CREDENTIAL_MASK}"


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
