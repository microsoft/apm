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

from pathlib import Path
from typing import Any

from .errors import MarketplacePolicyRefusedError
from .models import MarketplaceSource

_MEMO = "marketplace-catalog-policy"


def declare_catalog_policy(policy_root: Path, *, no_policy: bool) -> None:
    """Name the scope root and ``--no-policy`` the catalog gate reads for this command.

    An install entry calls this before resolution; any other command uses the
    current directory's project and the org policy it discovers.
    """
    from ..core.invocation_memo import invocation_memo

    memo = invocation_memo(_MEMO)
    if memo is not None:
        memo.clear()
        memo["root"], memo["no_policy"] = Path(policy_root), no_policy


def _blocking_policy() -> Any:
    """The blocking org policy of this command, read once per command.

    Only a CLI command (an open invocation scope) consults policy; its install
    gate reports the same rule for direct API callers.
    """
    from ..core.invocation_memo import invocation_memo
    from ..policy.install_preflight import prefetch_identity_policy

    memo = invocation_memo(_MEMO)
    if memo is None:
        return None  # not a command (a direct API caller): no policy is discovered here
    if "policy" not in memo:
        root = Path(memo.get("root") or Path.cwd()).resolve()
        memo["policy"] = prefetch_identity_policy(root, no_policy=bool(memo.get("no_policy")))
    return memo["policy"]


def catalog_denial(source: MarketplaceSource, allow: Any) -> str | None:
    """Why the ``marketplace.allow`` list *allow* refuses *source*, else ``None``.

    The same match the install gate makes: a catalog with no portable origin
    (a local catalog) cannot be named by an allow list, so it is refused.
    """
    from ..policy.matcher import first_matching_pattern
    from .source_identity import marketplace_origin, marketplace_policy_subject

    origin = marketplace_origin(source)
    subject = marketplace_policy_subject(origin) if origin else ""
    patterns = tuple(marketplace_policy_subject(pattern) for pattern in allow)
    if subject and first_matching_pattern(subject, patterns) is not None:
        return None
    named = subject or source.display_source
    return f"origin '{named}' is not in the org policy marketplace.allow list"


def refuse_denied_catalog(source: MarketplaceSource) -> None:
    """Raise :class:`MarketplacePolicyRefusedError` before reading a catalog policy denies.

    The single owner of the deny-before-fetch decision: every catalog read
    calls it first. No request, no cache read and no cache write follow a
    refusal.
    """
    policy = _blocking_policy()
    marketplace = getattr(policy, "marketplace", None)
    allow = getattr(marketplace, "allow", None)
    if allow is None:
        return
    reason = catalog_denial(source, allow)
    if reason is not None:
        raise MarketplacePolicyRefusedError(source.name, reason)
