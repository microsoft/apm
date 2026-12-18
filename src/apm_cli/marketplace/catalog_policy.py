"""The one deny-before-fetch decision for marketplace catalogs (G-MARKETPLACE-DENY-FETCH).

``marketplace.allow`` judges a catalog by its registered origin, which is known
before any request. :func:`refuse_denied_catalog` is called by every catalog
read (network fetch, cache read, registration probe) before it contacts the
catalog or reads its cache entry, so a catalog a blocking org policy does not
admit is never fetched, cached or served from a cache written before the rule.
The install gate still reports the same rule for locked and declared origins.

Cost: an allowed read pays one per-command policy lookup (memoized discovery)
and one pattern match; a denied read does no I/O at all.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from .errors import MarketplacePolicyRefusedError
from .models import MarketplaceSource

_MEMO = "marketplace-catalog-policy"
# The scope root and --no-policy a command declared. Not an invocation memo: a
# lifecycle script that runs mid-command drops the memos (forget_invocation_memos),
# which must re-discover the policy but never forget whose policy it is. Cleared
# when the command's invocation scope ends (forget_declaration).
_DECLARED: list[tuple[Path, bool]] = []
_DECLARED_LOCK = threading.Lock()


def declare_catalog_policy(policy_root: Path, *, no_policy: bool) -> None:
    """Name the scope root and ``--no-policy`` the catalog gate reads for this command.

    Install and update entries call this before resolution; any other command
    uses the current directory's project and the org policy it discovers.
    """
    from ..core.invocation_memo import invocation_memo

    with _DECLARED_LOCK:
        _DECLARED[:] = [(Path(policy_root), no_policy)]
    memo = invocation_memo(_MEMO)
    if memo is not None:
        memo.clear()


def forget_declaration() -> None:
    """Drop the command's declaration (its invocation scope ended)."""
    with _DECLARED_LOCK:
        _DECLARED.clear()


def _blocking_policy() -> tuple[Any, str | None]:
    """(the blocking org policy of this command, why policy is unusable), read once.

    Only a CLI command (an open invocation scope) consults policy; its install
    gate reports the same rule for direct API callers. A discovery outcome that
    blocks an install (an unreachable policy under ``fetch_failure_default:
    block``, a ``policy.hash`` mismatch, an incomplete chain, a failed
    ``--policy`` source) blocks every catalog read too: fail closed.
    """
    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    if memo is None:
        return None, None  # not a command (a direct API caller): no policy is discovered here
    if "policy" not in memo:
        with _DECLARED_LOCK:
            declared = _DECLARED[0] if _DECLARED else (Path.cwd(), False)
        root, no_policy = declared
        memo["policy"], memo["unusable"] = _discover(Path(root).resolve(), no_policy=no_policy)
    return memo["policy"], memo["unusable"]


def _discover(root: Path, *, no_policy: bool) -> tuple[Any, str | None]:
    from ..install.errors import PolicyViolationError
    from ..policy.discovery import policy_disabled_by_env
    from ..policy.outcome_routing import resolve_trust_policy

    if no_policy or policy_disabled_by_env():
        return None, None
    try:
        policy = resolve_trust_policy(root, announce=False, raise_blocking_errors=True)
    except PolicyViolationError as blocked:
        return None, str(blocked)
    if policy is None or policy.enforcement != "block":
        return None, None
    return policy, None


def catalog_denial(source: MarketplaceSource, allow: Any) -> str | None:
    """Why the ``marketplace.allow`` list *allow* refuses *source*, else ``None``.

    The same match the install gate makes: a catalog with no portable origin
    (a local catalog) cannot be named by an allow list, so it is refused.
    """
    from .source_identity import marketplace_origin

    return origin_denial(marketplace_origin(source), allow, label=source.display_source)


def origin_denial(origin: str, allow: Any, *, label: str = "") -> str | None:
    """Why the ``marketplace.allow`` list *allow* refuses the catalog *origin*, else ``None``."""
    from ..policy.matcher import first_matching_pattern
    from .source_identity import marketplace_policy_subject

    subject = marketplace_policy_subject(origin) if origin else ""
    patterns = tuple(marketplace_policy_subject(pattern) for pattern in allow)
    if subject and first_matching_pattern(subject, patterns) is not None:
        return None
    return f"origin '{subject or label}' is not in the org policy marketplace.allow list"


def locked_catalog_denied(lockfile: Any, dependency: Any, policy: Any) -> bool:
    """Whether *policy* refuses the catalog a locked marketplace *dependency* came from.

    A lock row with ``discovered_via`` names its catalog origin (``source_url``),
    so a replay refuses it before cloning anything, like a catalog read.
    Cost: one dict lookup and one pattern match, no I/O.
    """
    allow = getattr(getattr(policy, "marketplace", None), "allow", None)
    if allow is None or lockfile is None:
        return False
    row = getattr(lockfile, "dependencies", {}).get(dependency.get_unique_key())
    if row is None or not getattr(row, "discovered_via", None):
        return False
    return origin_denial(getattr(row, "source_url", "") or "", allow) is not None


def refuse_denied_catalog(source: MarketplaceSource) -> None:
    """Raise :class:`MarketplacePolicyRefusedError` before reading a catalog policy denies.

    The single owner of the deny-before-fetch decision: every catalog read
    calls it first. No request, no cache read and no cache write follow a
    refusal.
    """
    policy, unusable = _blocking_policy()
    if unusable is not None:
        raise MarketplacePolicyRefusedError(
            source.name, f"the org policy that governs marketplace.allow is unusable ({unusable})"
        )
    marketplace = getattr(policy, "marketplace", None)
    allow = getattr(marketplace, "allow", None)
    if allow is None:
        return
    reason = catalog_denial(source, allow)
    if reason is not None:
        raise MarketplacePolicyRefusedError(source.name, reason)
