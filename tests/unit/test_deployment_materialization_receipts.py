"""Local receipts prove rendered writes, never ownership or source selection."""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec, DeploymentMaterializationSession
from apm_cli.core.deployment_state import DeploymentLedger, DeploymentRecord
from apm_cli.core.scope import InstallScope
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.integration.targets import KNOWN_TARGETS, TargetProfile
from apm_cli.utils.content_hash import compute_file_hash

pytestmark = pytest.mark.component

TARGET = KNOWN_TARGETS["claude"]


def _fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, target: TargetProfile = TARGET
) -> tuple[Path, Path, LockFile]:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    root = tmp_path / "consumer"
    path = target.skills_deploy_path(root) / "demo/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("rendered old\n", encoding="utf-8")
    locator = DeploymentLedgerCodec.locator_for_path(
        path, project_root=root, target=target, scope=InstallScope.PROJECT
    )
    record = DeploymentRecord(locator, ("pkg",), "pkg", compute_file_hash(path))
    lock = LockFile()
    lock.dependencies["pkg"] = LockedDependency(repo_url="pkg")
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger({locator.key: record}), lock, write_legacy_views=False
    )
    return root, path, lock


def _session(root: Path, lock: LockFile) -> DeploymentMaterializationSession:
    return DeploymentMaterializationSession(root, InstallScope.PROJECT, lock)


def _receipt_evidence(root: Path):
    """Deletion evidence from this installation's persisted receipts only (#3701)."""
    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.utils.diagnostics import DiagnosticCollector

    return DeploymentEvidence.collect(
        root,
        user_scope=False,
        lockfile=None,
        lockfile_root=root,
        diagnostics=DiagnosticCollector(),
        kept=(),
    )


def test_receipt_outlives_checked_out_hash_only_while_disk_holds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A receipt for another lock's hash vouches only for its own bytes, never the disk's."""
    root, path, lock = _fixture(tmp_path, monkeypatch)
    old_hash = compute_file_hash(path)
    session = _session(root, lock)
    assert session.baseline(path, [TARGET]) is None
    session.record({path: old_hash}, [TARGET], "pkg")
    session.flush()
    row = next(iter(lock.deployment_ledger.records.values()))
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger(
            {
                row.locator.key: DeploymentRecord(
                    row.locator, row.owners, "pkg", "sha256:" + "b" * 64
                )
            }
        ),
        lock,
        write_legacy_views=False,
    )
    assert _session(root, lock).baseline(path, [TARGET]) == old_hash
    path.write_text("user edit\n", encoding="utf-8")
    assert _session(root, lock).baseline(path, [TARGET]) is None
    assert compute_file_hash(path) != old_hash


def test_hashless_claim_trusts_a_receipt_only_while_disk_holds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A legacy claim without a hash never lets a receipt vouch for different bytes."""
    root, path, lock = _fixture(tmp_path, monkeypatch)
    old_hash = compute_file_hash(path)
    session = _session(root, lock)
    session.record({path: old_hash}, [TARGET], "pkg")
    session.flush()
    row = next(iter(lock.deployment_ledger.records.values()))
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger({row.locator.key: DeploymentRecord(row.locator, row.owners, "pkg", None)}),
        lock,
        write_legacy_views=False,
    )
    assert _session(root, lock).baseline(path, [TARGET]) == old_hash
    path.write_text("user edit\n", encoding="utf-8")
    assert _session(root, lock).baseline(path, [TARGET]) is None
    assert path.read_text(encoding="utf-8") == "user edit\n"


@pytest.mark.parametrize("target_name", ["claude", "hermes", "copilot-cowork"])
@pytest.mark.parametrize("prior_claims", [False, True])
def test_external_user_receipt_uses_the_deployed_compatibility_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_name: str,
    prior_claims: bool,
) -> None:
    from dataclasses import replace
    from urllib.parse import urlparse

    from apm_cli.install.deployed_paths import deployed_path_entry

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    external_root = tmp_path / "external-target"
    if target_name == "copilot-cowork":
        target = replace(KNOWN_TARGETS[target_name], resolved_deploy_root=external_root)
    else:
        scoped_target = KNOWN_TARGETS[target_name].for_scope(user_scope=True)
        assert scoped_target is not None
        target = replace(scoped_target, root_dir=external_root.as_posix())
    path = target.skills_deploy_path(home) / "demo/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("rendered old\n", encoding="utf-8")
    content_hash = compute_file_hash(path)
    value = deployed_path_entry(path, home, [target])
    if target_name == "copilot-cowork":
        parsed = urlparse(value)
        assert (parsed.scheme, parsed.netloc, parsed.path) == (
            "cowork",
            "skills",
            "/demo/SKILL.md",
        )
    else:
        assert value == path.as_posix()
    lock = LockFile()
    lock.dependencies["pkg"] = LockedDependency(
        repo_url="pkg", deployed_files=[value], deployed_file_hashes={value: content_hash}
    )
    session = DeploymentMaterializationSession(
        home, InstallScope.USER, lock if prior_claims else None
    )
    session.record({path: content_hash}, [target], "pkg")
    session.flush()
    if prior_claims:
        assert (
            DeploymentMaterializationSession(home, InstallScope.USER, lock).baseline(path, [target])
            == content_hash
        )
    session.bind_committed_claims(lock)
    assert (
        DeploymentMaterializationSession(home, InstallScope.USER, lock).baseline(path, [target])
        == content_hash
    )
    moved_root = tmp_path / "other-external-target"
    moved_target = (
        replace(target, resolved_deploy_root=moved_root)
        if target.resolved_deploy_root is not None
        else replace(target, root_dir=moved_root.as_posix())
    )
    reloaded = DeploymentMaterializationSession(home, InstallScope.USER, lock)
    assert reloaded.baseline(path, [moved_target]) is None
    assert (
        reloaded.baseline(moved_target.skills_deploy_path(home) / "demo/SKILL.md", [moved_target])
        is None
    )
    lock.dependencies["foreign"] = lock.dependencies.pop("pkg")
    assert (
        DeploymentMaterializationSession(home, InstallScope.USER, lock).baseline(path, [target])
        is None
    )


@pytest.mark.parametrize(
    "condition", ["valid", "foreign-writer", "unbound", "mismatched-root", "changed-claims"]
)
def test_target_handoff_requires_authenticated_same_writer_without_promoting_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, condition: str
) -> None:
    from dataclasses import replace

    previous = KNOWN_TARGETS["copilot"]
    selected = KNOWN_TARGETS["codex"]
    root, path, lock = _fixture(tmp_path, monkeypatch, target=previous)
    session = _session(root, LockFile() if condition == "unbound" else lock)
    owner = "foreign" if condition == "foreign-writer" else "pkg"
    session.record({path: compute_file_hash(path)}, [previous], owner)
    session.flush()
    before = session.state_path.read_bytes()
    if condition == "mismatched-root":
        selected = replace(selected, resolved_deploy_root=tmp_path / "other-root")
    elif condition == "changed-claims":
        row = next(iter(lock.deployment_ledger.records.values()))
        changed = DeploymentRecord(row.locator, ("foreign",), "foreign", row.content_hash)
        lock.dependencies["foreign"] = LockedDependency(repo_url="foreign")
        DeploymentLedgerCodec.apply_to_lockfile(
            DeploymentLedger({row.locator.key: changed}), lock, write_legacy_views=False
        )
    reloaded = _session(root, lock)
    assert reloaded.requires_target_write(path, [previous], "pkg") is False
    assert reloaded.requires_target_write(path, [selected], "pkg") is (condition == "valid")
    reloaded.bind_committed_claims(lock)
    assert reloaded.state_path.read_bytes() == before


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "corrupt",
        "owner",
        "scope",
        "identity",
        "destination",
        "member",
        "target",
        "duplicate",
        "binding",
    ],
)
def test_missing_or_mismatched_evidence_never_falls_back_to_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    if damage == "missing":
        session.state_path.unlink()
    elif damage == "corrupt":
        session.state_path.write_text("{", encoding="utf-8")
    else:
        data = json.loads(session.state_path.read_text(encoding="utf-8"))
        if damage == "owner":
            data["records"][0]["owners"] = ["foreign"]
            data["records"][0]["active_owner"] = "foreign"
        elif damage == "scope":
            data["scope"] = "user"
        elif damage == "identity":
            data["installation"] = "0" * 32
        elif damage == "destination":
            key = next(iter(data["destinations"]))
            data["destinations"][key] = (root / "foreign/SKILL.md").as_posix()
        elif damage == "duplicate":
            data["records"].append(data["records"][0])
        elif damage == "binding":
            key = next(iter(data["bindings"]))
            data["bindings"][key] = [".", "[]"]
        else:
            data["records"][0]["value" if damage == "member" else "target"] = "foreign"
        session.state_path.write_text(json.dumps(data), encoding="utf-8")
    if damage in {"corrupt", "scope", "identity", "member", "target", "duplicate"}:
        with pytest.raises(ValueError, match="materialization evidence"):
            _session(root, lock)
    else:
        assert _session(root, lock).baseline(path, [TARGET]) is None


