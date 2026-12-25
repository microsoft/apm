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

import os
import re
import shlex
import sys
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

CREDENTIAL_MASK = "********"
CREDENTIAL_PRESENT = f"{CREDENTIAL_MASK} (set)"
NOT_SET = "Not set"
REDACTED = "[REDACTED]"
# What ``apm pack`` writes in place of an MCP secret it withholds from a bundle.
PACK_REDACTED = "***REDACTED***"
# A value that is only a reference to one held elsewhere (``${VAR}``, ``${env:VAR}``,
# ``${{ ns.name }}`` or ``$VAR``): it names a secret, it never holds one. The one owner
# of that shape for display masking and for pack's credential stripping.
PURE_REFERENCE_RE = re.compile(
    r"^(?:\$\{\{\s*[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_-]*)*\s*\}\}"
    r"|\$\{env:[A-Za-z_][A-Za-z0-9_]*\}|\$\{[A-Za-z_][A-Za-z0-9_]*\}"
    r"|\$[A-Za-z_][A-Za-z0-9_]*)$"
)


def is_pure_reference(value: object) -> bool:
    """Whether *value* is, as written, only a reference to a value held elsewhere."""
    return isinstance(value, str) and PURE_REFERENCE_RE.fullmatch(value) is not None


INVALID_URL_PLACEHOLDER = "<redacted-url>"

# Every GitLab token prefix GitLab documents
# (https://docs.gitlab.com/security/tokens/#token-prefixes). A routable token is
# ``<prefix><base64url payload>.<version>.<payload length><crc32>``, so a whole token
# runs on through ``.`` and ``-``; it ends on a letter, digit, ``_`` or ``-``, so a
# sentence's closing period stays outside it. The one owner of the GitLab token shape.
GITLAB_TOKEN_PREFIXES = (
    "glpat-",
    "gloas-",
    "gldt-",
    "glrt-",
    "glrtr-",
    "glcbt-",
    "gljsrt-",
    "glptt-",
    "glft-",
    "glimt-",
    "glagent-",
    "glwt-",
    "glsoat-",
    "glffct-",
)


def gitlab_token_pattern(min_body: int = 20, separator: str = "-") -> str:
    """A regex fragment for one whole GitLab token whose body has at least *min_body* chars."""
    names = sorted((prefix[2:-1] for prefix in GITLAB_TOKEN_PREFIXES), key=len, reverse=True)
    return rf"gl(?:{'|'.join(names)}){separator}[A-Za-z0-9_.-]{{{min_body - 1},}}[A-Za-z0-9_-]"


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
    r"\b" + gitlab_token_pattern() + r"|"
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

# Free-text userinfo rule, one owner for every free-text redactor: a ``user:``
# userinfo runs to the last ``@`` on its line (a later ``@`` on the same line is
# masked too).
_FREE_TEXT_USERINFO_SPAN = r"[^/@\s:]*:[^/\n'\"]*@"
FREE_TEXT_USERINFO = f"(?:{_FREE_TEXT_USERINFO_SPAN})?"
# scp-like ``user:pass@host:``: once per token, after an optional ``key=``.
_SCP_USERINFO_RE = re.compile(
    r"(https?://)[^/@\s]+@|(?<![^\s'\"<>])((?>[^\s'\"<>@:]*[^\w\s'\"<>@.:-])?)"
    r"[\w.-]+:(?!//)[^\s'\"<>]+@(?=[\w.-]+:)"
)

# A URL embedded anywhere in free text, e.g. ``--endpoint=https://...``.
_EMBEDDED_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://" + FREE_TEXT_USERINFO + r"[^\s'\"<>]+")


# Any ``scheme://`` userinfo in free text: a ``user:`` part by the rule above,
# otherwise a bare ``name@`` up to the first ``@``.
_TEXT_URL_USERINFO_RE = re.compile(
    r"\b([A-Za-z][\w+.-]*://)(?:" + _FREE_TEXT_USERINFO_SPAN + r"|[^/?#\s@:]+@)"
)


def mask_scp_userinfo(text: str, mask: str = "***") -> str:
    """Mask scp-like ``user:pass@`` userinfo in free *text* as ``<mask>@``."""
    return _SCP_USERINFO_RE.sub(lambda m: f"{m.group(1) or ''}{m.group(2) or ''}{mask}@", text)


def mask_text_userinfo(text: str, mask: str = "***") -> str:
    """Mask every URL and scp-like userinfo in free *text* as ``<mask>@``, keeping
    the host (the shared free-text rule for text that is not rendered as URLs)."""
    shown = _TEXT_URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}{mask}@", text)
    return mask_scp_userinfo(shown, mask)


# Last dotted segment of a configuration key that names a stored secret.
_CREDENTIAL_KEY_SEGMENTS = frozenset({"token", "password", "secret", "pat", "api-key", "apikey"})
_CREDENTIAL_KEY_SUFFIXES = ("-token", "_token", "-password", "_password", "-secret", "_secret")


def mask_resolved_values(text: Any) -> Any:
    """The output sink owner (#6768): *text* with every resolved credential value
    (``utils/secret_registry.py``) replaced by ``[REDACTED]``; any other value as is.

    Every output sink renders through it: the console helpers, the logging filter
    (via :func:`redact_secrets`), the JSON document, captured child-process
    diagnostics and the process output stream. Only a resolution point imports
    the registry, so a run that resolved no credential never loads it and its
    output keeps every byte. Cost: one ``sys.modules`` lookup per rendered text,
    then one substring scan per registered form.
    """
    # A registry another thread is still importing has registered nothing yet.
    registry = sys.modules.get("apm_cli.utils.secret_registry")
    mask_registered = getattr(registry, "mask_registered", None)
    if mask_registered is None or not isinstance(text, str):
        return text
    return mask_registered(text, REDACTED)


def mask_diagnostic_userinfo(text: str) -> str:
    """Git diagnostics' free-text masking: resolved credential values, then scp userinfo."""
    return mask_scp_userinfo(mask_resolved_values(text))


class RegistersResolvedCredential:
    """Base for a resolved-credential record with ``token`` and ``username`` fields.

    Constructing one registers its value with ``utils/secret_registry.py`` (#6768),
    so ``AuthContext`` registers every value the resolver hands out. The registry
    is imported only when there is a value.
    """

    def __post_init__(self) -> None:
        token = getattr(self, "token", None)
        if token:
            from .secret_registry import register_secret

            register_secret(token, username=getattr(self, "username", None))


def redact_secrets(text: str) -> str:
    """Replace every resolved credential value, and every credential-shaped substring,
    in *text* with ``[REDACTED]``."""
    text = mask_resolved_values(text)
    flagged = _SECRET_FLAG_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}{REDACTED}", text)
    return SECRET_RE.sub(REDACTED, flagged)


def redact_embedded_urls(text: object, *, drop_query: bool = False) -> str:
    """Apply :func:`redact_url_userinfo` to every URL embedded in free *text* (any value)."""
    if text is None:
        return text
    text = str(text)
    shown = _EMBEDDED_URL_RE.sub(
        lambda match: redact_url_userinfo(match.group(0), drop_query=drop_query), text
    )
    return mask_scp_userinfo(shown)


