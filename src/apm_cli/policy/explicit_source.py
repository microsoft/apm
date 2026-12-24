"""Explicit policy sources for install/update (#1925) and CI audit (#5992).

Install/update ``--policy`` adds to discovery. CI audit ``--policy-add``
adds to the discovered or explicitly selected base; audit ``--policy``
alone still replaces discovery.

This module owns two decisions:

* the process-scoped explicit source a command opens with
  :func:`explicit_policy_scope` and discovery reads with
  :func:`active_explicit_policy_source`, so every install-time policy reader
  (dependency gate, preflights, executable trust, lifecycle scripts) sees the
  same effective policy; and
* :func:`compose_explicit_policy`, which combines the discovered result with
  the explicit one through tighten-only inheritance (the explicit source can
  add constraints, never remove them). A source that cannot be loaded is kept
  in ``unavailable_sources``: outcome routing fails closed on the named
  ``--policy`` source whatever ``policy.fetch_failure_default`` says, and
  applies that default only to a failed discovered policy.
"""

from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import TYPE_CHECKING

from .discovery_support import explicit_origin_scope

if TYPE_CHECKING:  # pragma: no cover - type-checking only
    from pathlib import Path

    from .discovery import PolicyFetchResult

# Printed for a --policy URL that is not safe to print: the user types their own again.
UNPRINTED_POLICY_SOURCE = "<your-policy-url>"

_LOCK = threading.RLock()
_active_source: str | None = None
_replacing_source: str | None = None


def is_explicit_policy_source(source: str | None) -> bool:
    """An audit override names a required policy unless it requests discovery."""
    return bool(source) and source != "org"


def audit_policy_is_required(source: str | None, project_root: Path) -> bool:
    """Whether audit ``--policy`` *source* must resolve a policy or fail closed.

    A named source always must. ``org`` must too when it replaces an
    ``APM_POLICY_SOURCE`` selection that applies at *project_root*: the
    operator selected a policy, so an ``org`` that resolves none never silently
    drops enforcement. User scope ignores the selection, so it never applies there.
    """
    if is_explicit_policy_source(source):
        return True
    from .discovery import _selected_project_source

    return source == "org" and _selected_project_source(project_root) is not None


def replaced_selection_reason(fetch_result: PolicyFetchResult) -> str:
    """Why ``--policy org``, replacing the selection, resolved no policy."""
    from .outcome_routing import outcome_cause
    from .selected_source import selected_policy_source, selected_source_label

    cause = outcome_cause(
        fetch_result.outcome, fetch_result.source, fetch_result.error or fetch_result.fetch_error
    )
    label = selected_source_label(selected_policy_source() or "")
    return f"--policy org replaced {label} and resolved no org policy ({cause})"


def normalize_explicit_policy_source(source: str | None) -> str | None:
    """Return the canonical explicit source, or ``None`` for discovery only.

    ``org`` (and an empty value) means auto-discovery, which always runs, so
    it adds no explicit source. A local path is made absolute so a later
    working-directory change (``--root``) cannot retarget it.
    """
    if not source:
        return None
    source = source.strip()
    if not is_explicit_policy_source(source):
        return None
    from .discovery import _expand_policy_path, _is_unambiguous_local_policy_path

    path = _expand_policy_path(source)
    if path.is_file() or _is_unambiguous_local_policy_path(source):
        return str(path.resolve())
    return source


@contextlib.contextmanager
def explicit_policy_scope(source: str | None) -> Iterator[str | None]:
    """Bind an explicit policy source to one command invocation.

    Opened once per invocation by the shared ``--policy`` option of
    ``apm install`` and ``apm update`` (``commands/_helpers.py``).
    Yields the normalized source (``None`` when discovery alone applies).
    """
    global _active_source
    normalized = normalize_explicit_policy_source(source)
    with _LOCK:
        previous = _active_source
        _active_source = normalized
    try:
        yield normalized
    finally:
        with _LOCK:
            _active_source = previous


