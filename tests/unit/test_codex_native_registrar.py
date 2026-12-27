"""Hermetic ownership contracts; simulated responses are not native qualification."""

import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

from apm_cli.codex_plugins import registrar
from apm_cli.codex_plugins.admission import CodexNativeDeployment, CodexNativePlugin
from apm_cli.codex_plugins.client import CodexNativeClient, CodexNativeError, NativeUserConfig
from apm_cli.codex_plugins.registrar import (
    _observed_root,
    _preflight,
    _Record,
    _write_records,
    is_codex_source_pin,
    marketplace_name,
    synchronize_codex_plugins,
    verify_codex_source_identity,
)
from apm_cli.codex_plugins.snapshot import NativeSnapshot, prepare_snapshot
from apm_cli.core.scope import InstallScope
from apm_cli.install.deployable_source_plan import DeployableSourcePlan
from apm_cli.utils.content_hash import compute_native_bundle_hash
from apm_cli.utils.path_security import PathTraversalError
from tests.utils.git_link_fixture import git

pytestmark = pytest.mark.component


def _deployment(root: Path) -> CodexNativeDeployment:
    source = root / "source"
    (source / ".codex-plugin").mkdir(parents=True)
    (source / ".codex-plugin/plugin.json").write_text(json.dumps({"name": "example"}))
    skill = source / "skills/example/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: example\ndescription: fixture\n---\ninert\n")
    plan = DeployableSourcePlan(
        source.resolve(),
        frozenset({".codex-plugin/plugin.json", "skills/example/SKILL.md"}),
    )
    return CodexNativeDeployment(
        CodexNativePlugin(
            "owner/example", "example", source.resolve(), compute_native_bundle_hash(source)
        ),
        plan,
        compute_native_bundle_hash(source),
    )


def test_foreign_marketplace_collision_fails_before_native_or_snapshot_write(tmp_path, monkeypatch):
    deployment = _deployment(tmp_path)
    modules = tmp_path / "apm_modules"
    marketplace = marketplace_name(modules, deployment.plugin.dependency_key)
    client = Mock(spec=CodexNativeClient)
    rpc = Mock()
    client.connect.return_value.__enter__ = Mock(return_value=rpc)
    client.connect.return_value.__exit__ = Mock(return_value=False)
    client.read_config.return_value = NativeUserConfig(
        tmp_path / "native/config.toml",
        "version",
        {"marketplaces": {marketplace: {"source_type": "local", "source": "/foreign"}}},
    )
    monkeypatch.setattr(CodexNativeClient, "for_scope", Mock(return_value=client))
    with pytest.raises(CodexNativeError, match="ownership"):
        synchronize_codex_plugins(
            [deployment],
            modules_dir=modules,
            cwd=tmp_path,
            scope=InstallScope.USER,
            retained_keys={"owner/example"},
        )
    client.write_config.assert_not_called()
    client.upgrade.assert_not_called()
    assert not list(tmp_path.glob(".codex-native/snapshots/*"))


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX stand-in executable")
def test_malformed_app_server_on_newer_client_fails_closed_without_writes(tmp_path, monkeypatch):
    """Admitting a newer Codex never relaxes protocol checks before native writes."""
    from tests.unit.test_codex_native_client import _stand_in_codex

    deployment = _deployment(tmp_path)
    modules = tmp_path / "apm_modules"
    script = _stand_in_codex(tmp_path / "bin", "codex-cli 0.164.0", "not-json")
    monkeypatch.setenv("PATH", str(script.parent))
    with pytest.raises(CodexNativeError, match="initialize"):
        synchronize_codex_plugins(
            [deployment],
            modules_dir=modules,
            cwd=tmp_path,
            scope=InstallScope.USER,
            retained_keys={"owner/example"},
        )
    requests = (script.parent / "requests.log").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["method"] for line in requests] == ["initialize"]
    assert not (tmp_path / ".codex-native").exists()


def test_no_native_work_does_not_probe_user_configuration(tmp_path, monkeypatch):
    factory = Mock(side_effect=AssertionError("must not probe"))
    monkeypatch.setattr(CodexNativeClient, "for_scope", factory)
    assert (
        synchronize_codex_plugins(
            [],
            modules_dir=tmp_path / "apm_modules",
            cwd=tmp_path,
            scope=InstallScope.PROJECT,
            retained_keys=set(),
        )
        == ()
    )
    factory.assert_not_called()


def test_foreign_plugin_in_owned_namespace_blocks_removal(tmp_path):
    """Removing an owned marketplace must not discard another native entry."""
    config = NativeUserConfig(
        tmp_path / "config.toml",
        "version",
        {"plugins": {"other@apm-owned": {"enabled": False}}},
    )
    with pytest.raises(CodexNativeError, match="ownership"):
        _preflight(config, "apm-owned", "example", None, removing=True)


