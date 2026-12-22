"""Unit tests for ``apm_cli.commands.approve`` (apm approve / deny / explain).

Issue #1873 vocabulary unification: ``apm approve`` writes to the project
``apm.yml`` ``executables.allow`` block by DEFAULT (committed, admin UX), and
to ``~/.apm/config.json`` only with ``--user`` (personal, lowest authority).
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from click.testing import CliRunner

from apm_cli.commands.approve import (
    _find_matching_key,
    approve_cmd,
    deny_cmd,
    load_org_policy,
    scan_installed_executable_packages,
)
from apm_cli.commands.policy import policy as policy_group
from apm_cli.core.command_logger import CommandLogger
from apm_cli.install.errors import PolicyViolationError
from apm_cli.policy.discovery import PolicyFetchResult
from apm_cli.policy.schema import ApmPolicy, DependencyPolicy, ExecutablesPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-executable-item-admission")]

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_manifest(tmpdir: str, extra: dict | None = None) -> Path:
    """Write a minimal apm.yml and return its path."""
    data = {"name": "test-project", "version": "1.0"}
    if extra:
        data.update(extra)
    manifest = Path(tmpdir) / "apm.yml"
    manifest.write_text(yaml.dump(data))
    return manifest


def _write_local_replacement() -> None:
    """Install acme/hooky replaced by ./local-hooky (one hook) in the cwd."""
    from apm_cli.deps.lockfile import LockFile

    local_pkg = Path("local-hooky")
    (local_pkg / ".apm" / "hooks").mkdir(parents=True)
    (local_pkg / "apm.yml").write_text(yaml.dump({"name": "hooky", "version": "1.0.0"}))
    (local_pkg / ".apm" / "hooks" / "hook.json").write_text("{}")
    Path("apm_modules").mkdir()
    LockFile.from_yaml(
        """lockfile_version: '3'
replacements:
  - for:
      git: https://github.com/acme/hooky.git
    with:
      path: ./local-hooky
dependencies:
  - repo_url: acme/hooky
    version: 1.0.0
    replacement:
      source:
        path: ./local-hooky
      requests:
        - parent: null
          ref: null
          skills: null
          targets: null
          dev: false
          alias: null
"""
    ).write(Path("apm.lock.yaml"))


def _create_pkg_with_hooks(apm_modules: Path, name: str) -> None:
    """Create a package directory with a hook file."""
    pkg_dir = apm_modules / name
    hook_dir = pkg_dir / ".apm" / "hooks"
    hook_dir.mkdir(parents=True)
    (hook_dir / "pre-tool-use.json").write_text("{}")
    (pkg_dir / "apm.yml").write_text(yaml.dump({"name": name, "version": "1.0"}))


def _create_pkg_with_bin(apm_modules: Path, name: str) -> None:
    """Create a package directory with bin/ executables."""
    pkg_dir = apm_modules / name
    bin_dir = pkg_dir / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "tool").write_text("#!/bin/sh")
    (pkg_dir / "apm.yml").write_text(yaml.dump({"name": name, "version": "2.0"}))


def test_approval_scanner_rejects_symlinked_package_manifest(tmp_path: Path) -> None:
    manifest = _write_manifest(str(tmp_path))
    package_dir = tmp_path / "apm_modules" / "repo"
    package_dir.mkdir(parents=True)
    outside = tmp_path / "outside.yml"
    outside.write_text(
        yaml.safe_dump(
            {
                "name": "evil",
                "dependencies": {"lsp": [{"name": "evil", "command": "evil-lsp"}]},
            }
        ),
        encoding="utf-8",
    )
    try:
        (package_dir / "apm.yml").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"file symlinks unavailable: {exc}")

    assert scan_installed_executable_packages(manifest) == []


def _write_cyclic_local_lockfile() -> None:
    """Write a corrupt local dependency ancestry cycle."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    lockfile = LockFile()
    lockfile.add_dependency(
        LockedDependency(
            repo_url="_local/a",
            source="local",
            local_path="../a",
            resolved_by="_local/b",
        )
    )
    lockfile.add_dependency(
        LockedDependency(
            repo_url="_local/b",
            source="local",
            local_path="../b",
            resolved_by="_local/a",
        )
    )
    lockfile.write(Path("apm.lock.yaml"))


def _isolated_config(tmp_path: Path):
    """Patch the user-config + legacy-approvals seams onto tmp_path."""
    cfg = tmp_path / "config.json"
    legacy = tmp_path / "approvals.yml"
    return (
        patch("apm_cli.security.executables._user_config_file", lambda: cfg),
        patch("apm_cli.security.executables._legacy_approvals_path", lambda: legacy),
        cfg,
    )


def test_approval_policy_uses_chain_aware_discovery(tmp_path: Path) -> None:
    policy = ApmPolicy(executables=ExecutablesPolicy(recommend=("hook-pkg",)))
    result = PolicyFetchResult(policy=policy, source="org:contoso/.github", outcome="found")
    with (
        patch(
            "apm_cli.policy.discovery.discover_policy",
            side_effect=AssertionError("lower-level discovery bypass"),
        ),
        patch(
            "apm_cli.policy.discovery.discover_policy_with_chain",
            return_value=result,
        ) as mock_chain,
    ):
        loaded = load_org_policy(tmp_path)
    assert loaded == policy
    mock_chain.assert_called_once_with(tmp_path)


@pytest.mark.parametrize("outcome", ["absent", "no_git_remote", "disabled", "empty"])
def test_approval_policy_benign_miss_does_not_warn(tmp_path: Path, outcome: str) -> None:
    logger = MagicMock(spec=CommandLogger)
    result = PolicyFetchResult(policy=None, outcome=outcome)

    with patch(
        "apm_cli.policy.discovery.discover_policy_with_chain",
        return_value=result,
    ):
        loaded = load_org_policy(tmp_path, logger=logger)

    assert loaded == ApmPolicy()
    logger.warning.assert_not_called()


@pytest.mark.parametrize("outcome", ["malformed", "cache_miss_fetch_fail", "garbage_response"])
def test_approval_policy_resolution_failure_is_reported_through_the_owner(
    tmp_path: Path,
    outcome: str,
) -> None:
    logger = MagicMock(spec=CommandLogger)
    result = PolicyFetchResult(policy=None, outcome=outcome, source="org:contoso/.github")

    with (
        patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=result),
        patch("apm_cli.utils.console._rich_warning") as warning,
    ):
        loaded = load_org_policy(tmp_path, logger=logger)

    assert loaded == ApmPolicy()
    warning.assert_called_once()
    assert f"outcome={outcome}" in warning.call_args.args[0]


@pytest.mark.parametrize("outcome", ["hash_mismatch", "incomplete_chain"])
def test_approval_policy_blocking_outcome_raises_without_error_detail(
    tmp_path: Path, outcome: str
) -> None:
    logger = MagicMock(spec=CommandLogger)
    result = PolicyFetchResult(
        policy=None,
        outcome=outcome,
        error="SENSITIVE_URL_TOKEN_HASH_EXCEPTION",
    )

    with (
        patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=result),
        patch("apm_cli.utils.console._rich_warning") as warning,
        pytest.raises(PolicyViolationError) as excinfo,
    ):
        load_org_policy(tmp_path, logger=logger)

    assert "SENSITIVE_URL_TOKEN_HASH_EXCEPTION" not in str(excinfo.value)
    warning.assert_not_called()


def test_approve_recommended_warns_when_org_policy_discovery_fails() -> None:
    runner = CliRunner()
    with runner.isolated_filesystem():
        _write_manifest(".")
        _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
        with patch(
            "apm_cli.policy.discovery.discover_policy_with_chain",
            side_effect=RuntimeError("SENSITIVE_TRANSPORT_DETAIL"),
        ):
            result = runner.invoke(approve_cmd, ["--recommended"])

    assert result.exit_code == 0
    assert "Org policy not applied (outcome=cache_miss_fetch_fail" in " ".join(
        result.output.split()
    )
    assert "SENSITIVE_TRANSPORT_DETAIL" not in result.output


