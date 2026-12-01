"""Whose candidate an unmarked hook entry is (R179).

An unmarked entry in a removed owner's slot is that owner's candidate (S2),
unless it runs a DEPLOYED hook script that another owner's record in the same
slot runs and none of the removed owner's scripts: the entry is the other
owner's (edited, or retained after its removal), never this owner's. Only a
whole command word naming a deployed hook script counts (``.../hooks/...``),
so a shared interpreter (``/usr/bin/env``, ``/bin/sh``) or a lookalike path
(``../``, ``.bak``, a prefix) is never evidence. With no record of the removed
owner (S4) nothing narrows: the caller keeps every script match.
"""

from __future__ import annotations

import shlex


def _script_words(commands: list[str]) -> set[str]:
    """The whole command words that name a deployed hook script (``<root>/hooks/...``)."""
    words: set[str] = set()
    for command in commands:
        try:
            parts = shlex.split(command.replace("\\", "/"))
        except ValueError:
            parts = command.replace("\\", "/").split()
        words.update(part for part in parts if "/hooks/" in f"/{part.lstrip('./')}")
    return words


def runs_another_owners_script(event: str, entry: dict, sidecar: dict, markers: set[str]) -> bool:
    """True when *entry* runs a deployed script only another owner's record in its slot runs.

    Never without a record of the removed owner (S4), and never when the entry
    runs any script a removed owner's record runs: such an entry stays that
    owner's candidate and is refused, never left running a script its removal
    deletes.
    """
    from apm_cli.integration.hook_ownership import _entry_commands, _owned_entry, _same_slot

    mine = _script_words(_entry_commands(event, entry))
    records = sidecar.get(event)
    if not mine or not isinstance(records, list):
        return False
    removed = [
        _script_words(_entry_commands(record_event, record))
        for record_event, owned in sidecar.items()
        for record in (owned if isinstance(owned, list) else ())
        if _owned_entry(record) and record["_apm_source"] in markers
    ]
    if not removed or any(mine & words for words in removed):
        return False
    return any(
        _owned_entry(record)
        and record["_apm_source"] not in markers
        and _same_slot(record, entry, event)
        and mine & _script_words(_entry_commands(event, record))
        for record in records
    )
