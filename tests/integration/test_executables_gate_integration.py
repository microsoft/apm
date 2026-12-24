"""Integration tests for the executable approval gate.

Exercises real filesystem scanning, approval checking, manifest
read/write, the exec_gate pipeline helper, and the approve/deny CLI
commands -- raising integration coverage for security/executables.py,
install/exec_gate.py, and commands/approve.py.
"""

from __future__ import annotations

import os
import sys
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.install.exec_gate import (
    check_executable_approval,
    log_bin_status,
    resolve_package_key,
)
from apm_cli.install.phases.integrate import _run_executable_approval_prompt
from apm_cli.install.phases.lockfile import LockfileBuilder
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.security.executables import (
    ALL_EXEC_TYPES,
    ENFORCED_EXEC_TYPES,
    EXEC_TYPE_BIN,
    EXEC_TYPE_CANVAS,
    EXEC_TYPE_HOOKS,
    EXEC_TYPE_LSP,
    EXEC_TYPE_MCP,
    ExecutableDeclaration,
    build_approval_key,
    is_any_type_approved,
    is_package_approved,
    parse_allow_executables,
    scan_package_executables,
    write_allow_executables,
)
from tests.utils.ci_markers import NON_INTERACTIVE_ENV

# -------------------------------------------------------------------
# scan_package_executables -- real filesystem
# -------------------------------------------------------------------


