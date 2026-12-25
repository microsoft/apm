"""Every receipt writer keeps a record under its own locator key (#7697, QL 06:12).

``deployment_personal.team_row_under_personal_write`` tells this clone's receipt from
a lock claim with one lookup, ``session._records.get(claim.locator.key) is claim``.
That holds only while every writer stores a record under ``record.locator.key``.
Driven through the real ``DeploymentMaterializationSession`` (and its reanchor
subclass): the bulk load, ``record``, ``rename_owners``, ``rebind_to_lock``, the
root-explicit move and ``retire``.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec, DeploymentMaterializationSession
from apm_cli.core.deployment_reanchor import _ReanchorSession, move_to_root_explicit_key
from apm_cli.core.deployment_rebind import rebind_to_lock
from apm_cli.core.deployment_state import DeploymentLedger, DeploymentRecord, LocatorKind
from apm_cli.core.scope import InstallScope
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I1")]

TARGET = KNOWN_TARGETS["claude"]


def _lock(locator, owner: str, digest: str) -> LockFile:
    """A lockfile whose deployment ledger claims *locator* for *owner*."""
    lock = LockFile()
    lock.dependencies[owner] = LockedDependency(repo_url=owner)
    record = DeploymentRecord(locator, (owner,), owner, digest)
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger({locator.key: record}), lock, write_legacy_views=False
    )
    return lock


def _misfiled(session: DeploymentMaterializationSession) -> list[str]:
    """Each record key that is not that record's own locator key."""
    return [key for key, record in session._records.items() if key != record.locator.key]


def test_every_receipt_writer_keeps_each_record_under_its_own_locator_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    root = tmp_path / "consumer"
    path = TARGET.skills_deploy_path(root) / "demo/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("rendered\n", encoding="utf-8")
    digest = compute_file_hash(path)
    locator = DeploymentLedgerCodec.locator_for_path(
        path, project_root=root, target=TARGET, scope=InstallScope.PROJECT
    )
    value = DeploymentLedgerCodec.legacy_value(locator)

    # record (ledger.py:667), then flush: the durable receipts hold the same keys.
    session = DeploymentMaterializationSession(
        root, InstallScope.PROJECT, _lock(locator, "pkg", digest)
    )
    session.record({path: digest}, [TARGET], "pkg")
    assert list(session._records) == [locator.key] and _misfiled(session) == []
    session.flush()
    assert session.state_path.is_file()

    # the bulk load (ledger.py:366): a new session reads the persisted receipts.
    loaded = DeploymentMaterializationSession(
        root, InstallScope.PROJECT, _lock(locator, "pkg", digest)
    )
    assert list(loaded._records) == [locator.key] and _misfiled(loaded) == []

    # rename_owners (reanchor.py:152): the committed claim names the renamed owner.
    renamed_lock = _lock(locator, "new", digest)
    renaming = _ReanchorSession(root, InstallScope.PROJECT, renamed_lock)
    renaming.rename_owners({"pkg": "new"})
    assert renaming._records[locator.key].active_owner == "new"
    assert _misfiled(renaming) == []

    # rebind_to_lock (rebind.py:28): the lock re-owns the receipted bytes.
    rebinding = DeploymentMaterializationSession(root, InstallScope.PROJECT, renamed_lock)
    record = rebinding._records[locator.key]
    assert rebind_to_lock(rebinding, locator.key, value, record, rebinding._claims[value])
    assert _misfiled(rebinding) == []

    # the root-explicit move (reanchor.py:396): another user root's target-relative
    # receipt moves to its absolute key before a write takes the shared key.
    shared = replace(locator, kind=LocatorKind.TARGET_RELATIVE)
    moving = DeploymentMaterializationSession(root, InstallScope.PROJECT, renamed_lock)
    moving._records = {shared.key: replace(moving._records[locator.key], locator=shared)}
    moving._destinations = {shared.key: "/roots/first/demo/SKILL.md"}
    moving._bindings = {shared.key: ["new", "sig"]}
    move_to_root_explicit_key(moving, shared.key, "/roots/second/demo/SKILL.md")
    assert shared.key not in moving._records and _misfiled(moving) == []

    # retire (ledger.py:788): the deleted output's receipt goes, the rest keep their keys.
    other = path.with_name("notes.md")
    other.write_text("notes\n", encoding="utf-8")
    loaded.record({other: compute_file_hash(other)}, [TARGET], "pkg")
    kept = next(key for key in loaded._records if key != locator.key)
    path.unlink()
    loaded.retire([path])
    assert list(loaded._records) == [kept] and _misfiled(loaded) == []
