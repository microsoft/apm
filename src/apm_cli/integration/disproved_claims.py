"""Drop a carried-forward lock claim the deployment evidence disproves (#5865).

Install re-lists a stale path it did not delete so the next install can retry.
A claim is dropped instead only when the evidence disproves that APM wrote the
path: this run did not deploy it (it is stale), it is not a kept value (#4230),
the deployment receipts were read without error and none names it, the
render of the locked package version ran and does not produce it (the cleanup
verdict is already ``unproven``), and the file was not edited since its lock
row was written (its bytes match the one hash the lock records, or it records none).
Unavailable or inconclusive evidence keeps today's retention. The file is never
touched; the decision reads the receipts and renders the verdict already
loaded, and hashes the file only for a claim every other check disproves.
"""

from __future__ import annotations

import copy
import os
from pathlib import Path


class DisprovedClaims:
    """Mixin for ``DeploymentEvidence``: the install-only disproved-claim decision."""

    _drops_disproved_claims = False
    _drop_governance: tuple[set[str], set[str]] = (set(), set())

    def dropping_disproved_claims(self, targets):
        """Return this evidence, for install's carry-forward, with disproved claims dropped.

        Callers pass the returned view explicitly as the cleanup ``evidence``;
        this instance and every other caller (uninstall, prune, frozen paths)
        keep every claim as before. The shallow copy shares the receipts and
        renders already loaded, so it reads nothing new. Only a claim one of
        the current install *targets* governs may leave: a claim of another
        declared or recognized target stays (req-lk-020), even where the
        deletion evidence replays every recorded target (orphan cleanup).
        """
        from apm_cli.install.target_governance import install_governance

        view = copy.copy(self)
        view._drops_disproved_claims = True
        view._drop_governance = install_governance(list(targets or ()))
        return view

    def drops(self, claim: str, physical: Path) -> bool:
        """Return whether an ``unproven`` stale *claim* is disproved and leaves the lock."""
        if not self._drops_disproved_claims or not self._receipts_readable:
            return False
        claim = claim.replace("\\", "/")
        if self.kept(claim) or not self._governed_by_install(claim):
            return False
        try:
            if self._has_receipt(physical):
                return False
        except OSError:
            return False
        # The whole locked render, else the render of EVERY owner of the claim,
        # its enclosing skill directory and its alias spellings: one owner whose
        # render could not run, or that produces the path, leaves it claimed.
        if self._render is None:
            return False
        if self._render_root(None) is None:
            owners = self._owners_of(claim)
            if not owners or any(self._render_root(owner) is None for owner in owners):
                return False
            if self._an_owner_renders(claim):
                return False
        return not self._edited_since_recorded(claim, physical)

    def _governed_by_install(self, claim: str) -> bool:
        """Whether a current install target governs *claim* (its render can disprove it)."""
        from apm_cli.install.target_governance import is_governed_by_install

        return is_governed_by_install(claim, *self._drop_governance)

    def _an_owner_renders(self, claim: str) -> bool:
        """Whether any owner's locked render holds *claim* (or cannot be checked for it)."""
        relative = Path(claim)
        if "://" in claim:
            return True
        if relative.is_absolute():
            try:
                relative = relative.relative_to(self._deploy_root)
            except ValueError:
                return True
        return any(
            os.path.lexists(root / relative) for root in self._rendered_roots(claim, pooled=True)
        )

    def _recorded_envelopes(self, claim: str) -> set[str]:
        """The distinct hashes apm.lock.yaml records for *claim* across its owners."""
        from .cleanup import _hash_envelope

        return {
            _hash_envelope(value)
            for key in self._equivalent_keys(self._key(claim))
            for value in self._recorded_hashes.get(key, frozenset())
        }

    def _edited_since_recorded(self, claim: str, physical: Path) -> bool:
        """Whether *physical* may differ from the hash the lock records for *claim*.

        A deployed file the user edited keeps its claim and today's notice;
        only a row whose bytes still match (or that records no hash) is disproved.
        Owners that record two or more distinct hashes cannot all match, so the
        claim stays, as under the req-lk-024 consent exception.
        """
        from apm_cli.utils.content_hash import compute_file_hash

        recorded = self._recorded_envelopes(claim)
        if not recorded:
            return False
        if len(recorded) > 1:
            return True
        try:
            return compute_file_hash(physical) not in recorded
        except OSError:
            return True


def disproved_claim_line(path: str) -> str:
    """The one line naming a dropped claim, with its manual resolution (req-lk-024)."""
    return (
        f"Dropped lock claim for {path}: APM did not write it; the file is kept. "
        "Delete it if you no longer need it."
    )


def drop_disproved_claim(result, diagnostics, stale_path: str, dep_key: str) -> None:
    """Record *stale_path* as disproved: kept on disk, named once, not re-listed.

    Install decides a stale claim in its cleanup phase and again when it
    writes the lockfile, and several orphaned owners may share the path; the
    notice is keyed on the path alone so it prints once per install.
    """
    result.disproved.append(stale_path)
    diagnostics.warn_once(
        disproved_claim_line(stale_path),
        package=dep_key,
        key=f"disproved-claim:{stale_path}",
        per_package=False,
    )