class TestScanPackageExecutablesIntegration:
    """Integration: scan a package directory with real files."""

    def test_scan_hooks_in_apm_hooks_dir(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "pre-install.json").write_text("{}")
        (hooks_dir / "post-install.json").write_text("{}")
        # Non-JSON files should be ignored
        (hooks_dir / "README.md").write_text("docs")

        decl = scan_package_executables(tmp_path, "test-pkg", "1.0.0")

        assert decl.hook_count == 2
        assert decl.bin_count == 0
        assert decl.has_executables is True
        assert EXEC_TYPE_HOOKS in decl.exec_types
        assert EXEC_TYPE_BIN not in decl.exec_types
        assert "pre-install.json" in decl.hook_details
        assert "post-install.json" in decl.hook_details

    def test_scan_hooks_in_toplevel_hooks_dir(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / "hooks"
        hooks_dir.mkdir()
        (hooks_dir / "startup.json").write_text("{}")

        decl = scan_package_executables(tmp_path, "my-pkg", "2.0")

        assert decl.hook_count == 1
        assert decl.hook_details == ["startup.json"]

    def test_scan_bin_top_level(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "my-tool").write_text("#!/bin/sh")
        (bin_dir / "helper").write_text("#!/bin/sh")
        # Hidden files ignored
        (bin_dir / ".hidden").write_text("skip")

        decl = scan_package_executables(tmp_path, "bin-pkg", "0.5")

        assert decl.bin_count == 2
        assert decl.has_executables is True
        assert EXEC_TYPE_BIN in decl.exec_types
        assert "my-tool" in decl.bin_details
        assert "helper" in decl.bin_details

    def test_scan_bin_in_skill_subdirs(self, tmp_path: Path) -> None:
        skill_bin = tmp_path / ".apm" / "skills" / "my-skill" / "bin"
        skill_bin.mkdir(parents=True)
        (skill_bin / "tool-a").write_text("exec")

        decl = scan_package_executables(tmp_path, "skill-pkg", "1.0")

        assert decl.bin_count == 1
        assert "tool-a" in decl.bin_details

    def test_scan_combined_hooks_and_bin(self, tmp_path: Path) -> None:
        (tmp_path / "hooks").mkdir()
        (tmp_path / "hooks" / "on-start.json").write_text("{}")
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "cli-tool").write_text("exec")

        decl = scan_package_executables(
            tmp_path, "combo", "3.0", is_transitive=True, parent_name="parent-pkg"
        )

        assert decl.hook_count == 1
        assert decl.bin_count == 1
        assert decl.has_executables is True
        assert decl.is_transitive is True
        assert decl.parent_name == "parent-pkg"
        assert set(decl.exec_types) == {EXEC_TYPE_HOOKS, EXEC_TYPE_BIN}

    def test_scan_empty_package(self, tmp_path: Path) -> None:
        decl = scan_package_executables(tmp_path, "empty", "0.1")

        assert decl.hook_count == 0
        assert decl.bin_count == 0
        assert decl.mcp_count == 0
        assert decl.has_executables is False
        assert decl.exec_types == []

    def test_scan_mcp_from_apm_yml(self, tmp_path: Path) -> None:
        apm_yml = tmp_path / "apm.yml"
        apm_yml.write_text(
            "name: mcp-pkg\ndependencies:\n  mcp:\n    - name: server-a\n    - server-b\n"
        )

        decl = scan_package_executables(tmp_path, "mcp-pkg", "1.0")

        assert decl.mcp_count == 2
        # MCP is an enforced exec type (#1865 expanded the gate to MCP+canvas).
        assert decl.has_executables is True
        assert EXEC_TYPE_MCP in decl.exec_types

    def test_scan_package_key_format(self, tmp_path: Path) -> None:
        decl = scan_package_executables(tmp_path, "owner/repo", "v2.1.0")
        assert decl.package_key == "owner/repo#v2.1.0"

    def test_scan_package_key_no_version(self, tmp_path: Path) -> None:
        decl = scan_package_executables(tmp_path, "local-pkg", "")
        assert decl.package_key == "local-pkg"

    def test_symlinks_excluded_from_hooks(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        real = hooks_dir / "real.json"
        real.write_text("{}")
        link = hooks_dir / "link.json"
        link.symlink_to(real)

        decl = scan_package_executables(tmp_path, "pkg", "1.0")
        # Only the real file is counted
        assert decl.hook_count == 1
        assert decl.hook_details == ["real.json"]


class TestLockfileExecStatusIntegration:
    """Integration: install-phase trust state is serialized into the lockfile."""

    def test_attach_exec_status_serializes_to_lockfile_yaml(self) -> None:
        lockfile = LockFile()
        lockfile.add_dependency(LockedDependency(repo_url="owner/repo"))
        ctx = SimpleNamespace(package_exec_status={"owner/repo": "gated_pending_approval"})

        LockfileBuilder(ctx)._attach_exec_status(lockfile)

        assert lockfile.dependencies["owner/repo"].exec_status == "gated_pending_approval"
        assert "exec_status: gated_pending_approval" in lockfile.to_yaml()

    @pytest.mark.parametrize("lockfile_only", [True, False])
    def test_lock_only_carries_recorded_exec_status_forward(self, lockfile_only: bool) -> None:
        """``apm lock`` runs no gate, so recorded trust state survives (#4213)."""
        existing = LockFile()
        existing.add_dependency(
            LockedDependency(
                repo_url="owner/repo",
                exec_status="gated_pending_approval",
                exec_allowed_types=("mcp",),
            )
        )
        lockfile = LockFile()
        lockfile.add_dependency(LockedDependency(repo_url="owner/repo"))
        ctx = SimpleNamespace(
            package_exec_status={}, existing_lockfile=existing, lockfile_only=lockfile_only
        )

        LockfileBuilder(ctx)._attach_exec_status(lockfile)

        dep = lockfile.dependencies["owner/repo"]
        expected = ("gated_pending_approval", ("mcp",)) if lockfile_only else (None, ())
        assert (dep.exec_status, dep.exec_allowed_types) == expected


class TestNonInteractiveExecutablePromptIntegration:
    """Integration: CI installs park executables instead of aborting."""

    def test_noninteractive_blocked_executables_warn_without_exit(self, monkeypatch) -> None:
        decl = ExecutableDeclaration(
            package_key="owner/repo#1.0", package_name="owner/repo", hook_count=1
        )
        logger = MagicMock()
        ctx = SimpleNamespace(blocked_executables=[decl], logger=logger, frozen=False)

        monkeypatch.setenv("APM_NON_INTERACTIVE", "1")

        _run_executable_approval_prompt(ctx)

        logger.warning.assert_called_once()
        logger.info.assert_called_once()
        remedy = logger.info.call_args.args[0]
        assert "apm policy explain owner/repo" in remedy
        # The bulk one-liner appears only with an org recommend set (#3994).
        assert "apm approve --recommended" not in remedy

        logger.reset_mock()
        policy = SimpleNamespace(executables=SimpleNamespace(recommend=("owner/repo",)))
        ctx.policy_fetch = SimpleNamespace(policy=policy)
        _run_executable_approval_prompt(ctx)
        assert "apm approve --recommended" in logger.info.call_args.args[0]

    def test_interactive_decline_surfaces_parked_remedy(self, monkeypatch) -> None:
        # M3 (#1873): declining at the interactive prompt must still print a
        # remedy -- present-but-parked guidance is not approve-only.
        import sys

        import apm_cli.install.phases.integrate as integ
        import apm_cli.security.executables as ex

        decl = ExecutableDeclaration(
            package_key="owner/repo#1.0", package_name="owner/repo", hook_count=1
        )
        logger = MagicMock()
        ctx = SimpleNamespace(blocked_executables=[decl], logger=logger, frozen=False)

        # [interactive]: a developer terminal, so every CI marker a runner sets is cleared;
        # its [ci] pair: test_noninteractive_blocked_executables_warn_without_exit.
        for name in NON_INTERACTIVE_ENV:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
        monkeypatch.setattr("apm_cli.utils.env_prompt._STDOUT_TTY_PINS", [True])
        monkeypatch.setattr(ex, "load_user_executables", lambda: ({}, {}))
        # Simulate a full decline: prompt returns the seed unchanged.
        monkeypatch.setattr(ex, "prompt_executable_approval", lambda *a, **k: {})

        integ._run_executable_approval_prompt(ctx)

        info_msgs = " ".join(str(c.args[0]) for c in logger.info.call_args_list)
        assert "left parked" in info_msgs
        assert "apm approve owner/repo" in info_msgs
        assert "apm policy explain owner/repo" in info_msgs


# -------------------------------------------------------------------
# Approval checking integration
# -------------------------------------------------------------------


class TestApprovalCheckingIntegration:
    """Integration: approval logic with realistic data shapes."""

    def test_approve_hooks_only(self) -> None:
        allow = {"my-pkg#1.0": {"hooks": True, "bin": False}}
        assert is_package_approved(allow, "my-pkg#1.0", EXEC_TYPE_HOOKS) is True
        assert is_package_approved(allow, "my-pkg#1.0", EXEC_TYPE_BIN) is False

    def test_approve_all_types(self) -> None:
        allow = {"pkg#2.0": {"hooks": True, "bin": True, "mcp": True}}
        assert is_package_approved(allow, "pkg#2.0", EXEC_TYPE_HOOKS) is True
        assert is_package_approved(allow, "pkg#2.0", EXEC_TYPE_BIN) is True
        assert is_package_approved(allow, "pkg#2.0", EXEC_TYPE_MCP) is True

    def test_missing_package_key(self) -> None:
        allow = {"other#1.0": {"hooks": True}}
        assert is_package_approved(allow, "missing#1.0", EXEC_TYPE_HOOKS) is False

    def test_none_allow_executables(self) -> None:
        assert is_package_approved(None, "any#1.0", EXEC_TYPE_HOOKS) is False

    def test_empty_allow_executables(self) -> None:
        assert is_package_approved({}, "any#1.0", EXEC_TYPE_BIN) is False

    def test_is_any_type_approved_with_hooks_only(self) -> None:
        allow = {"pkg#1.0": {"hooks": True}}
        assert is_any_type_approved(allow, "pkg#1.0") is True

    def test_is_any_type_approved_all_false(self) -> None:
        allow = {"pkg#1.0": {"hooks": False, "bin": False}}
        assert is_any_type_approved(allow, "pkg#1.0") is False

    def test_is_any_type_approved_none(self) -> None:
        assert is_any_type_approved(None, "pkg#1.0") is False


# -------------------------------------------------------------------
# parse_allow_executables integration
# -------------------------------------------------------------------


class TestParseAllowExecutablesIntegration:
    """Integration: parse from realistic YAML-like data."""

    def test_absent_block_returns_none(self) -> None:
        assert parse_allow_executables({"name": "proj"}) is None

    def test_valid_block(self) -> None:
        data = {
            "allowExecutables": {
                "owner/repo#v1.0": {"hooks": True, "bin": False},
                "other#2.0": {"mcp": True},
            }
        }
        result = parse_allow_executables(data)
        assert result == {
            "owner/repo#v1.0": {"hooks": True, "bin": False},
            "other#2.0": {"mcp": True},
        }

    def test_empty_block(self) -> None:
        assert parse_allow_executables({"allowExecutables": {}}) == {}

    def test_invalid_block_type_raises(self) -> None:
        with pytest.raises(ValueError, match="must be a mapping"):
            parse_allow_executables({"allowExecutables": "invalid"})

    def test_invalid_entry_type_raises(self) -> None:
        with pytest.raises(ValueError, match="must be a mapping"):
            parse_allow_executables({"allowExecutables": {"pkg#1": "invalid"}})

    def test_unknown_exec_type_raises(self) -> None:
        with pytest.raises(ValueError, match="unknown exec type"):
            parse_allow_executables({"allowExecutables": {"pkg#1": {"scripts": True}}})

    def test_non_bool_value_raises(self) -> None:
        with pytest.raises(ValueError, match="must be a boolean"):
            parse_allow_executables({"allowExecutables": {"pkg#1": {"hooks": "yes"}}})


# -------------------------------------------------------------------
# write_allow_executables integration (real filesystem)
# -------------------------------------------------------------------


class TestWriteAllowExecutablesIntegration:
    """Integration: write to real YAML file and verify roundtrip."""

    def test_write_and_read_back(self, tmp_path: Path) -> None:
        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: my-project\nversion: 1.0.0\n")

        allow = {"risky-pkg#1.0": {"hooks": True, "bin": True}}
        write_allow_executables(manifest, allow)

        from apm_cli.utils.yaml_io import load_yaml

        data = load_yaml(manifest)
        assert data["allowExecutables"] == allow
        assert data["name"] == "my-project"

    def test_write_empty_removes_block(self, tmp_path: Path) -> None:
        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: proj\nallowExecutables:\n  pkg#1:\n    hooks: true\n")

        write_allow_executables(manifest, {})

        from apm_cli.utils.yaml_io import load_yaml

        data = load_yaml(manifest)
        assert "allowExecutables" not in data

    def test_write_overwrites_existing_block(self, tmp_path: Path) -> None:
        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: proj\nallowExecutables:\n  old#1:\n    hooks: true\n")

        new_allow = {"new#2.0": {"bin": True}}
        write_allow_executables(manifest, new_allow)

        from apm_cli.utils.yaml_io import load_yaml

        data = load_yaml(manifest)
        assert data["allowExecutables"] == new_allow
        assert "old#1" not in data.get("allowExecutables", {})


# -------------------------------------------------------------------
# exec_gate.check_executable_approval integration
# -------------------------------------------------------------------


class TestCheckExecutableApprovalIntegration:
    """Integration: full approval check with mocked package_info."""

    def _make_pkg_info(self, tmp_path: Path, name: str, version: str) -> MagicMock:
        pkg_info = MagicMock()
        pkg_info.install_path = str(tmp_path)
        pkg_info.package = MagicMock()
        pkg_info.package.name = name
        pkg_info.package.version = version
        pkg_info.dependency_ref = None
        return pkg_info

    def test_local_always_approved(self, tmp_path: Path) -> None:
        pkg_info = self._make_pkg_info(tmp_path, "_local", "")
        hooks_ok, bin_ok, _mcp_ok, _canvas_ok, _lsp_ok = check_executable_approval(
            "_local", pkg_info, {"deny-all": {}}
        )
        assert hooks_ok is True
        assert bin_ok is True

    def test_gate_disabled_map_means_all_approved(self, tmp_path: Path) -> None:
        from apm_cli.security.executables import AUTHORIZED_GATE_DISABLED, authorized_exec_map

        pkg_info = self._make_pkg_info(tmp_path, "any-pkg", "1.0")
        hooks_ok, bin_ok, _mcp_ok, _canvas_ok, _lsp_ok = check_executable_approval(
            "any-pkg", pkg_info, authorized_exec_map(AUTHORIZED_GATE_DISABLED)
        )
        assert hooks_ok is True
        assert bin_ok is True

    def test_missing_allow_executables_approves_nothing(self, tmp_path: Path) -> None:
        pkg_info = self._make_pkg_info(tmp_path, "any-pkg", "1.0")
        assert check_executable_approval("any-pkg", pkg_info, None) == (False,) * 5

    def test_empty_allow_executables_blocks_all(self, tmp_path: Path) -> None:
        pkg_info = self._make_pkg_info(tmp_path, "pkg", "1.0")
        hooks_ok, bin_ok, _mcp_ok, _canvas_ok, _lsp_ok = check_executable_approval(
            "pkg", pkg_info, {}
        )
        assert hooks_ok is False
        assert bin_ok is False

    def test_approved_package_passes(self, tmp_path: Path) -> None:
        pkg_info = self._make_pkg_info(tmp_path, "pkg", "1.0")
        allow = {"pkg#1.0": {"hooks": True, "bin": True}}
        hooks_ok, bin_ok, _mcp_ok, _canvas_ok, _lsp_ok = check_executable_approval(
            "pkg", pkg_info, allow
        )
        assert hooks_ok is True
        assert bin_ok is True

    def test_partial_approval(self, tmp_path: Path) -> None:
        pkg_info = self._make_pkg_info(tmp_path, "pkg", "1.0")
        allow = {"pkg#1.0": {"hooks": True, "bin": False}}
        hooks_ok, bin_ok, _mcp_ok, _canvas_ok, _lsp_ok = check_executable_approval(
            "pkg", pkg_info, allow
        )
        assert hooks_ok is True
        assert bin_ok is False

    def test_lsp_approval_is_enforced(self, tmp_path: Path) -> None:
        pkg_info = self._make_pkg_info(tmp_path, "pkg", "1.0")
        allow = {"pkg#1.0": {"lsp": True}}

        _hooks_ok, _bin_ok, _mcp_ok, _canvas_ok, lsp_ok = check_executable_approval(
            "pkg", pkg_info, allow
        )

        assert lsp_ok is True

    def test_dep_ref_key_takes_priority(self, tmp_path: Path) -> None:
        pkg_info = self._make_pkg_info(tmp_path, "pkg", "1.0")
        pkg_info.dependency_ref = DependencyReference.parse("owner/repo#v1.0")

        allow = {"owner/repo#v1.0": {"hooks": True, "bin": True}}
        hooks_ok, bin_ok, _mcp_ok, _canvas_ok, _lsp_ok = check_executable_approval(
            "pkg", pkg_info, allow
        )
        assert hooks_ok is True
        assert bin_ok is True

    def test_canonical_dependency_does_not_fallback_to_manifest_name(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "hook.json").write_text("{}", encoding="utf-8")
        pkg_info = self._make_pkg_info(tmp_path, "pkg", "1.0")
        pkg_info.dependency_ref = DependencyReference.parse("./packages/local-ref")
        ctx = MagicMock()
        ctx.blocked_executables = []

        # A package-controlled manifest name is not an authorization identity.
        allow = {"pkg#1.0": {"hooks": True, "bin": True}}
        hooks_ok, bin_ok, _mcp_ok, _canvas_ok, _lsp_ok = check_executable_approval(
            "pkg", pkg_info, allow, ctx=ctx
        )
        assert hooks_ok is False
        assert bin_ok is False
        assert ctx.blocked_executables[0].package_key == "./packages/local-ref"

    def test_blocked_packages_tracked_on_context(self, tmp_path: Path) -> None:
        # Create hooks so scan finds them
        hooks_dir = tmp_path / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "hook.json").write_text("{}")

        pkg_info = self._make_pkg_info(tmp_path, "risky", "1.0")
        ctx = MagicMock()
        ctx.blocked_executables = []

        check_executable_approval("risky", pkg_info, {}, ctx=ctx)

        assert len(ctx.blocked_executables) == 1
        assert ctx.blocked_executables[0].package_name == "risky"

    @pytest.mark.parametrize(
        ("denied_type", "denied"),
        [
            (EXEC_TYPE_HOOKS, frozenset({EXEC_TYPE_HOOKS})),
            (EXEC_TYPE_BIN, frozenset({EXEC_TYPE_BIN})),
        ],
        ids=["hooks-denied-bin-approvable", "bin-denied-hooks-approvable"],
    )
    def test_hard_denied_types_do_not_hide_approvable_ones(
        self, tmp_path: Path, denied_type: str, denied: frozenset
    ) -> None:
        """A one-type deny keeps the package parked for its approvable type (#3924)."""
        from apm_cli.security.executables import ExecTrustContext

        (tmp_path / ".apm" / "hooks").mkdir(parents=True)
        (tmp_path / ".apm" / "hooks" / "hook.json").write_text("{}", encoding="utf-8")
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
        pkg_info = self._make_pkg_info(tmp_path, "risky", "1.0")
        trust = ExecTrustContext(
            gate_enabled=True,
            org_deny_all=False,
            org_deny=frozenset(),
            org_require=frozenset(),
            org_recommend=frozenset(),
            org_enforce=frozenset(),
            org_bin_deny_all=False,
            org_bin_deny=frozenset(),
            project_allow={},
            project_deny={"risky#1.0": {denied_type: True}},
            user_allow={},
            user_deny={},
        )
        ctx = SimpleNamespace(
            blocked_executables=[],
            exec_trust_ctx=trust,
            package_exec_status={},
            package_denied_exec_types={},
        )

        check_executable_approval("risky", pkg_info, {}, ctx=ctx)

        assert [d.package_name for d in ctx.blocked_executables] == ["risky"]
        assert ctx.package_denied_exec_types == {"risky": denied}

    def test_only_hard_denied_types_are_not_parked(self, tmp_path: Path) -> None:
        """Approving cannot lift a deny, so an all-denied package is not parked (#3924)."""
        from apm_cli.security.executables import ExecTrustContext

        (tmp_path / ".apm" / "hooks").mkdir(parents=True)
        (tmp_path / ".apm" / "hooks" / "hook.json").write_text("{}", encoding="utf-8")
        pkg_info = self._make_pkg_info(tmp_path, "risky", "1.0")
        trust = ExecTrustContext(
            gate_enabled=True,
            org_deny_all=False,
            org_deny=frozenset(),
            org_require=frozenset(),
            org_recommend=frozenset(),
            org_enforce=frozenset(),
            org_bin_deny_all=False,
            org_bin_deny=frozenset(),
            project_allow={},
            project_deny={"risky#1.0": {EXEC_TYPE_HOOKS: True}},
            user_allow={},
            user_deny={},
        )
        ctx = SimpleNamespace(
            blocked_executables=[],
            exec_trust_ctx=trust,
            package_exec_status={},
            package_denied_exec_types={},
        )

        check_executable_approval("risky", pkg_info, {}, ctx=ctx)

        assert ctx.blocked_executables == []
        assert ctx.package_denied_exec_types == {"risky": frozenset({EXEC_TYPE_HOOKS})}


