"""Which primitives the overwrite gate plans for a target before any write."""

from __future__ import annotations

from typing import Any

# The file primitives whose managed files OverwriteGate guards (#4360).
GATED_PRIMITIVES = ("prompts", "agents", "commands", "instructions")
# Targets that split one package's hooks into a file per event: an edit to one
# file must hold back the others, so their hook files are planned too (#7743).
_PER_EVENT_HOOK_TARGETS = frozenset({"kiro"})
# Targets whose hook files are planned at user scope only (#7793): a project install
# keeps the edited hook file and records what else it wrote (R115).
_USER_SCOPE_HOOK_TARGETS = frozenset({"copilot"})
# Targets whose primitives deploy outside files (the Copilot App's SQLite
# workflows): no OverwriteGate applies and planning them would write.
_UNGATED_TARGETS = frozenset({"copilot-app"})


def gated_primitives(target: Any, *, user_scope: bool = False) -> tuple[str, ...]:
    """The primitives whose files *target*'s plan may refuse."""
    name = getattr(target, "name", None)
    if name in _UNGATED_TARGETS:
        return ()
    if name in _PER_EVENT_HOOK_TARGETS or (user_scope and name in _USER_SCOPE_HOOK_TARGETS):
        return (*GATED_PRIMITIVES, "hooks")
    return GATED_PRIMITIVES
