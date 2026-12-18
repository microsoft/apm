"""LSP/MCP readers share verified package-image selection."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.deps.patch_evidence import LockedPatchEvidence, PreparedPatchEvidence
from apm_cli.install.context import InstallContext
from apm_cli.install.errors import FrozenInstallError
from apm_cli.install.lsp.integration import _graph_declares_trusted_lsp
from apm_cli.install.service import InstallService
from apm_cli.integration.lsp_integrator import LSPIntegrator
from apm_cli.integration.mcp_config_view import CurrentMcpConfigView
from apm_cli.integration.service_sources import EffectiveServiceSource, ServiceSourceError
from apm_cli.models.apm_package import APMPackage
from apm_cli.security.executables import build_exec_trust_context
from apm_cli.security.trust import McpAdmission
from apm_cli.utils.content_hash import compute_native_bundle_hash, compute_package_hash

pytestmark = pytest.mark.component("integration")

_KEY = "owner/provider"


def _manifest(root: Path, name: str, server: str) -> None:
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": name,
                "version": "1.0.0",
                "dependencies": {
                    "mcp": [server],
                    "lsp": [
                        {
                            "name": server,
                            "command": "language-server",
                            "extensionToLanguage": {".py": "python"},
                        }
                    ],
                },
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def source_setup(tmp_path: Path) -> tuple[APMPackage, LockFile, Path, EffectiveServiceSource]:
    """Distinct synthetic declarations expose upstream path fallbacks in the readers."""
    root = APMPackage(name="consumer", version="1.0.0", package_path=tmp_path)
    modules = tmp_path / "apm_modules"
    upstream = modules / _KEY
    effective = tmp_path / "prepared"
    _manifest(upstream, "provider", "upstream-tools")
    _manifest(effective, "provider", "effective-tools")
    digest = compute_package_hash(upstream)
    record = LockedPatchEvidence(
        _KEY, "patches/provider.patch", "sha256:" + "a" * 64, compute_native_bundle_hash(effective)
    )
    source = EffectiveServiceSource(effective, PreparedPatchEvidence(record, digest))
    lock = LockFile()
    lock.add_dependency(LockedDependency(_KEY, name="provider", content_hash=digest, patch=record))
    return root, lock, modules, source


def test_mcp_and_lsp_read_effective_source(
    tmp_path: Path, source_setup: tuple[APMPackage, LockFile, Path, EffectiveServiceSource]
) -> None:
    root, lock, modules, source = source_setup
    view = CurrentMcpConfigView.derive(
        root, lock, modules, admission=McpAdmission(None), effective_sources={_KEY: source}
    )
    assert set(view.configs) == {"effective-tools"}
    assert view.brought_in_by == {"effective-tools": _KEY}
    assert view.provenance == {"effective-tools": _KEY}
    lock_path = tmp_path / "apm.lock.yaml"
    lock_path.write_bytes(lock.to_yaml().encode())
    lsp = LSPIntegrator.collect_transitive(modules, lock_path, effective_sources={_KEY: source})
    assert [(item.name, item.resolved_by) for item in lsp] == [("effective-tools", _KEY)]
    with pytest.raises(ServiceSourceError, match="Verified patched service source is unavailable"):
        LSPIntegrator.collect_transitive(modules, lock_path)


def test_lsp_preflight_checks_trust_against_effective_path(
    tmp_path: Path,
    source_setup: tuple[APMPackage, LockFile, Path, EffectiveServiceSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apm_cli.install import exec_gate, template

    root, lock, modules, source = source_setup
    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path, apm_package=root)
    ctx.existing_lockfile = lock
    ctx.apm_modules_dir = modules
    ctx.deps_to_install = [lock.dependencies[_KEY].to_dependency_ref()]
    monkeypatch.setattr(template, "effective_allow_map", lambda ctx: {})

    def no_approval(key: str, info: object, allow_map: object) -> tuple[bool, ...]:
        assert key == _KEY
        assert info.install_path == source.path
        return (False,) * 5

    monkeypatch.setattr(exec_gate, "check_executable_approval", no_approval)
    assert not _graph_declares_trusted_lsp(ctx, {_KEY: source})


def test_frozen_defers_then_compares_effective_mcp(
    source_setup: tuple[APMPackage, LockFile, Path, EffectiveServiceSource],
) -> None:
    root, lock, modules, source = source_setup
    sources = {_KEY: source}
    admission = McpAdmission(None)
    view = CurrentMcpConfigView.derive(
        root, lock, modules, admission=admission, effective_sources=sources
    )
    lock.mcp_servers = list(view.configs)
    lock.mcp_configs = view.configs
    lock.mcp_config_provenance = {"effective-tools": "provider"}
    assert not InstallService._frozen_mcp_reasons(
        root, lock, modules, admission=admission, logger=None, allow_pending=True
    )
    InstallService.enforce_hydrated_mcp(
        root, lock, modules, admission=admission, logger=None, effective_sources=sources
    )
    with pytest.raises(FrozenInstallError, match="restored MCP declarations differ"):
        InstallService.enforce_hydrated_mcp(root, lock, modules, admission=admission, logger=None)


def test_effective_manifest_fails_closed_if_image_changes(
    source_setup: tuple[APMPackage, LockFile, Path, EffectiveServiceSource],
) -> None:
    root, lock, modules, source = source_setup
    (source.path / "apm.yml").write_text("name: changed", encoding="utf-8")
    view = CurrentMcpConfigView.derive(
        root, lock, modules, admission=McpAdmission(None), effective_sources={_KEY: source}
    )
    assert not view.configs
    assert "image fingerprint differs" in view.problems[0].message


def test_effective_self_defined_mcp_still_requires_consent(tmp_path: Path) -> None:
    root = APMPackage(name="consumer", version="1.0.0", package_path=tmp_path)
    effective = tmp_path / "effective"
    effective.mkdir()
    (effective / "apm.yml").write_text(
        "name: provider\nversion: 1.0.0\ndependencies:\n  mcp:\n"
        "    - {name: private, registry: false, transport: stdio, command: test-command}\n",
        encoding="utf-8",
    )
    digest = "sha256:" + "b" * 64
    evidence = LockedPatchEvidence(
        _KEY, "patches/provider.patch", digest, compute_native_bundle_hash(effective)
    )
    lock = LockFile()
    lock.add_dependency(LockedDependency(_KEY, content_hash=digest, patch=evidence))
    source = EffectiveServiceSource(effective, PreparedPatchEvidence(evidence, digest))
    trust = build_exec_trust_context(
        policy=None, project_data={"executables": {"allow": {}}}, include_user=False
    )
    view = CurrentMcpConfigView.derive(
        root,
        lock,
        tmp_path / "apm_modules",
        admission=McpAdmission(trust),
        effective_sources={_KEY: source},
    )
    assert "private" not in view.configs
    assert view.omissions["private"]["reason"] == "unapproved-executables"


def test_merged_mcp_policy_denies_effective_declaration(
    tmp_path: Path,
    source_setup: tuple[APMPackage, LockFile, Path, EffectiveServiceSource],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from apm_cli.install import commit_gate, template
    from apm_cli.install.errors import PolicyViolationError
    from apm_cli.policy import install_preflight
    from apm_cli.policy.discovery import PolicyFetchResult
    from apm_cli.policy.parser import load_policy

    root, lock, modules, source = source_setup
    ctx = InstallContext(project_root=tmp_path, apm_dir=tmp_path, apm_package=root)
    ctx.logger = Mock()
    ctx.apm_modules_dir = modules
    ctx.update_plan_complete_dep_keys = {_KEY}
    policy, _ = load_policy("enforcement: block\nmcp: {deny: [effective-tools]}\n")
    fetch = PolicyFetchResult(policy=policy, source="org:test", outcome="found", cached=False)
    monkeypatch.setattr(template, "effective_allow_map", lambda ctx: {})
    monkeypatch.setattr(
        install_preflight, "discover_policy_with_chain", lambda *args, **kwargs: fetch
    )
    with pytest.raises(PolicyViolationError) as blocked:
        commit_gate._check_merged_mcp_policy(ctx, lock, effective_sources={_KEY: source})
    assert any(
        any(subject.ref == "effective-tools" for subject in check.subjects)
        for check in blocked.value.audit_result.checks
    )


def test_mcp_preparation_refuses_missing_effective_source(
    tmp_path: Path, source_setup: tuple[APMPackage, LockFile, Path, EffectiveServiceSource]
) -> None:
    from apm_cli.core.null_logger import NullCommandLogger
    from apm_cli.install.mcp.integration import prepare_mcp_integration

    root, lock, modules, _ = source_setup
    with pytest.raises(ServiceSourceError, match="Verified patched service source is unavailable"):
        prepare_mcp_integration(
            apm_package=root,
            mcp_deps=[],
            apm_modules_path=modules,
            lock_path=tmp_path / "apm.lock.yaml",
            should_install=True,
            trust_transitive_mcp=False,
            logger=NullCommandLogger(),
            user_scope=False,
            no_policy=True,
            prospective_lock=lock,
        )


def test_service_synchronization_reuses_verified_persistent_image(source_setup):
    from apm_cli.install.service_integration import _persistent_package_service_sources

    _, lock, modules, source = source_setup
    with pytest.raises(ServiceSourceError):
        _persistent_package_service_sources({_KEY: source}, modules, publish=False)
    assert not (modules / ".apm-patch-services").exists()

    persisted = _persistent_package_service_sources({_KEY: source}, modules, publish=True)[_KEY]
    assert persisted.path.is_relative_to(modules)
    assert persisted.path != source.path
    record = lock.dependencies[_KEY]
    assert persisted.manifest(_KEY, record).read_bytes() == (source.path / "apm.yml").read_bytes()
    assert (
        _persistent_package_service_sources({_KEY: source}, modules, publish=False)[_KEY]
        == persisted
    )

    (persisted.path / "apm.yml").write_text("name: modified", encoding="utf-8")
    for frozen in (False, True):
        with pytest.raises(ServiceSourceError, match="fingerprint differs"):
            _persistent_package_service_sources({_KEY: source}, modules, publish=not frozen)
    assert compute_package_hash(modules / _KEY) == record.content_hash


def test_service_renderers_bind_relative_runtime_paths_to_persistent_image(source_setup, tmp_path):
    from dataclasses import replace

    root, lock, modules, source = source_setup
    manifest = source.path / "apm.yml"
    data = yaml.safe_load(manifest.read_bytes())
    data["dependencies"]["mcp"] = [
        {
            "name": "runner",
            "registry": False,
            "transport": "stdio",
            "command": "./runner",
            "args": ["./work/input.txt"],
            "cwd": "./work",
        }
    ]
    data["dependencies"]["lsp"][0]["command"] = "./runner"
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    (source.path / "runner").write_bytes(b"fixture")
    work = source.path / "work"
    work.mkdir()
    (work / "input.txt").write_bytes(b"input")
    record = replace(source.evidence.record, image_hash=compute_native_bundle_hash(source.path))
    source = EffectiveServiceSource(source.path, replace(source.evidence, record=record))
    lock.dependencies[_KEY].patch = record
    lock_path = tmp_path / "apm.lock.yaml"
    lock.write(lock_path)
    with pytest.raises(ServiceSourceError, match="package-relative runtime path"):
        source.runtime_path("./runner", modules)

    persisted = source.persistent(modules, publish=True)
    sources = {_KEY: persisted}
    (lsp,) = LSPIntegrator.collect_transitive(modules, lock_path, effective_sources=sources)
    assert lsp.resolved_by == _KEY
    assert Path(lsp.command) == persisted.path / "runner"
    view = CurrentMcpConfigView.derive(
        root, lock, modules, admission=McpAdmission(None), effective_sources=sources
    )
    assert view.provenance["runner"] == _KEY
    rendered = view.configs["runner"]
    assert Path(rendered["command"]) == persisted.path / "runner"
    assert [Path(arg) for arg in rendered["args"]] == [persisted.path / "work/input.txt"]
    assert Path(rendered["cwd"]) == persisted.path / "work"
    for path in ("./../runner", "./missing"):
        with pytest.raises(ServiceSourceError, match="package-relative runtime path"):
            persisted.runtime_path(path, modules)
    (persisted.path / "runner").write_bytes(b"changed")
    with pytest.raises(ServiceSourceError):
        LSPIntegrator.collect_transitive(modules, lock_path, effective_sources=sources)