# -------------------------------------------------------------------
# resolve_package_key integration
# -------------------------------------------------------------------


class TestResolvePackageKeyIntegration:
    """Integration: key resolution with different package_info shapes."""

    @pytest.mark.parametrize(
        ("spelling", "expected"),
        [
            ("owner/repo#main", "owner/repo#main"),
            ("https://github.com/owner/repo.git#main", "owner/repo#main"),
            ("github.com/owner/repo", "owner/repo"),
            ("gitlab.com/owner/repo#v1", "gitlab.com/owner/repo#v1"),
            ("./local/path", "./local/path"),
        ],
    )
    def test_dep_ref_uses_locked_identity_domain(self, spelling: str, expected: str) -> None:
        dep_ref = DependencyReference.parse(spelling)
        pkg_info = SimpleNamespace(dependency_ref=dep_ref)

        key = resolve_package_key(pkg_info, "fallback")

        assert key == expected
        # ``apm approve`` keys grants by the locked identity; the gate must agree.
        assert key.split("#", 1)[0] == dep_ref.get_unique_key()

    def test_package_metadata_fallback(self) -> None:
        pkg_info = MagicMock()
        pkg_info.dependency_ref = None
        pkg_info.package = MagicMock()
        pkg_info.package.name = "my-pkg"
        pkg_info.package.version = "2.0.0"

        assert resolve_package_key(pkg_info, "unused") == "my-pkg#2.0.0"

    def test_bare_name_fallback(self) -> None:
        pkg_info = MagicMock()
        pkg_info.dependency_ref = None
        pkg_info.package = None

        assert resolve_package_key(pkg_info, "bare-name") == "bare-name"


