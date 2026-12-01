"""A user's byte-identical twin of an APM hook record (R135, R189).

Uninstall cleanup removes only the proven copy of a recorded entry and keeps
the user's identical unmarked twin, so the pre-write refusal never names one.
"""

from __future__ import annotations


def _bare(entry: dict) -> dict:
    return {key: value for key, value in entry.items() if key != "_apm_source"}


def exact_record_twin(event: str, entry: dict, sidecar: dict, owner: str) -> bool:
    """Whether *entry* equals one of *owner*'s *event* records, marker aside."""
    records = sidecar.get(event)
    if not isinstance(records, list):
        return False
    bare = _bare(entry)
    return any(
        isinstance(record, dict) and record.get("_apm_source") == owner and _bare(record) == bare
        for record in records
    )


def unclaimed_twin(event: str, entry: dict, hooks: dict, sidecar: dict, owner: str) -> bool:
    """Whether no live *owner* record claims *entry* (R189c): never refused.

    One record proves one entry. Every *owner* record in *entry*'s slot already
    proves its own entry on disk (*hooks*, markers restored), so an extra
    unmarked copy in that slot, such as a user's twin of a former version, is
    claimed by none. A record with no proven entry claims it: an edit refuses.
    """
    from collections import Counter

    from apm_cli.integration.hook_ownership import _content_key, _same_slot

    records = [
        record
        for record in sidecar.get(event) or ()
        if isinstance(record, dict)
        and record.get("_apm_source") == owner
        and _same_slot(record, entry, event)
    ]
    proven = Counter(
        _content_key(item)
        for item in hooks.get(event) or ()
        if isinstance(item, dict) and item.get("_apm_source") == owner
    )
    for record in records:
        key = _content_key(record)
        if not proven[key]:
            return False
        proven[key] -= 1
    return bool(records)


def never_refused(event: str, entry: dict, hooks: dict, sidecar: dict, owner: str) -> bool:
    """A twin cleanup keeps (R189): an exact record twin, or one no live record claims."""
    return exact_record_twin(event, entry, sidecar, owner) or unclaimed_twin(
        event, entry, hooks, sidecar, owner
    )