def active_explicit_policy_source() -> str | None:
    """Return the explicit policy source bound to this invocation, if any."""
    with _LOCK:
        return _active_source


def printable_explicit_policy_source() -> str | None:
    """The active ``--policy`` source for a printed command, never with a credential.

    A URL with a part that may hold one (user information, a query or a fragment) is
    replaced by :data:`UNPRINTED_POLICY_SOURCE`: without that part it could name a
    weaker policy. The placeholder names no policy, so running it as printed blocks.
    """
    from .discovery_support import _redact_policy_ref

    source = active_explicit_policy_source()
    if source is None:
        return None
    if os.path.isabs(source):  # a local file, made absolute when it was bound
        return source.replace(os.sep, "/")
    return source if _redact_policy_ref(source) == source else UNPRINTED_POLICY_SOURCE


@contextlib.contextmanager
def replacing_policy_scope(source: str | None) -> Iterator[None]:
    """Bind audit ``--policy``, which replaces discovery, to one invocation (#7192).

    Every policy reader of the run (the checks, the drift replay, executable and
    MCP trust) then resolves *source* instead of Git-remote discovery.
    """
    global _replacing_source
    with _LOCK:
        previous = _replacing_source
        _replacing_source = source or None
    try:
        yield
    finally:
        with _LOCK:
            _replacing_source = previous


def with_replacing_selection(discover: Callable[..., PolicyFetchResult]):
    """Give a discovery that names no override the run's replacing ``--policy``."""
    import functools

    @functools.wraps(discover)
    def selected(project_root: Path, **options) -> PolicyFetchResult:
        if options.get("policy_override") is None:
            with _LOCK:
                source = _replacing_source
            if source is not None:
                options["policy_override"] = source
        return discover(project_root, **options)

    return selected


def explicit_source_needs_standalone_check(apm_package, project_root=None) -> bool:
    """True when a named source (``--policy``, a selected APM_POLICY_SOURCE or,
    at user scope, the policy-source key), or an admin policy layer, applies and
    no APM dependency gate will load it (no APM dependencies): the caller must
    route it alone."""
    if apm_package.has_any_apm_dependencies():
        return False
    if active_explicit_policy_source() is not None:
        return True
    from .admin_source import admin_layer_applies

    if admin_layer_applies():
        # A machine policy applies to every project, dependency-free too (#6724 T3).
        return True
    from pathlib import Path

    from apm_cli.core.scope import policy_discovery_uses_git_remote

    from .selected_source import scope_selected_source, selected_policy_source

    if project_root is None:
        return selected_policy_source() is not None
    user_scope = not policy_discovery_uses_git_remote(Path(project_root))
    return scope_selected_source(user_scope=user_scope) is not None


def _as_unavailable(result: PolicyFetchResult, label: str) -> PolicyFetchResult:
    """Project a component that produced no policy into a routed failure.

    The label is credential-free: it is printed and raised as-is.
    """
    from .discovery import _redact_policy_ref
    from .outcome_routing import POLICY_NOT_PUBLISHED_OUTCOMES, classify_discovery_outcome

    source = _redact_policy_ref(result.source) if result.source else label
    if classify_discovery_outcome(result, fetch_failure_default="warn").unresolved:
        # A resolution failure keeps its outcome and fail-closed routing.
        return replace(result, source=source)
    reason = result.error or result.fetch_error
    if not reason and result.outcome in POLICY_NOT_PUBLISHED_OUTCOMES:
        # A cache-only (offline) lookup with no cached copy reports no source.
        reason = "no apm-policy.yml found" if result.source else "no cached copy available offline"
    return replace(
        result,
        policy=None,
        outcome="cache_miss_fetch_fail",
        source=source,
        error=reason or result.outcome or "no policy was resolved",
    )