@pytest.mark.parametrize("copy_identity", [False, True])
def test_recreated_checkout_cannot_reuse_old_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copy_identity: bool
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    root.rename(tmp_path / "old-consumer")
    path.parent.mkdir(parents=True)
    path.write_text("rendered old\n", encoding="utf-8")
    if copy_identity:
        identity = root / ".apm-local/installation"
        identity.parent.mkdir()
        identity.write_bytes((tmp_path / "old-consumer/.apm-local/installation").read_bytes())
        # #5611, #6332: every recorded file holds its bytes, so the recreated root
        # rebinds on every OS.
        assert _session(root, lock).baseline(path, [TARGET]) == compute_file_hash(path)
    else:
        assert _session(root, lock).baseline(path, [TARGET]) is None
    assert path.read_text(encoding="utf-8") == "rendered old\n"


def test_atomic_failure_cannot_publish_new_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.utils import atomic_io

    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    before = session.state_path.read_bytes()
    write = atomic_io.atomic_write_text

    def refuse(destination: Path, text: str, **kwargs) -> None:
        if destination == session.state_path:
            raise OSError("injected receipt refusal")
        write(destination, text, **kwargs)

    monkeypatch.setattr(atomic_io, "atomic_write_text", refuse)
    path.write_text("new rendered\n", encoding="utf-8")
    with pytest.raises(OSError, match="receipt refusal"):
        session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
        session.flush()
    assert session.state_path.read_bytes() == before


def test_identity_creation_preserves_existing_foreign_ignore_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.identity_path.parent.mkdir()
    ignore = session.identity_path.parent / ".gitignore"
    original = b"# Existing local tooling\n/private-state/\n"
    ignore.write_bytes(original)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    with pytest.raises(ValueError, match="Refusing to replace existing installation identity"):
        session.flush()
    assert ignore.read_bytes() == original
    assert not session.identity_path.exists()
    assert not session.state_path.exists()


def test_unclaimed_or_other_target_receipt_cannot_authorize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    assert _session(root, LockFile()).baseline(path, [TARGET]) is None
    assert _session(root, lock).baseline(path, [KNOWN_TARGETS["codex"]]) is None


def test_cleanup_retires_only_successfully_removed_members(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.integration.cleanup import remove_stale_deployed_files
    from apm_cli.utils.diagnostics import DiagnosticCollector

    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    entry = path.relative_to(root).as_posix()
    original_hash = compute_file_hash(path)
    path.write_text("edited\n", encoding="utf-8")
    result = remove_stale_deployed_files(
        [entry],
        root,
        dep_key="pkg",
        targets=[TARGET],
        diagnostics=DiagnosticCollector(),
        evidence=_receipt_evidence(root),
        recorded_hashes={entry: original_hash},
    )
    assert result.skipped_user_edit == [entry]
    assert _session(root, lock).baseline(path, [TARGET]) == original_hash
    path.write_text("rendered old\n", encoding="utf-8")
    result = remove_stale_deployed_files(
        [entry],
        root,
        dep_key="pkg",
        targets=[TARGET],
        diagnostics=DiagnosticCollector(),
        evidence=_receipt_evidence(root),
        recorded_hashes={entry: original_hash},
    )
    assert result.deleted == [entry]
    path.write_text("rendered old\n", encoding="utf-8")
    session.bind_committed_claims(lock)
    assert _session(root, lock).baseline(path, [TARGET]) is None


def test_sync_reports_only_successful_removals_for_receipt_retirement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    from types import SimpleNamespace

    from apm_cli.integration.skill_integrator import SkillIntegrator

    root, path, lock = _fixture(tmp_path, monkeypatch)
    blocked = path.parent.parent / "blocked/SKILL.md"
    blocked.parent.mkdir()
    blocked.write_bytes(path.read_bytes())
    locator = DeploymentLedgerCodec.locator_for_path(
        blocked, project_root=root, target=TARGET, scope=InstallScope.PROJECT
    )
    records = dict(lock.deployment_ledger.records)
    records[locator.key] = DeploymentRecord(locator, ("pkg",), "pkg", compute_file_hash(blocked))
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger(records), lock, write_legacy_views=False
    )
    session = _session(root, lock)
    session.record(
        {member: compute_file_hash(member) for member in (path, blocked)}, [TARGET], "pkg"
    )
    session.flush()
    rmtree = shutil.rmtree

    def remove(directory: Path, *args, **kwargs) -> None:
        if directory == blocked.parent:
            raise PermissionError("injected failed skill removal")
        rmtree(directory, *args, **kwargs)

    unlink = Path.unlink

    def unlink_or_refuse(member: Path, *args, **kwargs) -> None:
        if member == blocked:
            raise PermissionError("injected failed member removal")
        unlink(member, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", remove)
    monkeypatch.setattr(Path, "unlink", unlink_or_refuse)
    removed: list[Path] = []
    # Lockfiles list each skill directory and its members; members are
    # removed first, under receipt evidence (#3701).
    managed = set()
    for member in (path, blocked):
        managed.add(member.parent.relative_to(root).as_posix())
        managed.add(member.relative_to(root).as_posix())
    result = SkillIntegrator().sync_integration(
        SimpleNamespace(get_apm_dependencies=lambda: []),
        root,
        managed_files=managed,
        targets=[TARGET],
        removed_paths=removed,
        evidence=_receipt_evidence(root),
    )
    assert result == {"files_removed": 2, "errors": 2, "refused_links": 0}
    assert removed == [path, path.parent]
    monkeypatch.setattr(Path, "unlink", unlink)
    DeploymentMaterializationSession.retire_removed(root, removed, user_scope=False)
    path.parent.mkdir()
    path.write_bytes(blocked.read_bytes())
    reloaded = _session(root, lock)
    assert reloaded.baseline(path, [TARGET]) is None
    assert reloaded.baseline(blocked, [TARGET]) == compute_file_hash(blocked)


def test_uninstall_retires_before_recreating_and_binding_survivor_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import MagicMock

    from apm_cli.commands.uninstall.cli import _persist_uninstall_lockfile
    from apm_cli.commands.uninstall.engine import _sync_integrations_after_uninstall
    from apm_cli.commands.uninstall.lockfile_state import reconcile_uninstall_deployment_state
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo

    root, path, lock = _fixture(tmp_path, monkeypatch)
    owner = "acme/keeper"
    row = next(iter(lock.deployment_ledger.records.values()))
    lock.dependencies = {owner: LockedDependency(repo_url=owner)}
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger(
            {row.locator.key: DeploymentRecord(row.locator, (owner,), owner, row.content_hash)}
        ),
        lock,
    )
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], owner)
    session.flush()
    package = root / "apm_modules/acme/keeper"
    source = package / ".apm/skills/demo/SKILL.md"
    source.parent.mkdir(parents=True)
    source.write_text(
        "---\nname: demo\ndescription: survivor\n---\nNew survivor bytes.\n", encoding="utf-8"
    )
    (package / "apm.yml").write_text("name: keeper\nversion: 1.0.0\n", encoding="utf-8")
    (root / "apm.yml").write_text(
        f"name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm: [{owner}]\n",
        encoding="utf-8",
    )
    dep = DependencyReference.parse(owner)
    info = PackageInfo(APMPackage.from_apm_yml(package / "apm.yml"), package, dependency_ref=dep)
    entry = path.relative_to(root).as_posix()
    retire = DeploymentMaterializationSession.retire_removed
    observed = []

    def retire_before_copy(
        project_root: Path, paths: list[Path], *, user_scope: bool = False
    ) -> None:
        if paths:
            assert paths == [path]
            assert not path.exists()
        retire(project_root, paths, user_scope=user_scope)
        if paths:
            assert (
                path.as_posix()
                not in json.loads(session.state_path.read_text())["destinations"].values()
            )
            observed.append("retired")

    monkeypatch.setattr(DeploymentMaterializationSession, "retire_removed", retire_before_copy)
    outcome = _sync_integrations_after_uninstall(
        APMPackage.from_apm_yml(root / "apm.yml"),
        root,
        {entry},
        MagicMock(),
        lockfile=lock,
        modules_dir=root / "apm_modules",
        survivor_plan=[(dep, info)],
        evidence=_receipt_evidence(root),
    )
    assert observed == ["retired"]
    assert outcome.counts["skills"] == 1
    assert path.read_bytes() == source.read_bytes()
    reconcile_uninstall_deployment_state(
        lock,
        deploy_root=root,
        all_deployed_files={entry},
        surviving_deployed_files=outcome.deployed_files,
    )
    lock_path = root / "apm.lock.yaml"
    _persist_uninstall_lockfile(lock, lock_path, MagicMock(), outcome)
    final = _session(root, LockFile.read(lock_path))
    assert final.baseline(path, [TARGET]) == compute_file_hash(source)