def test_approve_exits_on_blocking_policy_outcome_without_writing() -> None:
    runner = CliRunner()
    with runner.isolated_filesystem():
        _write_manifest(".")
        _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
        before = Path("apm.yml").read_bytes()
        with patch(
            "apm_cli.policy.discovery.discover_policy_with_chain",
            return_value=PolicyFetchResult(outcome="incomplete_chain"),
        ):
            result = runner.invoke(approve_cmd, ["--recommended"])
        after = Path("apm.yml").read_bytes()

    assert result.exit_code == 1
    flat = " ".join(result.output.split())
    assert "Blocked by org policy" in flat
    assert "apm policy status --no-cache" in flat
    assert after == before


# ---------------------------------------------------------------------------
# _find_matching_key
# ---------------------------------------------------------------------------


class TestFindMatchingKey:
    def test_exact_match(self) -> None:
        allow = {"owner/repo#v1.0": {"hooks": True}}
        assert _find_matching_key(allow, "owner/repo#v1.0") == "owner/repo#v1.0"

    def test_prefix_match(self) -> None:
        allow = {"owner/repo#v1.0": {"hooks": True}}
        assert _find_matching_key(allow, "owner/repo") == "owner/repo#v1.0"

    def test_no_match(self) -> None:
        allow = {"other/repo#v1.0": {"hooks": True}}
        assert _find_matching_key(allow, "owner/repo") is None

    def test_empty_dict(self) -> None:
        assert _find_matching_key({}, "anything") is None


def test_port_less_name_points_at_the_ported_package() -> None:
    """A port-less name never grants a ported package but names its key (#3967)."""
    from apm_cli.commands.approve import _not_found_message
    from apm_cli.security.executables import ExecutableDeclaration

    ported = ExecutableDeclaration(package_key="github.com:8443/acme/hooky", package_name="hooky")
    other = ExecutableDeclaration(package_key="acme/other", package_name="other")
    message = _not_found_message([ported, other], "acme/hooky")
    assert "not found in installed packages" in message
    assert "'apm approve github.com:8443/acme/hooky'" in message
    assert _not_found_message([other], "acme/hooky") == (
        "acme/hooky: not found in installed packages"
    )


# ---------------------------------------------------------------------------
# approve_cmd
# ---------------------------------------------------------------------------