# How a command prints (#5990, #6280): a positive allowlist. A command shows
# as written only when every word is a plain literal (letters, digits, ``.``,
# ``_``, ``-`` and ``/``; no expansion, quoting, redirection, substitution,
# here-document, continuation or operator) and none reads as a credential.
# Otherwise only its program word and the placeholder show. No shell form is
# parsed, so no unparsed form can leak.
COMMAND_PLACEHOLDER = REDACTED
# A printed command reads at most this many characters; a longer one shows only
# its program word, the placeholder and "(truncated)" (#5990 v9).
COMMAND_DISPLAY_CAP = 4096
COMMAND_TRUNCATED = "(truncated)"
_COMMAND_NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")
_COMMAND_PROGRAM_MAX = 32
_COMMAND_URL_RE = re.compile(r"([A-Za-z][\w+.-]*)://(?:[^/?#]*@)?([^/?#:@\s]+(?::\d+)?)(.*)")
_PLAIN_HOST_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?")
_COMMAND_REFERENCE_RE = re.compile(r"\$\{?[A-Za-z_]\w*\}?")
_COMMAND_SCRIPT_RE = re.compile(
    r"(\.{1,2}/)?([\w.-]+/)*[\w.-]+\.(sh|bash|zsh|py|js|mjs|cjs|ts|ps1|rb|pl)", re.ASCII
)
# The only URL schemes a displayed URL may keep; any other shows as the placeholder.
_SHOWN_URL_SCHEMES = frozenset({"http", "https", "git", "ssh"})
# A plain operand: never an option (its value is unknowable), never an
# absolute path; at most 128 characters.
_PLAIN_OPERAND_RE = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._/-]*")
_PLAIN_WORD_MAX = 128
# A segment that reads as a token: dotless, 20+ characters with letters and
# digits, or one mixing upper case, lower case and digits.
_COMMAND_TOKEN_SEGMENT = re.compile(
    r"^(?:(?=[^.]*[0-9])(?=[^.]*[A-Za-z])[^.]{20,}"
    r"|(?=.*[0-9])(?=.*[a-z])(?=.*[A-Z]).+)$"
)
_PROJECT_ROOT_RE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))(.*)", re.DOTALL)
# A word naming a credential (``token``, ``api-key``, ``Bearer``).
_CREDENTIAL_WORD_RE = re.compile(
    r"(?:[A-Za-z0-9]+[-_])*"
    r"(?:token|password|passwd|secret|auth|authorization|api[-_]?key|apikey|credentials?|pat)"
    r"(?:[-_][A-Za-z0-9]+)*"
    r"|bearer|basic|digest|negotiate",
    re.IGNORECASE,
)


def _project_root_word(word: str) -> bool:
    """``${CLAUDE_PROJECT_DIR}`` alone or before ``/`` and a plain relative path with no ``..``.

    One pair of double quotes around the whole word is allowed (APM deploys Claude
    hook paths that way); the quoted text must itself pass, so nothing else expands.
    """
    if len(word) > 2 and word[0] == word[-1] == '"':
        word = word[1:-1]
    # Harness-documented project-root variables (#6280 amendment 1), a closed list
    # owned by HookIntegrator: shown by name, never expanded.
    from apm_cli.integration.hook_integrator import CLAUDE_PROJECT_DIR

    match = _PROJECT_ROOT_RE.fullmatch(word)
    if match is None or (match.group(1) or match.group(2)) != CLAUDE_PROJECT_DIR:
        return False
    rest = match.group(3)
    if not rest:
        return True
    path = rest[1:]
    return (
        rest.startswith("/")
        and bool(path)
        and ".." not in path.split("/")
        and _PLAIN_OPERAND_RE.fullmatch(path) is not None
        and not _credential_shaped(path)
    )


def _command_program(word: str) -> bool:
    """A program word that may show: a plain name of at most 32 characters, or a script path."""
    if len(word) > _PLAIN_WORD_MAX:
        return False
    if _project_root_word(word):
        return True
    if _credential_shaped(word):
        return False
    plain_name = _COMMAND_NAME_RE.fullmatch(word) and len(word) <= _COMMAND_PROGRAM_MAX
    return bool(plain_name or _COMMAND_SCRIPT_RE.fullmatch(word))


def _credential_shaped(word: str) -> bool:
    """Whether any part of *word* reads as a credential or a token."""
    if SECRET_RE.search(word):
        return True
    if any(_COMMAND_TOKEN_SEGMENT.fullmatch(part) for part in word.split("/")):
        return True
    # Each dot-separated part is judged too, so an extension never hides a token.
    parts = [part for part in re.split(r"[/.]", word) if part]
    return any(_COMMAND_TOKEN_SEGMENT.fullmatch(part) for part in parts) or any(
        _CREDENTIAL_WORD_RE.fullmatch(part) for part in parts
    )


def _plain_operand(word: str) -> bool:
    if len(word) > _PLAIN_WORD_MAX:
        return False
    if _project_root_word(word):
        return True
    return _PLAIN_OPERAND_RE.fullmatch(word) is not None and not _credential_shaped(word)


def _masked(first: str | None) -> str:
    """The masked form: the program word, when it may show, and the placeholder."""
    head = first if first and _command_program(first) else ""
    return f"{head} {COMMAND_PLACEHOLDER}".strip()


def _allowlisted(words: list[str], program: bool) -> str:
    """*words* as written when all are plain literals; else :func:`_masked`."""
    if not words:
        return ""
    first, rest = (words[0], words[1:]) if program else (None, words)
    if (first is None or _command_program(first)) and all(_plain_operand(w) for w in rest):
        return " ".join(words)
    return _masked(first)


def is_variable_reference(text: str) -> bool:
    """Whether *text* is only a ``$NAME`` or ``${NAME}`` reference (shown as written)."""
    return bool(_COMMAND_REFERENCE_RE.fullmatch(text.strip()))


def shape_url(text: str) -> str | None:
    """Return a URL as ``scheme://host[:port]``, plus the placeholder for any path or query.

    Userinfo, path, query and fragment are never shown. ``None`` when *text*
    is not a URL.
    """
    url = _COMMAND_URL_RE.fullmatch(text)
    if url is None:
        return None
    host = url.group(2)
    if url.group(1).lower() not in _SHOWN_URL_SCHEMES:
        return COMMAND_PLACEHOLDER  # a scheme outside the closed list may itself be a secret
    name = host.partition(":")[0]
    # Each DNS label is judged alone (one match per label), so dots never hide a token.
    labels = (name, *name.split("."))
    if not _PLAIN_HOST_RE.fullmatch(host) or any(map(_credential_shaped, labels)):
        return COMMAND_PLACEHOLDER  # a host must be a plain DNS name: nothing else shows
    rest = "" if url.group(3) in ("", "/") else f"/{COMMAND_PLACEHOLDER}"
    return f"{url.group(1)}://{host}{rest}"


def shape_argv(words: Iterable[str], *, program: bool = True) -> str:
    """An argument vector as written when every element is a plain literal (#6280).

    Each element is judged whole, never split again, so an element holding a
    space or any shell character is not plain. Otherwise the program word (when
    *program* and it may show) and the placeholder. *program* is False for an
    argument list with no program word.
    """
    return redact_secrets(_allowlisted([str(word) for word in words], program))


def shape_command_line(text: str) -> str:
    """A shell command line as written when every word is a plain literal (#6280).

    Words are split on spaces and tabs only; a line with any other character
    (quotes, ``$``, backticks, backslashes, operators, redirections, ``#``,
    globs, ``=``, ``:``, ``@``, a line break) is not plain, nor is an option or
    an absolute-path operand, nor a word that reads as a credential. Such a line
    shows only its program word and the placeholder. At most
    :data:`COMMAND_DISPLAY_CAP` characters are read; a longer line is never
    shown as written and ends in ``(truncated)``.

    A Windows path word is judged by its POSIX spelling on every branch (J13): a
    relative one (``.apm\\x``) prints as written, a drive- or UNC-anchored one is
    absolute and masks like ``/x/y``. Credential masking still applies after this.
    """
    if len(text) > COMMAND_DISPLAY_CAP:
        # The last word read may be cut: it never shows, even as the program word.
        head = text[:COMMAND_DISPLAY_CAP].split(None, 2)
        return f"{_masked_as_written(head[0] if len(head) > 1 else None)} {COMMAND_TRUNCATED}"
    head = text.split(None, 1)[:1]
    first = head[0] if head else None
    if any(char.isspace() and char not in " \t" for char in text):
        return _masked_as_written(first)
    words = text.split()
    if len(words) == 1 and (url := shape_url(words[0])) is not None:
        return url  # a lone URL (an http hook's url) is no command: scheme and host only
    judged = [_posix_path_spelling(word) for word in words]
    shown = _allowlisted(judged, True)
    if shown == " ".join(judged):
        shown = " ".join(words)
    else:
        shown = _program_as_written(shown, judged[0], words[0])
    return redact_secrets(shown)