def _installed_detail(record: _Record, marketplace: str, installed: Path) -> dict:
    return {
        "summary": {
            "id": f"{record.name}@{marketplace}",
            "installed": True,
            "source": {
                "type": "git",
                "url": record.snapshot.path.as_uri(),
                "sha": record.snapshot.content_commit,
            },
        },
        "mcpServers": [],
        "skills": [{"path": str(installed / "skills/example/SKILL.md")}],
    }


@pytest.mark.parametrize(
    "fault, diagnostic",
    [
        ("source-pin", "owned source pin"),
        ("mcp-names", "every declared MCP server"),
        ("missing-skills", "installed skill paths"),
        ("symlink", "symlink"),
        ("ambiguous-roots", "unambiguous"),
        ("source-root", "source content"),
        ("content-hash", "incomplete or changed"),
    ],
)
def test_observed_root_refuses_invalid_native_evidence(
    tmp_path: Path, fault: str, diagnostic: str
) -> None:
    """Native readback cannot certify a foreign or incomplete installed bundle."""
    deployment = _deployment(tmp_path)
    installed = tmp_path / "installed"
    shutil.copytree(deployment.plugin.source_root, installed)
    snapshot = NativeSnapshot(tmp_path / "transport", "a" * 40, "b" * 40)
    record = _Record("example", deployment.source_hash, snapshot, tmp_path / "config.toml")
    detail = _installed_detail(record, "apm-owned", installed)
    assert _observed_root(detail, deployment, record, "apm-owned") == installed
    if fault == "source-pin":
        detail["summary"]["source"]["sha"] = "c" * 40
    elif fault == "mcp-names":
        detail["mcpServers"] = ["undeclared"]
    elif fault == "missing-skills":
        del detail["skills"]
    elif fault == "symlink":
        link = tmp_path / "linked-install"
        link.symlink_to(installed, target_is_directory=True)
        detail["skills"] = [{"path": str(link / "skills/example/SKILL.md")}]
    elif fault == "ambiguous-roots":
        other = tmp_path / "other-install"
        shutil.copytree(installed, other)
        detail["skills"].append({"path": str(other / "skills/example/SKILL.md")})
    elif fault == "source-root":
        detail["skills"] = [
            {"path": str(deployment.plugin.source_root / "skills/example/SKILL.md")}
        ]
    else:
        (installed / "skills/example/SKILL.md").write_text("changed native content")
    with pytest.raises(CodexNativeError, match=diagnostic):
        _observed_root(detail, deployment, record, "apm-owned")


@pytest.mark.parametrize("source_commit", [None, "a" * 40])
def test_pending_refresh_retries_without_replacing_native_disable(
    tmp_path, monkeypatch, source_commit
):
    """A native failure after CAS leaves retryable ownership, not a fresh/adopted entry."""
    deployment = _deployment(tmp_path)
    deployment = replace(deployment, plugin=replace(deployment.plugin, source_commit=source_commit))
    modules = tmp_path / "apm_modules"
    marketplace = marketplace_name(modules, deployment.plugin.dependency_key)
    ledger = tmp_path / ".codex-native/ownership.json"
    values = {"plugins": {"foreign@external": {"enabled": False}}}
    client = Mock(spec=CodexNativeClient)
    client.connect.return_value.__enter__ = Mock(return_value=Mock())
    client.connect.return_value.__exit__ = Mock(return_value=False)
    client.read_config.side_effect = lambda rpc: NativeUserConfig(
        tmp_path / "config.toml",
        "version",
        values,
    )

    def write_config(rpc, edits, version):
        for edit in edits:
            table, key = edit["keyPath"].split(".", 1)
            values.setdefault(table, {})[json.loads(key)] = edit["value"]

    client.write_config.side_effect = write_config
    client.upgrade.side_effect = CodexNativeError("injected native refresh failure")
    monkeypatch.setattr(CodexNativeClient, "for_scope", Mock(return_value=client))
    options = {
        "modules_dir": modules,
        "cwd": tmp_path,
        "scope": InstallScope.USER,
        "retained_keys": {deployment.plugin.dependency_key},
    }
    with pytest.raises(CodexNativeError, match="injected"):
        synchronize_codex_plugins([deployment], **options)
    pending = json.loads(ledger.read_text())["plugins"][deployment.plugin.dependency_key]
    assert pending["pending"] is True
    assert values["plugins"][f"example@{marketplace}"] == {"enabled": False}
    snapshot = pending["snapshot"]
    installed = tmp_path / "native-installed"
    shutil.copytree(Path(snapshot["path"]) / "plugins/example", installed)
    native_market = tmp_path / "native-marketplace"
    manifest = native_market / ".agents/plugins/marketplace.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("{}")
    client.upgrade.side_effect = None
    client.upgrade.return_value = [native_market]
    client.read_plugin.return_value = {
        "summary": {
            "id": f"example@{marketplace}",
            "installed": True,
            "source": {
                "type": "git",
                "url": Path(snapshot["path"]).as_uri(),
                "sha": snapshot["content_commit"],
            },
        },
        "mcpServers": [],
        "skills": [{"path": str(installed / "skills/example/SKILL.md")}],
    }
    if source_commit is not None:
        deployment = replace(deployment, plugin=replace(deployment.plugin, source_commit="b" * 40))
    assert synchronize_codex_plugins([deployment], **options) == (deployment.plugin.dependency_key,)
    settled = json.loads(ledger.read_text())["plugins"][deployment.plugin.dependency_key]
    assert settled["pending"] is False
    assert settled["snapshot"] == snapshot
    assert settled["source_commit"] == deployment.plugin.source_commit
    assert values["plugins"]["foreign@external"] == {"enabled": False}
    assert values["plugins"][f"example@{marketplace}"] == {"enabled": False}
    client.write_config.assert_called_once()
    stable = ledger.read_bytes()
    assert synchronize_codex_plugins([deployment], **options) == ()
    assert ledger.read_bytes() == stable
    if source_commit is not None:
        deployment = replace(deployment, plugin=replace(deployment.plugin, source_commit="c" * 40))
        assert synchronize_codex_plugins([deployment], **options) == ()
        assert (
            json.loads(ledger.read_bytes())["plugins"][deployment.plugin.dependency_key][
                "source_commit"
            ]
            == "c" * 40
        )
        client.write_config.assert_called_once()


