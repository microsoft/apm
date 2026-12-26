"""``install --dev`` moves of ``dependencies`` declarations, undone when refused (#8002).

A requested package's ``dependencies`` declaration moves to ``devDependencies``
before validation (#3693). When validation refuses the request, the move is
undone, so the declaration stays where it was and is never reported as moved.
"""

from __future__ import annotations

import builtins
from collections.abc import Iterable
from typing import Any, NamedTuple


class MovedDeclaration(NamedTuple):
    """A ``dependencies`` declaration that ``install --dev`` moves."""

    request: int  # index of the requested package in the batch
    identity: str
    declared: tuple[Any, ...]  # the entries taken out of ``dependencies``
    position: int | None  # where it was appended to ``devDependencies``, if it was


def undo_refused_moves(
    declarations: Any,
    current_deps: builtins.list,
    other_deps: builtins.list,
    refused: Iterable[int],
) -> builtins.list[MovedDeclaration]:
    """Put each *refused* request's declarations back where they were; return the kept moves.

    *declarations* is the ``CrossSectionDeclarations`` that borrowed them:
    its ``moved`` records and its ``other_deps`` snapshot taken before any move.
    """
    refused = frozenset(refused)
    moves = declarations.moved
    undone = [move for move in moves if move.request in refused]
    # Moves append in order, so popping the last first leaves earlier positions valid.
    for move in reversed(undone):
        if move.position is not None:
            current_deps.pop(move.position)
    back = [entry for move in undone for entry in move.declared]
    gone = [entry for move in moves for entry in move.declared]
    index = 0
    for entry in declarations.other_deps:
        if any(entry is declared for declared in back):
            other_deps.insert(index, entry)
        elif any(entry is declared for declared in gone):
            continue
        index += 1
    return [move for move in moves if move.request not in refused]
