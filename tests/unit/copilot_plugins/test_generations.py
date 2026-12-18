"""Retained Copilot payload preparation does not mutate registration state."""

from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from apm_cli.copilot_plugins import generations
from apm_cli.copilot_plugins.generations import (
    prepare_copilot_generation,
    verify_copilot_generation,
)
from apm_cli.copilot_plugins.registrar import catalog_path_for, ledger_path_for
from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
from apm_cli.deps.patch_evidence import LockedPatchEvidence
from apm_cli.install.audit_patches import PatchReplayError
from apm_cli.install.patch_consent import PatchConsentError
from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
from apm_cli.native_plugins.layout import NativeLayoutError
from apm_cli.policy.schema import ApmPolicy, DependencyPolicy
from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
from apm_cli.utils.content_hash import compute_package_hash

from ._builders import write_agent_plugin

pytestmark = pytest.mark.component("install")

_KEY = "owner/agent"
_COMMIT = "a" * 40
_PATCH = (
    b"--- a/skills/tool-skill/SKILL.md\n+++ b/skills/tool-skill/SKILL.md\n"
    b"@@ -6 +6 @@\n-Use the plugin.\n+Use the patch.\n"
)


def _register(root: Path, key: str, source: Path, patch: bytes, lock: LockFile) -> dict:
    token = key.replace("/", "-")
    artifact = root / f"{token}.patch"
    artifact.write_bytes(patch)
    upstream_hash = compute_package_hash(source)
    with patched_source_image(
        source, VerifiedPackageSource(key, _COMMIT, upstream_hash), patch
    ) as image:
        record = LockedPatchEvidence(key, artifact.name, image.patch_hash, image.image_hash)
        payload_pin = native_plugin_fingerprint(image.path)
    lock.dependencies[key] = LockedDependency(
        repo_url=key, resolved_commit=_COMMIT, content_hash=upstream_hash, patch=record
    )
    return {"retained-patch": record.image_hash, "patched-native": {payload_pin: record.image_hash}}


def _manifest(root: Path, grants: dict, *, deny: dict | None = None) -> None:
    (root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "fixture",
                "version": "1.0.0",
                "dependencies": {"apm": list(grants)},
                "patches": [
                    {"package": key, "path": f"{key.replace('/', '-')}.patch"} for key in grants
                ],
                "executables": {"allow": grants, "deny": deny or {}},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def preparation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "project"
    modules = root / "apm_modules"
    source = write_agent_plugin(modules / _KEY, name="tool")
    skill = source / "skills/tool-skill/SKILL.md"
    skill.write_bytes(skill.read_text(encoding="utf-8").encode("utf-8"))
    lock = LockFile()
    lock.set_content_hash_stream(framed=True)
    grants = {_KEY: _register(root, _KEY, source, _PATCH, lock)}
    lock.write(get_lockfile_path(root))
    _manifest(root, grants)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.setattr(generations, "resolve_trust_policy", lambda *a, **kw: None)
    return root, modules, source, lock, grants


def test_prepare_reuse_and_cold_verify(preparation, tmp_path):
    root, modules, source, _, _ = preparation
    with pytest.raises(PatchReplayError, match="Missing prepared"):
        verify_copilot_generation(root, modules, _KEY, policy=None)
    prepared = prepare_copilot_generation(root, modules, _KEY)
    assert prepare_copilot_generation(root, modules, _KEY) == prepared
    cold = tmp_path / "cold"
    source.rename(cold)
    assert verify_copilot_generation(root, modules, _KEY, policy=None, upstream=cold) == prepared
    assert b"Use the patch." in (prepared.path / "skills/tool-skill/SKILL.md").read_bytes()
    assert b"Use the plugin." in (cold / "skills/tool-skill/SKILL.md").read_bytes()
    assert not catalog_path_for(modules).exists()
    assert not ledger_path_for(modules).exists()


@pytest.mark.parametrize("kind", ["file", "hardlink", "upstream", "patch"])
def test_refuse_drift(preparation, kind):
    root, modules, source, _, _ = preparation
    prepared = prepare_copilot_generation(root, modules, _KEY)
    if kind == "file":
        (prepared.path / "plugin.json").write_bytes(b"{}")
    elif kind == "hardlink":
        (prepared.path / "alias").hardlink_to(prepared.path / "plugin.json")
    elif kind == "upstream":
        (source / "plugin.json").write_bytes(b"{}")
    else:
        (root / "owner-agent.patch").write_bytes(_PATCH + b"\n")
    with pytest.raises((NativeLayoutError, PatchReplayError, ValueError)):
        prepare_copilot_generation(root, modules, _KEY)


@pytest.mark.parametrize("missing", ["retained-patch", "patched-native"])
def test_both_explicit_grants_required(preparation, missing):
    root, modules, _, _, grants = preparation
    del grants[_KEY][missing]
    _manifest(root, grants)
    with pytest.raises(PatchConsentError, match="consent"):
        prepare_copilot_generation(root, modules, _KEY)
    assert not ledger_path_for(modules).exists()


def test_policy_denial(preparation, monkeypatch):
    root, modules, _, _, _ = preparation
    monkeypatch.setattr(
        generations,
        "resolve_trust_policy",
        lambda *a, **kw: ApmPolicy(
            enforcement="block", dependencies=DependencyPolicy(deny_patched=True)
        ),
    )
    with pytest.raises(PatchReplayError, match="Policy forbids"):
        prepare_copilot_generation(root, modules, _KEY)


def test_distinct_keys_and_new_intent_preserve_old_payload(preparation):
    root, modules, source, lock, grants = preparation
    original = prepare_copilot_generation(root, modules, _KEY)
    other = "another/agent"
    grants[other] = _register(root, other, source, _PATCH, lock)
    grants[_KEY] = _register(
        root, _KEY, source, _PATCH.replace(b"the patch", b"another patch"), lock
    )
    lock.write(get_lockfile_path(root))
    _manifest(root, grants)
    newer = prepare_copilot_generation(root, modules, _KEY)
    isolated = prepare_copilot_generation(root, modules, other, upstream=source)
    assert newer.path.parent != original.path.parent
    assert isolated.path.parents[1] != original.path.parents[1]
    assert isolated.evidence.record.image_hash == original.evidence.record.image_hash
    assert original.path.is_dir()


def test_failed_publication_preserves_registration_and_retries(preparation, monkeypatch):
    root, modules, _, _, _ = preparation
    ledger = ledger_path_for(modules)
    ledger.parent.mkdir(parents=True)
    ledger.write_bytes(b"existing registration")
    rename = Path.rename

    def fail(path, destination):
        if destination.name == "payload":
            raise OSError("publication failed")
        return rename(path, destination)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "rename", fail)
        with pytest.raises(OSError, match="publication failed"):
            prepare_copilot_generation(root, modules, _KEY)
    assert ledger.read_bytes() == b"existing registration"
    assert prepare_copilot_generation(root, modules, _KEY).path.is_dir()


