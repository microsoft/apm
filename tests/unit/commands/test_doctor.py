"""Tests for the top-level ``apm doctor`` command and its deprecated alias."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = pytest.mark.component

# Token env vars that AuthResolver inspects.  Cleared so the doctor's auth
# check is deterministic regardless of the host environment.
_TOKEN_ENV_VARS = ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN")


@pytest.fixture(autouse=True)
def _clear_token_env(monkeypatch):
    for var in _TOKEN_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def mock_subprocess_success():
    """Stub git/gh subprocess calls to deterministic success."""
    with patch("subprocess.run") as run:
        run.return_value.returncode = 0
        run.return_value.stdout = "git version 2.42.0"
        run.return_value.stderr = ""
        yield run


def test_apm_doctor_registered_at_top_level():
    """`apm doctor --help` must succeed -- it is the discoverability fix."""
    runner = CliRunner()
    result = runner.invoke(cli, ["doctor", "--help"])
    assert result.exit_code == 0
    assert "environment diagnostics" in result.output.lower()
    assert "gh CLI" not in result.output


def test_apm_doctor_appears_in_root_help():
    """`apm --help` must list `doctor` so users can discover it."""
    runner = CliRunner()
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "doctor" in result.output


def test_common_workflows_footer_present():
    """`apm --help` epilog must surface the common-workflows hint."""
    runner = CliRunner()
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "Common workflows" in result.output
    assert "apm install --frozen" in result.output
    assert "apm doctor" in result.output
    # Experimental 'apm run' is not a common workflow (#3994).
    assert "apm run <script>" not in result.output


def test_marketplace_doctor_not_available():
    """``apm marketplace doctor`` must not be a registered subcommand."""
    runner = CliRunner()
    result = runner.invoke(cli, ["marketplace", "--help"])
    assert result.exit_code == 0
    assert "doctor  " not in result.output  # column-aligned listing


def test_apm_doctor_runs_diagnostics(mock_subprocess_success, tmp_path, monkeypatch):
        """Top-level invocation should produce the diagnostics table."""
        monkeypatch.chdir(tmp_path)
        network = mock_subprocess_success.return_value
        with patch(
        "apm_cli.utils.git_env.git_remote_refs", return_value=network
        ) as remote_refs:
            runner = CliRunner()
            result = runner.invoke(cli, ["doctor"])
        remote_refs.assert_called_once()
        assert result.exit_code == 0
        assert "git version 2.42.0" in result.output
        assert "github.com reachable" in result.output
        assert "No marketplace authoring config" in result.output
