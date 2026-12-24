"""Which primitives the overwrite gate plans for a target before any write."""

from __future__ import annotations

from typing import Any

# The file primitives whose managed files OverwriteGate guards (#4360).
GATED_PRIMITIVES = ("prompts", "agents", "commands", "instructions")
# Targets that split one package's hooks into a file per event: an edit to one
# file must hold back the others, so their hook files are planned too (#7743).
_PER_EVENT_HOOK_TARGETS = frozenset({"kiro"})
# Targets whose primitives deploy outside files (the Copilot App's SQLite
# workflows): no OverwriteGate applies and planning them would write.
_UNGATED_TARGETS = frozenset({"copilot-app"})


def gated_primitives(target: Any) -> tuple[str, ...]:
    """The primitives whose files *target*'s plan may refuse."""
    name = getattr(target, "name", None)
    if name in _UNGATED_TARGETS:
        return ()
    if name in _PER_EVENT_HOOK_TARGETS:
        return (*GATED_PRIMITIVES, "hooks")
    return GATED_PRIMITIVES