def _empty_cleanup_outcome():
    from apm_cli.commands.uninstall.engine import IntegrationCleanupOutcome

    return IntegrationCleanupOutcome(counts={}, deployed_files={}, failed_paths=[], error_count=0)


@pytest.mark.parametrize("keep", [True, False])
def test_empty_uninstall_lock_is_kept_unless_told_otherwise(tmp_path: Path, keep: bool) -> None:
    """The last package's uninstall keeps an empty lock (#3188).

    Converted from the deferred-removal pin per the QL and regent rulings of
    2026-12-13 12:30.
    """
    from unittest.mock import MagicMock

    from apm_cli.commands.uninstall.cli import _persist_uninstall_lockfile

    lock_path = tmp_path / "apm.lock.yaml"
    lock_path.write_text("stale\n", encoding="utf-8")
    outcome = _persist_uninstall_lockfile(
        LockFile(), lock_path, MagicMock(), _empty_cleanup_outcome(), keep_empty=keep
    )
    assert outcome.saved is True
    assert lock_path.exists() is keep
    if keep:
        assert not LockFile.read(lock_path).dependencies


@pytest.mark.parametrize("native_fails", [False, True])
def test_empty_uninstall_lock_is_kept_through_native_resync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, native_fails: bool
) -> None:
    """The empty lock exists during native resync and stays after it (#3188).

    Converted from the removal pin per the QL and regent rulings of
    2026-12-13 12:30: uninstall of the last package keeps an empty lock.
    """
    import contextlib
    from unittest.mock import MagicMock

    from apm_cli.claude_plugins.admission import ClaudeNativePluginError
    from apm_cli.commands.uninstall import cli

    def resync(**_kwargs) -> None:
        assert lock_path.exists()
        if native_fails:
            raise ClaudeNativePluginError("native cleanup interrupted")

    monkeypatch.setattr(cli, "_resync_native_registration_after_uninstall", resync)
    lock_path = tmp_path / "apm.lock.yaml"
    lock_path.write_text("stale\n", encoding="utf-8")
    expectation = (
        pytest.raises(ClaudeNativePluginError) if native_fails else contextlib.nullcontext()
    )
    with expectation:
        cli._persist_lock_then_resync_native(
            lock_changed=True,
            persist_allowed=True,
            lockfile=LockFile(),
            lockfile_path=lock_path,
            logger=MagicMock(),
            integration_cleanup=_empty_cleanup_outcome(),
            deploy_root=tmp_path,
            modules_dir=tmp_path / "apm_modules",
            scope=InstallScope.USER,
            native_before=cli._NativeBefore({}, None),
        )
    assert LockFile.read(lock_path).dependencies == {}


@pytest.mark.parametrize("case", ["withheld", "write_failed", "unchanged"])
def test_native_resync_never_runs_ahead_of_the_survivor_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """A withheld or failed required save leaves Claude registrations unchanged."""
    from unittest.mock import MagicMock

    from apm_cli.commands.uninstall import cli

    calls: list[dict] = []
    monkeypatch.setattr(
        cli, "_resync_native_registration_after_uninstall", lambda **kw: calls.append(kw)
    )
    modules = tmp_path / "apm_modules"
    lock = LockFile()
    if case == "write_failed":
        monkeypatch.setattr(lock, "write", MagicMock(side_effect=OSError("disk full")))
    logger = MagicMock()
    cli._persist_lock_then_resync_native(
        lock_changed=case != "unchanged",
        persist_allowed=case != "withheld",
        lockfile=lock,
        lockfile_path=tmp_path / "apm.lock.yaml",
        logger=logger,
        integration_cleanup=_empty_cleanup_outcome(),
        deploy_root=tmp_path,
        modules_dir=modules,
        scope=InstallScope.USER,
        native_before=cli._NativeBefore({"owner/plugin": object()}, b"lock"),
    )
    assert bool(calls) is (case == "unchanged")
    held = [c for c in logger.warning.call_args_list if "left unchanged" in str(c)]
    assert bool(held) is (case != "unchanged")


