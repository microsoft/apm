"""Drop a carried-forward lock claim the deployment evidence disproves (#5865).

Install re-lists a stale path it did not delete so the next install can retry.
A claim is dropped instead only when the evidence disproves that APM wrote the
path: this run did not deploy it (it is stale), it is not a kept value (#4230),
the deployment receipts were read without error and none names it, and the
render of the locked package version ran and does not produce it (the cleanup
verdict is already ``unproven``). Unavailable or inconclusive evidence keeps
today's retention. The file is never touched, and the decision reads only the
receipts and renders the verdict already loaded.
"""

from __future__ import annotations

import copy
from pathlib import Path


class DisprovedClaims:
    """Mixin for ``DeploymentEvidence``: the install-only disproved-claim decision."""

    _drops_disproved_claims = False

    def dropping_disproved_claims(self):
        """Return this evidence, for install's carry-forward, with disproved claims dropped.

        Callers pass the returned view explicitly as the cleanup ``evidence``;
        this instance and every other caller (uninstall, prune, frozen paths)
        keep every claim as before. The shallow copy shares the receipts and
        renders already loaded, so it reads nothing new.
        """
        view = copy.copy(self)
        view._drops_disproved_claims = True
        return view

    def drops(self, claim: str, physical: Path) -> bool:
        """Return whether an ``unproven`` stale *claim* is disproved and leaves the lock."""
        if not self._drops_disproved_claims or not self._receipts_readable:
            return False
        claim = claim.replace("\\", "/")
        if self.kept(claim):
            return False
        try:
            if self._has_receipt(physical):
                return False
        except OSError:
            return False
        # The whole locked render, else the render of EVERY owner of the claim:
        # one owner whose render could not run leaves it inconclusive, so it stays.
        if self._render is None:
            return False
        if self._render_root(None) is not None:
            return True
        owners = self._default_owners_of(claim)
        return bool(owners) and all(self._render_root(owner) is not None for owner in owners)


def disproved_claim_line(path: str) -> str:
    """The one line naming a dropped claim, with its manual resolution (req-lk-024)."""
    return (
        f"Dropped lock claim for {path}: APM did not write it; the file is kept. "
        "Delete it if you no longer need it."
    )


def drop_disproved_claim(result, diagnostics, stale_path: str, dep_key: str) -> None:
    """Record *stale_path* as disproved: kept on disk, named once, not re-listed.

    Install decides a stale claim in its cleanup phase and again when it
    writes the lockfile; the notice is keyed per path so it prints once.
    """
    result.disproved.append(stale_path)
    diagnostics.warn_once(
        disproved_claim_line(stale_path),
        package=dep_key,
        key=f"disproved-claim:{stale_path}",
    )