def test_concurrent_preparation_converges(preparation):
    root, modules, _, _, _ = preparation
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(prepare_copilot_generation, root, modules, _KEY) for _ in range(2)]
    assert results[0].result() == results[1].result()


def test_manifest_intent_without_locked_patch_is_refused(preparation):
    root, modules, _, lock, _ = preparation
    lock.dependencies[_KEY].patch = None
    lock.write(get_lockfile_path(root))
    with pytest.raises(PatchReplayError, match="locked patch evidence"):
        prepare_copilot_generation(root, modules, _KEY)


def test_unowned_generation_reservation_is_preserved(preparation):
    root, modules, _, lock, _ = preparation
    identity = hashlib.sha256(_KEY.encode()).hexdigest()
    digest = lock.dependencies[_KEY].patch.image_hash.removeprefix("sha256:")
    path = modules / ".github/plugin/apm-generations" / identity / digest
    path.mkdir(parents=True)
    with pytest.raises(NativeLayoutError, match="Incomplete or unowned"):
        prepare_copilot_generation(root, modules, _KEY)
    assert list(path.iterdir()) == []


def test_explicit_denial_wins_over_both_pins(preparation):
    root, modules, _, _, grants = preparation
    _manifest(root, grants, deny={_KEY: {"mcp": True}})
    with pytest.raises(PatchConsentError, match="denied"):
        prepare_copilot_generation(root, modules, _KEY)


def test_locked_image_mismatch_refuses_before_publication(preparation):
    from dataclasses import replace

    root, modules, _, lock, _ = preparation
    row = lock.dependencies[_KEY]
    row.patch = replace(row.patch, image_hash="sha256:" + "0" * 64)
    lock.write(get_lockfile_path(root))
    with pytest.raises(PatchReplayError, match="patched-image fingerprint mismatch"):
        prepare_copilot_generation(root, modules, _KEY)
    assert not ledger_path_for(modules).exists()


def test_generation_reparse_point_is_refused(preparation, monkeypatch):
    import stat
    from types import SimpleNamespace

    root, modules, _, _, _ = preparation
    prepared = prepare_copilot_generation(root, modules, _KEY)
    lstat = Path.lstat

    def reparse(path):
        if path == prepared.path:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT
            )
        return lstat(path)

    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(ValueError, match="linked or reparse"):
        verify_copilot_generation(root, modules, _KEY, policy=None)


def test_case_alias_in_generation_namespace_is_refused(preparation):
    root, modules, _, _, _ = preparation
    identity = hashlib.sha256(_KEY.encode()).hexdigest()
    alias = modules / ".github/plugin/apm-generations" / identity.upper()
    alias.mkdir(parents=True)
    with pytest.raises(NativeLayoutError, match="path alias"):
        prepare_copilot_generation(root, modules, _KEY)
    assert list(alias.iterdir()) == []