@pytest.mark.parametrize("state", ["healthy", "missing", "file", "dangling-link"])
def test_only_an_absent_copy_starts_codex_repair(tmp_path, monkeypatch, state):
    """#7812: validate healthy copies without writes and refuse unsafe cache entries."""
    deployment = _deployment(tmp_path)
    modules = tmp_path / "apm_modules"
    key = deployment.plugin.dependency_key
    marketplace = marketplace_name(modules, key)
    ledger = tmp_path / ".codex-native/ownership.json"
    snapshot = prepare_snapshot(
        deployment.source_plan,
        ledger.parent / "snapshots/owned",
        marketplace,
        deployment.plugin.name,
        expected_hash=deployment.source_hash,
    )
    installed = tmp_path / "installed"
    manifest = tmp_path / "marketplace.json"
    manifest.write_text("{}")
    record = _Record(
        deployment.plugin.name,
        deployment.source_hash,
        snapshot,
        tmp_path / "config.toml",
        marketplace_path=manifest,
        installed_root=installed,
        pending=False,
    )
    _write_records(ledger, {key: record})
    original = ledger.read_bytes()
    client = MagicMock(spec=CodexNativeClient)
    client.read_config.return_value = NativeUserConfig(
        record.config_path,
        "version",
        {
            "marketplaces": {marketplace: registrar._marketplace(snapshot)},
            "plugins": {f"{record.name}@{marketplace}": {"enabled": False}},
        },
    )
    client_type = Mock(spec=CodexNativeClient)
    client_type.for_scope.return_value = client
    monkeypatch.setattr(registrar, "CodexNativeClient", client_type)
    repair = Mock(wraps=registrar.repair_generation)
    monkeypatch.setattr(registrar, "repair_generation", repair)

    def sync():
        return synchronize_codex_plugins(
            [deployment],
            modules_dir=modules,
            cwd=tmp_path,
            scope=InstallScope.USER,
            retained_keys={key},
        )

    if state == "missing":
        client.upgrade.side_effect = CodexNativeError("interrupted refresh")
        with pytest.raises(CodexNativeError, match="interrupted refresh"):
            sync()
        repair.assert_called_once_with(snapshot)
        client.upgrade.assert_called_once()
        pending = json.loads(ledger.read_bytes())["plugins"][key]
        assert pending["pending"] is True
        assert pending["previous"] == record.data()["snapshot"]
        return

    if state == "healthy":
        shutil.copytree(deployment.plugin.source_root, installed)
        client.read_plugin.return_value = _installed_detail(record, marketplace, installed)
        assert sync() == ()
        client.read_plugin.assert_called_once()
    elif state == "file":
        installed.write_text("unrelated file")
        with pytest.raises(OSError, match="not a directory"):
            sync()
        assert installed.read_text() == "unrelated file"
    else:
        installed.symlink_to(tmp_path / "absent", target_is_directory=True)
        with pytest.raises(PathTraversalError, match="refuses symlink"):
            sync()
        assert installed.is_symlink()
    repair.assert_not_called()
    client.write_config.assert_not_called()
    client.upgrade.assert_not_called()
    assert git("-C", str(snapshot.path), "rev-parse", "HEAD") == snapshot.catalog_commit
    assert ledger.read_bytes() == original