def _masked_as_written(first: str | None) -> str:
    """:func:`_masked` judged on *first*'s POSIX spelling, the program word as written."""
    if first is None:
        return _masked(None)
    judged = _posix_path_spelling(first)
    return _program_as_written(_masked(judged), judged, first)


def _program_as_written(shown: str, judged: str, written: str) -> str:
    """*shown* (a masked form) with its judged program word back in its written spelling."""
    if shown.startswith(f"{judged} "):
        return written + shown[len(judged) :]
    return shown


# A Windows path: an optional drive (``C:\\``) or UNC (``\\\\server\\``) anchor, then
# plain segments joined by either separator, with an optional trailing separator.
_WINDOWS_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]|[\\/]{2}[A-Za-z0-9._-]+[\\/])?"
    r"(?:[A-Za-z0-9._-]+[\\/])*[A-Za-z0-9._-]*",
    re.ASCII,
)


def _posix_path_spelling(word: str) -> str:
    """*word* with ``/`` for ``\\`` when it is a Windows path, so the plain-operand rule
    judges it as POSIX would; the anchor is kept (``C:/x``, ``//srv/x``), so an absolute
    path stays absolute. Any other word unchanged (J13).

    A POSIX shell reads ``to\\ken`` as ``token``: a word whose unescaped spelling holds
    a credential label or a known secret prefix is never a path, so it stays unchanged
    and masks. The prefix is also sought from each former separator on, since
    ``.apm\\gh\\p_...`` reads as ``.apmghp_...`` with no word boundary before ``ghp_``
    (one regex search per segment). Token shape is judged on the path segments, as for
    POSIX. A word past :data:`_PLAIN_WORD_MAX` never shows, so it is returned unchanged
    before any scan.
    """
    if len(word) > _PLAIN_WORD_MAX or "\\" not in word:
        return word
    if _WINDOWS_PATH_RE.fullmatch(word) is None:
        return word
    segments = word.split("\\")
    unescaped = "".join(segments)
    parts = [part for part in re.split(r"[/.]", unescaped) if part]
    if any(SECRET_RE.search("".join(segments[i:])) for i in range(len(segments))) or any(
        map(_CREDENTIAL_WORD_RE.fullmatch, parts)
    ):
        return word
    return word.replace("\\", "/")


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
    """Mask every value of a ``name=value&...`` string (or the whole string).

    A bare component (no ``=``) is a value too, so it is masked; an empty
    component stays empty (#6135).
    """
    if "=" not in text:
        return CREDENTIAL_MASK
    return "&".join(
        f"{name}={CREDENTIAL_MASK}" if sep else (CREDENTIAL_MASK if name else "")
        for name, sep, _value in (pair.partition("=") for pair in text.split("&"))
    )


# A Windows drive or UNC path is a local path, never userinfo.
_LOCAL_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
# A scheme-less host after a bare ``token@``: dotted, optional numeric port.
_SCHEMELESS_HOST_RE = re.compile(r"[^/:@\s]*\.[^/:@\s]*(?::\d+)?")


def schemeless_userinfo(source: str) -> str:
    """The userinfo of a scheme-less *source*, without its ``@``; ``""`` if none.

    The one parse of scheme-less userinfo: it ends at the last ``@`` before the
    first ``/``, ``?`` or ``#`` after the first ``@``, so a password holding
    ``@``, ``?`` or ``#`` is never split. ``user:secret@`` always counts (a
    colon before ``@`` is never SCP or ``name@marketplace`` syntax); a bare
    ``token@`` counts before a dotted host with an optional numeric port.
    """
    first_at = source.find("@")
    if first_at <= 0 or "/" in source[:first_at] or _LOCAL_PATH_RE.match(source):
        return ""
    found = [i for i in (source.find(c, first_at) for c in "/?#") if i != -1]
    end = min(found) if found else len(source)
    last_at = source.rfind("@", 0, end)
    userinfo, host = source[:last_at], source[last_at + 1 : end]
    # Whitespace or control characters inside userinfo are still credentials.
    if ":" in userinfo or _SCHEMELESS_HOST_RE.fullmatch(host):
        return userinfo
    return ""


# ``scheme://``, everything up to the last ``@``, then the rest.
_LAST_USERINFO_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)[^\s]*@([^@]*)$")


def _reads_as_host(netloc: str) -> bool:
    """True when *netloc* is a real ``host[:port]``: a dotted name, an IPv6 literal
    or ``localhost``, with a numeric port if any (an '@' after it is path, query or
    fragment, such as an OCI digest); ``u:secret`` or ``u:1234`` is not."""
    host, sep, port = netloc.rpartition(":")
    if not sep or netloc.endswith("]"):
        host, port = netloc, ""
    if port and not port.isdigit():
        return False
    return "." in host or host.startswith("[") or host.lower() == "localhost"


def _hidden_userinfo(url: str) -> tuple[str, str] | None:
    """Return (scheme://, rest) when a '/', '?' or '#' comes before the last '@'
    and what precedes it is not a real host, where rest follows that '@';
    otherwise None."""
    match = _LAST_USERINFO_RE.match(url)
    if match is None:
        return None
    try:
        netloc = urlsplit(url).netloc
    except ValueError:
        return match.group(1), match.group(2)
    if "@" in netloc or not netloc or _reads_as_host(netloc):
        return None
    return match.group(1), match.group(2)


AUTHORITY_REFUSE = "refuse"
AUTHORITY_WARN = "warn"
_AUTHORITY_REFUSE_HINT = (
    "percent-encode '/', '?' or '#' in the URL's user-info part (%2F, %3F, %23)"
)
_AUTHORITY_WARN_HINT = "percent-encode '@' in the URL's user-info part as %40"
_warned_authorities: set[tuple[str, str]] = set()


def authority_verdict(url: object) -> str | None:
    """How an address's authority reads: ``refuse`` when its port does not parse or a
    ``/``, ``?`` or ``#`` comes before its last ``@``; ``warn`` when the userinfo holds
    another ``@``; ``None`` otherwise."""
    if url is None:
        return None
    url = str(url)
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 - parsing the port is the check
    except ValueError:
        return AUTHORITY_REFUSE
    if _hidden_userinfo(url) is not None:
        return AUTHORITY_REFUSE
    if parts.netloc.count("@") > 1:
        return AUTHORITY_WARN
    return None


def authority_problem(label: str, url: object) -> str | None:
    """The refusal message for *label*'s address, or ``None`` when it is accepted.

    An accepted address whose userinfo holds another ``@`` prints the encoding
    hint once to stderr.
    """
    verdict = authority_verdict(url)
    if verdict == AUTHORITY_REFUSE:
        return f"{label}: the address has an invalid authority; {_AUTHORITY_REFUSE_HINT}"
    if verdict == AUTHORITY_WARN and (label, str(url)) not in _warned_authorities:
        _warned_authorities.add((label, str(url)))
        sys.stderr.write(f"[!] {label}: {_AUTHORITY_WARN_HINT}\n")
    return None


def strip_url_userinfo_for_storage(url: str) -> str:
    """*url* with its userinfo REMOVED and every other byte kept: the one parse
    for a source APM stores or compares (#6507).

    Only RFC 3986 userinfo goes, read by offsets into *url* itself (``urlsplit``
    drops tabs and newlines, so its netloc is not always a slice of *url*): the
    authority after ``scheme://`` or a scheme-less ``//`` (a network-path
    reference) ends at the first ``/``, ``?`` or ``#``. An authority holding
    ``@`` loses everything up to its last ``@``; one whose port is not numeric
    (``u:a/b@host``) is no ``host[:port]``, so its userinfo ends at the last
    ``@`` before the first ``/``, ``?`` or ``#`` after the first ``@``. A valid
    ``host[:port]`` before a ``/`` and an ``@`` (``https://ghes:8443/o/r@v1``)
    is kept byte for byte: the display heuristic :func:`_hidden_userinfo` never
    rewrites a stored or compared value. Scheme-less userinfo is
    :func:`schemeless_userinfo`'s. Display masking is :func:`redact_url_userinfo`.
    """
    if url.startswith("//"):
        start = 2
    elif "://" in url:
        start = url.index("://") + 3
    else:
        userinfo = schemeless_userinfo(url)
        return url[len(userinfo) + 1 :] if userinfo else url
    end = _first_of(url, "/?#", start)
    authority = url[start:end]
    at = authority.rfind("@")
    if at != -1:
        return url[:start] + url[start + at + 1 :]
    _host, colon, port = authority.rpartition(":")
    if not colon or authority.endswith("]") or port.isdigit() or not port:
        return url
    first_at = url.find("@", end)
    if first_at == -1:
        return url
    last_at = url.rfind("@", start, _first_of(url, "/?#", first_at))
    return url[:start] + url[last_at + 1 :]