@pytest.mark.windows_compat
@pytest.mark.parametrize(
    ("target_name", "skill", "skill_dir"),
    [
        ("copilot", "skills", ".agents/skills/skills"),
        ("grok-bot", "research", "agent-data/workflows/research"),
    ],
    ids=["skill-named-skills", "workflows-skills-root"],
)
def test_adopted_user_root_skill_receipt_records_its_skill_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_name: str, skill: str, skill_dir: str
) -> None:
    """A migrated pre-0.38 skill member also gets the directory entry a normal install records."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    target = KNOWN_TARGETS[target_name].for_scope(user_scope=True)
    assert target is not None
    path = target.skills_deploy_path(home) / skill / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("rendered\n", encoding="utf-8")
    session = DeploymentMaterializationSession(home, InstallScope.USER, None)
    session.record({path: compute_file_hash(path)}, [target], ".")
    session.flush()
    data = json.loads(session.state_path.read_text(encoding="utf-8"))
    data["bindings"] = {key: [".", "[]"] for key in data["bindings"]}
    session.state_path.write_text(json.dumps(data), encoding="utf-8")

    migrating = DeploymentMaterializationSession(home, InstallScope.USER, None)
    adopted = migrating.adopt_root_receipts([], [target])
    migrating.flush()

    assert adopted == [skill_dir, f"{skill_dir}/SKILL.md"]
    persisted = json.loads(session.state_path.read_text(encoding="utf-8"))
    assert [".", "[]"] not in persisted["bindings"].values(), persisted


def test_scope_isolation_and_atomic_lf_serialization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    raw = session.state_path.read_bytes()
    assert b"\r" not in raw
    assert raw.endswith(b"\n")
    user = DeploymentMaterializationSession(root, InstallScope.USER, lock)
    assert user.state_path != session.state_path
    assert user.baseline(path, [TARGET]) is None


def test_receipts_live_under_apm_home_while_identity_stays_at_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    apm_home = tmp_path / "isolated-metadata"
    monkeypatch.setenv("APM_HOME", str(apm_home))
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    assert session.state_path.parent == apm_home / "deployment-receipts"
    assert session.state_path.is_file()
    assert session.identity_path == root.resolve() / ".apm-local" / "installation"
    assert not (tmp_path / "home" / ".apm").exists()
    assert _session(root, lock).baseline(path, [TARGET]) == compute_file_hash(path)


def test_unset_apm_home_keeps_receipts_under_home_dot_apm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _path, lock = _fixture(tmp_path, monkeypatch)
    monkeypatch.delenv("APM_HOME", raising=False)
    session = _session(root, lock)
    assert session.state_path.parent == tmp_path / "home" / ".apm" / "deployment-receipts"


def test_changed_canonical_claims_cannot_rebind_without_actual_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    before = session.state_path.read_bytes()
    row = next(iter(lock.deployment_ledger.records.values()))
    lock.dependencies["other"] = LockedDependency(repo_url="other")
    DeploymentLedgerCodec.apply_to_lockfile(
        DeploymentLedger(
            {row.locator.key: DeploymentRecord(row.locator, ("other",), "other", row.content_hash)}
        ),
        lock,
        write_legacy_views=False,
    )
    new_session = _session(root, lock)
    assert new_session.baseline(path, [TARGET]) is None
    new_session.bind_committed_claims(lock)
    assert session.state_path.read_bytes() == before
    assert _session(root, lock).baseline(path, [TARGET]) is None


@pytest.mark.parametrize("binding", ["identity", "state", "ignore"])
@pytest.mark.parametrize("outside", [False, True], ids=["contained", "escaping"])
def test_symlinked_evidence_is_rejected_without_touching_referent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binding: str, outside: bool
) -> None:
    from apm_cli.utils.path_security import PathTraversalError

    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    selected = {
        "identity": session.identity_path,
        "state": session.state_path,
        "ignore": session.identity_path.parent / ".gitignore",
    }[binding]
    referent = (tmp_path if outside else selected.parent) / f"saved-{binding}"
    selected.rename(referent)
    original = referent.read_bytes()
    selected.symlink_to(referent)
    # The link itself is named, contained or escaping (#7284).
    named = f"/{selected.name} -> {referent} is a link. Replace it with a regular file, then retry."
    with pytest.raises(PathTraversalError, match=re.escape(named)):
        _session(root, lock)
    assert referent.read_bytes() == original


def test_a_linked_apm_home_folder_keeps_evidence_through_the_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7284: APM home reached through a link records evidence in the real folder."""
    root, path, lock = _fixture(tmp_path, monkeypatch)
    real = tmp_path / "dotfiles" / "apm"
    real.mkdir(parents=True)
    (tmp_path / "apm-link").symlink_to(real)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-link"))
    session = _session(root, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()

    assert session.state_path.is_file()
    assert [p.name for p in (real / "deployment-receipts").glob("*.json")] == [
        session.state_path.name
    ]


@pytest.mark.parametrize("inside", [True, False], ids=["inside-apm-home", "outside-apm-home"])
def test_a_linked_receipts_folder_below_the_apm_home_folder_is_still_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inside: bool
) -> None:
    """#7284: only APM home itself may be an alias; a link below it is refused."""
    from apm_cli.utils.path_security import PathTraversalError

    root, _, lock = _fixture(tmp_path, monkeypatch)
    real = tmp_path / "home" / "dotfiles" / "apm"
    real.mkdir(parents=True)
    (real / "apm.yml").write_text("name: user\n", encoding="utf-8")  # the user manifest
    (tmp_path / "home" / ".apm").symlink_to(real)
    # Inside APM home, or outside it as Cloud B's world had it: the link is named.
    elsewhere = (real if inside else tmp_path / "home") / "elsewhere"
    elsewhere.mkdir(parents=True)
    (elsewhere / "kept.txt").write_bytes(b"foreign\n")
    (real / "deployment-receipts").symlink_to(elsewhere)
    monkeypatch.delenv("APM_HOME", raising=False)

    with pytest.raises(PathTraversalError) as refused:
        _session(root, lock)
    message = str(refused.value)
    assert message.startswith("Refusing symlinked materialization evidence at "), message
    assert message.endswith(
        f": deployment-receipts -> {elsewhere} is a link. "
        "Replace it with a regular directory, then retry."
    ), message
    assert "APM package" not in message
    assert sorted(p.name for p in elsewhere.iterdir()) == ["kept.txt"]


@pytest.mark.parametrize("binding", ["identity", "state", "ignore"])
def test_nonregular_control_path_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binding: str
) -> None:
    root, _, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    path = {
        "identity": session.identity_path,
        "state": session.state_path,
        "ignore": session.identity_path.parent / ".gitignore",
    }[binding]
    path.mkdir(parents=True)
    sentinel = path / "foreign.txt"
    sentinel.write_bytes(b"foreign directory contents\n")
    with pytest.raises(ValueError, match="non-regular materialization evidence"):
        _session(root, lock)
    assert sentinel.read_bytes() == b"foreign directory contents\n"


@pytest.mark.parametrize("binding", ["identity", "state", "ignore"])
def test_control_file_appearing_during_creation_is_never_clobbered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, binding: str
) -> None:
    from apm_cli.utils import atomic_io

    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    selected = {
        "identity": session.identity_path,
        "state": session.state_path,
        "ignore": session.identity_path.parent / ".gitignore",
    }[binding]
    link = atomic_io.os.link

    def competing_write(source: str, destination: Path) -> None:
        if destination == selected:
            destination.write_bytes(b"foreign control bytes\n")
        link(source, destination)

    monkeypatch.setattr(atomic_io.os, "link", competing_write)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    with pytest.raises(FileExistsError):
        session.flush()
    assert selected.read_bytes() == b"foreign control bytes\n"
    if binding != "state":
        assert not session.state_path.exists()
    assert list(selected.parent.glob("apm-atomic-*")) == []


@pytest.mark.parametrize("stage", ["copy", "rewrite", "hash", "persist"])
def test_failed_rendering_never_promotes_a_receipt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:

    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.utils import atomic_io, content_hash
    from tests.unit.integration.test_skill_materialization_completion import (
        _fixture as skill_fixture,
    )

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    package, root, plan = skill_fixture(tmp_path)
    session = _session(root, LockFile())
    integrator = SkillIntegrator()

    def fail(*args, **kwargs):
        raise OSError(f"injected {stage} failure")

    if stage == "copy":
        monkeypatch.setattr(os, "replace", fail)
    elif stage == "rewrite":
        monkeypatch.setattr(integrator, "_resolve_markdown_links_in_skill_bundle", fail)
    elif stage == "hash":
        monkeypatch.setattr(content_hash, "compute_file_hash", fail)
    else:
        monkeypatch.setattr(atomic_io, "atomic_write_text", fail)
    with (
        pytest.raises(OSError, match=f"injected {stage} failure"),
        integrator.ownership_snapshot(materialization_session=session),
    ):
        integrator.integrate_package_skill(
            package, root, targets=[TARGET], source_plan=plan, managed_files=set(), skip_bin=True
        )
    assert not session.state_path.exists()


def test_identical_unowned_members_do_not_create_local_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from apm_cli.integration.skill_integrator import SkillIntegrator
    from tests.unit.integration.test_skill_materialization_completion import (
        _fixture as skill_fixture,
    )

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    package, root, plan = skill_fixture(tmp_path)
    shutil.copytree(package.install_path / "skills/s", root / ".claude/skills/s")
    session = _session(root, LockFile())
    integrator = SkillIntegrator()
    with integrator.ownership_snapshot(materialization_session=session):
        result = integrator.integrate_package_skill(
            package, root, targets=[TARGET], source_plan=plan, managed_files=set(), skip_bin=True
        )
    assert result.deployed_files
    assert not session.state_path.exists()


