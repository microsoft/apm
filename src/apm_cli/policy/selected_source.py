"""Operator-selected policy source: ``APM_POLICY_SOURCE`` (#5547).

A local policy file or an ``https://`` URL that replaces Git-remote discovery
for project commands. This module owns reading the selection and turning an
unusable selected source into a fail-closed result; discovery owns fetching.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
from collections.abc import Iterator
from dataclasses import replace

from .discovery_support import PolicyFetchResult, _expand_policy_path, _redact_policy_ref

POLICY_SOURCE_ENV = "APM_POLICY_SOURCE"
# The user-scope selection (#3703): ``apm config set policy-source <ref>``.
USER_POLICY_SOURCE_KEY = "policy-source"
_USER_LABEL = f"config {USER_POLICY_SOURCE_KEY}"
# Which selection is resolving: names it in every message the owner builds.
_ORIGIN: contextvars.ContextVar[str] = contextvars.ContextVar(
    "apm_selected_policy_origin", default=POLICY_SOURCE_ENV
)


def selected_policy_source() -> str | None:
    """Return the selected source from ``APM_POLICY_SOURCE``, or ``None`` when unset."""
    return os.environ.get(POLICY_SOURCE_ENV, "").strip() or None


def user_policy_source() -> str | None:
    """Return the user-scope source from ``apm config``, or ``None`` when unset."""
    from apm_cli.config import get_policy_source

    return get_policy_source()


def scope_selected_source(*, user_scope: bool) -> str | None:
    """The one answer to which selected source replaces discovery for a scope (#3703).

    Project commands read ``APM_POLICY_SOURCE``; user-scope (``-g``) commands
    read only the ``policy-source`` config key, never the variable.
    """
    return user_policy_source() if user_scope else selected_policy_source()


@contextlib.contextmanager
def selection_origin(*, user_scope: bool) -> Iterator[None]:
    """Name the user-scope key, not the variable, while its selection resolves."""
    token = _ORIGIN.set(_USER_LABEL if user_scope else POLICY_SOURCE_ENV)
    try:
        yield
    finally:
        _ORIGIN.reset(token)


def current_selection_origin() -> str:
    """The display name of the selection currently resolving (variable or user key)."""
    return _ORIGIN.get()


def user_source_ref(ref: str) -> str:
    """Validate *ref* for the ``policy-source`` key; return it as stored (#3703).

    Raises:
        ValueError: If *ref* is neither an ``https://`` URL nor a local file path.
    """
    ref = ref.strip()
    with selection_origin(user_scope=True):
        reason = unsupported_selected_source(ref) if ref else f"{_USER_LABEL} needs a value"
    if reason is not None:
        raise ValueError(reason)
    return selected_fetch_ref(ref)


def ignored_variable_notice(*, user_scope: bool) -> str | None:
    """The one line a ``-g`` command prints when only ``APM_POLICY_SOURCE`` is set."""
    if not user_scope or selected_policy_source() is None or user_policy_source() is not None:
        return None
    from apm_cli.core.remediation import USER_POLICY_SOURCE_UNSET

    return (
        f"{POLICY_SOURCE_ENV} does not apply to user-scope (-g) commands; "
        f"{USER_POLICY_SOURCE_UNSET.clause()}."
    )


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


def display_policy_source(ref: str) -> str:
    """*ref* as output names a policy-source value (#6826 review FiEr6).

    A URL renders through the one policy-ref redactor ``apm policy status`` uses
    (userinfo, query and fragment dropped), and its credential components are
    declared to the process-output masker so any other sink masks them by value.
    A local policy file prints as stored: ``#`` and ``?`` belong to its name.

    cost: one urlsplit of the value per printed line; no I/O.
    """
    if "://" not in ref:
        return ref
    from apm_cli.utils.credential_rendering import note_declared_source

    note_declared_source(ref)
    return _redact_policy_ref(ref)


def selected_source_label(ref: str) -> str:
    """Name the selected source in output: the variable and the redacted ref."""
    return f"{_ORIGIN.get()} {_redact_policy_ref(ref)}"


def explicit_source_kind(source: str) -> str:
    """How the explicit *source* of a failed result was chosen (#7586).

    A selected source carries the label :func:`selected_source_label` gave it;
    any other explicit source was named by ``--policy``.
    """
    if source.startswith(f"{POLICY_SOURCE_ENV} "):
        return f"a source set by {POLICY_SOURCE_ENV}"
    if source.startswith(f"{_USER_LABEL} "):
        return f"a source set by the {USER_POLICY_SOURCE_KEY} config key"
    return "a named --policy source"


def unsupported_selected_source(ref: str) -> str | None:
    """Return why *ref* cannot be selected, or ``None`` for a file path or https URL."""
    if ref.startswith("https://"):
        return None
    shown = _redact_policy_ref(ref)
    if ref.startswith(("http://", "file:")) or "://" in ref or _uri_like(ref):
        return f"{_ORIGIN.get()} accepts a local policy file or an https:// URL, not {shown!r}"
    from .discovery import _is_unambiguous_local_policy_path

    # Only a path form or an existing file; a directory named like a ref
    # (``org``, ``owner/repo``) must never reach the repo or discovery parser.
    if _is_unambiguous_local_policy_path(ref) or _names_a_file(ref):
        return None
    if ref != _NOT_A_CALLER_FILE and _is_file(_expand_policy_path(ref)):
        return None
    return (
        f"{_ORIGIN.get()} accepts a local policy file or an https:// URL; "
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