def _first_of(text: str, chars: str, start: int) -> int:
    """Index of the first of *chars* in *text* at or after *start*; ``len(text)`` if none."""
    found = [i for i in (text.find(c, start) for c in chars) if i != -1]
    return min(found) if found else len(text)


def redact_url_userinfo(url: object, *, drop_query: bool = False) -> str:
    """Return *url* for display without credentials.

    Removes ``user:password@`` userinfo and masks every query value (and
    ``key=value`` fragment values), since query parameters such as
    ``?token=`` or ``?sig=`` can carry credentials under any name or
    encoding. With ``drop_query`` the query is removed instead. A URL with
    nothing to remove is returned unchanged; a malformed URL that carries
    userinfo renders as a placeholder.
    """
    if url is None:
        return url
    url = str(url)
    if not url:
        return url
    if "://" not in url:
        # Scheme-less userinfo has no netloc for urlsplit; SCP-style
        # ``git@host:path`` is left as written. The query and fragment are
        # still masked below.
        userinfo = schemeless_userinfo(url)
        url = url[len(userinfo) + 1 :] if userinfo else url
    hidden = _hidden_userinfo(url)
    if hidden is not None:
        scheme, rest = hidden
        shown = redact_url_userinfo(f"{scheme}{rest}", drop_query=drop_query)
        return f"{scheme}{CREDENTIAL_MASK}@{shown[len(scheme) :]}"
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
        else:
            userinfo = schemeless_userinfo(text)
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


# Credential variable denylist -- these must never be expanded into HTTP
# headers or leaked to script subprocesses. The credential token must end
# the name, but we also accept a trailing plural ``S`` and an optional
# ``_ID``/``_IDS`` qualifier so real-world families are caught:
#   - plurals: ...TOKENS, ...KEYS, ...SECRETS, ...CREDENTIALS, ...PATS
#   - qualified: AWS_ACCESS_KEY_ID, ..._KEY_IDS
#   - canonical: GOOGLE_APPLICATION_CREDENTIALS (CREDENTIAL + plural S)
#   - key passphrases: GPG_PASSPHRASE, SSH_KEY_PASSPHRASE (PASSPHRASE is the
#     same secret class as PASSWORD/PASSWD/PWD, which are already covered)
#   - bare PASS shorthand: DB_PASS, MYSQL_PASS, REDIS_PASS, SMTP_PASS,
#     ROOT_PASS (ubiquitous in docker-compose / 12-factor stacks). The bare
#     ``PASS`` token is anchored to a ``_``-or-start boundary (``(?:^|_)PASS``)
#     so the real ``*_PASS`` family is swept WITHOUT catching the common-
#     English suffix words SURPASS / BYPASS / COMPASS / TRESPASS / PASSAGE.
#   - one-time passcodes: MFA_PASSCODE, VPN_PASSCODE, *_PASSCODE (a dedicated
#     ``PASSCODE`` token; the ``(?:^|_)PASS`` arm cannot reach it because the
#     trailing ``CODE`` blocks the end anchor). Same password secret class.
#     Benign ``*_CODE`` names (BARCODE, ZIPCODE, QRCODE, STATUS_CODE,
#     COUNTRY_CODE, ERROR_CODE) never contain ``PASSCODE`` and stay benign.
#   - bare JWT bearer tokens: JWT, ACCESS_JWT, REFRESH_JWT, *_JWT (a trailing-
#     anchored ``JWT`` token). The ``eyJ...`` value matches no structural
#     masker, so a bare *_JWT name is the only signal; benign LEADING-JWT
#     config names (JWT_ALGORITHM, JWT_ISSUER, JWT_AUDIENCE) keep a non-token
#     tail and so stay benign. JWT_SECRET is already swept via SECRET.
#   - wallet seed phrases: MNEMONIC, *_MNEMONIC, *_SEED_PHRASE, *_RECOVERY_PHRASE,
#     *_BACKUP_PHRASE (the hardhat / foundry / truffle deploy lifecycle secret --
#     a single token that, if leaked, drains a wallet; same secret class as
#     PASSWORD). RECOVERY_PHRASE / BACKUP_PHRASE are the MetaMask / hardware-wallet
#     spellings; the curated *_SEED wallet names (WALLET_SEED, MASTER_SEED,
#     DERIVATION_SEED) live in _CREDENTIAL_BLOB_NAMES so a bare ``SEED`` token does
#     NOT sweep the legitimate RNG seeds a build needs (PYTHONHASHSEED, RANDOM_SEED).
# The trailing ``S?`` does not over-match unrelated names (e.g. PATH keeps
# a stray ``H`` after PAT and so never matches; TRACE_ID has no credential
# token before ``_ID`` and is left alone). The trailing rotation tail
# ``(?:_?(?:OLD|NEW|PREV|CURRENT))?(?:_?V[0-9]+)?[_0-9]*`` lets an ENUMERATED /
# ROTATED credential keep matching even when a digit, an underscore, a rotation
# word (DB_PASS_OLD, PASSWORD_NEW), or a version tag (DB_PASSV2, API_KEYV2) now
# follows the token -- without it a single trailing word/digit defeats the whole
# sweep. The rotation words and ``V<n>`` tag only ever apply AFTER a credential
# token, so RENEW / PREVIEW / CURRENT alone (no token) stay benign, and
# SURPASS / PASSAGE (letters after PASS) stay benign via the ``(?:^|_)PASS``
# boundary anchor.
# The looser tokens (KEY, PAT, ...) keep their suffix-match behaviour as a
# deliberate fail-safe: over-redacting a non-secret env var is harmless,
# under-redacting a secret is not.
# The trailing ENCODING tail closes a real, widely-deployed CI convention: a
# whole secret (a GCP service-account JSON, a TLS private key, a JWT signing
# secret, an RFC-6238 TOTP/MFA base32 seed, a Solana/web3 base58 key) is
# serialized or base-encoded into ONE single-line env var named ``<x>_BASE64`` /
# ``<x>_B64`` / ``<x>_BASE32`` / ``<x>_JSON`` / ``<x>_BASE58`` so it survives a
# flat secret store -- e.g. ``GCP_SA_KEY_BASE64``, ``TLS_PRIVATE_KEY_BASE64``,
# ``JWT_SECRET_B64``, ``GOOGLE_CREDENTIALS_JSON``, ``GCP_CREDENTIALS_YAML``,
# ``SOLANA_PRIVATE_KEY_BASE58``, ``TOTP_SECRET_BASE32``. The tail therefore spans
# three families: binary base encodings (BASE64/BASE32/BASE58/BASE62/B64/B32/HEX/
# ASCII85/A85/Z85/URLSAFE), key armor (PEM/DER/ASC), and raw structured-text
# serialization (JSON/YAML/YML/TOML -- how GCP/terraform inline a credentials
# blob). The credential token (KEY/TOKEN/SECRET/CREDENTIAL/AUTHORIZATION) is an
# INFIX and the name ENDS in the benign tail, which the bare suffix anchor could
# not express. The tail only ever applies AFTER a credential token, so a
# TOKEN-LESS asset (IMAGE_BASE64, LOGO_B64, CONFIG_JSON, PACKAGE_JSON, COLOR_HEX)
# never matches and still reaches the child env.
# ``(?:^|_)COOKIE`` is start-anchored like ``PASS``: a session/auth COOKIE is a
# bearer credential (SESSION_COOKIE / AUTH_COOKIE / COOKIE / COOKIES) but the
# benign cookie *config* a script reads (COOKIE_DOMAIN / COOKIE_NAME /
# COOKIE_PATH / COOKIE_SECURE -- COOKIE is a PREFIX there) must survive, so the
# token only matches when COOKIE is the trailing segment.
_CREDENTIAL_DENYLIST = re.compile(
    r"(?:(?:^|_)PASS|PASSCODE|TOKEN|SECRET|PAT|KEY|PASSWORD|PASSWD|PASSPHRASE|PWD"
    r"|CREDENTIAL|AUTHTOKEN|AUTHORIZATION|JWT|MNEMONIC|SEED_PHRASE|RECOVERY_PHRASE|BACKUP_PHRASE"
    r"|(?:^|_)COOKIE)"
    r"S?(?:_IDS?)?(?:_?(?:OLD|NEW|PREV|CURRENT))?(?:_?V[0-9]+)?"
    r"(?:_?(?:BASE64|BASE32|BASE58|BASE62|B64|B32|HEX|PEM|DER|ASCII85|A85|Z85|URL_?SAFE|JSON|YAML|YML|TOML|ASC))?"
    # A descriptive trailing word (AUTHORIZATION_HEADER, SECRET_VALUE,
    # TOKEN_VALUE, PRIVATE_KEY_DATA) must not break the end-anchor and let an
    # already-tokenised credential NAME escape redaction. Only appends after a
    # credential token already matched, so benign names that merely END in one
    # of these words (CONTENT_TYPE_HEADER, MAX_VALUE, USER_DATA) carry no token
    # to anchor on and stay unmatched.
    r"(?:_(?:HEADERS?|VALUES?|DATA))?[_0-9]*$",
    re.IGNORECASE,
)

