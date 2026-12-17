"""The credential values this process resolved: one registry (#6768).

Every point that resolves a credential calls :func:`register_secret` with the
value. The redaction owner (``credential_rendering.redact_secrets``) masks
every registered value, and every form APM builds from it, in any text it
renders, whatever the value's shape. A value shorter than
:data:`MIN_SECRET_LENGTH` is not registered: masking it would rewrite ordinary
words. Cost: one ``str`` scan per registered form per rendered text (one to
five values in a run); nothing when no credential was resolved.
"""

from __future__ import annotations

import threading
from urllib.parse import quote

MIN_SECRET_LENGTH = 8

# Basic-auth users APM pairs a token with (auth.py ``_build_git_env``): GitHub,
# GitLab, and an empty user for Azure DevOps PATs.
_BASIC_USERS = ("x-access-token", "oauth2", "")

# Placeholder passwords a token username is sent beside (``<token>:x-oauth-basic@``):
# the one list that makes a URL username a secret whatever its shape (#6770 FXzuI).
_DUMMY_PASSWORDS = ("", "x-oauth-basic")

_lock = threading.Lock()
_forms: frozenset[str] = frozenset()
_longest_first: tuple[str, ...] = ()


def secret_forms(value: str, username: str | None = None) -> frozenset[str]:
    """*value* and the forms APM builds from it: URL-encoded, JSON-escaped,
    repr-escaped (``%r`` logging escapes a quote) and Basic-auth base64."""
    import base64
    import json

    forms = {value, quote(value, safe=""), json.dumps(value)[1:-1], repr(value)[1:-1]}
    for user in {*_BASIC_USERS, username or ""}:
        forms.add(base64.b64encode(f"{user}:{value}".encode()).decode("ascii"))
    return frozenset(form for form in forms if len(form) >= MIN_SECRET_LENGTH)


def register_secret(value: object, *, username: str | None = None) -> None:
    """Remember a resolved credential *value* so no output ever shows it."""
    if not isinstance(value, str) or len(value) < MIN_SECRET_LENGTH:
        return
    _register_forms(secret_forms(value, username))


def register_userinfo(user: str, password: str) -> None:
    """Register URL userinfo. Either half may be the secret: a username-only
    credential (``https://<token>@host``) or a token username beside a dummy
    password (``<token>:x-oauth-basic@host``) is sent as Basic
    ``base64("<user>:<password>")``. A username is a secret only beside an empty
    or dummy password, or when it is token-shaped: an account name beside its
    real password stays readable. APM's well-known Basic users are not secret."""
    if password:
        register_secret(password, username=user)
    if len(user) < MIN_SECRET_LENGTH or user in _BASIC_USERS:
        return
    if password not in _DUMMY_PASSWORDS and not _token_shaped(user):
        return
    import base64

    sent = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    _register_forms(secret_forms(user) | {sent})


def _token_shaped(value: str) -> bool:
    """True when the redaction owner's shape rule recognises *value* as a token."""
    from apm_cli.utils.credential_rendering import SECRET_RE

    return SECRET_RE.search(value) is not None


def _register_forms(forms: frozenset[str]) -> None:
    global _forms, _longest_first
    forms = frozenset(form for form in forms if len(form) >= MIN_SECRET_LENGTH)
    with _lock:
        if forms <= _forms:
            return
        _forms = _forms | forms
        _longest_first = tuple(sorted(_forms, key=len, reverse=True))


def mask_registered(text: str, mask: str) -> str:
    """*text* with every registered value (and its forms) replaced by *mask*."""
    forms = _longest_first
    if not forms or not text:
        return text
    # Every occurrence of every form, overlapping ones included ("abcabcabcabc"
    # holds "abcabcabc" twice), masked as one merged span each.
    spans: list[tuple[int, int]] = []
    for form in forms:
        start = text.find(form)
        while start != -1:
            spans.append((start, start + len(form)))
            start = text.find(form, start + 1)
    if not spans:
        return text
    spans.sort()
    out, cursor, merged_end = [], 0, -1
    for begin, end in spans:
        if begin > merged_end:
            if merged_end >= 0:
                out.append(mask)
            out.append(text[cursor:begin])
            merged_end = end
        else:
            merged_end = max(merged_end, end)
        cursor = merged_end
    out.append(mask)
    out.append(text[cursor:])
    return "".join(out)


def registered_forms() -> tuple[str, ...]:
    """Every registered form, longest first (the masking stream's holdback bound)."""
    return _longest_first


def registered_secret_count() -> int:
    """How many distinct forms are registered (never the values)."""
    return len(_forms)


def clear_registered_secrets() -> None:
    """Forget every registered value (tests)."""
    global _forms, _longest_first
    with _lock:
        _forms = frozenset()
        _longest_first = ()
