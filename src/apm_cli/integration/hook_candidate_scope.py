"""Whose candidate an unmarked hook entry is (R179).

An unmarked entry in a removed owner's slot is that owner's candidate (S2),
unless a record of ANOTHER owner in the same slot runs a script the entry
runs and no record of the removed owner does: the entry is the other
owner's (edited, or retained after its removal), never this owner's.
"""

from __future__ import annotations

import shlex


def _script_words(commands: list[str]) -> set[str]:
    words: set[str] = set()
    for command in commands:
        try:
            parts = shlex.split(command)
        except ValueError:
            parts = command.split()
        words.update(part for part in parts if "/" in part)
    return words


def runs_another_owners_script(event: str, entry: dict, sidecar: dict, markers: set[str]) -> bool:
    """True when *entry* runs a script only another owner's record in its slot runs."""
    from apm_cli.integration.hook_ownership import _entry_commands, _owned_entry, _same_slot

    mine = _script_words(_entry_commands(event, entry))
    records = sidecar.get(event)
    if not mine or not isinstance(records, list):
        return False
    foreign = False
    for record in records:
        if not (_owned_entry(record) and _same_slot(record, entry, event)):
            continue
        if mine & _script_words(_entry_commands(event, record)):
            if record["_apm_source"] in markers:
                return False
            foreign = True
    return foreign
