"""Same-name agents, prompts and instructions: one winner per deployed path (#6610).

Two dependencies can ship a primitive that renders to the same path. Packages
integrate shallowest first, then in manifest declaration order (direct first,
transitive in resolver order), and the first package to claim a path in this
run keeps it; a later package skips it with one named warning. That is the
#5832 depth rule and OpenAPM req-pr-003 (the first declared wins), the rule
``install/skill_winners.py`` applies to skills (#6300). The claim
lives for one run and is never read from the lockfile, so the first install
and every later one pick the same package.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

_UNRANKED = 1 << 30
# Claimed path -> owning dependency key, per run (the run's materialization session).
_CLAIMS: WeakKeyDictionary[Any, dict[str, str]] = WeakKeyDictionary()


class _ReplayRun:
    """The claim scope of one audit replay, which has no materialization session."""


_REPLAY: ContextVar[_ReplayRun | None] = ContextVar("same_name_replay", default=None)


def integration_order(ctx: Any, deps: Sequence[Any]) -> list[Any]:
    """*deps* shallowest first, then in manifest declaration order; stable otherwise."""
    tree = getattr(getattr(ctx, "dependency_graph", None), "dependency_tree", None)
    depth: dict[str, int] = {}
    for node in getattr(tree, "nodes", {}).values():
        key = node.dependency_ref.get_unique_key()
        depth[key] = min(depth.get(key, node.depth), node.depth)
    from apm_cli.install.skill_winners import _graph_entries, declaration_order

    package = getattr(ctx, "apm_package", None)
    declared = declaration_order(
        package.get_all_apm_dependencies() if package else (),
        getattr(ctx, "existing_lockfile", None),
        _graph_entries(getattr(ctx, "dependency_graph", None)),
    )

    def rank(item: tuple[int, Any]) -> tuple[int, int, int]:
        index, dep_ref = item
        key = dep_ref.get_unique_key()
        return (depth.get(key, _UNRANKED), declared.get(key, _UNRANKED), index)

    return [dep_ref for _, dep_ref in sorted(enumerate(deps), key=rank)]


def replay_in_rank(prepared: Sequence[tuple], declared: dict[str, int]) -> Iterator[tuple]:
    """Audit replay's ``(lock_dep, ...)`` entries in install's integration order.

    While the replay loop runs, same-name paths are claimed as install claims
    them, so the replay renders the winner install deployed and reports no drift.
    """

    def rank(item: tuple[int, tuple]) -> tuple[int, int, int]:
        index, entry = item
        lock_dep = entry[0]
        key = lock_dep.get_unique_key()
        depth = getattr(lock_dep, "depth", None)
        return (depth if isinstance(depth, int) else _UNRANKED, declared.get(key, _UNRANKED), index)

    token = _REPLAY.set(_ReplayRun())
    try:
        yield from (entry for _, entry in sorted(enumerate(prepared), key=rank))
    finally:
        _REPLAY.reset(token)


def claim_scope(session: Any) -> Any:
    """The run whose claims apply: install's session, else the audit replay in progress."""
    return session if session is not None else _REPLAY.get()


def claim(scope: Any, path: Path, owner: str) -> str:
    """Claim *path* for *owner* in *scope*'s run; return the owner that holds it."""
    claims = _CLAIMS.setdefault(scope, {})
    return claims.setdefault(Path(path).resolve().as_posix(), owner)


def lost_claim_message(rel_path: str, winner: str, loser: str) -> str:
    """The one warning for a same-name primitive a later package does not deploy."""
    return (
        f"{rel_path}: {winner} and {loser} both ship this file; kept {winner}'s "
        f"(shallower, or declared first), skipped {loser}'s. Rename one of the files."
    )