def test_repeated_identical_unowned_delivery_does_not_create_local_authority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same-run shortcut hashes are not lockfile claims for cold adoption (#3391)."""
    import shutil

    from apm_cli.integration.skill_integrator import SkillIntegrator
    from tests.unit.integration.test_skill_materialization_completion import (
        _fixture as skill_fixture,
    )

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    package, root, plan = skill_fixture(tmp_path)
    shutil.copytree(package.install_path / "skills/s", root / ".claude/skills/s")
    session = _session(root, LockFile())
    integrator = SkillIntegrator()
    with integrator.ownership_snapshot(materialization_session=session):
        for _ in range(2):
            result = integrator.integrate_package_skill(
                package,
                root,
                targets=[TARGET],
                source_plan=plan,
                managed_files=set(),
                skip_bin=True,
            )
            assert result.deployed_files
    session.flush()
    assert not session.state_path.exists()


_LINUX_STYLE = None
_MACOS_STYLE = 1767225600.123456
_PLATFORM_STYLES = pytest.mark.parametrize(
    "birth_time", [_LINUX_STYLE, _MACOS_STYLE], ids=["linux-stat", "macos-stat"]
)


def _root_stat(dev: int, ino: int, birth_time: float | None) -> SimpleNamespace:
    """Model ``os.stat``: Linux omits ``st_birthtime``; macOS reports it."""
    values: dict[str, float] = {"st_dev": dev, "st_ino": ino}
    if birth_time is not None:
        values["st_birthtime"] = birth_time
    return SimpleNamespace(**values)


@pytest.fixture
def simulated_root_stat(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> dict[str, SimpleNamespace]:
    """Drive the root's reported stat; every other path keeps the real filesystem.

    The platform's device-rebind flag is on unless the test passes ``False``
    indirectly (the Windows value, #6332).
    """
    from apm_cli.core import deployment_ledger

    current: dict[str, SimpleNamespace] = {}
    flag = getattr(request, "param", True)
    monkeypatch.setattr(deployment_ledger, "_ROOT_DEVICE_REBIND_SUPPORTED", flag)
    monkeypatch.setattr(
        DeploymentMaterializationSession, "_root_stat", lambda self: current["stat"]
    )
    return current


def _recorded_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: InstallScope
) -> tuple[Path, Path, LockFile, DeploymentMaterializationSession]:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = DeploymentMaterializationSession(root, scope, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    return root, path, lock, session


@_PLATFORM_STYLES
@pytest.mark.parametrize("scope", [InstallScope.PROJECT, InstallScope.USER])
def test_device_only_change_rebinds_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    birth_time: float | None,
    scope: InstallScope,
) -> None:
    simulated_root_stat["stat"] = _root_stat(56, 257, birth_time)
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, scope)
    recorded = json.loads(session.state_path.read_text(encoding="utf-8"))
    assert recorded["root_identity"] == [56, 257]
    assert recorded.get("root_birth_time") == birth_time
    old_hash = compute_file_hash(path)

    simulated_root_stat["stat"] = _root_stat(30, 257, birth_time)
    rebound = DeploymentMaterializationSession(root, scope, lock)
    assert rebound.baseline(path, [TARGET]) == old_hash
    assert json.loads(rebound.state_path.read_text(encoding="utf-8")) == recorded
    rebound.flush()
    data = json.loads(rebound.state_path.read_text(encoding="utf-8"))
    assert data == {**recorded, "root_identity": [30, 257]}

    proof = rebound.state_path.read_bytes()
    settled = DeploymentMaterializationSession(root, scope, lock)
    settled.flush()
    assert settled.state_path.read_bytes() == proof
    assert settled.baseline(path, [TARGET]) == old_hash


@_PLATFORM_STYLES
@pytest.mark.parametrize("change", ["installation", "path", "birth-time"])
def test_device_change_with_other_identity_drift_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    birth_time: float | None,
    change: str,
) -> None:
    if change == "birth-time" and birth_time is None:
        pytest.skip("Linux-style stat reports no birth time")
    simulated_root_stat["stat"] = _root_stat(56, 257, birth_time)
    root, _path, lock, session = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    birth = birth_time + 1 if change == "birth-time" else birth_time
    simulated_root_stat["stat"] = _root_stat(30, 257, birth)
    if change in {"installation", "path"}:
        data = json.loads(session.state_path.read_text(encoding="utf-8"))
        if change == "installation":
            data["installation"] = "0" * 32
        else:
            data["root"] = (tmp_path / "elsewhere").as_posix()
        session.state_path.write_text(json.dumps(data), encoding="utf-8")
    proof = session.state_path.read_bytes()
    # A reused inode with another creation time is a recreated root (#5611).
    expected = "appears to have been recreated" if change == "birth-time" else "binding does not"
    with pytest.raises(ValueError, match=expected):
        _session(root, lock)
    assert session.state_path.read_bytes() == proof


@_PLATFORM_STYLES
@pytest.mark.parametrize(
    ("scope", "where", "command"),
    [
        (InstallScope.PROJECT, "project root", "apm install"),
        (InstallScope.USER, "home directory", "apm install -g"),
    ],
    ids=["project", "user"],
)
def test_recreated_root_names_the_receipt_and_the_remedy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    birth_time: float | None,
    scope: InstallScope,
    where: str,
    command: str,
) -> None:
    """#5611: same path, scope and installation, another root inode, an edited file.

    The receipt is rejected; the error says the root appears recreated, names the
    receipt and gives the remedy, and following it succeeds.
    """
    simulated_root_stat["stat"] = _root_stat(56, 257, birth_time)
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, scope)
    receipt = session.state_path
    proof = receipt.read_bytes()
    simulated_root_stat["stat"] = _root_stat(56, 9001, birth_time)
    path.write_text("rendered old\nlocal edit\n", encoding="utf-8")

    with pytest.raises(ValueError) as rejected:
        DeploymentMaterializationSession(root, scope, lock)

    message = str(rejected.value)
    assert f"the {where} {root} appears to have been recreated" in message
    assert "a container started from a rebuilt image" in message
    assert (
        f"Move locally edited files aside and remove {receipt}, then run '{command}' "
        "to write new receipts for this root." in message
    )
    assert "remove the invalid receipt file" not in message
    assert receipt.read_bytes() == proof
    assert path.read_text(encoding="utf-8") == "rendered old\nlocal edit\n"

    receipt.unlink()
    retried = DeploymentMaterializationSession(root, scope, lock)
    assert retried.baseline(path, [TARGET]) is None


@_PLATFORM_STYLES
@pytest.mark.parametrize("scope", [InstallScope.PROJECT, InstallScope.USER])
def test_recreated_root_rebinds_when_every_recorded_file_holds_its_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    birth_time: float | None,
    scope: InstallScope,
) -> None:
    """#5611 option B: another inode, same path, scope and installation, files intact."""
    simulated_root_stat["stat"] = _root_stat(56, 257, birth_time)
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, scope)
    recorded = json.loads(session.state_path.read_text(encoding="utf-8"))
    simulated_root_stat["stat"] = _root_stat(30, 9001, birth_time)

    rebound = DeploymentMaterializationSession(root, scope, lock)
    assert rebound.baseline(path, [TARGET]) == compute_file_hash(path)
    rebound.flush()
    data = json.loads(rebound.state_path.read_text(encoding="utf-8"))
    assert data == {**recorded, "root_identity": [30, 9001]}
    assert path.read_text(encoding="utf-8") == "rendered old\n"


@pytest.mark.skipif(sys.platform == "win32", reason="Windows receipts are not rebound")
@pytest.mark.parametrize("kind", ["regular", "fifo", "symlink", "hard-link", "array-servers"])
def test_another_profiles_mcp_config_is_read_only_as_a_singly_linked_regular_file(
    tmp_path: Path, kind: str
) -> None:
    """#5633: the other-profile reader refuses a FIFO, a symlink or a hard link unread."""
    from apm_cli.core.receipt_root import profile_mcp_entries

    servers = {"demo": {"command": "demo"}}
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    config = tmp_path / "mcp-config.json"
    if kind == "regular":
        source.rename(config)
    elif kind == "fifo":
        os.mkfifo(config)  # opened non-blocking: a FIFO without a writer never hangs
    elif kind == "symlink":
        config.symlink_to(source)
    elif kind == "array-servers":
        # A list the extraction would coerce back into the entry is not an object (#5653).
        config.write_text(json.dumps({"mcpServers": [["demo", servers["demo"]]]}), "utf-8")
    else:
        os.link(source, config)
    before = config.lstat()

    client = SimpleNamespace(mcp_servers_key="mcpServers")  # a JSON harness
    entries = profile_mcp_entries(client, config)

    assert entries == (servers if kind == "regular" else None)
    after = config.lstat()  # the reader leaves the file as it found it
    assert (after.st_mode, after.st_nlink) == (before.st_mode, before.st_nlink)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows receipts are not rebound")