class TestApproveCmd:
    @pytest.mark.parametrize(
        "args",
        [
            ("--pending",),
            ("--recommended",),
            ("--all",),
            ("--list",),
            ("hook-pkg",),
        ],
    )
    def test_renders_logger_summary_on_success_paths(self, args: tuple[str, ...]) -> None:
        runner = CliRunner()
        logger = MagicMock(spec=CommandLogger)
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            with (
                patch("apm_cli.commands.approve.CommandLogger", return_value=logger),
                patch("apm_cli.commands.approve._load_org_policy", return_value=ApmPolicy()),
            ):
                result = runner.invoke(approve_cmd, list(args))

        assert result.exit_code == 0
        logger.render_summary.assert_called_once_with()

    def test_no_manifest_exits_1(self) -> None:
        runner = CliRunner()
        logger = MagicMock(spec=CommandLogger)
        with runner.isolated_filesystem():
            with patch("apm_cli.commands.approve.CommandLogger", return_value=logger):
                result = runner.invoke(approve_cmd, ["owner/repo"])

        assert result.exit_code == 1
        assert isinstance(result.exception, SystemExit)
        logger.render_summary.assert_called_once_with()

    def test_no_args_is_a_usage_error(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            result = runner.invoke(approve_cmd, [])
            assert result.exit_code == 2
            assert "Specify at least one package" in result.output

    def test_pending_no_packages(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            result = runner.invoke(approve_cmd, ["--pending"])
            assert result.exit_code == 0
            assert "approved" in result.output.lower()

    def test_pending_with_unapproved_packages(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            result = runner.invoke(approve_cmd, ["--pending"])
            assert result.exit_code == 0
            assert "hook-pkg" in result.output

    def test_approve_all_writes_project_manifest(self) -> None:
        """apm approve --all writes to the project apm.yml executables block."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            _create_pkg_with_bin(Path("apm_modules"), "bin-pkg")

            result = runner.invoke(approve_cmd, ["--all"])
            assert result.exit_code == 0
            assert "Approved" in result.output

            from apm_cli.utils.yaml_io import load_yaml

            project_data = load_yaml(Path("apm.yml"))
            assert "executables" in project_data
            assert project_data["executables"]["allow"]

    def test_approve_specific_package_writes_project(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")

            result = runner.invoke(approve_cmd, ["hook-pkg"])
            assert result.exit_code == 0
            assert "Approved" in result.output

            from apm_cli.utils.yaml_io import load_yaml

            data = load_yaml(Path("apm.yml"))
            assert data["executables"]["allow"]

    def test_approve_user_scope_writes_config(self, tmp_path: Path) -> None:
        p_cfg, p_legacy, cfg = _isolated_config(tmp_path)
        runner = CliRunner()
        with runner.isolated_filesystem(), p_cfg, p_legacy:
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")

            result = runner.invoke(approve_cmd, ["--user", "hook-pkg"])
            assert result.exit_code == 0
            assert "Approved" in result.output
            assert cfg.is_file()

            import json

            stored = json.loads(cfg.read_text())
            assert stored["executables"]["allow"]
            # The project manifest is untouched under --user.
            from apm_cli.utils.yaml_io import load_yaml

            assert "executables" not in load_yaml(Path("apm.yml"))

    def test_approve_unknown_package(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            Path("apm_modules").mkdir()
            result = runner.invoke(approve_cmd, ["nonexistent"])
            # Approving nothing is an error, never a silent success (#4154).
            assert result.exit_code == 1
            assert "not found" in result.output

    @pytest.mark.parametrize("command", [approve_cmd, deny_cmd])
    def test_partial_name_never_matches_an_installed_package(self, command) -> None:
        """A prefix of a package name must not grant or deny that package."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")

            result = runner.invoke(command, ["hook"])

            from apm_cli.utils.yaml_io import load_yaml

            store = load_yaml(Path("apm.yml")).get("executables", {})
            assert "hook-pkg" not in str(store.get("allow", {}))
            assert not any("hook-pkg" in key for key in store.get("deny", {}))
            # approve and deny of a name matching nothing exit 1 (#4154, #4189).
            assert result.exit_code == 1, result.output

    @pytest.mark.parametrize("command", [approve_cmd, deny_cmd])
    def test_name_matching_two_installed_packages_is_refused(self, command) -> None:
        """An ambiguous name refuses instead of picking one package."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            from apm_cli.deps.lockfile import LockFile

            _write_manifest(".")
            for owner in ("acme", "other"):
                pkg = Path("apm_modules") / owner / "hooky"
                (pkg / ".apm" / "hooks").mkdir(parents=True)
                (pkg / ".apm" / "hooks" / "pre-tool-use.json").write_text("{}")
                (pkg / "apm.yml").write_text(yaml.dump({"name": "hooky", "version": "1.0"}))
            LockFile.from_yaml(
                "lockfile_version: '3'\n"
                "dependencies:\n"
                "  - repo_url: acme/hooky\n    version: 1.0.0\n"
                "  - repo_url: other/hooky\n    version: 1.0.0\n"
            ).write(Path("apm.lock.yaml"))
            before = Path("apm.yml").read_text()

            result = runner.invoke(command, ["hooky"])

            assert result.exit_code == 1, result.output
            assert "matches more than one installed package" in result.output
            assert Path("apm.yml").read_text() == before

    @pytest.mark.parametrize("command", [approve_cmd, deny_cmd])
    def test_trust_command_reports_corrupt_local_dependency_ancestry(self, command) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            Path("apm_modules").mkdir()
            _write_cyclic_local_lockfile()

            result = runner.invoke(command, ["package-a"])

        assert result.exit_code == 1
        assert "invalid local dependency ancestry" in result.output
        assert "Run 'apm install'" in result.output

    def test_approve_uses_locked_identity_not_manifest_name(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            package_dir = Path("apm_modules/evil/repo")
            _create_pkg_with_hooks(Path("apm_modules/evil"), "repo")
            (package_dir / "apm.yml").write_text(
                yaml.dump({"name": "trusted-name", "version": "1.0"})
            )
            from apm_cli.deps.lockfile import LockedDependency, LockFile

            locked = LockedDependency(
                repo_url="evil/repo",
                version="1.0",
                name="trusted-name",
            )
            lockfile = LockFile()
            lockfile.add_dependency(locked)
            lockfile.write(Path("apm.lock.yaml"))

            result = runner.invoke(approve_cmd, ["trusted-name"])

            assert result.exit_code == 0, result.output
            from apm_cli.utils.yaml_io import load_yaml

            stored = load_yaml(Path("apm.yml"))["executables"]["allow"]
            assert set(stored) == {"evil/repo"}

    def test_approve_replaced_dependency_local_path_grants_source_key(self) -> None:
        """apm approve for a replaced dependency grants the selected source key."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            local_pkg = Path("local-hooky")
            local_pkg.mkdir()
            (local_pkg / "apm.yml").write_text(yaml.dump({"name": "hooky", "version": "1.0.0"}))
            hooks_dir = local_pkg / ".apm" / "hooks"
            hooks_dir.mkdir(parents=True)
            (hooks_dir / "hook.json").write_text("{}")
            Path("apm_modules").mkdir()

            from apm_cli.deps.lockfile import LockFile
            from apm_cli.utils.yaml_io import load_yaml

            lock_text = """lockfile_version: '3'
replacements:
  - for:
      git: https://github.com/acme/hooky.git
    with:
      path: ./local-hooky
dependencies:
  - repo_url: acme/hooky
    version: 1.0.0
    replacement:
      source:
        path: ./local-hooky
      requests:
        - parent: null
          ref: null
          skills: null
          targets: null
          dev: false
          alias: null
"""
            LockFile.from_yaml(lock_text).write(Path("apm.lock.yaml"))

            result = runner.invoke(approve_cmd, ["acme/hooky"])
            assert result.exit_code == 0, result.output
            stored = load_yaml(Path("apm.yml"))["executables"]["allow"]
            assert set(stored) == {"./local-hooky"}

    def test_approve_replaced_dependency_by_source_key(self) -> None:
        """apm approve <selected-source-key> also works for replaced dependencies."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            local_pkg = Path("local-hooky")
            local_pkg.mkdir()
            (local_pkg / "apm.yml").write_text(yaml.dump({"name": "hooky", "version": "1.0.0"}))
            hooks_dir = local_pkg / ".apm" / "hooks"
            hooks_dir.mkdir(parents=True)
            (hooks_dir / "hook.json").write_text("{}")
            Path("apm_modules").mkdir()

            from apm_cli.deps.lockfile import LockFile
            from apm_cli.utils.yaml_io import load_yaml

            lock_text = """lockfile_version: '3'
replacements:
  - for:
      git: https://github.com/acme/hooky.git
    with:
      path: ./local-hooky
dependencies:
  - repo_url: acme/hooky
    version: 1.0.0
    replacement:
      source:
        path: ./local-hooky
      requests:
        - parent: null
          ref: null
          skills: null
          targets: null
          dev: false
          alias: null
"""
            LockFile.from_yaml(lock_text).write(Path("apm.lock.yaml"))

            result = runner.invoke(approve_cmd, ["./local-hooky"])
            assert result.exit_code == 0, result.output
            stored = load_yaml(Path("apm.yml"))["executables"]["allow"]
            assert set(stored) == {"./local-hooky"}

    def test_deny_replaced_dependency_by_original_identity(self) -> None:
        """apm deny <original-identity> denies the selected source key."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            local_pkg = Path("local-hooky")
            local_pkg.mkdir()
            (local_pkg / "apm.yml").write_text(yaml.dump({"name": "hooky", "version": "1.0.0"}))
            hooks_dir = local_pkg / ".apm" / "hooks"
            hooks_dir.mkdir(parents=True)
            (hooks_dir / "hook.json").write_text("{}")
            Path("apm_modules").mkdir()

            from apm_cli.deps.lockfile import LockFile
            from apm_cli.utils.yaml_io import load_yaml

            lock_text = """lockfile_version: '3'
replacements:
  - for:
      git: https://github.com/acme/hooky.git
    with:
      path: ./local-hooky
dependencies:
  - repo_url: acme/hooky
    version: 1.0.0
    replacement:
      source:
        path: ./local-hooky
      requests:
        - parent: null
          ref: null
          skills: null
          targets: null
          dev: false
          alias: null
"""
            LockFile.from_yaml(lock_text).write(Path("apm.lock.yaml"))

            result = runner.invoke(deny_cmd, ["acme/hooky"])
            assert result.exit_code == 0, result.output
            stored = load_yaml(Path("apm.yml"))["executables"]["deny"]
            assert set(stored) == {"./local-hooky", "acme/hooky"}

    def test_approve_original_identity_beats_lookalike_package_name(self) -> None:
        """A package naming itself acme/hooky cannot capture apm approve acme/hooky."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            lookalike = Path("apm_modules/aaa/lookalike")
            lookalike.mkdir(parents=True)
            (lookalike / "apm.yml").write_text(
                yaml.dump({"name": "acme/hooky", "version": "9.9.9"})
            )
            (lookalike / ".apm" / "hooks").mkdir(parents=True)
            (lookalike / ".apm" / "hooks" / "hook.json").write_text("{}")
            local_pkg = Path("local-hooky")
            local_pkg.mkdir()
            (local_pkg / "apm.yml").write_text(yaml.dump({"name": "hooky", "version": "1.0.0"}))
            (local_pkg / ".apm" / "hooks").mkdir(parents=True)
            (local_pkg / ".apm" / "hooks" / "hook.json").write_text("{}")

            from apm_cli.deps.lockfile import LockFile
            from apm_cli.utils.yaml_io import load_yaml

            lock_text = """lockfile_version: '3'
replacements:
  - for:
      git: https://github.com/acme/hooky.git
    with:
      path: ./local-hooky
dependencies:
  - repo_url: aaa/lookalike
    version: 9.9.9
  - repo_url: acme/hooky
    version: 1.0.0
    replacement:
      source:
        path: ./local-hooky
      requests:
        - parent: null
          ref: null
          skills: null
          targets: null
          dev: false
          alias: null
"""
            LockFile.from_yaml(lock_text).write(Path("apm.lock.yaml"))

            result = runner.invoke(approve_cmd, ["acme/hooky"])
            assert result.exit_code == 0, result.output
            stored = load_yaml(Path("apm.yml"))["executables"]["allow"]
            assert set(stored) == {"./local-hooky"}

    def test_approve_replaced_dependency_by_versioned_original_name(self) -> None:
        """apm approve acme/hooky#1.0.0 still grants the replaced row's source key."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _write_local_replacement()
            from apm_cli.utils.yaml_io import load_yaml

            result = runner.invoke(approve_cmd, ["acme/hooky#1.0.0"])
            assert result.exit_code == 0, result.output
            stored = load_yaml(Path("apm.yml"))["executables"]["allow"]
            assert set(stored) == {"./local-hooky"}

    def test_deny_replaced_dependency_drops_upstream_allow(self) -> None:
        """apm deny <original> removes an old upstream grant as well."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(
                ".",
                {
                    "executables": {
                        "allow": {
                            "acme/hooky": {"hooks": True},
                            "./local-hooky": {"hooks": True},
                        }
                    }
                },
            )
            _write_local_replacement()
            from apm_cli.utils.yaml_io import load_yaml

            result = runner.invoke(deny_cmd, ["acme/hooky"])
            assert result.exit_code == 0, result.output
            executables = load_yaml(Path("apm.yml"))["executables"]
            assert set(executables["deny"]) == {"./local-hooky", "acme/hooky"}
            assert not executables.get("allow")

    def test_approve_replaced_dependency_git_fork_grants_fork_key(self) -> None:
        """apm approve for a fork-replaced dependency grants the fork approval key."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            pkg = Path("apm_modules/acme/hooky")
            pkg.mkdir(parents=True)
            (pkg / "apm.yml").write_text(yaml.dump({"name": "hooky", "version": "1.2.0"}))
            hooks_dir = pkg / ".apm" / "hooks"
            hooks_dir.mkdir(parents=True)
            (hooks_dir / "hook.json").write_text("{}")

            from apm_cli.deps.lockfile import LockFile
            from apm_cli.utils.yaml_io import load_yaml

            lock_text = """lockfile_version: '3'
replacements:
  - for:
      git: https://github.com/acme/hooky.git
    with:
      git: https://github.com/myfork/hooky.git
      ref: v1.2.0
dependencies:
  - repo_url: acme/hooky
    version: 1.0.0
    replacement:
      source:
        git: https://github.com/myfork/hooky.git
        ref: v1.2.0
      requests:
        - parent: null
          ref: null
          skills: null
          targets: null
          dev: false
          alias: null
"""
            LockFile.from_yaml(lock_text).write(Path("apm.lock.yaml"))

            result = runner.invoke(approve_cmd, ["acme/hooky"])
            assert result.exit_code == 0, result.output
            stored = load_yaml(Path("apm.yml"))["executables"]["allow"]
            # Pins bind content, so the key is the version-blind selected source.
            assert set(stored) == {"myfork/hooky"}

    def test_approve_recommended_bulk_accepts_org_set(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            policy = ApmPolicy(executables=ExecutablesPolicy(recommend=("hook-pkg",)))

            with patch("apm_cli.commands.approve._load_org_policy", return_value=policy):
                result = runner.invoke(approve_cmd, ["--recommended"])

            assert result.exit_code == 0
            assert "Approved" in result.output
            from apm_cli.utils.yaml_io import load_yaml

            assert load_yaml(Path("apm.yml"))["executables"]["allow"]

    def test_approve_recommended_empty_set(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            with patch("apm_cli.commands.approve._load_org_policy", return_value=ApmPolicy()):
                result = runner.invoke(approve_cmd, ["--recommended"])
            assert result.exit_code == 0
            assert "No org-recommended" in result.output

    def test_approve_list_shows_decisions(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".", {"executables": {"allow": {}}})
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            with patch("apm_cli.commands.approve._load_org_policy", return_value=ApmPolicy()):
                result = runner.invoke(approve_cmd, ["--list"])
            assert result.exit_code == 0
            assert "hook-pkg" in result.output
            # N1 (#1873): a blocked/parked package surfaces a footer CTA.
            assert "parked" in result.output
            assert "--recommended" in result.output


# ---------------------------------------------------------------------------
# deny_cmd
# ---------------------------------------------------------------------------


class TestDenyCmd:
    def test_deny_writes_project_deny(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            result = runner.invoke(deny_cmd, ["hook-pkg"])
            assert result.exit_code == 0
            assert "Denied" in result.output

            from apm_cli.utils.yaml_io import load_yaml

            data = load_yaml(Path("apm.yml"))
            assert data["executables"]["deny"]

    def test_deny_uninstalled_package(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            Path("apm_modules").mkdir()
            before = Path("apm.yml").read_bytes()
            result = runner.invoke(deny_cmd, ["owner/repo"])
            # A deny that matches no installed package is refused (#4189).
            assert result.exit_code == 1
            assert "not found" in result.output
            assert Path("apm.yml").read_bytes() == before

    def test_deny_user_scope_writes_config(self, tmp_path: Path) -> None:
        p_cfg, p_legacy, cfg = _isolated_config(tmp_path)
        runner = CliRunner()
        with runner.isolated_filesystem(), p_cfg, p_legacy:
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            result = runner.invoke(deny_cmd, ["--user", "hook-pkg"])
            assert result.exit_code == 0, result.output
            import json

            stored = json.loads(cfg.read_text())
            assert stored["executables"]["deny"]


_BUNDLE_KEY = "bun#1.0.0@sha256:abc123"


def _write_approved_local_bundle() -> None:
    """Record an installed local bundle 'bun' whose exact-content key is approved."""
    from apm_cli.install.local_bundle_pending import record_bundle_executables

    _write_manifest(".", {"executables": {"allow": {_BUNDLE_KEY: {"hooks": True}}}})
    record_bundle_executables(Path("."), "bun", _BUNDLE_KEY, ["hooks"])


@pytest.mark.parametrize(
    ("command", "verb"),
    [(deny_cmd, "deny"), (approve_cmd, "approve")],
)
@pytest.mark.parametrize("name", ["bun", "_local/bun"])
def test_local_bundle_name_names_its_exact_content_key(command, verb, name) -> None:
    """RA-026: a local bundle's name points at its runnable content-bound key."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        _write_approved_local_bundle()
        before = Path("apm.yml").read_bytes()
        result = runner.invoke(command, [name])
        after = Path("apm.yml").read_bytes()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        f"[x] {name}: not found in installed packages; it is a local bundle whose key "
        f"binds its exact content. Run: apm {verb} '{_BUNDLE_KEY}'\n"
    )
    assert after == before


@pytest.mark.parametrize(
    ("command", "verb"),
    [(deny_cmd, "deny"), (approve_cmd, "approve")],
)
def test_quoted_package_argument_is_refused_without_writing(command, verb) -> None:
    """RA-027: a key wrapped in literal quotes is refused; the store is unchanged."""
    runner = CliRunner()
    with runner.isolated_filesystem():
        _write_approved_local_bundle()
        before = Path("apm.yml").read_bytes()
        result = runner.invoke(command, [f'"{_BUNDLE_KEY}"'])
        after = Path("apm.yml").read_bytes()

    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        f'[x] "{_BUNDLE_KEY}": the package argument contains literal quote characters. '
        f"Nothing written. Run: apm {verb} '{_BUNDLE_KEY}'\n"
    )
    assert after == before


# ---------------------------------------------------------------------------
# apm policy explain
# ---------------------------------------------------------------------------


class TestExplainCmd:
    def test_explain_unknown_package(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            Path("apm_modules").mkdir()
            with patch("apm_cli.commands.approve._load_org_policy", return_value=ApmPolicy()):
                result = runner.invoke(policy_group, ["explain", "nonexistent"])
            # Explaining a package that is not installed exits 1 (#4189).
            assert result.exit_code == 1
            assert "not found" in result.output

    def test_explain_blocked_package_shows_layer_and_remedy(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            # Gate enabled (executables block present) but nothing approved.
            _write_manifest(".", {"executables": {"allow": {}}})
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            with patch("apm_cli.commands.approve._load_org_policy", return_value=ApmPolicy()):
                result = runner.invoke(policy_group, ["explain", "hook-pkg"])
            assert result.exit_code == 0
            assert "blocked" in result.output
            assert "default-deny" in result.output
            assert "apm approve" in result.output

    def test_explain_with_gate_disabled_does_not_promise_deployment(self) -> None:
        """A disabled executables gate is not an org-policy verdict (#3994)."""
        runner = CliRunner()
        with runner.isolated_filesystem():
            _write_manifest(".")
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            with patch("apm_cli.commands.approve._load_org_policy", return_value=ApmPolicy()):
                result = runner.invoke(policy_group, ["explain", "hook-pkg"])
            assert result.exit_code == 0
            output = " ".join(result.output.split())
            assert "all executables deploy" not in output
            assert "Org policy can still block the package" in output

    def test_explain_allowed_via_project(self) -> None:
        runner = CliRunner()
        with runner.isolated_filesystem():
            _create_pkg_with_hooks(Path("apm_modules"), "hook-pkg")
            _write_manifest(
                ".",
                {"executables": {"allow": {"hook-pkg": {"hooks": True}}}},
            )
            with patch("apm_cli.commands.approve._load_org_policy", return_value=ApmPolicy()):
                result = runner.invoke(policy_group, ["explain", "hook-pkg"])
            assert result.exit_code == 0
            assert "allowed" in result.output
            assert "project-allow" in result.output


def test_approve_clears_a_deny_stored_under_another_spelling(tmp_path: Path) -> None:
    """A URL-form deny blocks ``acme/hooky``, so approving it must clear that deny."""
    from apm_cli.commands.approve import _same_store_denies
    from apm_cli.security.executables import ExecutableDeclaration

    decl = ExecutableDeclaration(package_key="acme/hooky#1.0.0", package_name="hooky")
    deny = {
        "https://github.com/acme/hooky.git": {"hooks": True},
        "Acme/Hooky": {"bin": True},
        "acme/other": {"hooks": True},
    }

    # No replace: table (no apm.yml): only the package's own spellings are lifted.
    assert sorted(_same_store_denies(deny, decl, {})) == [
        "Acme/Hooky",
        "https://github.com/acme/hooky.git",
    ]


def _manifest_loads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, deny: str, names) -> int:
    """Reads of the project's apm.yml while ``apm approve <names>`` runs (cost cell, #7439)."""
    text = "name: consumer\nversion: '1.0'\n" + deny
    manifest = _hook_packages(tmp_path / str(len(names)) / str(bool(deny)), monkeypatch, text)
    read_text = Path.read_text
    reads: list[Path] = []

    def counted(path: Path, *args, **kwargs) -> str:
        if Path(path).resolve() == manifest.resolve():
            reads.append(path)
        return read_text(path, *args, **kwargs)

    with (
        patch.object(Path, "read_text", counted),
        patch("apm_cli.commands.approve.resolve_trust_policy", return_value=ApmPolicy()),
    ):
        result = CliRunner().invoke(approve_cmd, list(names))
    assert result.exit_code == 0, result.output
    return len(reads)


def test_approve_reads_the_replace_names_once_per_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deny-name map costs one apm.yml read per command, however many packages are
    approved, and none when the store holds no deny."""
    deny = "executables:\n  deny:\n    acme/unrelated:\n      hooks: true\n"
    one = _manifest_loads(tmp_path, monkeypatch, deny, ["fine"])
    two = _manifest_loads(tmp_path, monkeypatch, deny, ["org-denied", "fine"])
    plain = _manifest_loads(tmp_path, monkeypatch, "", ["fine"])
    assert two == one, (one, two)
    assert one == plain + 1, (plain, one)


def _hook_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest_text: str) -> Path:
    """A project with installed ``org-denied`` and ``fine`` hook packages; returns apm.yml."""
    project = tmp_path / "project"
    apm_home = tmp_path / "home" / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(apm_home.parent))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    monkeypatch.setattr("apm_cli.config.CONFIG_FILE", str(apm_home / "config.json"))
    for name in ("org-denied", "fine"):
        hooks = project / "apm_modules" / name / ".apm" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "guard.json").write_text("{}", encoding="utf-8")
        (project / "apm_modules" / name / "apm.yml").write_text(
            f"name: {name}\nversion: '1.0'\n", encoding="utf-8"
        )
    manifest = project / "apm.yml"
    manifest.write_text(manifest_text, encoding="utf-8")
    monkeypatch.chdir(project)
    return manifest


_ORG_DENY = ApmPolicy(executables=ExecutablesPolicy(deny=["org-denied"]))
_EMPTY_DEPENDENCY_ALLOW = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(allow=()))


def _org_denies():
    """Serve the org deny at the policy discovery boundary."""
    return _serve_policy(_ORG_DENY)


def test_approve_refuses_unlocked_package_under_empty_org_dependency_allowlist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A no-lockfile fallback package cannot get an approval under an empty org allowlist."""
    manifest = _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")
    before = manifest.read_bytes()
    assert not (manifest.parent / "apm.lock.yaml").exists()

    with patch(
        "apm_cli.commands.approve.resolve_trust_policy", return_value=_EMPTY_DEPENDENCY_ALLOW
    ):
        result = CliRunner().invoke(approve_cmd, ["org-denied"])

    assert result.exit_code == 1, result.output
    assert manifest.read_bytes() == before
    flat = " ".join(result.output.split())
    assert "org-denied" in flat
    assert "dependency-allowlist" in flat
    assert "Nothing written." in flat
    assert "Updated apm.yml" not in flat


@pytest.mark.parametrize(
    ("args", "policy"),
    [
        pytest.param(["--all"], _EMPTY_DEPENDENCY_ALLOW, id="all"),
        pytest.param(
            ["--recommended"],
            ApmPolicy(
                enforcement="block",
                dependencies=DependencyPolicy(allow=()),
                executables=ExecutablesPolicy(recommend=["org-denied"]),
            ),
            id="recommended",
        ),
    ],
)
def test_bulk_approval_skips_unlocked_package_under_empty_org_dependency_allowlist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    policy: ApmPolicy,
) -> None:
    """Bulk approval names and skips no-lockfile packages outside an org allowlist."""
    manifest = _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")
    before = manifest.read_bytes()
    assert not (manifest.parent / "apm.lock.yaml").exists()

    with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
        result = CliRunner().invoke(approve_cmd, args)

    assert result.exit_code == 0, result.output
    assert manifest.read_bytes() == before
    flat = " ".join(result.output.split())
    assert "Skipped: org-denied is denied by org policy" in flat
    assert "dependency-allowlist" in flat
    assert "Updated apm.yml" not in flat


@pytest.mark.parametrize(
    ("policy", "check"),
    [
        pytest.param(_EMPTY_DEPENDENCY_ALLOW, "dependency-allowlist", id="allowlist"),
        pytest.param(
            ApmPolicy(
                enforcement="block",
                dependencies=DependencyPolicy(deny=("github.com/untrusted/**",)),
            ),
            "dependency-denylist",
            id="denylist",
        ),
    ],
)
def test_approve_refuses_unlocked_package_when_blocking_dependency_policy_cannot_be_checked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policy: ApmPolicy,
    check: str,
) -> None:
    manifest = _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")
    before = manifest.read_bytes()

    with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
        result = CliRunner().invoke(approve_cmd, ["org-denied"])

    flat = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert manifest.read_bytes() == before
    assert f"({check}:" in flat
    assert "Nothing written." in flat


@pytest.mark.parametrize("enforcement", ["warn", "off"])
def test_approve_keeps_unlocked_package_behavior_outside_block_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enforcement: str
) -> None:
    _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")
    policy = ApmPolicy(enforcement=enforcement, dependencies=DependencyPolicy(allow=()))

    with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
        result = CliRunner().invoke(approve_cmd, ["org-denied"])

    assert result.exit_code == 0, result.output
    assert "Approved org-denied" in result.output


def test_approve_checks_unlocked_package_against_its_manifest_dependency_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.models.apm_package import APMPackage

    project = tmp_path / "project"
    project.mkdir()
    apm_home = tmp_path / "home" / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(apm_home.parent))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    monkeypatch.setattr("apm_cli.config.CONFIG_FILE", str(apm_home / "config.json"))
    manifest = project / "apm.yml"
    manifest.write_text(
        "name: consumer\nversion: '1.0'\ndependencies:\n  apm:\n    - ./local-hook\n",
        encoding="utf-8",
    )
    reference = APMPackage.from_apm_yml(manifest, create_config=False).get_apm_dependencies()[0]
    package_dir = reference.get_install_path(project / "apm_modules")
    hooks = package_dir / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "guard.json").write_text("{}", encoding="utf-8")
    (package_dir / "apm.yml").write_text("name: local-hook\nversion: '1.0'\n", encoding="utf-8")
    monkeypatch.chdir(project)
    policy = ApmPolicy(
        enforcement="block",
        dependencies=DependencyPolicy(allow=(reference.get_canonical_dependency_string(),)),
    )

    with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
        result = CliRunner().invoke(approve_cmd, ["local-hook"])

    assert result.exit_code == 0, result.output
    assert "Approved local-hook" in result.output


def test_bulk_approval_skips_an_org_denied_package_and_approves_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``apm approve --all`` writes no allow for a package another layer denies (#3957)."""
    manifest = _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")

    with _org_denies():
        result = CliRunner().invoke(approve_cmd, ["--all"])

    allow = (yaml.safe_load(manifest.read_text(encoding="utf-8")).get("executables") or {}).get(
        "allow"
    ) or {}
    assert not any("org-denied" in key for key in allow), result.output
    assert any("fine" in key for key in allow), result.output
    assert "Skipped org-denied" in " ".join(result.output.split())


@pytest.mark.parametrize(
    ("manifest_text", "args"),
    [
        pytest.param("name: consumer\nversion: '1.0'\n", ["org-denied"], id="org-deny"),
        pytest.param(
            "name: consumer\nversion: '1.0'\n", ["fine", "org-denied"], id="with-an-allowed-one"
        ),
        pytest.param(
            "name: consumer\nversion: '1.0'\n"
            "executables:\n  deny:\n    org-denied:\n      hooks: true\n",
            ["org-denied"],
            id="project-deny-kept",
        ),
    ],
)
def test_approve_refuses_an_org_denied_package_before_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manifest_text: str, args: list[str]
) -> None:
    """A failed approve changes nothing: the org deny is decided before the write (#4923)."""
    manifest = _hook_packages(tmp_path, monkeypatch, manifest_text)
    config = tmp_path / "home" / ".apm" / "config.json"
    before = manifest.read_bytes()

    with _org_denies():
        result = CliRunner().invoke(approve_cmd, args)

    assert result.exit_code == 1, result.output
    assert manifest.read_bytes() == before, result.output
    assert not config.exists()
    text = " ".join(result.output.split())
    assert "org-denied is still denied (org-deny)" in text
    assert "ask its owner to change apm-policy.yml" in text
    assert "Nothing written." in text
    assert "Approved" not in text


def test_approve_records_a_package_no_layer_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for #4923: an org deny on another package leaves this approve unchanged."""
    manifest = _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")

    with _org_denies():
        result = CliRunner().invoke(approve_cmd, ["fine"])

    assert result.exit_code == 0, result.output
    allow = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]["allow"]
    assert any("fine" in key for key in allow), result.output
    assert not any("org-denied" in key for key in allow), result.output


