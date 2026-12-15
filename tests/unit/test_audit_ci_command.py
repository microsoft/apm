"""Tests for the ``apm audit --ci`` CLI integration."""

from __future__ import annotations

import json
import shutil
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest
from click.testing import CliRunner

import apm_cli.install.audit_replay  # noqa: F401 -- bind run_replay before tests patch drift
from apm_cli.agent_plugins import AgentPluginDeploymentBoundaryError
from apm_cli.commands.audit import audit
from apm_cli.models.apm_package import clear_apm_yml_cache

pytestmark = pytest.mark.component

# -- Fixtures -------------------------------------------------------


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture(autouse=True)
def _clear_cache():
    """Clear the APMPackage parse cache between tests."""
    clear_apm_yml_cache()
    yield
    clear_apm_yml_cache()


def _setup_clean_project(project: Path) -> None:
    """Create a fully consistent project (all CI checks pass)."""
    apm_yml = textwrap.dedent("""\
        name: test-project
        version: '1.0.0'
        dependencies:
          apm:
            - owner/repo#v1.0.0
    """)
    lockfile = textwrap.dedent("""\
        lockfile_version: '1'
        generated_at: '2025-01-01T00:00:00Z'
        dependencies:
          - repo_url: owner/repo
            resolved_ref: v1.0.0
            deployed_files:
              - .github/prompts/test.md
    """)
    (project / "apm.yml").write_text(apm_yml, encoding="utf-8")
    (project / "apm.lock.yaml").write_text(lockfile, encoding="utf-8")
    package = project / "apm_modules" / "owner" / "repo"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text(
        "name: repo\nversion: 1.0.0\n",
        encoding="utf-8",
    )
    prompts_dir = project / ".github" / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "test.md").write_text("Clean content\n", encoding="utf-8")


def _setup_failing_project(project: Path) -> None:
    """Create a project with ref mismatch (CI check will fail)."""
    apm_yml = textwrap.dedent("""\
        name: test-project
        version: '1.0.0'
        dependencies:
          apm:
            - owner/repo#v2.0.0
    """)
    lockfile = textwrap.dedent("""\
        lockfile_version: '1'
        generated_at: '2025-01-01T00:00:00Z'
        dependencies:
          - repo_url: owner/repo
            resolved_ref: v1.0.0
            deployed_files:
              - .github/prompts/test.md
    """)
    (project / "apm.yml").write_text(apm_yml, encoding="utf-8")
    (project / "apm.lock.yaml").write_text(lockfile, encoding="utf-8")
    package = project / "apm_modules" / "owner" / "repo"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text(
        "name: repo\nversion: 1.0.0\n",
        encoding="utf-8",
    )
    prompts_dir = project / ".github" / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "test.md").write_text("content\n", encoding="utf-8")


# -- Tests ----------------------------------------------------------


class TestCIFlagExists:
    def test_ci_flag_in_help(self, runner):
        result = runner.invoke(audit, ["--help"])
        assert result.exit_code == 0
        assert "--ci" in result.output


class TestCIIncompatibleFlags:
    def test_ci_with_strip(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "--strip"])
        assert result.exit_code != 0

    def test_ci_with_dry_run(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "--dry-run"])
        assert result.exit_code != 0

    def test_ci_with_file(self, runner, tmp_path):
        test_file = tmp_path / "dummy.md"
        test_file.write_text("hello", encoding="utf-8")
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "--file", str(test_file)])
        assert result.exit_code != 0

    def test_ci_with_package(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "some-package"])
        assert result.exit_code != 0


