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
    from apm_cli.core.claim_place import claim_place
    from apm_cli.integration.targets import KNOWN_TARGETS

    roots: dict[Path, object] = {}
    spellings = []
    for target in targets:
        known = KNOWN_TARGETS.get(target.name)
        names = {target.root_dir, known.effective_root(user_scope) if known else target.root_dir}
        spellings += [(target.name, name.rstrip("/")) for name in sorted(names) if name]

    def places(value: str) -> set[tuple]:
        found = set()
        for name, spelling in spellings:
            if value.startswith(spelling + "/"):
                relative = value[len(spelling) + 1 :]
                place = claim_place(project_root / value, relative, project_root / spelling, roots)
                found.add((name, place))
        return found

    dropped = [value for value in dropped if value]
    if not dropped:
        return frozenset()
    live = set().union(*(places(value) for value in current))
    return frozenset(value for value in dropped if places(value) & live)


def without_values(ledger, values: frozenset[str]):
    """*ledger* without the records whose locator value is in *values*."""
    from apm_cli.core.deployment_state import DeploymentLedger

    records = {k: r for k, r in ledger.records.items() if r.locator.value not in values}
    return DeploymentLedger(records=records)