@pytest.mark.parametrize("fault", ["same-pin", "missing-provenance", "invalid-pin"])
def test_source_identity_refusal_precedes_native_access(tmp_path, monkeypatch, fault):
    """A disposable cache cannot become a new native baseline at the same immutable pin."""
    deployment = _deployment(tmp_path)
    modules = tmp_path / "apm_modules"
    ledger = tmp_path / ".codex-native/ownership.json"
    config = tmp_path / "config.toml"
    config.write_text("user = 'retained'\n")
    record = _Record(
        deployment.plugin.name,
        deployment.source_hash,
        NativeSnapshot(ledger.parent / "snapshots/owned", "c" * 40, "d" * 40),
        config,
        source_commit=None if fault == "missing-provenance" else "a" * 40,
    )
    _write_records(ledger, {deployment.plugin.dependency_key: record})
    before = ledger.read_bytes(), config.read_bytes()
    (deployment.plugin.source_root / "skills/example/SKILL.md").write_text(
        "changed publisher bytes"
    )
    changed_hash = compute_native_bundle_hash(deployment.plugin.source_root)
    deployment = replace(
        deployment,
        source_hash=changed_hash,
        plugin=replace(
            deployment.plugin,
            source_hash=changed_hash,
            source_commit="invalid" if fault == "invalid-pin" else "a" * 40,
        ),
    )
    factory = Mock(side_effect=AssertionError("native access must not happen"))
    monkeypatch.setattr(CodexNativeClient, "for_scope", factory)
    diagnostic = {
        "same-pin": "package cache differs from its locked content",
        "missing-provenance": "source provenance is missing",
        "invalid-pin": "Invalid original Codex source pin",
    }[fault]
    with pytest.raises(CodexNativeError, match=diagnostic):
        synchronize_codex_plugins(
            [deployment],
            modules_dir=modules,
            cwd=tmp_path,
            scope=InstallScope.USER,
            retained_keys={deployment.plugin.dependency_key},
        )
    factory.assert_not_called()
    assert (ledger.read_bytes(), config.read_bytes()) == before


@pytest.mark.parametrize("pin", [True, 123, "latest"])
def test_ownership_rejects_invalid_source_commit(tmp_path, pin):
    record = _Record(
        "example",
        "sha256:" + "a" * 64,
        NativeSnapshot(tmp_path / "snapshots/owned", "b" * 40, "c" * 40),
        tmp_path / "config.toml",
    ).data()
    record["source_commit"] = pin
    with pytest.raises(CodexNativeError, match="Invalid Codex ownership record"):
        _Record.read(record, tmp_path)


def test_source_identity_records_are_cached_only_for_one_operation(tmp_path, monkeypatch):
    deployment = _deployment(tmp_path)
    modules = tmp_path / "apm_modules"
    reader = Mock(wraps=registrar._read_records)
    monkeypatch.setattr(registrar, "_read_records", reader)
    identity = deployment.plugin.source_identity()
    records = verify_codex_source_identity(modules, **identity)
    assert verify_codex_source_identity(modules, records=records, **identity) == {}
    assert reader.call_count == 1
    ledger = tmp_path / ".codex-native/ownership.json"
    _write_records(
        ledger,
        {
            deployment.plugin.dependency_key: _Record(
                deployment.plugin.name,
                deployment.source_hash,
                NativeSnapshot(ledger.parent / "snapshots/owned", "a" * 40, "b" * 40),
                tmp_path / "config.toml",
            )
        },
    )
    assert deployment.plugin.dependency_key in verify_codex_source_identity(modules, **identity)
    assert reader.call_count == 2


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a" * 40, True),
        ("a" * 64, True),
        ("a" * 7, False),
        ("A" * 40, False),
        ("main", False),
        ("cached", False),
        (None, False),
    ],
)
def test_source_pin_predicate_is_shared_by_ledger_and_identity_checks(
    tmp_path: Path, value: object, expected: bool
) -> None:
    assert is_codex_source_pin(value) is expected
    if isinstance(value, str) and not expected:
        with pytest.raises(CodexNativeError, match="Invalid original Codex source pin"):
            verify_codex_source_identity(
                tmp_path / "modules",
                dependency_key="owner/repo",
                source_hash="sha256:" + "0" * 64,
                source_commit=value,
            )
