"""Native transport generations preserve admitted package bytes and publisher identity."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from apm_cli.codex_plugins.snapshot import prepare_snapshot
from apm_cli.install.deployable_source_plan import DeployableSourcePlan
from apm_cli.utils.content_hash import compute_native_bundle_hash

pytestmark = pytest.mark.component


def test_complete_selection_excludes_only_transport_metadata(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/config").write_text("transport only")
    (tmp_path / ".apm-pin").write_text("transport only")
    (tmp_path / "resources").mkdir()
    (tmp_path / "resources/.apm-pin").write_text("publisher bytes")
    (tmp_path / "SKILL.md").write_text("publisher root skill")
    plan = DeployableSourcePlan.create(
        SimpleNamespace(install_path=tmp_path),
        [],
        skill_subset=None,
        hooks_approved=False,
        canvas_approved=False,
        skip_bin=False,
        native_plugin_root=tmp_path,
    )
    assert plan.paths == frozenset({"resources/.apm-pin", "SKILL.md"})


def test_complete_selection_rejects_symlinks_before_git_pruning(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    source = tmp_path / "source"
    source.mkdir()
    (source / ".git").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        DeployableSourcePlan.create(
            SimpleNamespace(install_path=source),
            [],
            skill_subset=None,
            hooks_approved=False,
            canvas_approved=False,
            skip_bin=False,
            native_plugin_root=source,
        )


def test_snapshot_keeps_ignored_resources_and_does_not_rewrite_manifest(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    manifest = source / ".codex-plugin/plugin.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"name": "example", "version": "1.0.0"}))
    (source / ".gitignore").write_text("resource.bin\n")
    (source / "resource.bin").write_bytes(b"\x00\x01\x02")
    paths = frozenset({".codex-plugin/plugin.json", ".gitignore", "resource.bin"})
    plan = DeployableSourcePlan(source_root=source, paths=paths)
    expected = compute_native_bundle_hash(source)
    snapshot = prepare_snapshot(
        plan, tmp_path / "transport", "apm-owned", "example", expected_hash=expected
    )
    assert compute_native_bundle_hash(snapshot.path / "plugins/example") == expected
    assert (
        snapshot.path / "plugins/example/.codex-plugin/plugin.json"
    ).read_bytes() == manifest.read_bytes()
    catalog = json.loads((snapshot.path / ".agents/plugins/marketplace.json").read_text())
    assert catalog["plugins"][0]["source"]["sha"] == snapshot.content_commit
    assert catalog["plugins"][0]["source"]["source"] == "url"
    assert snapshot.catalog_commit != snapshot.content_commit
    assert len(snapshot.catalog_commit) == 40


def test_snapshot_rejects_changed_source_after_admission(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "resource").write_text("admitted")
    plan = DeployableSourcePlan(source_root=source, paths=frozenset({"resource"}))
    expected = compute_native_bundle_hash(source)
    (source / "resource").write_text("changed after scan")
    with pytest.raises(ValueError, match="changed"):
        prepare_snapshot(
            plan, tmp_path / "transport", "apm-owned", "example", expected_hash=expected
        )
    assert not (tmp_path / "transport").exists()


def test_snapshot_does_not_accept_unselected_files(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "selected").write_text("selected")
    (source / "unselected").write_text("not admitted")
    plan = DeployableSourcePlan(source_root=source, paths=frozenset({"selected"}))
    with pytest.raises(ValueError, match="complete"):
        prepare_snapshot(
            plan,
            tmp_path / "transport",
            "apm-owned",
            "example",
            expected_hash=compute_native_bundle_hash(source),
        )
    assert not (tmp_path / "transport").exists()


_KEY = "owner/plugin"
_COMMIT = "a" * 40
_PATCH = b"--- a/README.md\n+++ b/README.md\n@@ -1 +1 @@\n-original\n+patched\n"


def _write_intent(root, key, source, lock, grants, patch=_PATCH):
    import yaml

    from apm_cli.deps.lockfile import LockedDependency, get_lockfile_path
    from apm_cli.deps.patch_evidence import LockedPatchEvidence
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
    from apm_cli.utils.content_hash import compute_package_hash

    artifact = root / f"{key.replace('/', '-')}.patch"
    artifact.write_bytes(patch)
    upstream_hash = compute_package_hash(source)
    with patched_source_image(
        source, VerifiedPackageSource(key, _COMMIT, upstream_hash), patch
    ) as effective:
        record = LockedPatchEvidence(key, artifact.name, effective.patch_hash, effective.image_hash)
        grants[key] = {
            "retained-patch": effective.image_hash,
            "patched-native": {native_plugin_fingerprint(effective.path): effective.image_hash},
        }
    lock.dependencies[key] = LockedDependency(
        repo_url=key, resolved_commit=_COMMIT, content_hash=upstream_hash, patch=record
    )
    lock.write(get_lockfile_path(root))
    (root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "fixture",
                "version": "1.0.0",
                "dependencies": {"apm": list(grants)},
                "patches": [
                    {"package": k, "path": d.patch.path} for k, d in lock.dependencies.items()
                ],
                "executables": {"allow": grants},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def prepared_fixture(tmp_path, monkeypatch):
    from apm_cli.codex_plugins import prepared_snapshot
    from apm_cli.codex_plugins.client import CodexNativeClient
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.cache_pin import write_marker

    home = tmp_path / "home"
    root = home / ".apm"
    source = root / "apm_modules" / _KEY
    (source / ".codex-plugin").mkdir(parents=True)
    (source / ".codex-plugin/plugin.json").write_bytes(b'{"name":"example","version":"1.0.0"}')
    (source / "README.md").write_bytes(b"original\n")
    skill = source / "skills/example/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_bytes(b"---\nname: example\ndescription: A test skill\n---\n")
    write_marker(source, _COMMIT)
    lock = LockFile()
    lock.set_content_hash_stream(framed=True)
    grants = {}
    _write_intent(root, _KEY, source, lock, grants)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(root))
    monkeypatch.setattr(prepared_snapshot, "resolve_trust_policy", lambda *a, **kw: None)

    def forbidden(*args, **kwargs):
        pytest.fail("snapshot preparation reached the Codex app-server")

    monkeypatch.setattr(CodexNativeClient, "connect", forbidden)
    return root, source, lock, grants


@pytest.mark.parametrize("prospective", [False, True])
def test_patched_snapshot_preparation_and_cold_readback(prepared_fixture, tmp_path, prospective):
    from apm_cli.codex_plugins.prepared_snapshot import (
        prepare_codex_snapshot,
        verify_codex_snapshot,
    )

    root, source, _, _ = prepared_fixture
    if prospective:
        from contextlib import ExitStack

        from apm_cli.deps.lockfile import get_lockfile_path
        from apm_cli.install.audit_patches import AuditPatchReplay

        root, source, lock, _ = prepared_fixture
        lock_path = get_lockfile_path(root)
        lock_path.unlink()
        with ExitStack() as lifetime:
            image = AuditPatchReplay(root, lock, enabled=True).verified_source(
                lifetime, lock.dependencies[_KEY], source
            )
            prepared = prepare_codex_snapshot(
                _KEY, upstream=source, prospective_lock=lock, effective_source=image
            )
        assert not lock_path.exists()
        lock.write(lock_path)
    else:
        prepared = prepare_codex_snapshot(_KEY)
    assert prepared.publisher_commit == _COMMIT
    assert prepared.publisher_bundle_hash == compute_native_bundle_hash(source)
    assert prepared.evidence.record.image_hash != prepared.publisher_bundle_hash
    assert prepare_codex_snapshot(_KEY) == prepared
    assert verify_codex_snapshot(_KEY, policy=None) == prepared
    path = prepared.snapshot.path
    catalog = json.loads((path / ".agents/plugins/marketplace.json").read_bytes())
    assert catalog["plugins"][0]["source"]["url"] == path.as_uri()
    assert (path / "plugins/example/README.md").read_bytes() == b"patched\n"
    cold = tmp_path / "cold"
    source.rename(cold)
    assert verify_codex_snapshot(_KEY, policy=None, upstream=cold) == prepared
    assert (cold / "README.md").read_bytes() == b"original\n"
    assert not (root / ".codex-native/ownership.json").exists()


@pytest.mark.parametrize("fault", ["commit", "upstream", "intent", "image", "manifest-only"])
def test_rejects_stale_source_evidence(prepared_fixture, fault):
    from dataclasses import replace

    from apm_cli.codex_plugins.client import CodexNativeError
    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.audit_patches import PatchReplayError
    from apm_cli.install.cache_pin import CachePinError, write_marker

    root, source, lock, _ = prepared_fixture
    expected = {
        "commit": "cache pin mismatch",
        "upstream": "verified content hash",
        "intent": "differs from apm.lock",
        "image": "patched-image fingerprint mismatch",
        "manifest-only": "locked patch evidence",
    }
    if fault == "commit":
        write_marker(source, "b" * 40)
    elif fault == "upstream":
        (source / "README.md").write_bytes(b"unverified\n")
    elif fault == "intent":
        (root / "owner-plugin.patch").write_bytes(_PATCH.replace(b"patched", b"other"))
    else:
        row = lock.dependencies[_KEY]
        row.patch = (
            None
            if fault == "manifest-only"
            else replace(row.patch, image_hash="sha256:" + "0" * 64)
        )
        lock.write(get_lockfile_path(root))
    with pytest.raises((CachePinError, PatchReplayError, CodexNativeError), match=expected[fault]):
        prepare_codex_snapshot(_KEY)


@pytest.mark.parametrize("fault", ["payload", "catalog", "git-control", "git-object", "hardlink"])
def test_reuse_refuses_modified_transport(prepared_fixture, fault):
    from apm_cli.codex_plugins.client import CodexNativeError
    from apm_cli.codex_plugins.prepared_snapshot import (
        prepare_codex_snapshot,
        verify_codex_snapshot,
    )
    from apm_cli.native_plugins.layout import NativeLayoutError

    prepared = prepare_codex_snapshot(_KEY)
    path = prepared.snapshot.path
    payload = path / "plugins/example/README.md"
    if fault == "payload":
        payload.write_bytes(b"corrupt")
    elif fault == "catalog":
        (path / ".agents/plugins/marketplace.json").write_bytes(b"{}")
    elif fault == "git-control":
        (path / ".git/objects/info/alternates").write_bytes(b"outside\n")
    elif fault == "git-object":
        import stat

        commit = prepared.snapshot.content_commit
        obj = path / ".git/objects" / commit[:2] / commit[2:]
        obj.chmod(obj.stat().st_mode | stat.S_IWUSR)
        obj.write_bytes(b"corrupt")
    else:
        payload.with_name("alias").hardlink_to(payload)
    with pytest.raises((CodexNativeError, NativeLayoutError)):
        verify_codex_snapshot(_KEY, policy=None)


@pytest.mark.parametrize("grant", ["retained-patch", "patched-native", "deny"])
def test_retained_native_consent_and_revocation(prepared_fixture, grant):
    import yaml

    from apm_cli.codex_plugins.prepared_snapshot import (
        prepare_codex_snapshot,
        verify_codex_snapshot,
    )
    from apm_cli.install.patch_consent import PatchConsentError

    root, _, _, _ = prepared_fixture
    manifest = root / "apm.yml"
    original = manifest.read_bytes()
    data = yaml.safe_load(original)
    if grant == "deny":
        data["executables"]["deny"] = {_KEY: {"hooks": True}}
    else:
        del data["executables"]["allow"][_KEY][grant]
    revoked = yaml.safe_dump(data).encode()
    manifest.write_bytes(revoked)
    with pytest.raises(PatchConsentError):
        prepare_codex_snapshot(_KEY)
    manifest.write_bytes(original)
    prepare_codex_snapshot(_KEY)
    manifest.write_bytes(revoked)
    with pytest.raises(PatchConsentError):
        verify_codex_snapshot(_KEY, policy=None)
    assert manifest.read_bytes() == revoked


def test_codex_patch_policy_blocks_before_snapshot(prepared_fixture, monkeypatch):
    from apm_cli.codex_plugins import prepared_snapshot
    from apm_cli.install.audit_patches import PatchReplayError
    from apm_cli.policy.schema import ApmPolicy, DependencyPolicy

    monkeypatch.setattr(
        prepared_snapshot,
        "resolve_trust_policy",
        lambda *a, **kw: ApmPolicy(
            enforcement="block", dependencies=DependencyPolicy(deny_patched=True)
        ),
    )
    with pytest.raises(PatchReplayError, match="Policy forbids"):
        prepared_snapshot.prepare_codex_snapshot(_KEY)


def test_distinct_images_and_identities_preserve_prior_snapshot(prepared_fixture):
    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot

    root, source, lock, grants = prepared_fixture
    previous = prepare_codex_snapshot(_KEY)
    _write_intent(root, _KEY, source, lock, grants, _PATCH.replace(b"patched", b"other"))
    other = "other/plugin"
    _write_intent(root, other, source, lock, grants)
    next_snapshot = prepare_codex_snapshot(_KEY)
    isolated = prepare_codex_snapshot(other, upstream=source)
    assert isolated.evidence.record.image_hash == previous.evidence.record.image_hash
    assert len({previous.snapshot.path, next_snapshot.snapshot.path, isolated.snapshot.path}) == 3
    assert (previous.snapshot.path / "plugins/example/README.md").read_bytes() == b"patched\n"


def test_failed_snapshot_publication_preserves_ownership_and_retries(prepared_fixture, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot
    from apm_cli.codex_plugins.registrar import _Record

    root, source, lock, grants = prepared_fixture
    initial = prepare_codex_snapshot(_KEY)
    ledger = root / ".codex-native/ownership.json"
    record = _Record(
        "example",
        initial.publisher_bundle_hash,
        initial.snapshot,
        root / "config.toml",
        pending=True,
        source_commit=_COMMIT,
    )
    ledger.write_text(json.dumps({"version": 1, "plugins": {_KEY: record.data()}}))
    ledger_before = ledger.read_bytes()
    settings = root / "config.toml"
    settings.write_bytes(b"[plugins.example]\nenabled = false\n")
    settings_before = settings.read_bytes()
    _write_intent(root, _KEY, source, lock, grants, _PATCH.replace(b"patched", b"new"))
    rename = Path.rename

    def fail_publication(path, destination):
        if destination.name == "payload":
            raise OSError("injected snapshot publication failure")
        return rename(path, destination)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "rename", fail_publication)
        with pytest.raises(OSError, match="injected snapshot publication failure"):
            prepare_codex_snapshot(_KEY)
    assert ledger.read_bytes() == ledger_before
    assert settings.read_bytes() == settings_before
    assert initial.snapshot.path.is_dir()
    assert not list(ledger.parent.rglob(".staging-*"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = (pool.submit(prepare_codex_snapshot, _KEY) for _ in range(2))
        assert first.result() == second.result()


def test_interrupted_snapshot_reservation_is_preserved(prepared_fixture):
    import hashlib

    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot
    from apm_cli.native_plugins.layout import NativeLayoutError

    root, _, lock, _ = prepared_fixture
    image = lock.dependencies[_KEY].patch.image_hash
    identity = hashlib.sha256(f"{_KEY}\0{image}".encode()).hexdigest()
    reservation = root / ".codex-native/snapshots/prepared" / identity
    reservation.mkdir(parents=True)
    with pytest.raises(NativeLayoutError, match="Incomplete or unowned"):
        prepare_codex_snapshot(_KEY)
    assert list(reservation.iterdir()) == []


def test_retained_patch_cannot_rename_the_publisher_plugin(prepared_fixture):
    from apm_cli.codex_plugins.client import CodexNativeError
    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot

    root, source, lock, grants = prepared_fixture
    manifest = source / ".codex-plugin/plugin.json"
    original = manifest.read_bytes() + b"\n"
    manifest.write_bytes(original)
    patch = (
        b"--- a/.codex-plugin/plugin.json\n+++ b/.codex-plugin/plugin.json\n@@ -1 +1 @@\n-"
        + original
        + b"+"
        + original.replace(b"example", b"changed")
    )
    _write_intent(root, _KEY, source, lock, grants, patch)
    with pytest.raises(CodexNativeError, match="changes the Codex publisher identity"):
        prepare_codex_snapshot(_KEY)


def test_codex_native_mcp_transport_policy_fails_closed(prepared_fixture, monkeypatch):
    from apm_cli.codex_plugins import prepared_snapshot
    from apm_cli.codex_plugins.client import CodexNativeError
    from apm_cli.policy.schema import ApmPolicy, McpPolicy, McpTransportPolicy

    root, source, lock, grants = prepared_fixture
    (source / ".mcp.json").write_bytes(b'{"mcpServers":{"local":{"command":"tool"}}}')
    _write_intent(root, _KEY, source, lock, grants)
    policy = ApmPolicy(
        enforcement="block", mcp=McpPolicy(transport=McpTransportPolicy(allow=("stdio",)))
    )
    monkeypatch.setattr(prepared_snapshot, "resolve_trust_policy", lambda *a, **kw: policy)
    with pytest.raises(CodexNativeError, match="cannot satisfy the configured policy"):
        prepared_snapshot.prepare_codex_snapshot(_KEY)


def test_patched_codex_requires_skill_before_publication(prepared_fixture):
    from apm_cli.codex_plugins.client import CodexNativeError
    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot

    root, source, lock, grants = prepared_fixture
    (source / "skills/example/SKILL.md").unlink()
    _write_intent(root, _KEY, source, lock, grants)
    with pytest.raises(CodexNativeError, match="native-discoverable skill"):
        prepare_codex_snapshot(_KEY)
    assert not (root / ".codex-native").exists()


@pytest.mark.parametrize("observed", [_COMMIT, None, "b" * 40])
def test_cold_replay_hands_off_verified_publisher_commit(prepared_fixture, tmp_path, observed):
    import shutil
    from types import SimpleNamespace

    from apm_cli.codex_plugins.prepared_snapshot import (
        prepare_codex_snapshot,
        verify_codex_snapshot,
    )
    from apm_cli.install.cache_pin import MARKER_FILENAME, CachePinError
    from apm_cli.install.drift import CacheMissError, _materialize_install_path

    root, source, lock, _ = prepared_fixture
    prepared = prepare_codex_snapshot(_KEY)
    original = tmp_path / "publisher"
    source.rename(original)
    scratch = tmp_path / "scratch"
    evidence = {}

    def acquire(ref, candidate):
        shutil.copytree(original, candidate, ignore=shutil.ignore_patterns(MARKER_FILENAME))
        return SimpleNamespace(resolved_reference=SimpleNamespace(resolved_commit=observed))

    def acquire_cold():
        return _materialize_install_path(
            lock.dependencies[_KEY],
            root,
            scratch,
            cache_only=False,
            lockfile=lock,
            live_modules_dir=root / "apm_modules",
            downloader=SimpleNamespace(download_package=acquire),
            cold_publishers=evidence,
        )

    if observed != _COMMIT:
        with pytest.raises(CacheMissError, match=r"publisher commit|expected"):
            acquire_cold()
        assert not evidence
        return
    candidate = acquire_cold()
    assert not (candidate / MARKER_FILENAME).exists()
    with pytest.raises(CachePinError, match="marker missing"):
        verify_codex_snapshot(_KEY, policy=None, upstream=candidate)
    assert (
        verify_codex_snapshot(_KEY, policy=None, upstream=candidate, cold=evidence[_KEY])
        == prepared
    )
    assert not (candidate / MARKER_FILENAME).exists()


def test_guarded_codex_binds_snapshot_then_verifies_installed_payload(
    prepared_fixture, tmp_path, monkeypatch
):
    import shutil
    from unittest.mock import Mock

    import yaml

    from apm_cli.codex_plugins.admission import CodexNativeDeployment, CodexNativePlugin
    from apm_cli.codex_plugins.client import CodexNativeClient, CodexNativeError, NativeUserConfig
    from apm_cli.codex_plugins.prepared_snapshot import prepare_codex_snapshot
    from apm_cli.codex_plugins.registrar import (
        ledger_path_for,
        marketplace_name,
        synchronize_codex_plugins,
        verify_registered_codex_snapshot,
    )
    from apm_cli.core.scope import InstallScope

    root, source, lock, _ = prepared_fixture
    modules = root / "apm_modules"
    marketplace = marketplace_name(modules, _KEY)
    prepared = prepare_codex_snapshot(_KEY)
    payload = prepared.snapshot.path / "plugins/example"
    hash_ = prepared.evidence.record.image_hash
    plan = DeployableSourcePlan(
        payload, frozenset({".codex-plugin/plugin.json", "README.md", "skills/example/SKILL.md"})
    )
    deployment = CodexNativeDeployment(
        CodexNativePlugin(_KEY, "example", payload, hash_, source_commit=_COMMIT),
        plan,
        hash_,
    )
    env = {"plugins": {}}
    client = Mock(spec=CodexNativeClient)
    client.connect.return_value.__enter__ = Mock(return_value=Mock())
    client.connect.return_value.__exit__ = Mock(return_value=False)
    client.read_config.side_effect = lambda rpc: NativeUserConfig(root / "config.toml", "one", env)

    def write_config(_rpc, edits, _version):
        for edit in edits:
            table, item = edit["keyPath"].split(".", 1)
            env.setdefault(table, {})[json.loads(item)] = edit["value"]

    client.write_config.side_effect = write_config
    monkeypatch.setattr(CodexNativeClient, "for_scope", Mock(return_value=client))
    monkeypatch.setattr(
        "apm_cli.policy.outcome_routing.resolve_trust_policy", lambda *a, **kw: None
    )
    opts = dict(modules_dir=modules, cwd=root, scope=InstallScope.USER, retained_keys={_KEY})
    with pytest.raises(CodexNativeError, match="verified retained intent"):
        synchronize_codex_plugins([deployment], **opts)
    client.connect.assert_not_called()

    from apm_cli.install.audit_patches import AuditPatchReplay, PatchReplayError
    from apm_cli.install.context import InstallContext
    from apm_cli.install.patch_preparation import PatchEvidenceRefusal, _verify_frozen_native_patch

    row = lock.dependencies[_KEY]
    replay = AuditPatchReplay(root, lock, enabled=True)
    frozen = InstallContext(
        project_root=root.parent,
        apm_dir=root,
        apm_modules_dir=modules,
        existing_lockfile=lock,
        scope=InstallScope.USER,
        frozen=True,
    )
    _verify_frozen_native_patch(frozen, _KEY, source)
    client.connect.assert_not_called()

    def audit():
        return replay.verify_registered_native(
            row, source, modules, project_root=root, user_scope=True, policy=None
        )

    target = tmp_path / "native"
    native_catalog = tmp_path / "market/.agents/plugins/marketplace.json"
    native_catalog.parent.mkdir(parents=True)
    native_catalog.write_text("{}")
    client.upgrade.return_value = [native_catalog.parents[2]]
    client.read_plugin.return_value = {
        "summary": {
            "id": f"example@{marketplace}",
            "installed": True,
            "source": {
                "type": "git",
                "url": prepared.snapshot.path.as_uri(),
                "sha": prepared.snapshot.content_commit,
            },
        },
        "skills": [],
        "mcpServers": [],
    }
    opts["patched_snapshots"] = {_KEY: prepared}
    with pytest.raises(CodexNativeError, match="native-discoverable skill"):
        synchronize_codex_plugins([deployment], **opts)
    journal = ledger_path_for(modules)
    assert json.loads(journal.read_bytes())["plugins"][_KEY]["pending"] is True
    with pytest.raises(PatchReplayError, match="incomplete or stale"):
        audit()
    with pytest.raises(PatchEvidenceRefusal, match="incomplete or stale"):
        _verify_frozen_native_patch(frozen, _KEY, source)
    with pytest.raises(CodexNativeError, match="incomplete or stale"):
        verify_registered_codex_snapshot(modules, deployment, prepared, client=client, policy=None)

    from apm_cli.install.patch_consent import PatchConsentError

    artifact = root / "owner-plugin.patch"
    artifact.write_bytes(_PATCH.replace(b"patched", b"again"))
    with pytest.raises(PatchReplayError, match=r"differs from apm\.lock"):
        synchronize_codex_plugins([deployment], **opts)
    artifact.write_bytes(_PATCH)
    manifest = root / "apm.yml"
    original = manifest.read_bytes()
    revoked = yaml.safe_load(original)
    revoked.pop("executables")
    manifest.write_text(yaml.safe_dump(revoked), encoding="utf-8")
    with pytest.raises(PatchConsentError, match="consent"):
        synchronize_codex_plugins([deployment], **opts)
    manifest.write_bytes(original)
    assert client.upgrade.call_count == 1

    shutil.copytree(payload, target)
    client.read_plugin.return_value["skills"] = [{"path": str(target / "skills/example/SKILL.md")}]
    assert synchronize_codex_plugins([deployment], **opts) == (_KEY,)
    settled = json.loads(journal.read_bytes())["plugins"][_KEY]
    assert settled["pending"] is False
    assert settled["publisher_hash"] == prepared.publisher_bundle_hash
    assert settled["patch_hash"] == prepared.evidence.record.hash
    assert settled["source_hash"] == hash_
    assert env["plugins"][f"example@{marketplace}"] == {"enabled": False}
    assert synchronize_codex_plugins([deployment], **opts) == ()
    settled_bytes = journal.read_bytes()
    writes = (client.write_config.call_count, client.upgrade.call_count)
    assert audit()
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.drift import CheckLogger, ReplayConfig, run_replay

    scratch = tmp_path / "audit-scratch"
    config = ReplayConfig(
        project_root=root,
        lockfile_path=get_lockfile_path(root),
        scratch_root=scratch,
        user_scope=True,
        retained_patches=True,
        policy_provider=lambda: None,
    )
    assert run_replay(config, CheckLogger(verbose=False)) == scratch
    _verify_frozen_native_patch(frozen, _KEY, source)
    assert (client.write_config.call_count, client.upgrade.call_count) == writes
    for message in ("Codex config/read timed out", "Codex plugin/read returned an invalid result"):
        client.read_plugin.side_effect = CodexNativeError(message)
        with pytest.raises(PatchReplayError, match=message):
            audit()
    client.read_plugin.side_effect = None
    with monkeypatch.context() as scoped:
        scoped.setattr(
            CodexNativeClient,
            "for_scope",
            Mock(side_effect=CodexNativeError("Codex CLI unavailable")),
        )
        with pytest.raises(PatchReplayError, match="Codex CLI unavailable"):
            audit()
    assert journal.read_bytes() == settled_bytes
    assert (
        verify_registered_codex_snapshot(modules, deployment, prepared, client=client, policy=None)
        == target
    )
    assert journal.read_bytes() == settled_bytes
    (target / "README.md").write_bytes(b"bad readback")
    with pytest.raises(CodexNativeError, match="incomplete or changed"):
        verify_registered_codex_snapshot(modules, deployment, prepared, client=client, policy=None)
    assert journal.read_bytes() == settled_bytes


def _codex_git_update_fixture(root, source, tmp_path, monkeypatch):
    import os
    import shutil

    import yaml

    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.cache_pin import MARKER_FILENAME, write_marker
    from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
    from tests.utils.local_git_repository import LocalGitRepositoryFactory

    tree = tmp_path / "publisher"
    shutil.copytree(source, tree, ignore=shutil.ignore_patterns(MARKER_FILENAME))
    isolated = IsolatedApmEnvironment.create(tmp_path / "git-fixture", base_env=dict(os.environ))
    repos = LocalGitRepositoryFactory(isolated.repository_root, env=isolated.subprocess_env())
    repo = repos.create("publisher", source_tree=tree)
    commit = repos.commit(repo, message="initial Codex revision")
    remote = "https://git.example.invalid/acme/publisher"
    for name, value in repos.url_rewrite_subprocess_env_many([(repo, remote)]).items():
        if name.startswith("GIT_CONFIG_") or name in {"GIT_ALLOW_PROTOCOL", "GIT_TERMINAL_PROMPT"}:
            monkeypatch.setenv(name, value)
    key = "git.example.invalid/acme/publisher"
    lock = LockFile()
    lock.set_content_hash_stream(framed=True)
    _write_intent(root, key, source, lock, {})
    row = lock.dependencies[key]
    row.repo_url = "acme/publisher"
    row.host = "git.example.invalid"
    row.resolved_ref = "main"
    row.resolved_commit = commit.sha
    upstream = row.to_dependency_ref().get_install_path(root / "apm_modules")
    upstream.parent.mkdir(parents=True)
    source.rename(upstream)
    write_marker(upstream, commit.sha)
    manifest = root / "apm.yml"
    consumer = yaml.safe_load(manifest.read_bytes())
    consumer["dependencies"]["apm"] = [{"git": remote, "ref": "main"}]
    manifest.write_text(yaml.safe_dump(consumer), encoding="utf-8")
    return root, upstream, lock, key, repo, repos


def _assert_codex_git_update(runner, cli, *, registry, state):
    import yaml

    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.patch_image import VerifiedPackageSource, patched_source_image
    from apm_cli.security.trust_fingerprint import native_plugin_fingerprint
    from apm_cli.utils.content_hash import compute_package_hash

    repo, repos = registry
    root, source, key, installed = state
    lock_path = get_lockfile_path(root)
    prior = LockFile.read(lock_path).dependencies[key]
    before = lock_path.read_bytes()
    (repo.worktree / "notes.txt").write_bytes(b"new publisher revision\n")
    updated = repos.commit(repo, message="compatible Codex revision")
    args = ["update", "--global", "--target", "codex", "--yes"]
    denied = runner.invoke(cli, args, catch_exceptions=False)
    assert denied.exit_code != 0, denied.output
    assert "content-bound executable consent" in denied.output
    assert lock_path.read_bytes() == before

    import shutil

    publisher = root.parent.parent / "approval-source"
    shutil.copytree(repo.worktree, publisher, ignore=shutil.ignore_patterns(".git"))
    digest = compute_package_hash(publisher)
    with patched_source_image(
        publisher, VerifiedPackageSource(key, updated.sha, digest), _PATCH
    ) as image:
        grants = {
            "retained-patch": image.image_hash,
            "patched-native": {native_plugin_fingerprint(image.path): image.image_hash},
        }
    manifest = root / "apm.yml"
    config = yaml.safe_load(manifest.read_bytes())
    config["executables"]["allow"][key] = grants
    manifest.write_text(yaml.safe_dump(config), encoding="utf-8")
    result = runner.invoke(cli, args, catch_exceptions=False)
    assert result.exit_code == 0, result.output
    lock = LockFile.read(lock_path).dependencies[key]
    assert lock.resolved_commit == updated.sha
    assert lock.content_hash == digest == compute_package_hash(source)
    assert lock.patch.hash == prior.patch.hash
    assert lock.patch.image_hash != prior.patch.image_hash
    assert (installed / "README.md").read_bytes() == b"patched\n"
    assert (installed / "notes.txt").read_bytes() == b"new publisher revision\n"
    for args in (["audit"], ["audit", "--ci"], ["install", "--global", "--frozen"]):
        result = runner.invoke(cli, args, catch_exceptions=False)
        assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    ("opt_out", "git_update", "remove"),
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True)],
    ids=["applied", "native-opt-out", "git-update", "native-removal"],
)
def test_retained_codex_native_cli(
    prepared_fixture, tmp_path, monkeypatch, opt_out, git_update, remove
):
    import shutil
    from pathlib import Path
    from unittest.mock import MagicMock
    from urllib.parse import urlsplit
    from urllib.request import url2pathname

    import yaml
    from click.testing import CliRunner

    from apm_cli.cli import cli
    from apm_cli.codex_plugins.client import CodexNativeClient, NativeUserConfig
    from apm_cli.codex_plugins.registrar import ledger_path_for, marketplace_name
    from apm_cli.deps import lockfile_write_authority as authority
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    root, source, lock, _ = prepared_fixture
    key = _KEY
    if git_update:
        root, source, lock, key, repo, repos = _codex_git_update_fixture(
            root, source, tmp_path, monkeypatch
        )
    modules = root / "apm_modules"
    monkeypatch.chdir(root)
    lock_path = get_lockfile_path(root)
    row = lock.dependencies[key]
    original_digest = row.content_hash
    row.patch = None
    lock.write(lock_path)
    manifest = root / "apm.yml"
    consumer = yaml.safe_load(manifest.read_bytes())
    consumer["targets"] = ["codex"]
    if opt_out:
        consumer["patches"][0]["allow_unused"] = True
        artifact = root / consumer["patches"][0]["path"]
        artifact.write_bytes(_PATCH.replace(b"-original", b"-absent"))
        consumer.pop("executables", None)
    expected = b"original\n" if opt_out else b"patched\n"
    manifest.write_text(yaml.safe_dump(consumer), encoding="utf-8")
    market = marketplace_name(modules, key)
    state = {"plugins": {}}
    installed = tmp_path / "installed"
    client = MagicMock(spec=CodexNativeClient)
    client.read_config.side_effect = lambda _: NativeUserConfig(root / "config.toml", "v", state)

    def write_config(_rpc, edits, _version):
        for edit in edits:
            table, key = edit["keyPath"].split(".", 1)
            state.setdefault(table, {})[json.loads(key)] = edit["value"]

    def upgrade(_rpc, _marketplace):
        uri = state["marketplaces"][market]["source"]
        snapshot = Path(url2pathname(urlsplit(uri).path))
        shutil.copytree(snapshot / "plugins/example", installed, dirs_exist_ok=True)
        catalog = json.loads((snapshot / ".agents/plugins/marketplace.json").read_bytes())
        client.read_plugin.return_value = {
            "summary": {
                "id": f"example@{market}",
                "installed": True,
                "source": {
                    "type": "git",
                    "url": uri,
                    "sha": catalog["plugins"][0]["source"]["sha"],
                },
            },
            "skills": [{"path": str(installed / "skills/example/SKILL.md")}],
            "mcpServers": [],
        }
        return [snapshot]

    client.write_config.side_effect = write_config
    client.upgrade.side_effect = upgrade
    monkeypatch.setattr(CodexNativeClient, "for_scope", lambda *_: client)
    runner = CliRunner()
    if opt_out:
        monkeypatch.setattr("apm_cli.security.executables._is_interactive", lambda: True)
        approval = runner.invoke(
            cli,
            ["approve", "--global", "--retained-patch", key],
            input="y\ny\n",
            catch_exceptions=False,
        )
        assert approval.exit_code == 0, approval.output
    before = lock_path.read_bytes()

    def fail_publication():
        assert (installed / "README.md").read_bytes() == expected
        raise authority.LockfileCommitError("forced Codex lockfile publication failure")

    with monkeypatch.context() as injected:
        injected.setattr(authority, "flush_lockfile_writes", fail_publication)
        failed = runner.invoke(cli, ["install", "--global"], catch_exceptions=False)
    assert failed.exit_code != 0 and "forced Codex lockfile publication failure" in failed.output
    assert lock_path.read_bytes() == before
    assert runner.invoke(cli, ["audit", "--ci"], catch_exceptions=False).exit_code != 0

    result = runner.invoke(cli, ["install", "--global"], catch_exceptions=False)
    assert result.exit_code == 0, result.output
    assert (installed / "README.md").read_bytes() == expected
    assert (source / "README.md").read_bytes() == b"original\n"
    locked = LockFile.read(lock_path).dependencies[key]
    assert locked.content_hash == original_digest
    assert locked.patch.skipped is opt_out
    journal = json.loads(ledger_path_for(modules).read_bytes())["plugins"][key]
    assert journal["pending"] is False
    before = lock_path.read_bytes()
    for args in (["audit"], ["audit", "--ci"], ["install", "--global", "--frozen"]):
        result = runner.invoke(cli, args, catch_exceptions=False)
        assert result.exit_code == 0, result.output
        assert lock_path.read_bytes() == before

    if git_update:
        _assert_codex_git_update(
            runner, cli, registry=(repo, repos), state=(root, source, key, installed)
        )
        return

    if remove:
        from apm_cli.security.trust_fingerprint import native_plugin_fingerprint

        consumer = yaml.safe_load(manifest.read_bytes())
        consumer.pop("patches")
        consumer["executables"]["allow"][key] = {"plugin": native_plugin_fingerprint(source)}
        manifest.write_text(yaml.safe_dump(consumer), encoding="utf-8")

        def fail_removal():
            assert (installed / "README.md").read_bytes() == b"original\n"
            raise authority.LockfileCommitError("forced Codex removal publication failure")

        with monkeypatch.context() as injected:
            injected.setattr(authority, "flush_lockfile_writes", fail_removal)
            failed = runner.invoke(cli, ["install", "--global"], catch_exceptions=False)
        assert failed.exit_code != 0, failed.output
        assert "forced Codex removal publication failure" in failed.output
        assert lock_path.read_bytes() == before
        assert runner.invoke(cli, ["audit", "--ci"], catch_exceptions=False).exit_code != 0
        assert lock_path.read_bytes() == before
        for args in (
            ["install", "--global"],
            ["audit"],
            ["audit", "--ci"],
            ["install", "--global", "--frozen"],
            ["install", "--global"],
        ):
            result = runner.invoke(cli, args, catch_exceptions=False)
            assert result.exit_code == 0, result.output
        restored = LockFile.read(lock_path).dependencies[key]
        assert restored.patch is None
        assert restored.content_hash == original_digest
        assert (installed / "README.md").read_bytes() == b"original\n"
        settled = json.loads(ledger_path_for(modules).read_bytes())["plugins"][key]
        assert not settled["pending"] and "patch_hash" not in settled
        return

    (installed / "README.md").write_bytes(b"drift\n")
    for args in (["audit"], ["audit", "--ci"], ["install", "--global", "--frozen"]):
        result = runner.invoke(cli, args, catch_exceptions=False)
        assert result.exit_code != 0, result.output
        assert lock_path.read_bytes() == before
    recovered = runner.invoke(cli, ["install", "--global"], catch_exceptions=False)
    assert recovered.exit_code == 0, recovered.output
    assert (installed / "README.md").read_bytes() == expected
