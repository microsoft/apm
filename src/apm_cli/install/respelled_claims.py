"""Claims a harness root's new spelling replaces (#7537).

When a harness folder is reached under a new spelling (``~/.claude`` moved
into a dotfiles folder and linked back, with ``CLAUDE_CONFIG_DIR`` naming the
link), the install records its files under the new spelling. A prior claim
that names the same place as a current one is the old spelling of that file:
its claim is dropped, and nothing on disk is touched.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path


def respelled_claims(
    dropped: Iterable[str],
    current: Iterable[str],
    targets: Sequence,
    project_root: Path,
    user_scope: bool,
) -> frozenset[str]:
    """The *dropped* values naming the place a *current* value of the same target names."""
    from apm_cli.core.claim_place import respelling_map

    return frozenset(respelling_map(dropped, current, targets, project_root, user_scope))


def without_values(ledger, values: frozenset[str]):
    """*ledger* without the records whose locator value is in *values*."""
    from apm_cli.core.deployment_state import DeploymentLedger

    records = {k: r for k, r in ledger.records.items() if r.locator.value not in values}
    return DeploymentLedger(records=records)