class TestCIExitCodes:
    def test_exit_0_all_pass(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift"])
        assert result.exit_code == 0

    def test_exit_1_on_failure(self, runner, tmp_path):
        _setup_failing_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift"])
        assert result.exit_code == 1

    def test_cold_cache_manifest_lock_mismatch_fails_without_writes(self, runner, tmp_path):
        _setup_failing_project(tmp_path)
        shutil.rmtree(tmp_path / "apm_modules")
        before = {
            "manifest": (tmp_path / "apm.yml").read_bytes(),
            "lockfile": (tmp_path / "apm.lock.yaml").read_bytes(),
            "deployed": (tmp_path / ".github" / "prompts" / "test.md").read_bytes(),
        }
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-policy", "-f", "json"])
        assert result.exit_code == 1
        assert (tmp_path / "apm.yml").read_bytes() == before["manifest"]
        assert (tmp_path / "apm.lock.yaml").read_bytes() == before["lockfile"]
        assert (tmp_path / ".github" / "prompts" / "test.md").read_bytes() == before["deployed"]
        assert not (tmp_path / "apm_modules").exists()

    def test_missing_lockfile_fails_without_creating_artifacts(self, runner, tmp_path):
        apm_yml = textwrap.dedent("""\
            name: test-project
            version: '1.0.0'
            dependencies:
              apm:
                - owner/repo#v1.0.0
        """)
        (tmp_path / "apm.yml").write_text(apm_yml, encoding="utf-8")
        before_manifest = (tmp_path / "apm.yml").read_bytes()
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-policy", "-f", "json"])
        assert result.exit_code == 1
        assert (tmp_path / "apm.yml").read_bytes() == before_manifest
        assert not (tmp_path / "apm.lock.yaml").exists()
        assert not (tmp_path / "apm_modules").exists()


class TestCIOutputFormats:
    def test_json_output(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "-f", "json"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert "passed" in data
        assert "checks" in data
        assert "summary" in data
        assert data["passed"] is True

    def test_sarif_output(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "-f", "sarif"])
        assert result.exit_code == 0
        data = json.loads(result.stdout)
        assert data["version"] == "2.1.0"
        assert "runs" in data

    @pytest.mark.parametrize("output_format", ("json", "sarif"))
    def test_native_drift_boundary_remains_structured(
        self,
        runner,
        tmp_path,
        output_format,
    ):
        _setup_clean_project(tmp_path)
        error = AgentPluginDeploymentBoundaryError(
            "Native Agent Plugin components are not enabled yet"
        )
        with (
            patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path),
            patch("apm_cli.install.drift.run_replay", side_effect=error),
        ):
            result = runner.invoke(
                audit,
                ["--ci", "--no-policy", "-f", output_format],
            )

        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        if output_format == "json":
            drift = next(check for check in payload["checks"] if check["name"] == "drift")
            assert drift["passed"] is False
            assert "drift replay blocked" in drift["message"]
            assert drift["details"] == [str(error)]
        else:
            drift = next(
                item for item in payload["runs"][0]["results"] if item["ruleId"] == "drift"
            )
            assert drift["level"] == "error"
            assert str(error) in drift["message"]["text"]

    def test_policy_blocked_drift_replay_is_a_failed_check(self, runner, tmp_path):
        from apm_cli.install.errors import PolicyViolationError

        _setup_clean_project(tmp_path)
        error = PolicyViolationError("no enforceable org policy (fetch_failure_default=block)")
        with (
            patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path),
            patch("apm_cli.install.drift.run_replay", side_effect=error),
        ):
            result = runner.invoke(audit, ["--ci", "--no-policy", "-f", "json"])

        assert result.exit_code == 1
        payload = json.loads(result.stdout)
        drift = next(check for check in payload["checks"] if check["name"] == "drift")
        assert drift["passed"] is False
        assert drift["message"].startswith("drift replay blocked")
        assert drift["details"] == [str(error)]

    def test_json_output_with_failures(self, runner, tmp_path):
        _setup_failing_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "-f", "json"])
        assert result.exit_code == 1
        data = json.loads(result.stdout)
        assert data["passed"] is False
        assert data["summary"]["failed"] > 0

    def test_text_output_shows_checks(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift"])
        assert result.exit_code == 0
        assert "passed" in result.output.lower() or "check" in result.output.lower()

    def test_output_to_file(self, runner, tmp_path):
        _setup_clean_project(tmp_path)
        outfile = tmp_path / "report.json"
        with patch("apm_cli.commands.audit.Path.cwd", return_value=tmp_path):
            result = runner.invoke(audit, ["--ci", "--no-drift", "-f", "json", "-o", str(outfile)])
        assert result.exit_code == 0
        assert outfile.exists()
        data = json.loads(outfile.read_text(encoding="utf-8"))
        assert data["passed"] is True


def _footer(capsys: pytest.CaptureFixture[str], *checks) -> list[str]:
    """The lines ``apm audit --ci`` prints for a passing run of *checks*."""
    from apm_cli.commands.audit import _report_passed
    from apm_cli.policy.models import CIAuditResult

    _report_passed(CIAuditResult(checks=list(checks)), len(checks))
    captured = capsys.readouterr()
    return [line.strip() for line in (captured.out + captured.err).splitlines() if line.strip()]


_POLICY_LINE = (
    "2 check(s) passed; 1 reports violations under 'enforcement: warn' and fail once the "
    "policy switches to block."
)


@pytest.mark.parametrize("kind", ["advisory", "policy", "both"])
def test_the_footer_words_advisory_and_policy_warnings_apart(
    capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """An always-warn check (shared-mcp-entries) is advisory and never fails the run,
    whatever the policy says; only a policy warning is told it fails once the policy
    switches to block (#6473). Both kinds print both lines, once each."""
    from apm_cli.policy.models import CheckResult

    clean = CheckResult(name="lockfile-exists", passed=True, message="ok")
    advisory = CheckResult(
        name="shared-mcp-entries", passed=True, message="m", warned=True, advisory=True
    )
    policy = CheckResult(name="dependency-allowlist", passed=True, message="m", warned=True)
    checks = {"advisory": (clean, advisory), "policy": (clean, policy)}.get(
        kind, (clean, policy, advisory)
    )

    lines = _footer(capsys, *checks)

    if kind == "advisory":
        assert lines == [
            "[*] All 2 check(s) passed",
            "1 advisory warning(s); they never fail the audit.",
        ]
    elif kind == "policy":
        assert lines == [_POLICY_LINE]
    else:
        # Main's footer order (#6382): advisory, then stale, then policy.
        assert lines == [
            "1 advisory warning(s); they never fail the audit.",
            "3 check(s) passed; 1 reports violations under 'enforcement: warn' and fail "
            "once the policy switches to block.",
        ]
