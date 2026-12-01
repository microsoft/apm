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