def compose_explicit_policy(
    discovered: PolicyFetchResult,
    resolve: Callable[[str], PolicyFetchResult],
    *,
    additive_sources: tuple[str, ...] = (),
) -> PolicyFetchResult:
    """Fold ordered audit additions, or the active install/update source, over the base.

    *resolve* loads one source with its ``extends:`` chain. The project's
    ``policy.hash`` pin covers the base only, so *resolve* runs unpinned.

    The discovered policy is the parent and the explicit policy the child of
    a tighten-only merge, so the explicit source can never re-allow what the
    discovered policy denies. A failed component is carried in
    ``unavailable_sources`` (the explicit one marked ``explicit=True``) and
    routed by ``route_discovery_outcome``. A valid stale cached copy counts
    as loaded.
    """
    from .discovery import _redact_policy_ref
    from .outcome_routing import POLICY_DISCOVERY_ERRORS, discovery_failure_result

    if discovered.outcome == "disabled":
        return discovered
    if not additive_sources:
        source = active_explicit_policy_source()
        if source is None:
            return discovered
        with explicit_origin_scope():
            resolved = resolve(source)
        return _compose_one(discovered, resolved, f"--policy {_redact_policy_ref(source)}")

    from .attribution import RuleOrigins, extend_origins

    chain = list(discovered.chain_sources)
    if not chain and discovered.found:
        chain.append(_redact_policy_ref(discovered.source))
    # Attribution evidence follows the chain layer by layer (#6000).
    origins = discovered.rule_origins if discovered.found else RuleOrigins(size=0, rules={})
    if origins is not None and origins.size != len(chain):
        origins = None
    for source in additive_sources:
        try:
            with explicit_origin_scope():
                explicit = resolve(source)
        except POLICY_DISCOVERY_ERRORS as exc:
            explicit = discovery_failure_result(exc)
        discovered = _compose_one(discovered, explicit, _redact_policy_ref(source))
        if not explicit.found:
            # A later layer must never mask a failed required source.
            return discovered
        layer = explicit.chain_sources or [_redact_policy_ref(explicit.source)]
        chain.extend(layer)
        origins = extend_origins(origins, explicit.rule_origins, added_size=len(layer))
    return replace(discovered, chain_sources=chain, rule_origins=origins)


def _compose_one(
    discovered: PolicyFetchResult, explicit: PolicyFetchResult, label: str
) -> PolicyFetchResult:
    """Apply one explicit child, preserving the routing of each failed component."""
    from . import inheritance
    from .discovery_support import merged_outcome
    from .outcome_routing import POLICY_NOT_PUBLISHED_OUTCOMES

    if explicit.outcome == "disabled":
        return discovered
    if explicit.policy is None:
        # The named source failed: routing blocks on it unconditionally.
        failed = replace(_as_unavailable(explicit, label), explicit=True)
        return replace(
            discovered,
            explicit=True,
            unavailable_sources=[*discovered.unavailable_sources, failed],
        )

    if discovered.policy is None:
        failed = []
        if discovered.outcome not in POLICY_NOT_PUBLISHED_OUTCOMES and (
            discovered.outcome or discovered.error
        ):
            failed.append(_as_unavailable(discovered, "org policy discovery"))
        return replace(
            explicit,
            explicit=True,
            unavailable_sources=[*explicit.unavailable_sources, *failed],
        )

    merged = inheritance.merge_policies(discovered.policy, explicit.policy)
    stale = next(
        (r for r in (discovered, explicit) if r.outcome == "cached_stale"),
        None,
    )
    outcome = merged_outcome(merged, (discovered.outcome, explicit.outcome))
    return replace(
        discovered,
        policy=merged,
        # The discovered evidence does not cover the explicit source (#6000).
        rule_origins=None,
        source=f"{discovered.source} + {explicit.source}",
        outcome=outcome,
        explicit=True,
        cached=discovered.cached and explicit.cached,
        cache_stale=stale is not None,
        cache_age_seconds=stale.cache_age_seconds if stale else None,
        fetch_error=stale.fetch_error if stale else None,
        warnings=[*discovered.warnings, *explicit.warnings],
        unavailable_sources=[*discovered.unavailable_sources, *explicit.unavailable_sources],
    )