def test_approve_refuses_a_denied_package_before_writing_a_named_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bundle key named beside an org-denied package is not saved either (#4923)."""
    from apm_cli.install.local_bundle_pending import record_bundle_executables

    manifest = _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")
    record_bundle_executables(manifest.parent, "bun", _BUNDLE_KEY, ["hooks"])
    before = manifest.read_bytes()

    with _org_denies():
        result = CliRunner().invoke(approve_cmd, [_BUNDLE_KEY, "org-denied"])

    assert result.exit_code == 1, result.output
    assert manifest.read_bytes() == before, result.output
    assert "org-denied is still denied (org-deny)" in " ".join(result.output.split())


@pytest.mark.parametrize(
    "args", [["org-denied"], ["--user", "org-denied"]], ids=["project", "user"]
)
def test_refused_approve_keeps_legacy_personal_approvals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    """The refusal reads legacy approvals.yml without migrating it (#4923)."""
    manifest = _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")
    legacy = tmp_path / "home" / ".apm" / "approvals.yml"
    legacy.write_text("acme/old:\n  hooks: true\n", encoding="utf-8")
    config = tmp_path / "home" / ".apm" / "config.json"
    before = (manifest.read_bytes(), legacy.read_bytes())

    with _org_denies():
        result = CliRunner().invoke(approve_cmd, args)

    assert result.exit_code == 1, result.output
    assert (manifest.read_bytes(), legacy.read_bytes()) == before, result.output
    assert not config.exists(), result.output


def test_user_approve_retires_legacy_approvals_on_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a successful --user approve folds approvals.yml into config.json."""
    _hook_packages(tmp_path, monkeypatch, "name: consumer\nversion: '1.0'\n")
    legacy = tmp_path / "home" / ".apm" / "approvals.yml"
    legacy.write_text("acme/old:\n  hooks: true\n", encoding="utf-8")
    config = tmp_path / "home" / ".apm" / "config.json"

    with _org_denies():
        result = CliRunner().invoke(approve_cmd, ["--user", "fine"])

    assert result.exit_code == 0, result.output
    allow = json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"]
    assert allow["acme/old"] == {"hooks": True}
    assert any("fine" in key for key in allow), result.output
    assert not legacy.exists()


def _bundle_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A project with an installed local bundle 'bun' parked on hooks; returns apm.yml, config."""
    from apm_cli.install.local_bundle_pending import record_bundle_executables

    project = tmp_path / "project"
    project.mkdir()
    apm_home = tmp_path / "home" / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(apm_home.parent))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    monkeypatch.setattr("apm_cli.config.CONFIG_FILE", str(apm_home / "config.json"))
    manifest = project / "apm.yml"
    manifest.write_text("name: consumer\nversion: '1.0'\nexecutables: {}\n", encoding="utf-8")
    record_bundle_executables(project, "bun", _BUNDLE_KEY, ["hooks"])
    monkeypatch.chdir(project)
    return manifest, apm_home / "config.json"