# Bare shell variables that end in a denylist token (``PWD``) yet hold no
# secret -- they are the current/previous working directory. Without this
# exemption the ``PWD`` token would sweep the ubiquitous ``$PWD``/``$OLDPWD``
# out of every command env and corrupt logs that echo a path.
_DENYLIST_EXEMPT: frozenset[str] = frozenset({"PWD", "OLDPWD"})

# Credential *blobs* whose NAME ends in a benign suffix (CONFIG / AUTH /
# STRING / BASE / DSN) that the suffix-token regex cannot express, yet whose
# VALUE is a secret: base64 registry auth (DOCKER_AUTH_CONFIG), a basic-auth
# header (BASIC_AUTH), a DSN with an embedded password (*_CONNECTION_STRING,
# *_DSN, *_CONN_STR), or a framework master secret whose credential token is
# an infix (SECRET_KEY_BASE -- the Rails master secret; the suffix anchor sees
# only the benign _BASE tail and its SECRET_KEY sibling is masked, so the exact
# name is curated here). Exact-name membership keeps benign siblings (KEYBASE_*,
# CODEBASE_*, DATABASE, RELEASE_BASE) unaffected. The ``_AUTH`` suffix sweeps
# the real npm/registry auth vars (NPM_CONFIG__AUTH -- the actual ``npm_config__auth``
# env name -- and ARTIFACTORY_AUTH) that the curated NPM_AUTH/REGISTRY_AUTH
# names alone miss; over-redacting a non-secret ``*_AUTH`` name is harmless.
# The curated wallet-seed names (WALLET_SEED, MASTER_SEED, DERIVATION_SEED) are
# listed here -- rather than as a bare ``SEED`` regex token -- precisely so the
# legitimate RNG seeds a build legitimately needs (PYTHONHASHSEED, RANDOM_SEED,
# TEST_SEED) are NOT stripped from the child env (which would break reproducible
# builds); exact-name membership masks the wallet secret without that collision.
_CREDENTIAL_BLOB_NAMES: frozenset[str] = frozenset(
    {
        "DOCKER_AUTH_CONFIG",
        "BASIC_AUTH",
        # ``AUTH`` alone is intentionally NOT a denylist token (too FP-prone),
        # so the bare-stem Authorization-header carriers AUTH_HEADER /
        # AUTH_HEADERS -- whose VALUE is a Basic/Bearer/opaque header secret --
        # have no token to anchor the descriptive-suffix regex on. Curate the
        # exact names so the header value is masked in scripts.log and stripped
        # from the child env. Benign siblings (AUTH_HEADER_NAME, CONTENT_TYPE_HEADER)
        # are not exact members and survive.
        "AUTH_HEADER",
        "AUTH_HEADERS",
        "NPM_AUTH",
        "REGISTRY_AUTH",
        "SECRET_KEY_BASE",
        "DSN",
        "CONN_STR",
        "WALLET_SEED",
        "MASTER_SEED",
        "DERIVATION_SEED",
        # Secret-manager CLI unlock-session keys. ``bw unlock``/``op signin``/
        # fastlane emit an opaque session blob (BW_SESSION / OP_SESSION /
        # FASTLANE_SESSION) that grants vault/keychain access for the shell's
        # lifetime -- a bearer to every other secret, with no token marker in the
        # value (no structural masker fires). Exact-name membership strips it from
        # the child env (a lifecycle script should not silently inherit an unlocked
        # vault session; opt in via allowedEnvVars), masks it in scripts.log, and
        # refuses it for $VAR header expansion. ``OP_SESSION_<account>`` (1Password
        # keys the session by account suffix) is handled by _CREDENTIAL_NAME_PREFIX.
        "BW_SESSION",
        "OP_SESSION",
        "FASTLANE_SESSION",
    }
)
# A base64/hex-encoded CONFIG blob keyed by the bare ``KUBE_CONFIG`` /
# ``KUBECONFIG`` stem (no credential token, so the denylist cannot see it) is
# the kubeconfig content secret -- it embeds a client cert / bearer token. The
# encoding tail is REQUIRED here so the bare ``KUBECONFIG`` *path* var (which
# merely names a file, like PWD) is NOT stripped from the child env and break
# ``kubectl``. The existing blob suffixes also accept an optional encoding tail
# so ``DOCKER_AUTH_CONFIG_BASE64`` / ``*_DSN_B64`` are caught the same way.
_CREDENTIAL_BLOB_SUFFIX = re.compile(
    r"(?:"
    r"(?:_AUTH|_AUTH_CONFIG|_CONNECTION_STRING|CONNECTIONSTRING|_DSN|_CONN_STR)"
    r"(?:_?(?:BASE64|BASE32|B64|B32|HEX|PEM|DER|ASC))?"
    r"|KUBE_?CONFIG_?(?:BASE64|BASE32|B64|B32|HEX)"
    # Binary private-key CONTAINER names (Android app-signing + JVM/Windows
    # code-signing): the signing key lives inside a keystore/PKCS#12 blob that
    # CI base64-encodes into one var (ANDROID_KEYSTORE_BASE64, SIGNING_KEYSTORE,
    # WINDOWS_PFX_BASE64, APPLE_CERT_P12, SERVER_JKS_BASE64). ``KEY`` is a token
    # but only as the compound ``KEY+STORE`` -- the denylist tail cannot consume
    # ``STORE`` so the token never reaches ``$``; PFX/P12/JKS carry no token and
    # the value is binary base64 (no PEM armor / ``=`` key / URL) so no value-
    # shape masker catches it either. The KEY_?STORE arm matches a bare keystore
    # tail (RELEASE_KEYSTORE, SIGNING_KEY_STORE) OR a keystore token followed by
    # an encoding tail anywhere to the end (KEYSTORE_FILE_BASE64), so the encoded
    # blob is caught while the benign PATH/FILE/ALIAS file vars (no encoding
    # tail) and TRUSTSTORE_* (public certs, no KEY) keep their suffixes and stay
    # in the child env.
    r"|(?:_PFX|_P12|_PKCS12|_JKS|KEY_?STORE)(?:[A-Z0-9_]*?(?:BASE64|BASE32|B64|B32|HEX|DER))?"
    r")$",
    re.IGNORECASE,
)