# -------------------------------------------------------------------
# log_bin_status integration
# -------------------------------------------------------------------


class TestLogBinStatusIntegration:
    """Integration: log_bin_status emits correct messages."""

    def test_deployed_message(self) -> None:
        result = SimpleNamespace(bin_deployed=3, bin_skipped_reason=None)
        lines: list[str] = []
        log_bin_status(result, "/path/to/bin", "pkg", MagicMock(), lines.append)
        assert any("3 executable(s) deployed" in line for line in lines)
        assert any("reload-plugins" in line for line in lines)

    def test_skipped_project_scope(self) -> None:
        result = SimpleNamespace(bin_deployed=0, bin_skipped_reason="project_scope")
        lines: list[str] = []
        log_bin_status(result, "", "pkg", MagicMock(), lines.append)
        assert any("re-run with -g" in line for line in lines)

    def test_skipped_no_claude_target(self) -> None:
        result = SimpleNamespace(bin_deployed=0, bin_skipped_reason="no_claude_target")
        lines: list[str] = []
        log_bin_status(result, "", "pkg", MagicMock(), lines.append)
        assert any("no active Claude Code" in line for line in lines)

    def test_skipped_not_approved(self) -> None:
        result = SimpleNamespace(bin_deployed=0, bin_skipped_reason="not_approved")
        lines: list[str] = []
        log_bin_status(result, "", "risky-pkg", MagicMock(), lines.append)
        assert any("not approved" in line for line in lines)
        assert any("apm approve" in line for line in lines)


# -------------------------------------------------------------------
# ExecutableDeclaration summary and properties
# -------------------------------------------------------------------


class TestExecutableDeclarationIntegration:
    """Integration: full dataclass behaviour."""

    def test_summary_line_hooks_only(self) -> None:
        decl = ExecutableDeclaration(package_key="p#1", package_name="p", hook_count=3)
        assert "3 hook(s)" in decl.summary_line()
        assert "bin" not in decl.summary_line()

    def test_summary_line_bin_only(self) -> None:
        decl = ExecutableDeclaration(package_key="p#1", package_name="p", bin_count=2)
        assert "2 bin executable(s)" in decl.summary_line()

    def test_summary_line_combined(self) -> None:
        decl = ExecutableDeclaration(package_key="p#1", package_name="p", hook_count=1, bin_count=4)
        line = decl.summary_line()
        assert "1 hook(s)" in line
        assert "4 bin executable(s)" in line


# -------------------------------------------------------------------
# build_approval_key integration
# -------------------------------------------------------------------


class TestBuildApprovalKeyIntegration:
    """Integration: key construction edge cases."""

    def test_standard_format(self) -> None:
        assert build_approval_key("owner/repo", "v1.0.0") == "owner/repo#v1.0.0"

    def test_empty_version(self) -> None:
        assert build_approval_key("local-pkg", "") == "local-pkg"

    def test_marketplace_format(self) -> None:
        assert build_approval_key("name@marketplace", "2.0") == "name@marketplace#2.0"


# -------------------------------------------------------------------
# Constants validation
# -------------------------------------------------------------------


class TestConstantsIntegration:
    """Integration: ensure constants are consistent."""

    def test_enforced_types_subset_of_all(self) -> None:
        for t in ENFORCED_EXEC_TYPES:
            assert t in ALL_EXEC_TYPES

    def test_mcp_and_canvas_in_enforced(self) -> None:
        # #1865 expanded the executable gate to cover MCP and canvas.
        assert EXEC_TYPE_MCP in ENFORCED_EXEC_TYPES
        assert EXEC_TYPE_CANVAS in ENFORCED_EXEC_TYPES
        assert EXEC_TYPE_LSP in ENFORCED_EXEC_TYPES

    def test_hooks_and_bin_in_enforced(self) -> None:
        assert EXEC_TYPE_HOOKS in ENFORCED_EXEC_TYPES
        assert EXEC_TYPE_BIN in ENFORCED_EXEC_TYPES