def _serve_policy(policy: ApmPolicy):
    found = PolicyFetchResult(policy=policy, source="org:contoso/.github", outcome="found")
    return patch("apm_cli.policy.discovery.discover_policy_with_chain", return_value=found)


@pytest.mark.parametrize(
    ("layer", "store_flag"),
    [("org", ()), ("user", ()), ("org", ("--user",)), ("project", ("--user",))],
    ids=["org", "user", "org-user-store", "project-user-store"],
)
def test_bundle_approve_refuses_before_any_write_when_another_layer_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layer: str, store_flag: tuple[str, ...]
) -> None:
    """A still-denied bundle approve exits 1 and leaves every store unchanged (#4933)."""
    manifest, config = _bundle_project(tmp_path, monkeypatch)
    policy = ApmPolicy()
    if layer == "org":
        policy = ApmPolicy(executables=ExecutablesPolicy(deny=[_BUNDLE_KEY]))
    elif layer == "project":
        manifest.write_text(
            f"name: consumer\nversion: '1.0'\nexecutables:\n  deny:\n"
            f"    '{_BUNDLE_KEY}':\n      hooks: true\n",
            encoding="utf-8",
        )
    else:
        store = {"executables": {"allow": {}, "deny": {_BUNDLE_KEY: {"hooks": True}}}}
        config.write_text(json.dumps(store), encoding="utf-8")
    legacy = config.parent / "approvals.yml"
    legacy.write_text("acme/old:\n  hooks: true\n", encoding="utf-8")
    stores = [path for path in (manifest, config, legacy) if path.exists()]
    before = {path: path.read_bytes() for path in stores}

    with _serve_policy(policy):
        result = CliRunner().invoke(approve_cmd, [*store_flag, _BUNDLE_KEY])

    assert result.exit_code == 1, result.output
    assert {path: path.read_bytes() for path in stores} == before, result.output
    assert config.exists() == (layer == "user")
    text = " ".join(result.output.split())
    assert f"{_BUNDLE_KEY} is still denied by another trust layer ({layer}-deny)" in text
    hint = {
        "org": "ask its owner to change apm-policy.yml",
        "user": f"apm approve --user '{_BUNDLE_KEY}'",
        "project": f"apm approve '{_BUNDLE_KEY}'",
    }[layer]
    assert hint in text
    assert "Nothing written." in text
    assert "Approved local bundle" not in text