# Some ecosystems key a credential by HOST as a NAME SUFFIX, so the credential
# token sits in a fixed PREFIX rather than the suffix the denylist anchors on.
# Terraform Cloud / Enterprise reads ``TF_TOKEN_<host>`` (dots -> ``_``, e.g.
# ``TF_TOKEN_app_terraform_io``) as the API bearer for ``terraform init``; the
# ``_TOKEN`` is an infix, so the suffix-anchored denylist misses it and the
# bearer both leaks to scripts.log AND expands into an outbound HTTP header with
# no warning. A START-anchored prefix match closes both: nothing benign begins
# with ``TF_TOKEN_`` (Terraform's other vars are ``TF_VAR_*`` / ``TF_CLI_*`` /
# ``TF_LOG*``), so there is zero false-positive risk. The 1Password CLI keys its
# unlock session by account as ``OP_SESSION_<account>``; the ``OP_SESSION_``
# namespace is 1Password-owned (nothing benign begins with it), so the same
# START-anchored treatment strips/masks/refuses every per-account session blob.
_CREDENTIAL_NAME_PREFIX = re.compile(r"^(?:TF_TOKEN_|OP_SESSION_)", re.IGNORECASE)

# Minimum value length that is substring-masked in the audit log. Short
# values (e.g. a 4-char ``test``) are common substrings of ordinary words
# and masking them would corrupt unrelated log text; real credential
# values are long, so an 8-char floor catches secrets without false hits.
_MIN_REDACT_LEN = 8


def _matches_credential(name: str) -> bool:
    """True if *name* conventionally holds a credential value.

    Combines the suffix-token regex with a curated set of credential-blob
    names whose benign suffix the regex cannot express. Bare shell
    working-directory vars (``PWD`` / ``OLDPWD``) are exempt.
    """
    upper = name.upper()
    if upper in _DENYLIST_EXEMPT:
        return False
    if _CREDENTIAL_DENYLIST.search(name):
        return True
    if _CREDENTIAL_NAME_PREFIX.search(name):
        return True
    if upper in _CREDENTIAL_BLOB_NAMES:
        return True
    return bool(_CREDENTIAL_BLOB_SUFFIX.search(name))


# A credential keyed by a name suffix, such as a per-catalog marketplace token
# or password, ``APM_REGISTRY_PASS_<NAME>`` or ``GITHUB_APM_PAT_<ORG>``: a
# credential word followed by ``_<NAME>`` (#5990).
_CREDENTIAL_SEGMENT_SUFFIX = re.compile(r"(?:^|_)(?:TOKEN|PAT|PASS|PASSWORD|SECRET)_[A-Z0-9_]+$")


def credential_env_values(environ: Any) -> list[str]:
    """Values of the credential env vars in *environ* that output must never show.

    The one collector for script logs and the process-output backstop: a name
    the credential denylist matches (or an APM-namespaced ``..._TOKEN_<NAME>``),
    a value of at least ``_MIN_REDACT_LEN`` characters, and its newline-normalised
    form when that differs (captured output rewrites CRLF and CR to LF).
    """
    values: list[str] = []
    for name, value in environ.items():
        if not value or len(value) < _MIN_REDACT_LEN:
            continue
        if not (_matches_credential(name) or _CREDENTIAL_SEGMENT_SUFFIX.search(name.upper())):
            continue
        values.append(value)
        normalized = value.replace("\r\n", "\n").replace("\r", "\n")
        if normalized != value and len(normalized) >= _MIN_REDACT_LEN:
            values.append(normalized)
    return values


def _trailing_secret_prefix(text: str, forms: Iterable[str]) -> int:
    """Length of the longest suffix of *text* that is a proper prefix of a form."""
    best = 0
    for form in forms:
        for k in range(min(len(text), len(form) - 1), best, -1):
            if text.endswith(form[:k]):
                best = k
                break
    return best


def _mask_all(text: str, known: tuple[str, ...]) -> str:
    """Every value the output stream masks: resolved, declared and APM's env values."""
    text = mask_declared_values(mask_resolved_values(text))
    return mask_known_values(text, known) if known else text


def mask_json_leaves(value: Any, known: tuple[str, ...] = ()) -> Any:
    """*value* (a JSON document) with every string and number leaf, and every key,
    masked with the output stream's full set before serialization (#6768).

    Masking leaves never rewrites JSON syntax, and the document still goes out
    through the masking stream (there is no unmasked path). A number whose digits
    are a credential becomes the string ``[REDACTED]``. *known* is APM's own
    credential env values. Cost: one walk of the leaves; one serialization.
    """
    if isinstance(value, dict):
        return {_mask_all(str(k), known): mask_json_leaves(v, known) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [mask_json_leaves(v, known) for v in value]
    if isinstance(value, str):
        return _mask_all(value, known)
    if isinstance(value, int | float) and not isinstance(value, bool):
        return REDACTED if _mask_all(str(value), known) != str(value) else value
    return value


class _MaskingStream:
    """A text stream that masks recorded credential components on write.

    A credential split across writes is still masked: the longest suffix that
    could begin a registered form (at most the longest form minus one
    character) is held back and masked with the next write; it is drained at
    close and at exit. A write that cannot end inside a secret is forwarded at
    once. Cost: an O(k) suffix check per write.
    """

    def __init__(self, stream: Any, known: tuple[str, ...] = ()) -> None:
        import threading

        self._stream = stream
        self._known = known
        self._pending = ""
        self._lock = threading.Lock()
        self._buffer: _MaskingBuffer | None = None

    @property
    def buffer(self) -> Any:
        """The underlying binary stream, masked too: Click rebuilds a text stream
        over it when the stream encoding is ASCII, and callers write bytes to it."""
        with self._lock:
            if self._buffer is None:
                raw = getattr(self._stream, "buffer", None)
                if raw is None:
                    raise AttributeError("buffer")
                self._buffer = _MaskingBuffer(self, raw)
            return self._buffer

    def _forms(self) -> tuple[str, ...]:
        registry = sys.modules.get("apm_cli.utils.secret_registry")
        forms = getattr(registry, "registered_forms", lambda: ())()
        return (*forms, *self._known)

    def _mask(self, text: Any) -> Any:
        text = mask_declared_values(mask_resolved_values(text))
        if self._known and isinstance(text, str):
            text = mask_known_values(text, self._known)
        return text

    def _hold(self, text: str) -> str:
        """The masked text ready to go out after the ONE holdback both layers share
        (call under ``self._lock``). Complete forms are masked first (a
        self-overlapping secret such as "abcabcabc" is never split), then only a
        suffix of the masked text that could still begin a form is held; it holds
        no complete form."""
        masked = self._mask(self._pending + text)
        hold = _trailing_secret_prefix(masked, self._forms())
        ready, self._pending = masked[: len(masked) - hold], masked[len(masked) - hold :]
        return ready

    def write(self, text: Any) -> Any:
        if not isinstance(text, str):
            return self._stream.write(self._mask(text))
        with self._lock:
            ready = self._hold(text)
            if ready:
                self._stream.write(ready)
        return len(text)

    def writelines(self, lines: Iterable[Any]) -> None:
        for line in lines:
            self.write(line)

    def drain(self) -> None:
        """Write the held suffix at close and at exit, masked again under the lock:
        a credential registered after it was held is masked too. The binary layer's
        undecoded tail joins the shared holdback first."""
        if self._buffer is not None:
            self._buffer.drain()
        with self._lock:
            pending, self._pending = self._pending, ""
            if pending:
                self._stream.write(self._mask(pending))
                self._stream.flush()

    def close(self) -> None:
        self.drain()
        self._stream.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


class _MaskingBuffer:
    """The binary layer under a :class:`_MaskingStream` (#6768).

    Bytes are decoded as UTF-8 (undecodable bytes round-trip unchanged), masked
    through the text layer's ONE holdback (a secret split across text and byte
    writes is still whole when masked), and re-encoded. Cost: one incremental
    decode and encode per write.
    """

    def __init__(self, owner: _MaskingStream, buffer: Any) -> None:
        import codecs

        self._owner = owner
        self._buffer = buffer
        self._decoder = codecs.getincrementaldecoder("utf-8")("surrogateescape")

    def _emit(self, text: str) -> None:
        """Mask *text* after the shared holdback and write what is ready as bytes,
        after any text written before it (call under the owner's lock)."""
        ready = self._owner._hold(text)
        if ready:
            self._owner._stream.flush()
            self._buffer.write(ready.encode("utf-8", "surrogateescape"))

    def write(self, data: Any) -> int:
        data = bytes(data)
        with self._owner._lock:
            self._emit(self._decoder.decode(data))
        return len(data)

    def writelines(self, lines: Iterable[Any]) -> None:
        for line in lines:
            self.write(line)

    def drain(self) -> None:
        with self._owner._lock:
            self._emit(self._decoder.decode(b"", final=True))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._buffer, name)