# -------------------------------------------------------------------
# Non-interactive prompt (CI mode) integration
# -------------------------------------------------------------------


class TestPromptNonInteractiveIntegration:
    """Integration: CI mode raises SystemExit for unapproved packages."""

    def test_ci_mode_exits_on_unapproved(self, tmp_path: Path, monkeypatch) -> None:
        from apm_cli.security.executables import prompt_executable_approval

        monkeypatch.setenv("CI", "true")
        monkeypatch.delenv("APM_NON_INTERACTIVE", raising=False)

        decl = ExecutableDeclaration(
            package_key="risky#1.0",
            package_name="risky",
            hook_count=2,
        )

        with pytest.raises(SystemExit):
            prompt_executable_approval([decl])

    def test_trust_all_approves_without_prompt(self, monkeypatch) -> None:
        from apm_cli.security.executables import prompt_executable_approval

        monkeypatch.setenv("CI", "true")

        decl = ExecutableDeclaration(
            package_key="pkg#1.0",
            package_name="pkg",
            hook_count=1,
            bin_count=2,
        )

        result = prompt_executable_approval([decl], trust_all=True)
        assert result["pkg#1.0"] == {"hooks": True, "bin": True}

    def test_no_executables_denies_without_prompt(self, monkeypatch) -> None:
        from apm_cli.security.executables import prompt_executable_approval

        monkeypatch.setenv("CI", "true")

        decl = ExecutableDeclaration(
            package_key="pkg#1.0",
            package_name="pkg",
            hook_count=1,
        )

        result = prompt_executable_approval([decl], no_executables=True)
        assert "pkg#1.0" not in result

    def test_already_approved_skipped(self) -> None:
        from apm_cli.security.executables import prompt_executable_approval

        decl = ExecutableDeclaration(
            package_key="pkg#1.0",
            package_name="pkg",
            hook_count=1,
        )

        # Already approved -- should return immediately
        existing = {"pkg#1.0": {"hooks": True}}
        result = prompt_executable_approval([decl], allow_executables=existing)
        assert result == existing

    def test_no_pending_returns_early(self) -> None:
        from apm_cli.security.executables import prompt_executable_approval

        # Empty declarations -- nothing to prompt
        result = prompt_executable_approval([])
        assert result == {}

    def test_no_executables_in_declaration(self) -> None:
        from apm_cli.security.executables import prompt_executable_approval

        # Declaration with zero counts
        decl = ExecutableDeclaration(package_key="pkg#1.0", package_name="pkg")
        result = prompt_executable_approval([decl])
        assert result == {}


# -------------------------------------------------------------------
# approve/deny CLI commands integration (real filesystem)
# -------------------------------------------------------------------


_HOOKS_ONLY = {"hooks/session.json": "{}"}
_SKILL_WITH_HOOKS = {
    "SKILL.md": (
        "---\nname: hooky\ndescription: d\nhooks:\n  PreToolUse:\n    - matcher: Bash\n"
        "      hooks:\n        - type: command\n          command: echo hi\n---\nbody\n"
    )
}
_PLUGIN_WITH_SKILL = {
    ".claude-plugin/plugin.json": '{"name": "hooky", "version": "1.0.0"}',
    "skills/s/SKILL.md": _SKILL_WITH_HOOKS["SKILL.md"],
}
_NESTED_IN_MANIFEST = {
    "apm.yml": "name: mono\nversion: 1.0.0\n",
    "packages/hooky/hooks/session.json": "{}",
}
_AGENT_PLUGIN = {
    "plugin.json": (
        '{"$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",'
        ' "name": "r", "version": "1.0.0", "description": "d"}'
    ),
    "mcp.json": (
        '{"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",'
        ' "mcpServers": {"s": {"type": "stdio", "command": "printf"}}}'
    ),
}
# Every folder name the scan reads, two names that look like root files, and a plain one.
_REPOSITORY_NAMES = [
    ".apm",
    "bin",
    "hooks",
    "skills",
    ".claude-plugin",
    ".codex-plugin",
    "apm.yml",
    "SKILL.md",
    "plugin.json",
    "plain",
]
_REPOSITORY_KINDS = {
    "readme": {"README.md": "x"},
    "skill": {"SKILL.md": "---\nname: s\ndescription: d\n---\nbody\n", "package.json": "{}"},
    "skill-with-hooks": _SKILL_WITH_HOOKS,
    "manifest": {"apm.yml": "name: r\nversion: 1.0.0\n", "x.json": "{}"},
    "plugin": {"plugin.json": '{"name": "r", "version": "1.0.0"}'},
    "pinned": {".apm-pin": "{}", "package.json": "{}"},
    "json": {"a.json": "{}"},
    "hooks": _HOOKS_ONLY,
    "bin": {"bin/tool": "#!/bin/sh"},
    "apm-folder": {".apm/hooks/a.json": "{}"},
    "nested-skill": {"skills/s/SKILL.md": _SKILL_WITH_HOOKS["SKILL.md"]},
    "agent-plugin": _AGENT_PLUGIN,
    "pinned-subdirectory": {"skills/hooky/.apm-pin": "{}", "skills/hooky/bin/tool": "#!/bin/sh"},
}