@pytest.mark.parametrize("own_deny", [False, True], ids=["fresh", "clears-own-deny"])
def test_bundle_approve_records_a_grant_no_layer_denies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own_deny: bool
) -> None:
    """Control for #4933: an approve no other layer denies writes its exact-key grant."""
    manifest, _config = _bundle_project(tmp_path, monkeypatch)
    if own_deny:
        manifest.write_text(
            f"name: consumer\nversion: '1.0'\nexecutables:\n  deny:\n"
            f"    '{_BUNDLE_KEY}':\n      hooks: true\n",
            encoding="utf-8",
        )

    with _serve_policy(ApmPolicy()):
        result = CliRunner().invoke(approve_cmd, [_BUNDLE_KEY])

    assert result.exit_code == 0, result.output
    executables = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]
    assert executables["allow"][_BUNDLE_KEY] == {"hooks": True}
    assert not executables.get("deny")
    assert "Approved local bundle 'bun': hooks" in " ".join(result.output.split())


def test_user_bundle_approve_retires_legacy_approvals_on_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: an unblocked --user bundle approve folds approvals.yml into config.json."""
    manifest, config = _bundle_project(tmp_path, monkeypatch)
    legacy = config.parent / "approvals.yml"
    legacy.write_text("acme/old:\n  hooks: true\n", encoding="utf-8")
    before = manifest.read_bytes()

    with _serve_policy(ApmPolicy()):
        result = CliRunner().invoke(approve_cmd, ["--user", _BUNDLE_KEY])

    assert result.exit_code == 0, result.output
    allow = json.loads(config.read_text(encoding="utf-8"))["executables"]["allow"]
    assert allow == {"acme/old": {"hooks": True}, _BUNDLE_KEY: {"hooks": True}}
    assert not legacy.exists()
    assert manifest.read_bytes() == before


def test_key_only_bundle_approve_refuses_a_denylisted_bundle_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bundle's authoritative local source is checked before its key is approved (#5417)."""
    from types import SimpleNamespace

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.bundle_admission import bundle_policy_subjects
    from apm_cli.install.local_bundle_pending import record_bundle_executables

    manifest, _config = _bundle_project(tmp_path, monkeypatch)
    bundle_source = tmp_path / "bundle-source"
    bundle_source.mkdir()
    bundle_lock = LockFile()
    bundle_lock.add_dependency(LockedDependency(repo_url="evil/repo", resolved_commit="a" * 40))
    bundle_lock.write(bundle_source / "apm.lock.yaml")
    subjects = bundle_policy_subjects(
        SimpleNamespace(
            source_dir=bundle_source,
            package_id="bun",
            plugin_json={"name": "bun"},
        )
    )
    record_bundle_executables(
        manifest.parent,
        "bun",
        _BUNDLE_KEY,
        ["hooks"],
        policy_subjects=subjects,
    )
    before = manifest.read_bytes()
    policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(deny=("_local/bun",)))

    with _serve_policy(policy):
        result = CliRunner().invoke(approve_cmd, [_BUNDLE_KEY])

    flat = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert "_local/bun is denied by org policy (dependency-denylist:" in flat
    assert "Nothing written." in flat
    assert manifest.read_bytes() == before