def _route_click_through_the_masker() -> None:
    """Never let Click hand a masking stream to its Windows console writer.

    That writer calls WriteConsoleW on the console handle, past ``sys.stdout``.
    Click then writes through the masking stream itself; Python's own console
    I/O keeps Unicode output working. ``_get_windows_console_stream`` is a
    PRIVATE hook of Click 8.2.1 (uv.lock); a cell in test_secret_registry.py
    fails if an upgrade renames it, changes its signature or stops looking it
    up by module global, any of which would reopen the bypass.
    """
    try:
        from click import _compat
    except ImportError:
        return
    console_stream = getattr(_compat, "_get_windows_console_stream", None)
    if console_stream is None or getattr(console_stream, "_apm_masked", False):
        return

    def _masked_console_stream(f: Any, encoding: str | None, errors: str | None) -> Any:
        if isinstance(f, _MaskingStream):
            return None
        return console_stream(f, encoding, errors)

    _masked_console_stream._apm_masked = True  # type: ignore[attr-defined]
    _compat._get_windows_console_stream = _masked_console_stream


def mask_process_output() -> None:
    """Route ``sys.stdout`` and ``sys.stderr`` through the declared-value masker.

    It also masks the values of APM's own credential env vars (8+ characters).

    A backstop behind ``redact_source_echo`` at each echo site. Bytes written
    to the streams' ``buffer`` (a text stream Click rebuilds over an ASCII
    stdout) are masked too, and Click never takes its Windows console writer
    for them. It cannot see the output of a child process such as git. Costs
    one check per write while nothing is recorded.
    """
    import atexit
    import os

    # The values of APM's own credential env vars, read once (#5990).
    known = tuple(credential_env_values(os.environ))
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is not None and not isinstance(stream, _MaskingStream):
            masking = _MaskingStream(stream, known)
            setattr(sys, name, masking)
            atexit.register(masking.drain)
    _route_click_through_the_masker()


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
    "authority_problem",
    "authority_verdict",
    "is_credential_key",
    "mask_known_values",
    "redact_secrets",
    "redact_url_userinfo",
    "render_config_value",
    "render_credential_value",
]


# Printed in place of a package argument a command never repeats (#7874), and of a
# bundle path ASCII output cannot show (#7593): the reader types their own.
UNPRINTED_PACKAGE = "<your-package>"
UNPRINTED_BUNDLE_PATH = "<your-bundle-path>"


def placeholder_refusal(packages: Any) -> str | None:
    """Why ``apm install`` refuses *packages* before any work: one is a placeholder a
    printed step holds in place of what the reader must type (#7874), else ``None``."""
    held = [p for p in packages or () if p in (UNPRINTED_PACKAGE, UNPRINTED_BUNDLE_PATH)]
    if not held:
        return None
    return (
        f"{held[0]} is a placeholder, not a package: nothing was installed. Run the "
        f"command again with the package you gave in place of {held[0]}."
    )


# An scp-style ``user@host:path`` (no scheme): its user is judged like URL userinfo.
_SCP_USER_RE = re.compile(r"^([^@/:\s]+)@[^@/:\s]+:")
# A scheme-less ``user:password@host`` whose password holds a "/" or whitespace, which
# the scheme-less parse stops at; a "//" after the colon is a scheme (5054533178).
_SCHEMELESS_PASSWORD_RE = re.compile(r"^[^@/:\s]+:(?!//).+@[^@/:\s]+(?:[:/]|$)")
# A credential keyword with any value in a package word: SECRET_RE's keywords, without the
# four-character floor its free-text rule needs, also a value that starts with "/"
# (5054670890, 5054972228).
_PACKAGE_KEYWORD_RE = re.compile(
    r"(?:token|password|secret|authorization|api[_-]?key)\s*[:=]\s*\S", re.IGNORECASE
)


# A token shape inside a package word: SECRET_RE's shapes with nothing required before
# them, so one after "_", a letter or a digit counts too (5050152586, 5053946155). After
# a letter or digit a gh?_ token needs its exact 36-character body: a name such as
# laughs_and_tears_v2 stays as typed. Package words only; free-text rules keep theirs.
_PACKAGE_TOKEN_RE = re.compile(
    r"(?:github_pat_[A-Za-z0-9_]{20,}|(?<![A-Za-z0-9])gh[psour]_[A-Za-z0-9_]{20,}|"
    r"gh[psour]_[A-Za-z0-9]{36}|"
    + gitlab_token_pattern()
    + r"|eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,})"
)


# A path's "@ref" version tag, never a host: v1, 1.2, v1.2.3-rc.1 (an IPv4 has four parts).
_VERSION_TAG_RE = re.compile(r"v?\d+(?:\.\d+){0,2}(?:[-+][\w.-]*)?", re.IGNORECASE)


# A path's "@ref" branch name, never a host, even with a path after it.
_BRANCH_WORD_RE = re.compile(
    r"main|master|trunk|develop|dev|release|feature|hotfix|bugfix|fix", re.IGNORECASE
)


# A run as long as a personal access token: never a user name or a host label.
_PAT_LENGTH_RUN_RE = re.compile(r"[A-Za-z0-9_-]{40,}")
# A host name with no dot, such as an intranet server.
_DOTLESS_HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
# A 4-part IPv4 literal.
_IPV4_RE = re.compile(r"\d{1,3}(?:\.\d{1,3}){3}")
# The last label of a dotted host name: it starts with a letter (release.2026 is a ref).
_ALPHA_LABEL_RE = re.compile(r"[A-Za-z][A-Za-z0-9-]*")


def _without_port(head: str) -> str:
    """*head* without a trailing numeric ``:port``."""
    return re.sub(r":\d{1,5}$", "", head)


def _tail_host_with_path(tail: str) -> bool | None:
    """Whether *tail* (the text after a URL's last "@", before "?" or "#") reads as a
    host followed by a path; ``None`` when no path follows, for the caller to judge.

    A git ref never holds ":", so a head with a numeric port is a host. A version tag or
    a branch name is a ref, even with a path after it. A dotless head counts only before
    "/<owner>/<repo>" (#8045).
    """
    head, slash, path = tail.partition("/")
    if not slash or not path:
        return None
    host = _without_port(head)
    if host != head:
        return True
    if _VERSION_TAG_RE.fullmatch(host) or _BRANCH_WORD_RE.fullmatch(host):
        return False
    if _reads_as_host(head):
        return True
    owner, _, repo = path.partition("/")
    return bool(_DOTLESS_HOST_RE.fullmatch(host) and owner and repo.split("/", 1)[0])


def _tail_host_without_path(tail: str) -> bool:
    """Whether *tail*, with no path, reads as a host: a numeric port, ``localhost``, an
    IP literal, or a dotted name whose last label starts with a letter and which is no
    version tag. A dotted ref such as ``release.2026`` is no host (#8045)."""
    host = _without_port(tail)
    if host != tail:
        return True
    if host.lower() == "localhost" or _IPV4_RE.fullmatch(host):
        return True
    if host.startswith("[") and host.endswith("]"):
        return True
    if "." in host and not _VERSION_TAG_RE.fullmatch(host):
        return bool(_ALPHA_LABEL_RE.fullmatch(host.rsplit(".", 1)[1]))
    return False