def test_a_fifo_swapped_in_for_a_recorded_file_is_refused_without_blocking(
    tmp_path: Path,
) -> None:
    """The proof hash opens non-blocking: a FIFO raced in after lstat is refused, not awaited."""
    from apm_cli.core.receipt_root import recorded_bytes_hash

    fifo = tmp_path / "SKILL.md"
    os.mkfifo(fifo)

    with pytest.raises(ValueError, match="not a singly linked regular file"):
        recorded_bytes_hash(fifo)
    assert fifo.is_fifo()


def test_a_malformed_root_identity_never_rebinds_through_the_file_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
) -> None:
    """Intact files do not launder a non-integer root identity into a new binding."""
    simulated_root_stat["stat"] = _root_stat(56, 257, None)
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    recorded = json.loads(session.state_path.read_text(encoding="utf-8"))
    recorded["root_identity"] = ["bad-device", "bad-inode"]
    session.state_path.write_text(json.dumps(recorded), encoding="utf-8")
    before = session.state_path.read_bytes()

    with pytest.raises(ValueError, match="Invalid local materialization evidence"):
        _session(root, lock)
    assert session.state_path.read_bytes() == before
    assert path.read_text(encoding="utf-8") == "rendered old\n"


def test_a_receipt_path_with_braces_renders_the_recreated_root_remedy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
) -> None:
    """A user path is never a format template: APM_HOME=.../apm{backup} still renders."""
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm{backup}"))
    simulated_root_stat["stat"] = _root_stat(56, 257, None)
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    receipt = session.state_path
    assert "{backup}" in str(receipt)
    path.write_text("rendered old\nlocal edit\n", encoding="utf-8")
    simulated_root_stat["stat"] = _root_stat(56, 9001, None)

    with pytest.raises(ValueError, match="appears to have been recreated") as rejected:
        _session(root, lock)
    assert f"remove {receipt}, then run 'apm install'" in str(rejected.value)


def _break(case: str, root: Path, path: Path, receipt: Path) -> None:
    """Make one recorded file (or the receipt) fail the recreated-root proof."""
    data = json.loads(receipt.read_text(encoding="utf-8"))
    if case == "edited":
        path.write_text("rendered old\nlocal edit\n", encoding="utf-8")
    elif case == "missing":
        path.unlink()
    elif case == "symlink":
        target = root.parent / "elsewhere.md"
        target.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(target)
    elif case == "outside-root":
        outside = root.parent / "outside.md"
        outside.write_bytes(path.read_bytes())
        key = next(iter(data["destinations"]))
        data["destinations"][key] = outside.as_posix()
    elif case == "receipt-hash":
        data["records"][0]["content_hash"] = "sha256:" + "0" * 64
    elif case == "no-records":
        data["records"], data["destinations"], data["bindings"] = [], {}, {}
    if case in {"outside-root", "receipt-hash", "no-records"}:
        receipt.write_text(json.dumps(data), encoding="utf-8")


@pytest.mark.parametrize("simulated_root_stat", [False], indirect=True, ids=["win32-flag"])
@pytest.mark.parametrize("edited", [False, True], ids=["identical", "edited"])
def test_a_recreated_root_with_crlf_files_is_proven_on_every_os(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    edited: bool,
) -> None:
    """#6332: with the Windows platform flag, byte-identical CRLF files rebind; an edit refuses."""
    simulated_root_stat["stat"] = _root_stat(56, 257, None)
    root, path, lock = _fixture(tmp_path, monkeypatch)
    path.write_bytes(b"---\r\nname: alpha\r\n---\r\n# alpha\r\n")
    session = DeploymentMaterializationSession(root, InstallScope.PROJECT, lock)
    session.record({path: compute_file_hash(path)}, [TARGET], "pkg")
    session.flush()
    proof = session.state_path.read_bytes()
    if edited:
        path.write_bytes(b"---\r\nname: alpha\r\n---\r\n# alpha edited\r\n")
    simulated_root_stat["stat"] = _root_stat(56, 9001, None)  # a recreated root

    if edited:
        with pytest.raises(ValueError, match="appears to have been recreated") as refused:
            _session(root, lock)
        assert "not every file it records still holds the bytes APM wrote" in str(refused.value)
        assert session.state_path.read_bytes() == proof
    else:
        rebound = _session(root, lock)
        assert rebound.baseline(path, [TARGET]) == compute_file_hash(path)
        assert path.read_bytes().count(b"\r\n") == 4


@pytest.mark.parametrize(
    "case", ["edited", "missing", "symlink", "outside-root", "receipt-hash", "no-records"]
)
def test_recreated_root_without_full_file_proof_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    case: str,
) -> None:
    """#5611: one edited, missing, linked or uncontained file, or an altered receipt, refuses."""
    if case == "symlink" and sys.platform == "win32":
        pytest.skip("symlink creation needs privileges on Windows")
    simulated_root_stat["stat"] = _root_stat(56, 257, None)
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    _break(case, root, path, session.state_path)
    proof = session.state_path.read_bytes()
    simulated_root_stat["stat"] = _root_stat(56, 9001, None)

    with pytest.raises(ValueError, match="appears to have been recreated"):
        _session(root, lock)
    assert session.state_path.read_bytes() == proof


@pytest.mark.parametrize(
    ("change", "hashed"),
    [("none", 0), ("device-only", 0), ("other-installation", 0), ("inode", 1)],
)
def test_the_recreated_root_proof_reads_files_only_on_an_inode_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    change: str,
    hashed: int,
) -> None:
    """Cost: bound, device-only and other-installation receipts hash nothing."""
    simulated_root_stat["stat"] = _root_stat(56, 257, None)
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    if change == "other-installation":
        data = json.loads(session.state_path.read_text(encoding="utf-8"))
        data["installation"] = "0" * 32
        session.state_path.write_text(json.dumps(data), encoding="utf-8")
    dev, ino = {"none": (56, 257), "device-only": (30, 257)}.get(change, (56, 9001))
    simulated_root_stat["stat"] = _root_stat(dev, ino, None)
    reads: list[str] = []
    real_open = os.open

    def counting_open(file, flags, *args, **kwargs):
        if Path(file) == path.resolve():
            reads.append(str(file))
        return real_open(file, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", counting_open)

    if change == "other-installation":
        with pytest.raises(ValueError, match="installation binding does not match"):
            _session(root, lock)
    else:
        _session(root, lock)
    assert len(reads) == hashed


def test_recorded_birth_time_is_required_when_the_platform_stops_reporting_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
) -> None:
    simulated_root_stat["stat"] = _root_stat(56, 257, _MACOS_STYLE)
    root, _path, lock, _ = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    simulated_root_stat["stat"] = _root_stat(30, 257, None)
    with pytest.raises(ValueError, match="installation binding does not match"):
        _session(root, lock)


@_PLATFORM_STYLES
def test_recreated_checkout_with_copied_identity_and_new_device_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
    birth_time: float | None,
) -> None:
    simulated_root_stat["stat"] = _root_stat(56, 257, birth_time)
    root, path, lock, _ = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    root.rename(tmp_path / "old-consumer")
    path.parent.mkdir(parents=True)
    path.write_text("rendered old\n", encoding="utf-8")
    identity = root / ".apm-local/installation"
    identity.parent.mkdir()
    identity.write_bytes((tmp_path / "old-consumer/.apm-local/installation").read_bytes())
    # A recreated directory has a new inode; on macOS even a reused inode has a new birth time.
    recreated = (
        _root_stat(30, 258, None) if birth_time is None else _root_stat(30, 257, birth_time + 60)
    )
    simulated_root_stat["stat"] = recreated
    if birth_time is None:
        # #5611: another inode, and every recorded file holds its bytes: rebound.
        assert _session(root, lock).baseline(path, [TARGET]) == compute_file_hash(path)
    else:
        # Same inode, another creation time: recreated, and not rebound (#5611).
        with pytest.raises(ValueError, match="appears to have been recreated"):
            _session(root, lock)


