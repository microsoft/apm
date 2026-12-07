"""The only evidence -> state judgment of ``apm list``.

Readers and the APM layers collect :class:`~apm_cli.lens.model.Evidence`;
this module alone turns it into a :data:`~apm_cli.lens.model.State`, folds a
folder's member results into one content result, and takes an item's state
over its locations. A partial comparison never yields ``ok``.
"""

from __future__ import annotations

from collections.abc import Iterable

from .model import Content, Evidence, State

# Worst first: an item takes the first of these that any location has.
_SEVERITY: tuple[State, ...] = ("modified", "missing", "orphaned", "unverifiable", "ok")


def state(evidence: Evidence) -> State:
    """Judge one location.

    ``declared == "n/a"`` means APM recorded nothing for it, so it carries
    no health claim (``found``). For an APM-recorded location: drift beats
    absence, absence beats an undeclared (orphaned) owner, and anything
    short of a full match on a present path is ``unverifiable``.
    """
    if evidence.declared == "n/a":
        return "found"
    if evidence.content == "modified":
        return "modified"
    if evidence.present == "no" or evidence.content == "missing":
        return "missing"
    if evidence.declared == "no":
        return "orphaned"
    if evidence.present == "yes" and evidence.content == "matches":
        return "ok"
    return "unverifiable"


def item_state(states: Iterable[State]) -> State:
    """The worst state over an item's locations (``found`` when none is APM's)."""
    seen = set(states)
    for candidate in _SEVERITY:
        if candidate in seen:
            return candidate
    return "found"


def folder_content(
    members: Iterable[Content],
    *,
    folder_present: bool,
    extra_files: bool | None,
) -> Content:
    """Fold the recorded members of one APM folder into one content result.

    *extra_files* is ``True`` when the recursive name inventory found a file
    the record does not list, ``False`` when the walk completed and found
    none, and ``None`` when the walk was partial (truncated, unreadable
    subtree, a link not followed). An empty member set is no baseline.
    """
    if not folder_present:
        return "missing"
    results = tuple(members)
    if not results:
        # No baseline: extra files cannot be told from recorded ones.
        return "unverifiable"
    if extra_files is True or any(result in {"modified", "missing"} for result in results):
        return "modified"
    if extra_files is None:
        return "unverifiable"
    if all(result == "matches" for result in results):
        return "matches"
    return "unverifiable"


__all__ = ["folder_content", "item_state", "state"]
