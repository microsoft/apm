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
    """Whether *entry* is a twin no live *owner* record claims (R189c): never refused.

    One record proves one entry. Every *owner* record in *entry*'s slot already
    proves its own entry on disk (*hooks*, markers restored), and *entry* runs a
    hook script one of them runs: a user's copy of a former version, claimed by
    none. A record with no proven entry claims it (an edit refuses), and an
    entry running none of their scripts stays the owner's candidate (R179, S2).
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
    ran = set().union(*(_script_words(event, record) for record in records))
    return bool(ran & _script_words(event, entry))


def _script_words(event: str, entry: dict) -> set[str]:
    """The command words of *entry* that name a deployed hook script (``.../hooks/...``)."""
    import shlex

    from apm_cli.integration.hook_ownership import _entry_commands

    words: set[str] = set()
    # A Windows path survives tokenizing, compared with "/" separators (#5602 review).
    for command in (raw.replace("\\", "/") for raw in _entry_commands(event, entry)):
        try:
            parts = shlex.split(command)
        except ValueError:
            parts = command.split()
        words |= {part for part in parts if "/hooks/" in f"/{part}"}
    return words


def never_refused(event: str, entry: dict, hooks: dict, sidecar: dict, owner: str) -> bool:
    """A twin cleanup keeps (R189): an exact record twin, or one no live record claims."""
    return exact_record_twin(event, entry, sidecar, owner) or unclaimed_twin(
        event, entry, hooks, sidecar, owner
    )


def named_twin(shown: str, event: str, entry: dict) -> bool:
    """Whether the one R189c twin owner already named *entry* in *shown* this command.

    The owner (hook_merge_keeps.name_former_twins, where present) names a
    user's twin once and holds its script; rule F then names nothing more.
    It records ``(shown, event, content key)`` in ``hook-former-twins``.
    """
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.integration.hook_ownership import _content_key

    named = invocation_memo("hook-former-twins")
    return bool(named) and (shown, event, _content_key(entry)) in named