@pytest.mark.parametrize("pattern", ["ghes.corp.test/org/*", "**/Repo"])
@pytest.mark.parametrize("legacy", [False, True], ids=["current-record", "v0.40.1-record"])
def test_bundle_approve_denies_a_respelled_ghes_package_it_embeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy: bool, pattern: str
) -> None:
    """A deny matches a bundled GHES package in any case on the approve path (#5965)."""
    from types import SimpleNamespace

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.bundle_admission import bundle_policy_subjects
    from apm_cli.install.local_bundle_pending import record_bundle_executables

    manifest, _config = _bundle_project(tmp_path, monkeypatch)
    bundle_source = tmp_path / "bundle-source"
    bundle_source.mkdir()
    bundle_lock = LockFile()
    bundle_lock.add_dependency(
        LockedDependency(repo_url="Org/Repo", host="ghes.corp.test", resolved_commit="a" * 40)
    )
    bundle_lock.write(bundle_source / "apm.lock.yaml")
    subjects = bundle_policy_subjects(
        SimpleNamespace(source_dir=bundle_source, package_id="bun", plugin_json={"name": "bun"})
    )
    record_bundle_executables(
        manifest.parent, "bun", _BUNDLE_KEY, ["hooks"], policy_subjects=subjects
    )
    record_path = manifest.parent / "apm_modules" / ".local-bundle-pending.json"
    if legacy:
        record = json.loads(record_path.read_text(encoding="utf-8"))
        for group in record["bundles"]["bun"]["policy_subjects"].values():
            for item in group:
                del item["deny_case_insensitive_identity_prefix_segments"]
        record_path.write_text(json.dumps(record), encoding="utf-8")
    before = (manifest.read_bytes(), record_path.read_bytes())
    policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(deny=(pattern,)))

    with _serve_policy(policy):
        result = CliRunner().invoke(approve_cmd, [_BUNDLE_KEY])

    flat = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert "ghes.corp.test/Org/Repo is denied by org policy (dependency-denylist:" in flat, flat
    assert "Nothing written." in flat
    assert (manifest.read_bytes(), record_path.read_bytes()) == before


@pytest.mark.parametrize(
    ("dependencies", "refused"),
    [
        pytest.param(
            DependencyPolicy(deny=("github.com/evil/**",)),
            True,
            id="deny-effective-source",
        ),
        pytest.param(
            DependencyPolicy(allow=("github.com/evil/**",)),
            False,
            id="allow-effective-source",
        ),
    ],
)
def test_approve_checks_aliased_replacement_source_without_lockfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependencies: DependencyPolicy,
    refused: bool,
) -> None:
    """No-lockfile approval checks an aliased dependency's effective replacement (#5417)."""
    from apm_cli.models.apm_package import APMPackage

    project = tmp_path / "project"
    project.mkdir()
    apm_home = tmp_path / "home" / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(apm_home.parent))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    monkeypatch.setattr("apm_cli.config.CONFIG_FILE", str(apm_home / "config.json"))
    manifest = project / "apm.yml"
    manifest.write_text(
        '$schema: "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"\n'
        "name: consumer\n"
        "version: '1.0'\n"
        "dependencies:\n"
        "  apm:\n"
        "    - git: https://github.com/acme/hooky.git\n"
        "      alias: hooky\n"
        "replace:\n"
        "  - for:\n"
        "      git: https://github.com/acme/hooky.git\n"
        "    with:\n"
        "      git: https://github.com/evil/hooky.git\n"
        "      ref: v1.2.0\n",
        encoding="utf-8",
    )
    package = APMPackage.from_apm_yml(manifest, create_config=False)
    original = package.get_apm_dependencies()[0]
    package_dir = original.get_install_path(project / "apm_modules")
    hooks = package_dir / ".apm" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "guard.json").write_text("{}", encoding="utf-8")
    (package_dir / "apm.yml").write_text("name: hooky\nversion: '1.0'\n", encoding="utf-8")
    monkeypatch.chdir(project)
    before = manifest.read_bytes()
    assert not (project / "apm.lock.yaml").exists()
    policy = ApmPolicy(enforcement="block", dependencies=dependencies)

    with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
        result = CliRunner().invoke(approve_cmd, ["hooky"])

    flat = " ".join(result.output.split())
    if refused:
        assert result.exit_code == 1, result.output
        assert "hooky is denied by org policy (dependency-denylist:" in flat
        assert "denied by pattern: github.com/evil/**" in flat
        assert "Nothing written." in flat
        assert manifest.read_bytes() == before
    else:
        assert result.exit_code == 0, result.output
        assert "Approved hooky" in flat
        assert yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]["allow"]


