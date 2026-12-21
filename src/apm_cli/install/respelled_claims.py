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
    return frozenset(respelling_map(dropped, current, targets, project_root, user_scope))


def respelling_map(
    old: Iterable[str],
    current: Iterable[str],
    targets: Sequence,
    project_root: Path,
    user_scope: bool,
) -> dict[str, str]:
    """Each *old* value mapped to the *current* value naming the same place (#7537)."""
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

    old = [value for value in old if value]
    if not old:
        return {}
    live = {place: value for value in current for place in places(value)}
    mapping = {}
    for value in old:
        match = next(
            (live[place] for place in sorted(places(value), key=str) if place in live), None
        )
        if match is not None:
            mapping[value] = match
    return mapping


def bind_final_claims(session, lockfile, targets: Sequence) -> None:
    """Bind the receipt to the committed claims, re-keying re-spelled records (#7537).

    A receipt record whose claim the install dropped as the old spelling of a
    current claim moves to that claim when the file still holds its bytes, so
    the receipt carries one spelling per file, as the lockfile does.
    """
    from apm_cli.core.scope import InstallScope

    session.bind_committed_claims(lockfile)
    if lockfile is None:
        return
    committed = type(session)(session.root, session.scope, lockfile)
    user_scope = session.scope is InstallScope.USER
    moves = respelling_map(
        committed.unclaimed_receipt_values(),
        committed.claimed_values(),
        targets,
        session.root,
        user_scope,
    )
    if moves:
        committed.rekey_respelled(moves, targets)


def without_values(ledger, values: frozenset[str]):
    """*ledger* without the records whose locator value is in *values*."""
    from apm_cli.core.deployment_state import DeploymentLedger

    records = {k: r for k, r in ledger.records.items() if r.locator.value not in values}
    return DeploymentLedger(records=records)