@pytest.mark.parametrize("prospective", [False, True])
def test_guarded_copilot_reconciliation_verifies_live_catalog(
    preparation, monkeypatch, prospective
):
    import json
    from contextlib import ExitStack

    from apm_cli.agent_plugins.errors import AgentPluginError
    from apm_cli.agent_plugins.loader import load_agent_plugin
    from apm_cli.claude_plugins.admission import (
        ClaudeNativePlugin,
        fingerprint_native_claude_source,
    )
    from apm_cli.claude_plugins.registrar import (
        RetainedNativeDeployment,
        reconcile_native_plugins,
        scope_binding,
    )
    from apm_cli.copilot_plugins.registrar import (
        candidates_from_lockfile,
        verify_registered_generation,
    )
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.audit_patches import AuditPatchReplay

    root, modules, source, lock, _ = preparation
    monkeypatch.setattr(
        "apm_cli.policy.outcome_routing.resolve_trust_policy", lambda *a, **kw: None
    )
    lock_path = get_lockfile_path(root)
    if prospective:
        lock_path.unlink()
        replay = AuditPatchReplay(root, lock, enabled=True)
        with ExitStack() as stack:
            effective = replay.verified_source(stack, lock.dependencies[_KEY], source)
            generation = prepare_copilot_generation(
                root,
                modules,
                _KEY,
                upstream=source,
                prospective_lock=lock,
                effective_source=effective,
            )
    else:
        generation = prepare_copilot_generation(root, modules, _KEY)

    def verify():
        return verify_registered_generation(
            root,
            modules,
            _KEY,
            scope=InstallScope.PROJECT,
            policy=None,
            prospective_lock=lock,
        )

    with pytest.raises(AgentPluginError, match="missing or stale"):
        verify()
    with pytest.raises(AgentPluginError, match="verified persistent source"):
        candidates_from_lockfile(lock, modules)
    candidates = candidates_from_lockfile(lock, modules, patched_sources={_KEY: generation})
    assert candidates[0].install_path == generation.path
    assert candidates[0].install_path != source
    from apm_cli.native_plugins.record import NativePluginRecord

    row = lock.dependencies[_KEY]
    name = load_agent_plugin(generation.path).identity.name
    digest = fingerprint_native_claude_source(generation.path, portable=True)
    marketplace, binding = scope_binding(
        user_scope=False, modules_dir=modules, deploy_root=root, previous=None
    )
    row.native_plugin = NativePluginRecord(name, digest, marketplace, binding)
    plugin = ClaudeNativePlugin(
        _KEY,
        name,
        generation.path,
        digest,
        approved_pin=generation.payload_fingerprint,
        harnesses=frozenset({"copilot"}),
        agent_plugin=True,
    )
    declarations = reconcile_native_plugins(
        modules_dir=modules,
        scope=InstallScope.PROJECT,
        previous=None,
        lockfile=lock,
        prepared={_KEY: plugin},
        retained=RetainedNativeDeployment(copilot_generations={_KEY: generation}),
        deploy_root=root,
        run_targets={"copilot"},
    )
    assert declarations[name] == frozenset({"copilot"})
    assert verify() == generation
    if prospective:
        assert not lock_path.exists()
        lock.write(lock_path)
    row = lock.dependencies[_KEY]
    row.package_type = "agent_plugin"
    replay = AuditPatchReplay(root, lock, enabled=True)
    assert replay.verify_registered_native(
        row, source, modules, project_root=root, user_scope=False, policy=None
    )
    from ._builders import native_catalog_path

    catalog = native_catalog_path(root)
    document = json.loads(catalog.read_bytes())
    document["plugins"] = []
    catalog.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(AgentPluginError, match="missing native Copilot catalog ownership"):
        verify()
    assert generation.path.is_dir()


@pytest.mark.parametrize("exec_status", [None, "denied"])
@pytest.mark.parametrize("manifest_only", [False, True])
def test_locked_patch_refuses_native_resync_before_reading_upstream(
    tmp_path: Path, exec_status: str | None, manifest_only: bool
) -> None:
    from unittest.mock import Mock

    from apm_cli.agent_plugins.errors import AgentPluginError
    from apm_cli.copilot_plugins.registrar import candidates_from_lockfile
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.deps.patch_evidence import LockedPatchEvidence

    project = tmp_path
    modules = project / "apm_modules"
    modules.mkdir()
    key = "owner/plugin"
    digest = "sha256:" + "a" * 64
    locked = LockedDependency(repo_url=key, exec_status=exec_status)
    if manifest_only:
        manifest = project / "apm.yml"
        manifest.write_text(
            "name: consumer\nversion: 1.0.0\ndependencies: {apm: [" + key + "]}\n"
            "patches: [{package: " + key + ", path: local.patch}]\n",
            encoding="utf-8",
        )
        (project / "local.patch").write_bytes(
            b"--- a/rules.md\n+++ b/rules.md\n@@ -1 +1 @@\n-old\n+new\n"
        )
    else:
        locked.patch = LockedPatchEvidence(key, "patches/plugin.patch", digest, digest)
    lock = LockFile()
    lock.add_dependency(locked)
    read_source = Mock(side_effect=AssertionError("unexpected upstream source lookup"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(LockedDependency, "to_dependency_ref", read_source)
        with pytest.raises(AgentPluginError, match="verified persistent source"):
            candidates_from_lockfile(lock, modules)  # also the Codex install phase's source
    read_source.assert_not_called()
    assert not catalog_path_for(modules).exists()
    assert not ledger_path_for(modules).exists()