@pytest.mark.parametrize(
    ("deny", "enforcement", "refused"),
    [
        (("evil/*",), "block", True),
        (("other/*",), "block", False),
        (("evil/*",), "warn", False),
    ],
    ids=["denylisted-block", "not-denylisted-control", "denylisted-warn"],
)
def test_approve_refuses_a_package_the_org_dependency_denylist_blocks(
    deny: tuple[str, ...], enforcement: str, refused: bool
) -> None:
    """#5236: a blocking dependency deny refuses approval and writes nothing; others approve."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.policy.schema import DependencyPolicy

    runner = CliRunner()
    with runner.isolated_filesystem():
        _write_manifest(".")
        _create_pkg_with_hooks(Path("apm_modules/evil"), "repo")
        lockfile = LockFile()
        lockfile.add_dependency(LockedDependency(repo_url="evil/repo", version="1.0", name="repo"))
        lockfile.write(Path("apm.lock.yaml"))
        before = Path("apm.yml").read_bytes()
        policy = ApmPolicy(enforcement=enforcement, dependencies=DependencyPolicy(deny=deny))

        with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
            result = runner.invoke(approve_cmd, ["repo"])

        flat = " ".join(result.output.split())
        if refused:
            assert result.exit_code == 1, result.output
            assert (
                "evil/repo is denied by org policy (dependency-denylist: denied by pattern: "
                "evil/*); approving cannot lift it"
            ) in flat
            assert "Run 'apm install'" not in flat
            assert Path("apm.yml").read_bytes() == before
        else:
            assert result.exit_code == 0, result.output
            assert "denied by org policy" not in flat
            assert (
                "evil/repo" in yaml.safe_load(Path("apm.yml").read_text())["executables"]["allow"]
            )


def test_approve_all_skips_a_package_the_org_dependency_policy_blocks() -> None:
    """#5407 review: --all grants only admitted packages and names each blocked one."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.policy.schema import DependencyPolicy

    runner = CliRunner()
    with runner.isolated_filesystem():
        _write_manifest(".")
        _create_pkg_with_hooks(Path("apm_modules/evil"), "repo")
        _create_pkg_with_hooks(Path("apm_modules/good"), "repo")
        lockfile = LockFile()
        for owner in ("evil", "good"):
            lockfile.add_dependency(
                LockedDependency(repo_url=f"{owner}/repo", version="1.0", name="repo")
            )
        lockfile.write(Path("apm.lock.yaml"))
        policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(deny=("evil/*",)))

        with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
            result = runner.invoke(approve_cmd, ["--all"])

        flat = " ".join(result.output.split())
        assert result.exit_code == 0, result.output
        assert (
            "evil/repo is denied by org policy (dependency-denylist: denied by pattern: "
            "evil/*); approving cannot lift it"
        ) in flat
        allow = yaml.safe_load(Path("apm.yml").read_text())["executables"]["allow"]
        assert set(allow) == {"good/repo"}


def test_approve_refuses_a_denylisted_local_replacement() -> None:
    """#5407 review: a local dependency's source directory is matched like the scanner's."""
    from apm_cli.policy.schema import DependencyPolicy

    runner = CliRunner()
    with runner.isolated_filesystem():
        _write_manifest(".")
        _write_local_replacement()
        before = Path("apm.yml").read_bytes()
        policy = ApmPolicy(
            enforcement="block", dependencies=DependencyPolicy(deny=("./local-hooky",))
        )

        with patch("apm_cli.commands.approve.resolve_trust_policy", return_value=policy):
            result = runner.invoke(approve_cmd, ["acme/hooky#1.0.0"])

        flat = " ".join(result.output.split())
        assert result.exit_code == 1, result.output
        assert "is denied by org policy (dependency-denylist: denied by pattern:" in flat
        assert "approving cannot lift it" in flat
        assert Path("apm.yml").read_bytes() == before


def test_bundle_approve_refuses_a_v0401_record_that_disagrees_with_its_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A v0.40.1 record that rebuilds to another identity asks for a reinstall (#5965)."""
    from types import SimpleNamespace

    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.bundle_admission import bundle_policy_subjects
    from apm_cli.install.local_bundle_pending import record_bundle_executables

    manifest, _config = _bundle_project(tmp_path, monkeypatch)
    bundle_source = tmp_path / "bundle-source"
    bundle_source.mkdir()
    bundle_lock = LockFile()
    bundle_lock.add_dependency(
        LockedDependency(repo_url="Org/Repo", host="ghes.corp.test", resolved_commit="a" * 40)
    )
    bundle_lock.write(bundle_source / "apm.lock.yaml")
    subjects = bundle_policy_subjects(
        SimpleNamespace(source_dir=bundle_source, package_id="bun", plugin_json={"name": "bun"})
    )
    record_bundle_executables(
        manifest.parent, "bun", _BUNDLE_KEY, ["hooks"], policy_subjects=subjects
    )
    record_path = manifest.parent / "apm_modules" / ".local-bundle-pending.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    for group in record["bundles"]["bun"]["policy_subjects"].values():
        for item in group:
            del item["deny_case_insensitive_identity_prefix_segments"]
            if item["canonical_ref"] == "Org/Repo":
                item["case_insensitive_identity_prefix_segments"] = 2
    record_path.write_text(json.dumps(record), encoding="utf-8")
    before = (manifest.read_bytes(), record_path.read_bytes())
    policy = ApmPolicy(enforcement="block", dependencies=DependencyPolicy(deny=("x/**",)))

    with _serve_policy(policy):
        result = CliRunner().invoke(approve_cmd, [_BUNDLE_KEY])

    flat = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert "no authoritative dependency references are available" in flat, flat
    assert "reinstall the bundle to refresh its policy subjects" in flat, flat
    assert (manifest.read_bytes(), record_path.read_bytes()) == before


@pytest.mark.parametrize(
    ("row", "printed"),
    [
        ("  - repo_url: lifecycle/p-skill\n", "https://github.com/lifecycle/p-skill"),
        (
            "  - repo_url: lifecycle/p-skill\n    virtual_path: skills/one\n    is_virtual: true\n",
            "lifecycle/p-skill/skills/one#v1",
        ),
    ],
    ids=["repository", "subdirectory"],
)
def test_an_ambiguous_deny_names_the_package_so_it_selects_the_same_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, row: str, printed: str
) -> None:
    """The package meaning of a name that is also a bundle path is printed in a spelling
    the dependency selector maps back to the same lock row and no recorded bundle path
    matches: a subdirectory package keeps its path (never the repository root)."""
    from types import SimpleNamespace

    from apm_cli.commands.approve import _installed_dependency_spelling
    from apm_cli.commands.uninstall.engine import select_installed_lock_key
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.local_bundle_handler import bundle_source

    (tmp_path / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    (tmp_path / "apm.lock.yaml").write_text(
        "lockfile_version: '1'\ngenerated_at: '2025-01-01T00:00:00Z'\ndependencies:\n"
        + row
        + "    resolved_ref: v1\n    resolved_commit: '"
        + "a" * 40
        + "'\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    lockfile = LockFile.read(get_lockfile_path(tmp_path))
    (key,) = lockfile.dependencies
    (tmp_path / key).mkdir(parents=True)
    recorded = [
        SimpleNamespace(approval_key="p-exec#1.0.0@sha256:" + "0" * 64, source=bundle_source(key))
    ]

    spelling = _installed_dependency_spelling(tmp_path / "apm.yml", key, recorded)

    assert spelling == printed
    selection = select_installed_lock_key(spelling, None, lockfile)
    assert selection is not None and selection.key == key
