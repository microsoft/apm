"""Operator-selected policy source: ``APM_POLICY_SOURCE`` (#5547).

A local policy file or an ``https://`` URL that replaces Git-remote discovery
for project commands. This module owns reading the selection and turning an
unusable selected source into a fail-closed result; discovery owns fetching.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import replace

from .discovery_support import PolicyFetchResult, _expand_policy_path, _redact_policy_ref

POLICY_SOURCE_ENV = "APM_POLICY_SOURCE"


def selected_policy_source() -> str | None:
    """Return the selected source from ``APM_POLICY_SOURCE``, or ``None`` when unset."""
    return os.environ.get(POLICY_SOURCE_ENV, "").strip() or None


# The ref a command left unbound because it is no file in the caller's directory:
# it is never re-probed as a file after the command changes directory.
_NOT_A_CALLER_FILE: str | None = None


def _uri_like(ref: str) -> bool:
    """``scheme:...`` or ``git@host:path``: never a local file (a drive path is absolute)."""
    return ":" in ref.split("/", 1)[0] and not os.path.isabs(ref)


def _names_a_file(ref: str) -> bool:
    """A local file-form ref, even when missing: bound to the caller's directory."""
    if ref.startswith((".", "/", "~", "\\")) or os.path.isabs(ref):
        return True
    return ref.lower().endswith((".yml", ".yaml"))


def _is_file(path) -> bool:
    """``Path.is_file`` that treats an unreadable path as not a file."""
    try:
        return path.is_file()
    except OSError:
        return False


def bind_selected_policy_source(*, user_scope: bool = False) -> None:
    """Make a relative selected file absolute before a command changes directory.

    ``apm install --root`` changes the working directory; the selection names
    the caller's file, as ``--policy`` binds its path before the redirect.
    User scope and ``APM_POLICY_DISABLE`` ignore the selection, so they never probe it.
    """
    from .discovery import policy_disabled_by_env

    ref = selected_policy_source()
    if ref is None or user_scope or policy_disabled_by_env() or "://" in ref:
        return
    if _uri_like(ref) or not (_names_a_file(ref) or _is_file(_expand_policy_path(ref))):
        global _NOT_A_CALLER_FILE
        _NOT_A_CALLER_FILE = ref  # a URI or git-ish ref stays rejected, never a path
        return
    os.environ[POLICY_SOURCE_ENV] = str(_expand_policy_path(ref).absolute())


def selected_file_fingerprint(ref: str) -> bytes | None:
    """The selected local policy's content identity, for the install replay record.

    ``None`` for a URL, which the record keys through the policy cache like a
    discovered policy. The bytes of every local ``extends:`` ancestor follow, as
    the loader resolves the chain (the leaf is always parsed by the loader's own
    parser). A missing or unreadable file is its own state, so an edit or a
    deletion never replays a past success.
    """
    if "://" in ref:
        return None
    try:
        data = _expand_policy_path(ref).read_bytes()
    except OSError:
        return b"\x00absent"
    from ._chain_refs import local_ancestor_identity

    parts = [b"\x01" + hashlib.sha256(data).hexdigest().encode()]
    parts.extend(local_ancestor_identity(ref, data))
    return b"\n".join(parts)


def selected_source_label(ref: str) -> str:
    """Name the selected source in output: the variable and the redacted ref."""
    return f"{POLICY_SOURCE_ENV} {_redact_policy_ref(ref)}"


def unsupported_selected_source(ref: str) -> str | None:
    """Return why *ref* cannot be selected, or ``None`` for a file path or https URL."""
    if ref.startswith("https://"):
        return None
    shown = _redact_policy_ref(ref)
    if ref.startswith(("http://", "file:")) or "://" in ref or _uri_like(ref):
        return f"{POLICY_SOURCE_ENV} accepts a local policy file or an https:// URL, not {shown!r}"
    from .discovery import _is_unambiguous_local_policy_path

    # Only a path form or an existing file; a directory named like a ref
    # (``org``, ``owner/repo``) must never reach the repo or discovery parser.
    if _is_unambiguous_local_policy_path(ref) or _names_a_file(ref):
        return None
    if ref != _NOT_A_CALLER_FILE and _is_file(_expand_policy_path(ref)):
        return None
    return (
        f"{POLICY_SOURCE_ENV} accepts a local policy file or an https:// URL; "
        f"{shown!r} is neither (use a path such as ./{shown} for a file)"
    )


def selected_fetch_ref(ref: str) -> str:
    """The ref discovery loads: the https URL, or the file as an absolute path.

    An absolute path is always parsed as a local file, so the selection can
    only load that file or that URL, never a repository or discovery.
    """
    if ref.startswith("https://"):
        return ref
    return str(_expand_policy_path(ref).absolute())


def is_usable(result: PolicyFetchResult) -> bool:
    """A selected source counts only when it loaded fresh or from a fresh cache."""
    return result.policy is not None and not result.cache_stale and result.outcome != "cached_stale"


def selected_source_failure(
    result: PolicyFetchResult, ref: str, *, label: str | None = None
) -> PolicyFetchResult:
    """Project an unusable selected source into a result that always blocks.

    The failed source is carried as an explicit unavailable component, the
    routing every named policy source uses, so ``policy.fetch_failure_default``
    cannot downgrade it and neither discovery nor a stale cache replaces it.
    """
    from .explicit_source import _as_unavailable

    label = label or selected_source_label(ref)
    if result.policy is not None:
        stale = result.fetch_error or result.error or "the source could not be fetched"
        result = replace(
            result,
            policy=None,
            outcome="cache_miss_fetch_fail",
            error=f"the cached copy is stale and a fresh fetch failed ({stale})",
        )
    failed = replace(_as_unavailable(result, label), source=label, explicit=True)
    return PolicyFetchResult(
        source=label,
        outcome="absent",
        # Kept on the result so ``policy status`` can show why it failed.
        error=failed.error,
        warnings=list(result.warnings),
        explicit=True,
        unavailable_sources=[failed],
    )
