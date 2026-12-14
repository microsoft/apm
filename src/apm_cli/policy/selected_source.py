"""Operator-selected policy source: ``APM_POLICY_SOURCE`` (#5547).

A local policy file or an ``https://`` URL that replaces Git-remote discovery
for project commands. This module owns reading the selection and turning an
unusable selected source into a fail-closed result; discovery owns fetching.
"""

from __future__ import annotations

import os
from dataclasses import replace

from .discovery_support import PolicyFetchResult, _expand_policy_path, _redact_policy_ref

POLICY_SOURCE_ENV = "APM_POLICY_SOURCE"


def selected_policy_source() -> str | None:
    """Return the selected source from ``APM_POLICY_SOURCE``, or ``None`` when unset."""
    return os.environ.get(POLICY_SOURCE_ENV, "").strip() or None


def selected_source_label(ref: str) -> str:
    """Name the selected source in output: the variable and the redacted ref."""
    return f"{POLICY_SOURCE_ENV} {_redact_policy_ref(ref)}"


def unsupported_selected_source(ref: str) -> str | None:
    """Return why *ref* cannot be selected, or ``None`` for a file path or https URL."""
    if ref.startswith("https://"):
        return None
    if ref.startswith(("http://", "file:")) or "://" in ref:
        return f"{POLICY_SOURCE_ENV} accepts a local policy file or an https:// URL, not {ref!r}"
    from .discovery import _is_unambiguous_local_policy_path

    if _is_unambiguous_local_policy_path(ref) or _expand_policy_path(ref).exists():
        return None
    return (
        f"{POLICY_SOURCE_ENV} accepts a local policy file or an https:// URL; "
        f"{ref!r} is neither (use a path such as ./{ref} for a file)"
    )


def is_usable(result: PolicyFetchResult) -> bool:
    """A selected source counts only when it loaded fresh or from a fresh cache."""
    return result.policy is not None and not result.cache_stale and result.outcome != "cached_stale"


def selected_source_failure(result: PolicyFetchResult, ref: str) -> PolicyFetchResult:
    """Project an unusable selected source into a result that always blocks.

    The failed source is carried as an explicit unavailable component, the
    routing every named policy source uses, so ``policy.fetch_failure_default``
    cannot downgrade it and neither discovery nor a stale cache replaces it.
    """
    from .explicit_source import _as_unavailable

    label = selected_source_label(ref)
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
        explicit=True,
        unavailable_sources=[failed],
    )