def test_windows_root_identity_is_not_rebound(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    simulated_root_stat: dict[str, SimpleNamespace],
) -> None:
    from apm_cli.core import deployment_ledger

    monkeypatch.setattr(deployment_ledger, "_ROOT_DEVICE_REBIND_SUPPORTED", False)
    simulated_root_stat["stat"] = _root_stat(56, 257, _MACOS_STYLE)
    root, _path, lock, session = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    assert "root_birth_time" not in json.loads(session.state_path.read_text(encoding="utf-8"))
    simulated_root_stat["stat"] = _root_stat(30, 257, _MACOS_STYLE)
    with pytest.raises(ValueError, match="installation binding does not match"):
        _session(root, lock)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows root identity is not rebound")
def test_native_receipt_with_drifted_device_number_is_rebound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, lock, session = _recorded_session(tmp_path, monkeypatch, InstallScope.PROJECT)
    data = json.loads(session.state_path.read_text(encoding="utf-8"))
    actual = data["root_identity"]
    data["root_identity"] = [actual[0] + 1, actual[1]]
    session.state_path.write_text(json.dumps(data), encoding="utf-8")
    rebound = _session(root, lock)
    assert rebound.baseline(path, [TARGET]) == compute_file_hash(path)
    rebound.flush()
    assert json.loads(rebound.state_path.read_text(encoding="utf-8"))["root_identity"] == actual


def test_non_skill_write_records_receipt_under_target_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every file primitive's final write is receipted, not only skills (#3701)."""
    root, _path, lock = _fixture(tmp_path, monkeypatch)
    rule = root / ".claude/rules/style.md"
    rule.parent.mkdir(parents=True)
    rule.write_text("rendered rule\n", encoding="utf-8")
    session = _session(root, lock)
    session.record({rule: compute_file_hash(rule)}, [TARGET], "pkg")
    session.flush()
    state = json.loads(session.state_path.read_text(encoding="utf-8"))
    assert rule.resolve().as_posix() in state["destinations"].values()
    assert rule.resolve().as_posix() in _session(root, lock).receipt_hashes()


def test_write_outside_every_target_root_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _path, lock = _fixture(tmp_path, monkeypatch)
    stray = root / "notes/stray.md"
    stray.parent.mkdir(parents=True)
    stray.write_text("user\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Cannot record unverified materialization"):
        _session(root, lock).record({stray: compute_file_hash(stray)}, [TARGET], "pkg")


def test_orphaned_receipt_collection_keeps_every_doubtful_receipt(tmp_path, monkeypatch) -> None:
    """Only a receipt naming its own key for a root gone from a live parent goes (#4176)."""
    import json as _json

    from apm_cli.core import deployment_ledger

    home = tmp_path / "apm-home"
    receipts = home / "deployment-receipts"
    receipts.mkdir(parents=True)
    monkeypatch.setenv("APM_HOME", str(home))
    live = tmp_path / "live"
    live.mkdir()

    def receipt(root: Path, *, name: str | None = None) -> Path:
        stem = name or deployment_ledger._receipt_key(root.as_posix(), "project")
        path = receipts / f"{stem}.json"
        path.write_text(_json.dumps({"root": root.as_posix(), "scope": "project"}))
        return path

    gone = receipt(tmp_path / "gone")
    kept = {
        "live": receipt(live),
        "renamed": receipt(tmp_path / "other-gone", name="0" * 64),
        "unmounted": receipt(tmp_path / "missing-volume" / "project"),
    }
    corrupt = receipts / f"{'1' * 64}.json"
    corrupt.write_text("{not json")

    assert deployment_ledger.retire_receipts_of_missing_projects() == 1
    assert not gone.exists()
    assert all(path.exists() for path in kept.values()), kept
    assert corrupt.exists()


def _rewrite(session: DeploymentMaterializationSession, path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    content_hash = compute_file_hash(path)
    session.record({path: content_hash}, [TARGET], "pkg")
    session.flush()
    return content_hash


def test_an_earlier_write_on_this_checkout_is_a_baseline_but_not_deletion_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#4428: bytes this installation wrote earlier stay provable after a rewrite."""
    root, path, lock = _fixture(tmp_path, monkeypatch)
    old_bytes = path.read_bytes()
    session = _session(root, lock)
    old_hash = _rewrite(session, path, "rendered old\n")
    _rewrite(session, path, "rendered on another branch\n")
    path.write_bytes(old_bytes)  # git checkout restores the earlier render

    persisted = json.loads(session.state_path.read_text(encoding="utf-8"))
    assert [old_hash in hashes for hashes in persisted["history"].values()] == [True]
    assert _session(root, lock).baseline(path, [TARGET]) == old_hash
    assert _receipt_evidence(root).receipt_hashes.get(path.resolve().as_posix()) != old_hash
    path.write_text("user edit\n", encoding="utf-8")
    assert _session(root, lock).baseline(path, [TARGET]) is None


def test_the_write_history_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from apm_cli.core.receipt_history import HISTORY_LIMIT

    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    first = _rewrite(session, path, "write 0\n")
    for index in range(1, HISTORY_LIMIT + 2):
        _rewrite(session, path, f"write {index}\n")
    data = json.loads(session.state_path.read_text(encoding="utf-8"))
    (history,) = data["history"].values()
    assert len(history) == HISTORY_LIMIT
    assert first not in history


def test_an_invalid_write_history_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    _rewrite(session, path, "write 0\n")
    _rewrite(session, path, "write 1\n")
    data = json.loads(session.state_path.read_text(encoding="utf-8"))
    data["history"] = {key: ["not-a-hash"] for key in data["history"]}
    session.state_path.write_text(json.dumps(data), encoding="utf-8")

    with pytest.raises(ValueError, match="rendered-write history"):
        _session(root, lock)


@pytest.mark.parametrize("handoff", ["owner", "claims"])
def test_earlier_writes_never_acquire_a_new_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handoff: str
) -> None:
    """A new owner or claim binding starts a fresh history (#4428)."""
    root, path, lock = _fixture(tmp_path, monkeypatch)
    old_bytes = path.read_bytes()
    session = _session(root, lock)
    _rewrite(session, path, "rendered old\n")
    if handoff == "owner":
        path.write_text("another owner's render\n", encoding="utf-8")
        session.record({path: compute_file_hash(path)}, [TARGET], "other")
        session.flush()
    else:
        _rewrite(session, path, "rendered new\n")
        assert json.loads(session.state_path.read_text(encoding="utf-8"))["history"]
        session.bind_committed_claims(LockFile())
    path.write_bytes(old_bytes)

    persisted = json.loads(session.state_path.read_text(encoding="utf-8"))
    assert "history" not in persisted
    assert _session(root, lock).baseline(path, [TARGET]) is None


@pytest.mark.parametrize("target_name", ["claude", "copilot-cowork"])
def test_owner_receipts_stand_in_with_the_claim_spelling_current_claims_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_name: str
) -> None:
    """A lost lock's stand-in uses each receipt's lock value, so cleanup compares like with like."""
    from dataclasses import replace

    from apm_cli.install.deployed_paths import deployed_path_entry

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    target = KNOWN_TARGETS[target_name]
    if target_name == "copilot-cowork":
        target = replace(target, resolved_deploy_root=tmp_path / "external-target")
    else:
        target = target.for_scope(user_scope=True)
    path = target.skills_deploy_path(home) / "demo/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("rendered\n", encoding="utf-8")
    content_hash = compute_file_hash(path)
    session = DeploymentMaterializationSession(home, InstallScope.USER, None)
    session.record({path: content_hash}, [target], "pkg")
    session.flush()

    evidence = _receipt_evidence_for(home)

    assert evidence.receipted_claims("pkg", [target]) == {
        deployed_path_entry(path, home, [target]): content_hash
    }
    assert evidence.receipted_claims("other", [target]) == {}
    assert session.state_path.is_file(), "the receipt must persist across a lost lock"
    assert path.read_text(encoding="utf-8") == "rendered\n", "reading claims must not touch files"


