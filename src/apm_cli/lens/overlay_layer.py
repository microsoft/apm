"""The personal-harness layer of ``apm list``: files the overlay receipt records.

A project install for a harness outside the team's ``targets:`` is personal
(#6608): its files land only in this clone's overlay receipt, never in
apm.lock.yaml. Items come only from that receipt, read through its owner
(:func:`apm_cli.install.overlay_state.load_receipt`); outside git there is no
receipt and so no personal row. Each recorded file goes through the same
layout grouping and hash check as a lockfile row, so a personal skill lists
once, as its folder, exactly like a team one.
"""

from __future__ import annotations

import dataclasses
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
    """The personal-harness items of the project at *cwd*, or ``None`` with no receipt."""
    from ..install.overlay_state import load_receipt

    ctx = scope_context("project", cwd=cwd)
    receipt = load_receipt(Path(ctx.deploy_root))
    if not receipt:
        return None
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


__all__ = ["RECEIPT_SOURCE", "read_overlay_layer"]