class TestApproveDenyCommandsIntegration:
    """Integration: approve/deny commands with real apm.yml + apm_modules."""

    def _setup_project(self, tmp_path: Path) -> Path:
        """Create a minimal project with apm.yml and apm_modules."""
        project = tmp_path / "project"
        project.mkdir()
        manifest = project / "apm.yml"
        manifest.write_text("name: test-project\nversion: 1.0.0\n")

        # Create apm_modules with a package that has hooks
        pkg_dir = project / "apm_modules" / "risky-pkg"
        pkg_dir.mkdir(parents=True)
        (pkg_dir / "apm.yml").write_text("name: risky-pkg\nversion: 2.0.0\n")
        hooks_dir = pkg_dir / ".apm" / "hooks"
        hooks_dir.mkdir(parents=True)
        (hooks_dir / "pre-tool.json").write_text("{}")

        # Create a package with bin
        bin_pkg = project / "apm_modules" / "tool-pkg"
        bin_pkg.mkdir(parents=True)
        (bin_pkg / "apm.yml").write_text("name: tool-pkg\nversion: 1.0.0\n")
        bin_dir = bin_pkg / "bin"
        bin_dir.mkdir()
        (bin_dir / "my-tool").write_text("#!/bin/sh")

        # Create a text-only package (no executables)
        safe_pkg = project / "apm_modules" / "safe-pkg"
        safe_pkg.mkdir(parents=True)
        (safe_pkg / "apm.yml").write_text("name: safe-pkg\nversion: 1.0.0\n")

        return project

    def test_approve_pending_shows_unapproved(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["--pending"])

        assert result.exit_code == 0
        assert "risky-pkg" in result.output
        assert "tool-pkg" in result.output

    def test_approve_pending_all_approved(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        manifest = project / "apm.yml"
        manifest.write_text(
            "name: test\nallowExecutables:\n"
            "  risky-pkg#2.0.0:\n    hooks: true\n"
            "  tool-pkg#1.0.0:\n    bin: true\n"
        )
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["--pending"])

        assert result.exit_code == 0
        assert "All packages with executables are approved" in result.output

    @pytest.mark.parametrize(
        ("package", "files", "unread"),
        [
            ("acme/hooky", _HOOKS_ONLY, True),
            ("acme/.github", _HOOKS_ONLY, True),
            ("org/project/hooky", _HOOKS_ONLY, True),
            ("acme/hooky", _SKILL_WITH_HOOKS, True),
            ("acme/mono", _NESTED_IN_MANIFEST, True),
            ("hooky", _HOOKS_ONLY, True),
            ("hooky", {**_HOOKS_ONLY, ".apm-pin": "{}"}, False),
            ("hooky", _SKILL_WITH_HOOKS, False),
            ("hooky", {**_PLUGIN_WITH_SKILL, ".apm-pin": "{}"}, False),
            ("_local/hooky", _HOOKS_ONLY, False),
        ],
        ids=[
            "owner-repo",
            "owner-dot-repo",
            "org-project-repo",
            "owner-skill",
            "nested-under-manifest",
            "flat-hooks-or-a-repo-named-hooks",
            "flat-hooks-pinned",
            "flat-skill",
            "flat-plugin-pinned",
            "local",
        ],
    )
    def test_approve_pending_without_lockfile_by_package_layout(
        self, tmp_path: Path, monkeypatch, package: str, files: dict[str, str], unread: bool
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        (tmp_path / "apm.yml").write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        for name, text in files.items():
            path = tmp_path / "apm_modules" / package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        if not unread:
            approved = runner.invoke(approve_cmd, [package.removeprefix("_local/")])
            assert approved.exit_code == 0, approved.output

        result = runner.invoke(approve_cmd, ["--pending"])

        assert result.exit_code == 0, result.output
        assert ("apm.lock.yaml is missing" in result.output) is unread, result.output
        assert ("All packages with executables are approved" in result.output) is not unread

    @pytest.mark.parametrize(
        ("folder", "files", "listed"),
        [
            ("acme/hooky", _HOOKS_ONLY, "acme/hooky: 1 hook(s)"),
            ("acme/mono/sub", _HOOKS_ONLY, "acme/mono/sub: 1 hook(s)"),
            ("org/project/hooky", _HOOKS_ONLY, "org/project/hooky: 1 hook(s)"),
            ("org/project/mono/a/b/c/d", _HOOKS_ONLY, "org/project/mono/a/b/c/d: 1 hook(s)"),
            ("acme/hooky/skills/s", _SKILL_WITH_HOOKS, "acme/hooky/skills/s: 1 hook(s)"),
            ("acme/hooks", _HOOKS_ONLY, "acme/hooks: 1 hook(s)"),
            ("_local/hooky", _HOOKS_ONLY, "hooky: 1 hook(s)"),
            ("_local/hooky/skills/s", _SKILL_WITH_HOOKS, "hooky: 1 hook(s)"),
            ("_local/0123456789ab/hooky", _HOOKS_ONLY, "_local/0123456789ab/hooky: 1 hook(s)"),
        ],
        ids=[
            "owner-repo",
            "owner-repo-sub",
            "azure-devops",
            "azure-devops-deep-sub",
            "nested-skill",
            "hooks-repo-with-hooks",
            "local",
            "local-nested-skill",
            "local-declared-by-local",
        ],
    )
    @pytest.mark.parametrize(
        "neighbour",
        [None, "acme/.apm/apm.yml", "acme/.apm/README.md", "acme/hooks/package.json"],
        ids=["alone", "dot-apm-repo", "dot-apm-repo-no-manifest", "hooks-repo"],
    )
    def test_pending_without_lockfile_lists_each_install_layout(
        self,
        tmp_path: Path,
        monkeypatch,
        folder: str,
        files: dict[str, str],
        listed: str,
        neighbour: str | None,
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        (tmp_path / "apm.yml").write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        tree = {f"{folder}/{name}": text for name, text in files.items()}
        if neighbour:
            tree[neighbour] = "{}"
        for name, text in tree.items():
            path = tmp_path / "apm_modules" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(approve_cmd, ["--pending"])

        assert result.exit_code == 0, result.output
        assert f"  {listed}" in result.output.splitlines(), result.output
        assert "All packages with executables are approved" not in result.output

    @pytest.mark.parametrize("repo", ["acme/.apm", "acme/hooks"])
    @pytest.mark.parametrize("neighbour", [None, "acme/hooky"], ids=["alone", "neighbour"])
    @pytest.mark.parametrize("root_file", ["SKILL.md", "plugin.json", "apm.yml", ".apm-pin"])
    def test_a_repo_named_like_a_package_part_is_not_its_owner(
        self, tmp_path: Path, monkeypatch, repo: str, neighbour: str | None, root_file: str
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd, deny_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        repos = [repo, neighbour] if neighbour else [repo]
        skill = _SKILL_WITH_HOOKS["SKILL.md"]
        for name in repos:
            root = tmp_path / "apm_modules" / name
            root.mkdir(parents=True)
            if name == repo and root_file != "SKILL.md":
                (root / root_file).write_text("{}")
                (root / "hooks").mkdir()
                (root / "hooks" / "session.json").write_text("{}")
            else:
                (root / "SKILL.md").write_text(skill)
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        pending = runner.invoke(approve_cmd, ["--pending"])
        refused = [
            runner.invoke(approve_cmd, ["acme"]),
            runner.invoke(approve_cmd, ["--all"]),
            runner.invoke(deny_cmd, ["acme"]),
        ]

        assert {f"  {name}: 1 hook(s)" for name in repos} <= set(pending.output.splitlines()), (
            pending.output
        )
        assert [result.exit_code for result in refused] == [1, 1, 1]
        assert manifest.read_bytes() == before

    @pytest.mark.parametrize("pinned", [False, True], ids=["no-pin", "pinned"])
    @pytest.mark.parametrize("neighbour", [None, "acme/plain"], ids=["alone", "neighbour"])
    @pytest.mark.parametrize("root_file", ["SKILL.md", "plugin.json", "apm.yml"])
    @pytest.mark.parametrize("repo_name", ["hooks", "bin"])
    def test_a_repo_without_executables_never_stands_for_its_owner(
        self,
        tmp_path: Path,
        monkeypatch,
        repo_name: str,
        root_file: str,
        neighbour: str | None,
        pinned: bool,
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd, deny_cmd
        from apm_cli.install.cache_pin import write_marker

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        repo = tmp_path / "apm_modules" / "acme" / repo_name
        repo.mkdir(parents=True)
        text = {"SKILL.md": "---\nname: hooks\ndescription: d\n---\nbody\n"}
        (repo / root_file).write_text(text.get(root_file, "{}"))
        (repo / "package.json").write_text("{}")
        if pinned:
            write_marker(repo, "a" * 40)
        if neighbour:
            plain = tmp_path / "apm_modules" / neighbour / "SKILL.md"
            plain.parent.mkdir()
            plain.write_text(text["SKILL.md"])
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        pending = runner.invoke(approve_cmd, ["--pending"])
        refused = [
            runner.invoke(approve_cmd, ["--all"]),
            runner.invoke(approve_cmd, ["acme"]),
            runner.invoke(deny_cmd, ["acme"]),
        ]

        assert [result.exit_code for result in refused] == [1, 1, 1]
        assert manifest.read_bytes() == before
        lines = pending.output.splitlines()
        assert f"  acme/{repo_name}: cannot be checked without apm.lock.yaml" in lines, (
            pending.output
        )
        assert not any(line.startswith("  acme:") for line in lines), pending.output

    @pytest.mark.parametrize("kind", sorted(_REPOSITORY_KINDS))
    @pytest.mark.parametrize("name", _REPOSITORY_NAMES)
    def test_no_repository_name_hides_a_hook_or_takes_a_grant_for_its_owner(
        self, tmp_path: Path, monkeypatch, name: str, kind: str
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd, deny_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        for path, text in _REPOSITORY_KINDS[kind].items():
            target = tmp_path / "apm_modules" / "acme" / name / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        hook = tmp_path / "apm_modules" / "acme" / "hooky" / "hooks" / "session.json"
        hook.parent.mkdir(parents=True)
        hook.write_text("{}")
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        pending = runner.invoke(approve_cmd, ["--pending"])
        refused = [
            runner.invoke(approve_cmd, ["--all"]),
            runner.invoke(approve_cmd, ["acme"]),
            runner.invoke(deny_cmd, ["acme"]),
        ]

        assert "  acme/hooky: 1 hook(s)" in pending.output.splitlines(), pending.output
        assert [result.exit_code for result in refused] == [1, 1, 1]
        assert manifest.read_bytes() == before

    @pytest.mark.parametrize("name", _REPOSITORY_NAMES)
    @pytest.mark.parametrize(
        ("kind", "listed"),
        [
            ("pinned-subdirectory", "/skills/hooky: 1 bin executable(s)"),
            ("agent-plugin", ": native plugin (mcp, bin)"),
        ],
    )
    def test_a_lone_repository_is_listed_whatever_its_name(
        self, tmp_path: Path, monkeypatch, name: str, kind: str, listed: str
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd, deny_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        for path, text in _REPOSITORY_KINDS[kind].items():
            target = tmp_path / "apm_modules" / "acme" / name / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        pending = runner.invoke(approve_cmd, ["--pending"])
        refused = [
            runner.invoke(approve_cmd, ["--all"]),
            runner.invoke(approve_cmd, ["acme"]),
            runner.invoke(deny_cmd, ["acme"]),
        ]

        assert f"  acme/{name}{listed}" in pending.output.splitlines(), pending.output
        assert [result.exit_code for result in refused] == [1, 1, 1]
        assert manifest.read_bytes() == before

    @pytest.mark.skipif(
        sys.platform == "win32" or os.geteuid() == 0, reason="needs folders this user cannot read"
    )
    @pytest.mark.parametrize("folder", ["acme", "acme/hooks", "acme/hooky"])
    def test_a_folder_that_cannot_be_read_is_named_without_lockfile(
        self, tmp_path: Path, monkeypatch, folder: str
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        for name in ("acme/hooks", "acme/hooky"):
            (tmp_path / "apm_modules" / name).mkdir(parents=True)
        locked = tmp_path / "apm_modules" / folder
        monkeypatch.chdir(tmp_path)
        locked.chmod(0)
        try:
            pending = CliRunner().invoke(approve_cmd, ["--pending"])
            approve_all = CliRunner().invoke(approve_cmd, ["--all"])
        finally:
            locked.chmod(0o755)

        assert pending.exit_code == 0, pending.output
        assert f"  {folder}: cannot be read" in pending.output.splitlines(), pending.output
        assert approve_all.exit_code == 1, approve_all.output
        assert manifest.read_bytes() == before

    @pytest.mark.skipif(sys.platform != "linux", reason="the path is too long elsewhere")
    @pytest.mark.parametrize("hook", [False, True], ids=["no-hook", "hook-at-the-bottom"])
    def test_very_deep_modules_tree_without_lockfile(
        self, tmp_path: Path, monkeypatch, hook: bool
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        chain = [str(tmp_path / "apm_modules"), str(tmp_path / "apm_modules" / "acme")]
        for _ in range(1200):
            chain.append(f"{chain[-1]}/d")
        bottom = chain[-1]
        if hook:
            chain.append(f"{bottom}/hooks")
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()
        try:
            for folder in chain:
                os.mkdir(folder)
            if hook:
                Path(chain[-1], "session.json").write_text("{}")
            started = time.perf_counter()
            pending = runner.invoke(approve_cmd, ["--pending"])
            approve_all = runner.invoke(approve_cmd, ["--all"])
            elapsed = time.perf_counter() - started
        finally:  # shutil.rmtree recurses, so pytest could not remove this tree later
            if hook:
                Path(chain[-1], "session.json").unlink(missing_ok=True)
            for folder in reversed(chain):
                if os.path.isdir(folder):
                    os.rmdir(folder)
        print(f"1200 levels, --pending and --all: {elapsed:.2f}s")

        assert pending.exception is None, pending.exception
        assert pending.exit_code == 0, pending.output
        assert manifest.read_bytes() == before
        clear = "All packages with executables are approved." in pending.output
        assert clear is not hook, pending.output[:300]
        assert ("apm.lock.yaml is missing" in pending.output) is hook, pending.output[:300]
        listed = f"  {Path(bottom).relative_to(chain[0]).as_posix()}: 1 hook(s)"
        assert (listed in pending.output.splitlines()) is hook, pending.output[:300]
        assert approve_all.exit_code == (1 if hook else 0), approve_all.output[:300]
        assert elapsed < 30

    def test_wide_modules_tree_without_lockfile_is_walked_once(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        (tmp_path / "apm.yml").write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        for repo in range(50):
            for folder in range(99):
                (tmp_path / "apm_modules" / "acme" / f"r{repo}" / f"f{folder}").mkdir(parents=True)
        listed: list[Path] = []
        iterdir = Path.iterdir

        def counting_iterdir(folder: Path):
            listed.append(folder)
            return iterdir(folder)

        monkeypatch.setattr(Path, "iterdir", counting_iterdir)
        monkeypatch.chdir(tmp_path)

        started = time.perf_counter()
        result = CliRunner().invoke(approve_cmd, ["--pending"])
        print(f"5,000 folders, --pending: {time.perf_counter() - started:.2f}s")

        assert "All packages with executables are approved." in result.output
        owner = tmp_path / "apm_modules" / "acme"
        walked = Counter(folder for folder in listed if owner in folder.parents)
        assert len(walked) == 5000
        assert set(walked.values()) == {1}, walked.most_common(3)

    @pytest.mark.parametrize(
        "args", [["approve", "hooky"], ["approve", "--recommended"], ["deny", "hooky"]]
    )
    def test_an_ambiguous_folder_refuses_every_decision(
        self, tmp_path: Path, monkeypatch, args: list[str]
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd, deny_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        for name in ("_local/hooky", "acme/.apm/skills/other"):
            hook = tmp_path / "apm_modules" / name / "hooks" / "session.json"
            hook.parent.mkdir(parents=True)
            hook.write_text("{}")
        monkeypatch.chdir(tmp_path)

        command = {"approve": approve_cmd, "deny": deny_cmd}[args[0]]
        result = CliRunner().invoke(command, args[1:])

        assert result.exit_code == 1, result.output
        assert "Run 'apm install' to generate apm.lock.yaml" in " ".join(result.output.split())
        assert "  acme/.apm/skills/other: 1 hook(s)" in result.output.splitlines()
        assert manifest.read_bytes() == before

    @pytest.mark.skipif(sys.platform == "win32", reason="links need a privilege on Windows")
    def test_a_linked_repository_is_listed_and_a_loop_ends(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        (tmp_path / "apm.yml").write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        hook = tmp_path / "elsewhere" / "hooks" / "session.json"
        hook.parent.mkdir(parents=True)
        hook.write_text("{}")
        owner = tmp_path / "apm_modules" / "acme"
        owner.mkdir(parents=True)
        (owner / "hooky").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
        (owner / "loop").symlink_to(owner, target_is_directory=True)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(approve_cmd, ["--pending"])

        assert result.exit_code == 0, result.output
        assert "  acme/hooky: 1 hook(s)" in result.output.splitlines(), result.output

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX folder layouts")
    def test_a_folder_that_cannot_be_read_is_listed_and_refused(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Review thread 5045549785: without the lockfile, a folder whose declaration
        cannot be read (an OSError) is listed with a named reason and ``--all`` refuses,
        never a traceback. Red on 08ea75f2: the read error escapes."""
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        unreadable = tmp_path / "apm_modules" / "acme"
        (unreadable / "empty").mkdir(parents=True)
        is_file = Path.is_file

        def failing_is_file(path: Path) -> bool:
            if path == unreadable / "apm.yml":
                raise PermissionError(13, "Permission denied", str(path))
            return is_file(path)

        monkeypatch.setattr(Path, "is_file", failing_is_file)
        monkeypatch.chdir(tmp_path)

        result = CliRunner().invoke(approve_cmd, ["--all"])

        assert result.exit_code == 1, result.output
        assert not isinstance(result.exception, PermissionError), result.exception
        assert "  acme: cannot be read" in result.output.splitlines(), result.output
        assert "Run 'apm install' to generate apm.lock.yaml" in " ".join(result.output.split())
        assert manifest.read_bytes() == before

    @pytest.mark.parametrize("args", [["approve", "--all"], ["approve", "acme"], ["deny", "acme"]])
    def test_no_grant_for_an_owner_folder_without_lockfile(
        self, tmp_path: Path, monkeypatch, args: list[str]
    ) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd, deny_cmd

        manifest = tmp_path / "apm.yml"
        manifest.write_text("name: test\nversion: 1.0.0\nexecutables: {}\n")
        before = manifest.read_bytes()
        skill = tmp_path / "apm_modules" / "acme" / "hooky" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(_SKILL_WITH_HOOKS["SKILL.md"])
        flat = tmp_path / "apm_modules" / "flat" / "SKILL.md"
        flat.parent.mkdir()
        flat.write_text(_SKILL_WITH_HOOKS["SKILL.md"])
        monkeypatch.chdir(tmp_path)
        runner = CliRunner()

        result = runner.invoke({"approve": approve_cmd, "deny": deny_cmd}[args[0]], args[1:])
        pending = runner.invoke(approve_cmd, ["--pending"])

        assert result.exit_code == 1, result.output
        assert manifest.read_bytes() == before, result.output
        assert "Run 'apm install' to generate apm.lock.yaml" in " ".join(result.output.split())
        assert "acme:" not in pending.output, pending.output

    def test_approve_specific_package(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["risky-pkg"])

        assert result.exit_code == 0
        assert "Approved" in result.output
        assert "risky-pkg" in result.output

        # Verify manifest was updated (unified executables.allow noun)
        from apm_cli.utils.yaml_io import load_yaml

        data = load_yaml(project / "apm.yml")
        assert "executables" in data
        # Pins bind content, so the stored key is version-blind (#3902).
        grant = data["executables"]["allow"]["risky-pkg"]
        assert all(pin.startswith("sha256:") for pin in grant["hooks"].values())

    def test_approve_all(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["--all"])

        assert result.exit_code == 0
        assert "Approved" in result.output

        from apm_cli.utils.yaml_io import load_yaml

        data = load_yaml(project / "apm.yml")
        allow = data["executables"]["allow"]
        assert "risky-pkg" in allow
        assert allow["tool-pkg"] == {"bin": True}

    def test_approve_nonexistent_package(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["nonexistent"])

        # Approving nothing exits 1 (#4154).
        assert result.exit_code == 1
        assert "not found" in result.output

    def test_approve_safe_package_no_executables(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["safe-pkg"])

        # Approving nothing exits 1 (#4154).
        assert result.exit_code == 1
        # safe-pkg has no executables so _scan_installed_packages skips it
        assert "not found" in result.output

    def test_approve_no_args_errors(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, [])

        assert result.exit_code == 2  # click usage error (#4262)

    def test_deny_package(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import deny_cmd

        project = self._setup_project(tmp_path)
        manifest = project / "apm.yml"
        manifest.write_text(
            "name: test\nallowExecutables:\n"
            "  risky-pkg#2.0.0:\n    hooks: true\n"
            "  tool-pkg#1.0.0:\n    bin: true\n"
        )
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(deny_cmd, ["risky-pkg"])

        assert result.exit_code == 0
        assert "Denied" in result.output

        from apm_cli.utils.yaml_io import load_yaml

        data = load_yaml(manifest)
        # deny migrates the legacy alias onto the unified noun
        deny = data["executables"]["deny"]
        assert "risky-pkg#2.0.0" in deny
        # tool-pkg should remain allowed, not denied
        assert "tool-pkg#1.0.0" in data["executables"]["allow"]
        assert "tool-pkg#1.0.0" not in deny

    def test_deny_nonexistent_package(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import deny_cmd

        project = self._setup_project(tmp_path)
        manifest = project / "apm.yml"
        manifest.write_text("name: test\nallowExecutables:\n  pkg#1:\n    hooks: true\n")
        monkeypatch.chdir(project)

        runner = CliRunner()
        before = manifest.read_bytes()
        result = runner.invoke(deny_cmd, ["missing"])

        # A deny that matches no installed package is refused, never recorded (#4189).
        assert result.exit_code == 1
        assert "not found" in result.output
        assert manifest.read_bytes() == before

    def test_approve_no_manifest_errors(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        monkeypatch.chdir(tmp_path)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["--pending"])

        assert result.exit_code == 1
        assert "No apm.yml" in result.output

    def test_deny_no_manifest_errors(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import deny_cmd

        monkeypatch.chdir(tmp_path)

        runner = CliRunner()
        result = runner.invoke(deny_cmd, ["pkg"])

        assert result.exit_code == 1
        assert "No apm.yml" in result.output

    def test_approve_all_already_approved(self, tmp_path: Path, monkeypatch) -> None:
        from click.testing import CliRunner

        from apm_cli.commands.approve import approve_cmd

        project = self._setup_project(tmp_path)
        manifest = project / "apm.yml"
        manifest.write_text(
            "name: test\nallowExecutables:\n"
            "  risky-pkg#2.0.0:\n    hooks: true\n"
            "  tool-pkg#1.0.0:\n    bin: true\n"
        )
        monkeypatch.chdir(project)

        runner = CliRunner()
        result = runner.invoke(approve_cmd, ["--all"])

        assert result.exit_code == 0
        assert "already approved" in result.output