def _cut_reads_as_credential(url: str, cut: str) -> bool:
    """Whether the userinfo-shaped *cut* of *url* is a credential, not a package's
    ``host[:port]/owner/repo@ref`` (#8045). A "@" is a userinfo's end only when what
    follows it reads as a host; otherwise it starts a ref, and the word holds none."""
    if ":" in cut and not cut.partition(":")[2].isdigit():
        return True  # a "user:secret": only a port is all digits
    before_at = url.partition("://")[2][len(cut) :].partition("@")[0]
    segments = [part for part in re.split(r"[?#]", before_at)[0].split("/") if part]
    if len(segments) < 2:
        return True  # a package names "/<owner>/<repo>" before its "@ref"
    if _PACKAGE_TOKEN_RE.search(cut) or _PAT_LENGTH_RUN_RE.search(cut):
        return True  # a token shape, or a run as long as a token, whatever follows
    if url.partition("://")[2][len(cut) :].count("@") >= 2:
        return True  # a second "@": the first one closed a userinfo
    tail = re.split(r"[?#]", url.rpartition("@")[2], maxsplit=1)[0]
    with_path = _tail_host_with_path(tail)
    return _tail_host_without_path(tail) if with_path is None else with_path


def _cut_userinfo(url: str) -> bool:
    """A userinfo the URL parser cuts short at a "/", "?" or "#": the cut part reads as one
    by SECRET_RE's URL rules (a "user:secret", a long or token-shaped user) and is not a
    package's host: see :func:`_cut_reads_as_credential`. A ``host:port/owner/repo@ref``
    or ``host/owner/repo@release.2026`` holds none (#8045)."""
    if _hidden_userinfo(url) is None:
        return False
    cut = re.split(r"[/?#]", url.partition("://")[2], maxsplit=1)[0]
    authority = f"://{cut}@"
    if redact_secrets(authority) == authority:
        return False
    return _cut_reads_as_credential(url, cut)


def _parse_missed_credential(form: str) -> bool:
    """A credential the URL and scheme-less parses miss in *form*: a credential keyword with
    any value, a userinfo the parser cuts short at a "/", "?" or "#" (also after a space),
    or a scheme-less password holding a "/" or whitespace (never a drive path)."""
    return bool(
        _PACKAGE_KEYWORD_RE.search(form)
        or _cut_userinfo(re.sub(r"\s", "%20", form))
        or (_SCHEMELESS_PASSWORD_RE.match(form) and not _LOCAL_PATH_RE.match(form))
    )


def _https_spelling(form: str) -> str:
    return f"https:{form}" if form.startswith("//") else form


def holds_credential(word: str) -> bool:
    """Whether *word* carries a credential; the one rule for every package argument APM
    records or prints (#7874, #7891).

    By structure, whatever its characters: a password the URL parser finds (or a
    scheme-less ``user:password@``), any query value, a ``key=value`` fragment, and an
    encoding too deep to read. By shape: a long or token-shaped user (:data:`SECRET_RE`'s
    URL rules, scp-style ``user@host:path`` too, so ``git@host:o/r`` stays as typed), a
    token shape anywhere in the word, and a ``key=value`` with a credential keyword.
    Each form is judged in every bounded decoded spelling.
    """
    if is_hostile_encoding(word):
        return True
    # Whitespace around a spelling, typed or decoded, never hides a credential
    # (5054670872, 5054972262); a scheme-relative "//..." is judged as its "https://"
    # spelling, by every rule (5055420078).
    for form in (_https_spelling(spelling.strip()) for spelling in _decodings(word)):
        if _parse_missed_credential(form):
            return True
        users = [schemeless_userinfo(form)]  # a later "://" never hides it
        users += [m.group(1) for m in [_SCP_USER_RE.match(form)] if m]
        if any(user.partition(":")[2] for user in users):
            return True  # a scheme-less password part (5050152674)
        for text in (form, *(f"://{user}@" for user in users if user)):
            if redact_secrets(text) != text or _PACKAGE_TOKEN_RE.search(text):
                return True
        try:
            parts = urlsplit(form)
            password = parts.password  # the parser's own answer (5050152674)
        except ValueError:
            return True
        if password or parts.query or "=" in parts.fragment:
            return True
    return False


def recorded_package(word: str) -> str:
    """*word* as the install record keeps it: never with a credential (#7874)."""
    return UNPRINTED_PACKAGE if holds_credential(word) else word


def operand_placeholder(option: str) -> str:
    """Printed in place of *option*'s value the command cannot repeat: the reader types it."""
    return f"<your {option} value>"


_OPERAND_PLACEHOLDER_RE = re.compile(r"<your (--[a-z][a-z-]*) value>")


def unrecorded_package_step(printed: str) -> str:
    """What a *printed* command needs when it shows a package as :data:`UNPRINTED_PACKAGE`
    (a credential it never repeats, or a word a Windows shell would expand), or an option
    value as :func:`operand_placeholder`."""
    steps = [
        f" Type the {option} value you gave in place of {operand_placeholder(option)}."
        for option in dict.fromkeys(_OPERAND_PLACEHOLDER_RE.findall(printed))
    ]
    if UNPRINTED_PACKAGE in printed:
        steps.insert(0, f" Type the package you gave in place of {UNPRINTED_PACKAGE}.")
    return "".join(steps)


def printable_package(word: str) -> str:
    """*word* as a printed command repeats it: :data:`UNPRINTED_PACKAGE` for one holding a
    credential or one ASCII output cannot show, which the reader types themselves."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    if holds_credential(word) or printable_ascii_text(word) != word:
        return UNPRINTED_PACKAGE
    return word


_WINDOWS_SPECIAL = frozenset(" \t\"&|^%$<>()!;,'`@{}")


# Expanded even inside double quotes: PowerShell's backtick, "$name", "${", "$(" and cmd's
# "%name%" (#7887). The two shells share no escape for these: the one owner of the rule.
_EXPANDED_IN_QUOTES = re.compile(r"`|\$[A-Za-z0-9_:{($?^]|%[^%]+%")


def expands_in_windows_quotes(word: str) -> bool:
    """Whether cmd or PowerShell would change *word* even inside double quotes (#7887)."""
    return _EXPANDED_IN_QUOTES.search(word) is not None


def _windows_word(word: str, placeholder: str = "<path>") -> str:
    """Double-quote a word cmd or PowerShell would split or interpret; keep backslashes. A
    word no quoting keeps literal in both shells prints as *placeholder* (#7887's rule)."""
    if expands_in_windows_quotes(word):
        return f'"{placeholder}"'
    if word and not _WINDOWS_SPECIAL.intersection(word):
        return word
    return '"' + word.replace('"', '""') + '"'


def shell_words(
    words: list[str | tuple[str, str]],
    *,
    windows: bool | None = None,
    placeholder: str = "<path>",
) -> str:
    """*words* as one command line for this platform's shell (*windows* overrides it). On
    Windows a word a shell would expand inside quotes prints as *placeholder*: a package
    retry passes :data:`UNPRINTED_PACKAGE` and adds :func:`unrecorded_package_step`. An
    ``(option, value)`` pair prints as two words; its value's placeholder is
    :func:`operand_placeholder`, never the package one (5053946208)."""
    from apm_cli.utils.diagnostics import printable_ascii_text

    pairs: list[tuple[str, str]] = []  # each word with what it prints as when unprintable
    for word in words:
        if isinstance(word, tuple):
            pairs += [(word[0], placeholder), (word[1], operand_placeholder(word[0]))]
        else:
            pairs.append((word, placeholder))
    # Words can come from data on disk: never echo control or ANSI bytes to the terminal.
    safe = [(printable_ascii_text(w), shown) for w, shown in pairs]
    if os.name == "nt" if windows is None else windows:
        return " ".join(_windows_word(w, shown) for w, shown in safe)
    return " ".join(shlex.quote(w) for w, _ in safe)


# The recorded options that take a value: they print as (option, value) pairs.
_VALUED_OPTIONS = frozenset({"--root", "--skill", "--target"})


def option_pairs(options: list[str]) -> list[str | tuple[str, str]]:
    """A flat recorded option list with each valued option paired with its value."""
    words: list[str | tuple[str, str]] = []
    rest = list(options)
    while rest:
        word = rest.pop(0)
        words.append((word, rest.pop(0)) if word in _VALUED_OPTIONS and rest else word)
    return words