def _receipt_evidence_for(root: Path):
    from apm_cli.integration.cleanup import DeploymentEvidence
    from apm_cli.utils.diagnostics import DiagnosticCollector

    return DeploymentEvidence.collect(
        root,
        user_scope=True,
        lockfile=None,
        lockfile_root=root,
        diagnostics=DiagnosticCollector(),
        kept=(),
    )


@pytest.mark.parametrize("lost", ["receipt-store", "installation-marker"])
def test_trust_lockfile_consent_needs_a_receipt_store_it_could_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    """An absent store holds no receipt; a store no installation marker binds went unread (#4295)."""
    from apm_cli.integration.cleanup import DeploymentEvidence, remove_stale_deployed_files
    from apm_cli.utils.diagnostics import DiagnosticCollector

    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    root, path, lock = _fixture(tmp_path, monkeypatch)
    content_hash = compute_file_hash(path)
    session = _session(root, lock)
    session.record({path: content_hash}, [TARGET], "pkg")
    session.flush()
    (session.state_path if lost == "receipt-store" else session.identity_path).unlink()

    def source_gone(*_args, **_kwargs):
        raise OSError("source unreachable")

    # The locked render is a collaborator: its source is gone, so it cannot run.
    monkeypatch.setattr("apm_cli.install.drift.run_replay", source_gone)
    claim = next(iter(lock.deployment_ledger.records.values())).locator.value
    diagnostics = DiagnosticCollector()
    evidence = DeploymentEvidence.collect(
        root, user_scope=False, lockfile=lock, lockfile_root=root, diagnostics=diagnostics, kept=()
    )
    evidence.consent_to_lockfile_hashes()
    result = remove_stale_deployed_files(
        [claim],
        root,
        dep_key="pkg",
        targets=None,
        diagnostics=diagnostics,
        evidence=evidence,
        recorded_hashes={claim: content_hash},
        receipt_retirements=[],
    )

    if lost == "receipt-store":
        assert not path.exists() and result.deleted == [claim]
        assert evidence.consented_deletions() == [claim]
    else:
        assert path.read_text(encoding="utf-8") == "rendered old\n" and result.deleted == []
        assert evidence.kept_under_consent() == frozenset({claim})


def test_consent_never_waives_a_skill_directory_cleanup_failed_to_read(tmp_path: Path) -> None:
    """Only evidence-based retention is waived; an I/O failure still stops the uninstall."""
    from apm_cli.commands.uninstall.cli import _abort_if_retained_target_cleanup_paths
    from apm_cli.core.command_logger import CommandLogger
    from apm_cli.install.selected_cleanup import SelectedCleanupOutcome

    skill = ".agents/skills/alpha"
    outcome = SelectedCleanupOutcome(retained_paths={skill}, failed_paths={skill})
    lock_path = tmp_path / "apm.lock.yaml"

    with pytest.raises(SystemExit) as stopped:
        _abort_if_retained_target_cleanup_paths(
            outcome,
            LockFile(),
            lock_path,
            CommandLogger("uninstall"),
            frozenset({f"{skill}/SKILL.md"}),
        )

    assert stopped.value.code == 1
    assert outcome.retained_paths == {skill}

    evidence_only = SelectedCleanupOutcome(retained_paths={skill})
    _abort_if_retained_target_cleanup_paths(
        evidence_only,
        LockFile(),
        lock_path,
        CommandLogger("uninstall"),
        frozenset({f"{skill}/SKILL.md"}),
    )
    assert evidence_only.retained_paths == set()


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges")
def test_locator_refuses_a_link_planted_after_a_first_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link planted under the skills root after a first check still cannot pass."""
    root, path, lock = _fixture(tmp_path, monkeypatch)
    session = _session(root, lock)
    skills_root = TARGET.skills_deploy_path(root)
    assert session._locator(path, [TARGET]) is not None
    outside = tmp_path / "outside"
    (outside / "SKILL.md").parent.mkdir(parents=True)
    (outside / "SKILL.md").write_text("planted\n", encoding="utf-8")
    (skills_root / "planted").symlink_to(outside, target_is_directory=True)

    planted = skills_root / "planted" / "SKILL.md"
    assert session._locator(planted, [TARGET]) is None
    with pytest.raises(RuntimeError, match="outside"):
        DeploymentLedgerCodec.locator_for_path(
            planted, project_root=root, target=TARGET, scope=InstallScope.PROJECT
        )
    assert planted.read_text(encoding="utf-8") == "planted\n"


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges")
def test_locator_resolves_a_retargeted_skills_root_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retargeting the skills root and linking back into its old target is refused."""
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    root = tmp_path / "consumer"
    old, new = root / "old", root / "new"
    (old / "demo").mkdir(parents=True)
    (old / "demo" / "SKILL.md").write_text("old\n", encoding="utf-8")
    new.mkdir()
    skills_root = TARGET.skills_deploy_path(root)
    skills_root.parent.mkdir(parents=True)
    skills_root.symlink_to(old, target_is_directory=True)
    session = _session(root, LockFile())
    path = skills_root / "demo" / "SKILL.md"
    assert session._locator(path, [TARGET]) is not None

    skills_root.unlink()
    skills_root.symlink_to(new, target_is_directory=True)
    (new / "demo").symlink_to(old / "demo", target_is_directory=True)

    assert session._locator(path, [TARGET]) is None
    assert path.read_text(encoding="utf-8") == "old\n"


def test_recording_many_writes_resolves_each_root_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One record() call observes each root once; every written file is still resolved."""
    root, path, lock = _fixture(tmp_path, monkeypatch)
    paths = [path]
    for name in ("a", "b", "c"):
        extra = path.parent.parent / name / "SKILL.md"
        extra.parent.mkdir(parents=True)
        extra.write_text(f"rendered {name}\n", encoding="utf-8")
        paths.append(extra)
    session = _session(root, lock)
    # Every resolution reaches one of these: pathlib's realpath, the Linux
    # /proc form's open(O_PATH), the openat2 form's fsencode, or the Windows
    # fast form's final-path call.
    resolved: list[str] = []
    realpath, open_, fsencode = os.path.realpath, os.open, os.fsencode

    def counted(value, *args, **kwargs):
        resolved.append(os.fspath(value))
        return realpath(value, *args, **kwargs)

    def counted_open(value, *args, **kwargs):
        resolved.append(os.fspath(value))
        return open_(value, *args, **kwargs)

    def counted_fsencode(value):
        resolved.append(os.fspath(value))
        return fsencode(value)

    with monkeypatch.context() as patch:
        patch.setattr(os.path, "realpath", counted)
        patch.setattr(os, "open", counted_open)
        patch.setattr(os, "fsencode", counted_fsencode)
        if sys.platform == "win32":
            import nt  # type: ignore[import-not-found]

            final_path = nt._getfinalpathname

            def counted_final(value, *args, **kwargs):
                resolved.append(os.fspath(value))
                return final_path(value, *args, **kwargs)

            patch.setattr(nt, "_getfinalpathname", counted_final)
        session.record({p: compute_file_hash(p) for p in paths}, [TARGET], "pkg")
    session.flush()
    assert resolved.count(os.fspath(TARGET.skills_deploy_path(root))) == 1
    assert {os.fspath(p) for p in paths} <= set(resolved)
    assert lock.deployment_ledger.records


@pytest.fixture(autouse=True)
def _path_operation_deletes(monkeypatch):
    """These cells patch Path.unlink/rmdir, as on Windows: no dir_fd, so no pinned deletes."""
    monkeypatch.setattr("os.supports_dir_fd", set())
