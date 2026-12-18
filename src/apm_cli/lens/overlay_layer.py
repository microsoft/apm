"""The personal-harness layer of ``apm list``: files the overlay receipt records.

A project install for a harness outside the team's ``targets:`` is personal
(#6608): its files land only in this clone's overlay receipt, never in
apm.lock.yaml. Items come only from that receipt, read through its owner
(:func:`apm_cli.install.overlay_state.load_receipt`, less the team's paths by
:func:`~apm_cli.install.overlay_state.personal_entries`); outside git there is no
receipt and so no personal row. Each recorded file goes through the same
layout grouping and hash check as a lockfile row, so a personal skill lists
once, as its folder, exactly like a team one. A path the team lock claims (its
file or a folder above it, as after pulling a teammate's promotion before the
next install) is the team's: the lock wins and the receipt row is not listed.
"""

from __future__ import annotations

import dataclasses
import os
from dataclasses import replace as _with_source
from pathlib import Path

from .apm_layers import ApmLayer, _group, _Unclassified, build_items, scope_context
from .model import Source

RECEIPT_SOURCE = "personal overlay receipt"
_OWNER = "."


@dataclasses.dataclass(frozen=True)
class _ReceiptRow:
    """One receipt file in the shape the lockfile grouping reads."""

    locator: object
    active_owner: str
    content_hash: str


def _rows(receipt) -> list[_ReceiptRow]:
    from ..core.deployment_state import DeploymentLocator, LocatorKind

    return [
        _ReceiptRow(
            locator=DeploymentLocator(
                kind=LocatorKind.PROJECT_RELATIVE,
                target=entry.harness,
                value=path,
                runtime=None,
                scope="project",
            ),
            active_owner=entry.owner or _OWNER,
            content_hash=f"sha256:{entry.sha256}",
        )
        for path, entry in sorted(receipt.items())
    ]


def read_overlay_layer(cwd: str) -> ApmLayer | None:
    """The personal-harness items of the project at *cwd*, or ``None`` with no receipt.

    A linked ``.git/apm`` folder or receipt is never followed (#6608 FSN3C): the layer
    is one unreadable source, named once, and the listing goes on with the team's.
    """
    from ..install.overlay_state import load_receipt, personal_entries, state_path
    from ..install.overlay_state_file import (
        OverlayStateUnreadable,
        name_unreadable,
        unreadable_remedy,
    )

    ctx = scope_context("project", cwd=cwd)
    root = Path(ctx.deploy_root)
    try:
        path = state_path(root)
    except Exception as error:  # the store refuses a linked state path; list goes on
        return _unreadable(str(error))
    if path is not None and path.is_symlink():
        return _unreadable("the overlay receipt is a symbolic link, which is not followed")
    try:
        receipt = _unclaimed(root, load_receipt(root))
    except OverlayStateUnreadable as error:  # this layer's cell names it once
        name_unreadable(error, None)
        return _unreadable(f"{error.path}: {error.reason}; {unreadable_remedy(error)}")
    # Team claims win (#6628 FTFRc): a path the lock or git now holds, as after a
    # teammate promoted the harness and this clone pulled, is never personal.
    receipt = personal_entries(root, receipt) if receipt else receipt
    if not receipt:
        return None
    from ..install.overlay_retire import dead_personal
    from ..install.overlay_state import file_digest

    # An edit kept for a package the lock dropped is the developer's now (#6972, QL (b));
    # an unedited one is still APM's until the next install retires it.
    edited = _edited_dead(root, receipt, dead_personal(root, None, receipt), file_digest)
    unclassified = _Unclassified("project")
    entries = _group(_rows(receipt), ctx, False, unclassified)
    items = tuple(
        _with_source(
            item,
            source=Source(
                layer="apm-project",
                owner="you",
                tier="knows",
                package=item.source.package,
                personal=True,
                removed=_holds_an_edit(item, edited),
            ),
        )
        for item in build_items(entries, None, "project", RECEIPT_SOURCE)
    )
    return ApmLayer(
        scope="project",
        items=items,
        coverage=tuple(unclassified.cells.values()),
        lock="absent",
        roots=tuple(sorted({str(entry.base) for entry in entries})),
    )


def _edited_dead(root: Path, receipt: dict, dead, file_digest) -> frozenset[str]:
    """Absolute paths of dead-owner receipt files with a proven edit: an unreadable or
    missing one proves none, so it never aborts the listing or marks a copy kept."""
    edited = set()
    for path in dead:
        try:
            current = file_digest(root / path)
        except OSError:
            continue
        if current is not None and current != receipt[path].sha256:
            edited.add(os.path.normpath(os.path.abspath(root / path)))
    return frozenset(edited)


def _holds_an_edit(item, edited: frozenset[str]) -> bool:
    """Whether one of *item*'s locations is, or holds, a proven edit of a removed
    package's file (#6972): only that copy is the developer's ``kept`` one."""
    for loc in item.locations:
        base = os.path.normpath(os.path.abspath(loc.path))
        if any(p == base or p.startswith(base + os.sep) for p in edited):
            return True
    return False


def _unclaimed(root: Path, receipt: dict) -> dict:
    """*receipt* without the paths the team lock claims, file or folder (#6608 FK1wk)."""
    if not receipt:
        return receipt
    from ..install.overlay_lock_claims import lock_claimed

    claimed = lock_claimed(root, receipt)
    return {path: entry for path, entry in receipt.items() if path not in claimed}


def _unreadable(reason: str) -> ApmLayer:
    from .model import CoverageCell

    cell = CoverageCell(
        harness="apm", scope="project", source=RECEIPT_SOURCE, status="unreadable", reason=reason
    )
    return ApmLayer(scope="project", items=(), coverage=(cell,), lock="absent", roots=())


__all__ = ["RECEIPT_SOURCE", "read_overlay_layer"]
