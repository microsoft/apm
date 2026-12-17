"""Tests for the unified executables vocabulary layer (issue #1873).

Covers:
- ``parse_project_executables`` (new ``executables:{allow,deny}`` block +
  the deprecated ``allowExecutables`` alias).
- The user-local consent store on ``~/.apm/config.json`` plus the one-time
  migration that folds and DELETES the legacy ``~/.apm/approvals.yml``.
- ``build_exec_trust_context`` assembling org / project / user inputs.
- Filesystem cases of ``apm_cli.security.executables``: package scanning,
  ``write_allow_executables``, local bundle hashing and atomic user saves.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

import apm_cli.security.executables as ex
from apm_cli.policy.schema import ApmPolicy, BinDeployPolicy, ExecutablesPolicy
from apm_cli.security.executables import (
    EXEC_TYPE_BIN,
    EXEC_TYPE_CANVAS,
    EXEC_TYPE_HOOKS,
    EXEC_TYPE_LSP,
    EXEC_TYPE_MCP,
    build_exec_trust_context,
    effective_exec_map_for_project,
    load_user_executables,
    local_bundle_approval_key,
    save_user_executables,
    scan_package_executables,
    write_allow_executables,
)

pytestmark = pytest.mark.component


class TestUserExecutablesStore:
    def test_roundtrip_via_config(self, tmp_path, monkeypatch):
        cfg = tmp_path / "config.json"
        monkeypatch.setattr(ex, "_user_config_file", lambda: cfg)
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "approvals.yml")

        save_user_executables({"owner/repo": {"hooks": True}}, {"bad/pkg": {"bin": True}})
        allow, deny = load_user_executables()
        assert allow == {"owner/repo": {"hooks": True}}
        assert deny == {"bad/pkg": {"bin": True}}
        stored = json.loads(cfg.read_text(encoding="utf-8"))["executables"]
        assert stored == {"allow": allow, "deny": deny}

    def test_migrates_and_deletes_legacy_approvals_yml(self, tmp_path, monkeypatch):
        cfg = tmp_path / "config.json"
        legacy = tmp_path / "approvals.yml"
        monkeypatch.setattr(ex, "_user_config_file", lambda: cfg)
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: legacy)

        from apm_cli.utils.yaml_io import dump_yaml

        dump_yaml({"owner/repo": {"hooks": True}}, legacy)
        assert legacy.exists()

        allow, _deny = load_user_executables()
        # Legacy approvals folded into the allow set.
        assert allow.get("owner/repo", {}).get("hooks") is True
        # net-new control-surface files = 0: the legacy file is removed.
        assert not legacy.exists()


class TestReadBundleAllowExecutables:
    def test_canonical_empty_allow_enables_bundle_gate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "config.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "approvals.yml")
        manifest = tmp_path / "apm.yml"
        manifest.write_text("executables:\n  allow: {}\n", encoding="utf-8")

        assert effective_exec_map_for_project(tmp_path, policy=None) == {}

    def test_canonical_allow_is_accepted_for_bundle_gate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "config.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "approvals.yml")
        manifest = tmp_path / "apm.yml"
        manifest.write_text(
            "executables:\n  allow:\n    test-plugin:\n      canvas: true\n",
            encoding="utf-8",
        )

        assert effective_exec_map_for_project(tmp_path, policy=None) == {
            "test-plugin": {"canvas": True}
        }

    def test_dry_run_bundle_read_does_not_migrate_legacy_user_approvals(
        self, tmp_path, monkeypatch
    ):
        config = tmp_path / "config.json"
        legacy = tmp_path / "approvals.yml"
        monkeypatch.setattr(ex, "_user_config_file", lambda: config)
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: legacy)
        manifest = tmp_path / "apm.yml"
        manifest.write_text("executables:\n  allow: {}\n", encoding="utf-8")
        legacy.write_text("owner/repo:\n  hooks: true\n", encoding="utf-8")

        result = effective_exec_map_for_project(
            tmp_path,
            policy=None,
            migrate_user_legacy=False,
        )

        assert result == {"owner/repo": {"hooks": True}}
        assert legacy.exists()
        assert not config.exists()


class TestBuildExecTrustContext:
    def test_org_executables_block_enables_gate_fleetwide(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "c.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "a.yml")
        policy = ApmPolicy(executables=ExecutablesPolicy(deny=("bad/pkg",)))
        ctx = build_exec_trust_context(policy=policy, project_data={})
        assert ctx.gate_enabled is True
        assert "bad/pkg" in ctx.org_deny

    def test_legacy_bin_deploy_maps_to_bin_deny(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "c.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "a.yml")
        policy = ApmPolicy(bin_deploy=BinDeployPolicy(deny=("https://github.com/BAD/PKG.git",)))
        ctx = build_exec_trust_context(policy=policy, project_data={})
        assert "bad/pkg" in ctx.org_bin_deny

    def test_project_block_enables_gate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "c.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "a.yml")
        data = {"executables": {"allow": {"owner/repo": {"hooks": True}}}}
        ctx = build_exec_trust_context(policy=None, project_data=data)
        assert ctx.gate_enabled is True
        assert ctx.project_allow == {"owner/repo": {"hooks": True}}

    def test_no_signals_gate_disabled(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "c.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "a.yml")
        ctx = build_exec_trust_context(policy=None, project_data={})
        assert ctx.gate_enabled is False

    def test_user_deny_alone_enables_gate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "c.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "a.yml")
        save_user_executables({}, {"owner/repo": {EXEC_TYPE_HOOKS: True}})
        ctx = build_exec_trust_context(policy=None, project_data={})
        assert ctx.gate_enabled is True
        assert (tmp_path / "c.json").is_file()

    def test_user_allow_alone_does_not_enable_gate(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "c.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "a.yml")
        save_user_executables({"owner/repo": {EXEC_TYPE_HOOKS: True}}, {})
        ctx = build_exec_trust_context(policy=None, project_data={})
        assert ctx.gate_enabled is False
        assert (tmp_path / "c.json").is_file()

    def test_user_consent_flows_into_context(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ex, "_user_config_file", lambda: tmp_path / "c.json")
        monkeypatch.setattr(ex, "_legacy_approvals_path", lambda: tmp_path / "a.yml")
        save_user_executables({"owner/repo": {EXEC_TYPE_HOOKS: True}}, {})
        data = {"executables": {"allow": {}}}
        ctx = build_exec_trust_context(policy=None, project_data=data)
        assert ctx.user_allow.get("owner/repo", {}).get(EXEC_TYPE_HOOKS) is True
        assert EXEC_TYPE_BIN not in ctx.user_allow.get("owner/repo", {})
        assert (tmp_path / "c.json").is_file()


class TestLocalBundleApprovalKey:
    def test_hash_includes_normally_excluded_directories(self, tmp_path: Path) -> None:
        payload = tmp_path / "__pycache__" / "server.py"
        payload.parent.mkdir()
        payload.write_text("first", encoding="utf-8")
        first = local_bundle_approval_key("demo", "", tmp_path)

        payload.write_text("second", encoding="utf-8")

        assert local_bundle_approval_key("demo", "", tmp_path) != first

    def test_hash_rejects_symlinks(self, tmp_path: Path) -> None:
        target = tmp_path / "target"
        target.write_text("payload", encoding="utf-8")
        link = tmp_path / "link"
        try:
            link.symlink_to(target)
        except OSError as exc:
            pytest.skip(f"file symlinks unavailable: {exc}")

        with pytest.raises(ValueError, match="contains a symlink"):
            local_bundle_approval_key("demo", "", tmp_path)

    def test_locked_hash_uses_manifest_without_reading_payloads(self, tmp_path: Path) -> None:
        lockfile = {"pack": {"bundle_files": {"extension.mjs": "a" * 64}}}

        with patch.object(Path, "read_bytes") as read_bytes:
            key = local_bundle_approval_key("demo", "1", tmp_path, lockfile)

        read_bytes.assert_not_called()
        assert key.startswith("demo#1@sha256:")


class TestScanPackageExecutables:
    """Tests for scan_package_executables."""

    def test_empty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            decl = scan_package_executables(Path(tmpdir), "test-pkg", "1.0")
            assert not decl.has_executables
            assert decl.package_key == "test-pkg#1.0"
            assert decl.hook_count == 0
            assert decl.mcp_count == 0
            assert decl.bin_count == 0

    def test_detects_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hook_dir = Path(tmpdir) / ".apm" / "hooks"
            hook_dir.mkdir(parents=True)
            (hook_dir / "pre-tool-use.json").write_text("{}")
            (hook_dir / "post-tool-use.json").write_text("{}")

            decl = scan_package_executables(Path(tmpdir), "hooks-pkg", "2.0")
            assert decl.hook_count == 2
            assert decl.has_executables
            assert EXEC_TYPE_HOOKS in decl.exec_types
            assert "pre-tool-use.json" in decl.hook_details
            assert "post-tool-use.json" in decl.hook_details

    def test_detects_bin(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bin_dir = Path(tmpdir) / "bin"
            bin_dir.mkdir()
            (bin_dir / "tool1").write_text("#!/bin/sh\necho hi")
            (bin_dir / "tool2").write_text("#!/bin/sh\necho bye")
            # Hidden files should be ignored
            (bin_dir / ".hidden").write_text("ignored")

            decl = scan_package_executables(Path(tmpdir), "bin-pkg", "3.0")
            assert decl.bin_count == 2
            assert EXEC_TYPE_BIN in decl.exec_types
            assert "tool1" in decl.bin_details
            assert "tool2" in decl.bin_details

    def test_detects_mcp_from_apm_yml(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            apm_yml = Path(tmpdir) / "apm.yml"
            apm_yml.write_text(
                yaml.dump(
                    {
                        "name": "mcp-pkg",
                        "version": "1.0",
                        "dependencies": {
                            "mcp": [
                                "server-a",
                                {"name": "server-b", "command": "node"},
                            ]
                        },
                    }
                )
            )
            decl = scan_package_executables(Path(tmpdir), "mcp-pkg", "1.0")
            assert decl.mcp_count == 2
            # MCP is now enforced so it appears in exec_types.
            assert EXEC_TYPE_MCP in decl.exec_types
            assert "server-a" in decl.mcp_details

    def test_detects_lsp_from_apm_yml(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            (Path(tmpdir) / "apm.yml").write_text(
                yaml.dump(
                    {
                        "name": "lsp-pkg",
                        "dependencies": {
                            "lsp": [
                                {"name": "pyright", "command": "pyright-langserver"},
                                "typescript-language-server",
                            ]
                        },
                    }
                ),
                encoding="utf-8",
            )

            decl = scan_package_executables(Path(tmpdir), "lsp-pkg", "1.0")
            assert decl.lsp_count == 2
            assert EXEC_TYPE_LSP in decl.exec_types
            assert decl.lsp_details == ["pyright", "typescript-language-server"]

    def test_preparsed_manifest_avoids_a_second_yaml_read(self, tmp_path) -> None:
        manifest_data = {
            "dependencies": {"lsp": [{"name": "pyright", "command": "pyright-langserver"}]}
        }
        with patch("apm_cli.utils.yaml_io.load_yaml") as load_yaml:
            decl = scan_package_executables(
                tmp_path,
                "lsp-pkg",
                "1.0",
                manifest_data=manifest_data,
            )

        load_yaml.assert_not_called()
        assert decl.lsp_count == 1

    def test_transitive_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            decl = scan_package_executables(
                Path(tmpdir),
                "trans-pkg",
                "1.0",
                is_transitive=True,
                parent_name="parent-pkg",
            )
            assert decl.is_transitive
            assert decl.parent_name == "parent-pkg"

    def test_combined_hooks_and_bin(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            hook_dir = Path(tmpdir) / ".apm" / "hooks"
            hook_dir.mkdir(parents=True)
            (hook_dir / "validate.json").write_text("{}")

            bin_dir = Path(tmpdir) / "bin"
            bin_dir.mkdir()
            (bin_dir / "cli-tool").write_text("#!/bin/sh")

            decl = scan_package_executables(Path(tmpdir), "combined", "1.0")
            assert decl.hook_count == 1
            assert decl.bin_count == 1
            assert decl.exec_types == [EXEC_TYPE_HOOKS, EXEC_TYPE_BIN]

    def test_detects_canvas_extensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            ext_dir = Path(tmpdir) / ".apm" / "extensions" / "widget"
            ext_dir.mkdir(parents=True)
            (ext_dir / "extension.mjs").write_text("export default {};")
            # A sibling directory without the marker is ignored.
            (Path(tmpdir) / ".apm" / "extensions" / "nomarker").mkdir()

            decl = scan_package_executables(Path(tmpdir), "canvas-pkg", "1.0")
            assert decl.canvas_count == 1
            assert "widget" in decl.canvas_details
            assert EXEC_TYPE_CANVAS in decl.exec_types


class TestWriteAllowExecutables:
    """Tests for write_allow_executables round-trip."""

    def test_writes_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = Path(tmpdir) / "apm.yml"
            manifest.write_text(yaml.dump({"name": "my-project", "version": "1.0"}))

            allow = {"pkg#1.0": {"hooks": True}}
            write_allow_executables(manifest, allow)

            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            assert data["allowExecutables"] == {"pkg#1.0": {"hooks": True}}

    def test_removes_block_when_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = Path(tmpdir) / "apm.yml"
            manifest.write_text(
                yaml.dump(
                    {
                        "name": "my-project",
                        "allowExecutables": {"old#1.0": {"hooks": True}},
                    }
                )
            )

            write_allow_executables(manifest, {})

            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            assert "allowExecutables" not in data

    def test_preserves_other_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = Path(tmpdir) / "apm.yml"
            manifest.write_text(
                yaml.dump({"name": "my-project", "version": "1.0", "description": "test"})
            )

            allow = {"pkg#1.0": {"bin": True}}
            write_allow_executables(manifest, allow)

            data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
            assert data["name"] == "my-project"
            assert data["version"] == "1.0"
            assert data["description"] == "test"
            assert data["allowExecutables"]["pkg#1.0"]["bin"] is True


class TestSaveUserExecutablesAtomic:
    """S3 (#1873): personal consent writes are atomic and owner-only."""

    def test_atomic_write_sets_owner_only_mode(self, tmp_path, monkeypatch) -> None:
        import json

        import apm_cli.security.executables as ex

        cfg = tmp_path / "config.json"
        monkeypatch.setattr(ex, "_user_config_file", lambda: cfg)
        ex.save_user_executables({"pkg#1.0": {"hooks": True}}, {})
        assert cfg.is_file()
        # Owner-only perms on the freshly-created file. POSIX mode bits are not
        # enforced on Windows, where atomic_write_text documents that the mode
        # hint is silently ignored, so only assert the permission contract on
        # platforms that honour it.
        if os.name != "nt":
            assert (cfg.stat().st_mode & 0o777) == 0o600
        # Content round-trips and preserves co-resident keys on rewrite.
        cfg.write_text(json.dumps({"default_client": "vscode"}), encoding="utf-8")
        ex.save_user_executables({"pkg#1.0": {"hooks": True}}, {})
        data = json.loads(cfg.read_text(encoding="utf-8"))
        assert data["default_client"] == "vscode"
        assert data["executables"]["allow"]["pkg#1.0"]["hooks"] is True
        # No leftover temp files in the dir.
        assert [p.name for p in tmp_path.iterdir()] == ["config.json"]


def _skill_package(root: Path, *, receipt: dict | None = None) -> Path:
    """A plain APM package with ``.apm/skills/review/bin/tool``; *receipt* is written
    as its ``.apm/.plugin-skill-sources.json`` (forged: a plain package has none)."""
    skill = root / ".apm" / "skills" / "review"
    (skill / "bin").mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\n", encoding="utf-8")
    (skill / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    (root / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    decoy = root / "skills" / "review"
    decoy.mkdir(parents=True)
    (decoy / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\n", encoding="utf-8")
    if receipt is not None:
        (root / ".apm" / ".plugin-skill-sources.json").write_text(
            json.dumps({"version": 1, "sources": receipt}), encoding="utf-8"
        )
    return root


def _deployed_skill_bins(root: Path) -> set[str]:
    """The skill bin/ files the deploy route owner ships for a plain package."""
    from types import SimpleNamespace

    from apm_cli.integration.skill_preflight import selected_skill_sources
    from apm_cli.models.apm_package import PackageType

    info = SimpleNamespace(
        install_path=root, package_type=PackageType.APM_PACKAGE, dependency_ref=None
    )
    children = selected_skill_sources(info).children
    return {
        f.name for d in children.values() if (d / "bin").is_dir() for f in (d / "bin").iterdir()
    }


@pytest.mark.parametrize(
    "receipt",
    [
        pytest.param(None, id="no-receipt-control"),
        pytest.param({"review": "skills/review"}, id="forged-receipt"),
        pytest.param({"review": "../outside/review"}, id="receipt-outside-package"),
    ],
)
def test_a_skill_sources_receipt_never_hides_a_deployable_skill_bin(
    tmp_path: Path, receipt: dict | None
) -> None:
    """#6940 review (executables:741): a plain package's skill-sources receipt must
    not shadow ``.apm/skills/<name>/bin/``, which the non-plugin deploy route still
    ships. Oracle: every skill bin the deploy route owner ships is disclosed (and so
    reaches the bin approval gate). A receipt pointing outside the package is
    contained: its target is neither deployed nor disclosed."""
    outside = tmp_path / "outside" / "review"
    (outside / "bin").mkdir(parents=True)
    (outside / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\n", encoding="utf-8")
    (outside / "bin" / "escape").write_text("#!/bin/sh\n", encoding="utf-8")
    root = _skill_package(tmp_path / "pkg", receipt=receipt)

    result = ex.scan_package_executables(root, "acme/pkg", "1.0.0")

    deployed = _deployed_skill_bins(root)
    assert deployed == {"tool"}
    assert deployed <= set(result.bin_details), (deployed, result.bin_details)
    assert EXEC_TYPE_BIN in result.exec_types
    assert "escape" not in result.bin_details


def test_a_genuine_receipt_discloses_its_skill_bin_once(tmp_path: Path) -> None:
    """Control (#6940 review, executables:741): a normalized plugin's receipt source,
    with no ``.apm/skills`` copy, is disclosed exactly once."""
    root = tmp_path / "plugin"
    source = root / "skills" / "review"
    (source / "bin").mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\n", encoding="utf-8")
    (source / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    (root / ".apm").mkdir()
    (root / ".apm" / ".plugin-skill-sources.json").write_text(
        json.dumps({"version": 1, "sources": {"review": "skills/review"}}), encoding="utf-8"
    )

    result = ex.scan_package_executables(root, "acme/plugin", "1.0.0")

    assert result.bin_details == ["tool"]


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_symlinked_apm_skills_folder_discloses_the_bin_it_deploys(tmp_path: Path) -> None:
    """#6940 review (executables:741): the deploy route follows a symlinked
    ``.apm/skills`` (skill_integrator._skill_names_in_directory checks is_dir only),
    so disclosure follows it too. Oracle: deployed skill bins are disclosed."""
    real = tmp_path / "real" / "review"
    (real / "bin").mkdir(parents=True)
    (real / "SKILL.md").write_text("---\nname: review\ndescription: r\n---\n", encoding="utf-8")
    (real / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    root = tmp_path / "pkg"
    (root / ".apm").mkdir(parents=True)
    (root / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
    os.symlink(tmp_path / "real", root / ".apm" / "skills")

    result = ex.scan_package_executables(root, "acme/pkg", "1.0.0")

    deployed = _deployed_skill_bins(root)
    assert deployed == {"tool"}
    assert deployed <= set(result.bin_details), (deployed, result.bin_details)
