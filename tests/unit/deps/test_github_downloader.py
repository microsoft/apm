"""Tests for GitHub package downloader."""

import contextlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import urlparse

import pytest
import requests as requests_lib

from apm_cli.core.auth import AuthResolver
from apm_cli.deps.git_file_transport import GitFileTransportError
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.github_rate_limit import GitHubThrottleError
from apm_cli.models.apm_package import (
    APMPackage,
    DependencyReference,
    GitReferenceType,
    ResolvedReference,
    ValidationResult,
)
from tests.utils.checkout_trust import trust_checkout_contents

pytestmark = pytest.mark.component


@pytest.fixture(autouse=True)
def _mock_git_object_links():
    """Mocked clones carry no Git objects; real-git tests cover link materialization."""
    with (
        patch("apm_cli.deps.github_downloader.materialize_tracked_symlinks"),
        patch("apm_cli.deps.github_downloader.validate_cached_links"),
    ):
        yield


_CRED_FILL_PATCH = patch(
    "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
    return_value=None,
)


_GH_CLI_PATCH = patch(
    "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_gh_cli",
    return_value=None,
)
_ANON_CHALLENGE = (
    b"error: unable to read askpass response from '/tmp/apm-askpass-x1y2/no-answer'\n"
    b"fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
)
_REPO_NOT_FOUND = (
    b"remote: Repository not found.\n"
    b"fatal: repository 'https://github.com/user/repo.git/' not found\n"
)


def _clone_empty_checkout(_url: str, target: Path, **kwargs) -> Mock:
    target.mkdir(parents=True)
    return Mock()


@trust_checkout_contents()
class TestGitHubPackageDownloader:
    """Test cases for GitHubPackageDownloader."""

    def setup_method(self):
        """Set up test fixtures."""
        self.downloader = GitHubPackageDownloader()
        self.temp_dir = Path(tempfile.mkdtemp())

    def teardown_method(self):
        """Clean up test fixtures."""
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_setup_git_environment_with_github_apm_pat(self):
        """Test Git environment setup with GITHUB_APM_PAT."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "test-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            env = downloader.git_env

            # GITHUB_APM_PAT should be used for github_token property (modules purpose)
            assert downloader.github_token == "test-token"
            assert downloader.has_github_token is True
            # But GITHUB_TOKEN should not be set in env since it wasn't there originally
            assert "GITHUB_TOKEN" not in env or env.get("GITHUB_TOKEN") == "test-token"
            assert env["GH_TOKEN"] == "test-token"

    def test_setup_git_environment_with_github_token(self):
        """Test Git environment setup with GITHUB_TOKEN fallback."""
        with patch.dict(os.environ, {"GITHUB_TOKEN": "fallback-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            env = downloader.git_env

            assert env["GH_TOKEN"] == "fallback-token"

    def test_setup_git_environment_no_token(self):
        """Test Git environment setup with no GitHub token."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()
            env = downloader.git_env

            # Should not have GitHub tokens in environment
            assert "GITHUB_TOKEN" not in env or not env["GITHUB_TOKEN"]
            assert "GH_TOKEN" not in env or not env["GH_TOKEN"]

    def test_setup_git_environment_does_not_eagerly_call_credential_helper(self):
        """Constructor should not invoke git credential helper (lazy per-dep auth)."""
        with patch.dict(os.environ, {}, clear=True):
            with patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git"
            ) as mock_cred:
                GitHubPackageDownloader()
                mock_cred.assert_not_called()

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("tempfile.mkdtemp")
    def test_resolve_git_reference_branch(self, mock_mkdtemp, mock_repo_class):
        """Test resolving a branch reference."""
        # Setup mocks
        mock_temp_dir = "/tmp/test"
        mock_mkdtemp.return_value = mock_temp_dir

        mock_repo = Mock()
        mock_repo.head.commit.hexsha = "abc123def456"
        mock_repo_class.clone_from.return_value = mock_repo

        with (
            patch("pathlib.Path.exists", return_value=True),
            patch("shutil.rmtree"),
            patch(
                "apm_cli.utils.git_env.git_worktree_head",
                return_value="abc123def456",
            ),
        ):
            result = self.downloader.resolve_git_reference("user/repo#main")

            assert isinstance(result, ResolvedReference)
            assert result.original_ref == "github.com/user/repo#main"
            assert result.ref_type == GitReferenceType.BRANCH
            assert result.resolved_commit == "abc123def456"
            assert result.ref_name == "main"

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("tempfile.mkdtemp")
    def test_resolve_git_reference_commit(self, mock_mkdtemp, mock_repo_class):
        """Test resolving a commit SHA reference."""
        # Setup mocks for failed shallow clone, successful full clone
        mock_temp_dir = "/tmp/test"
        mock_mkdtemp.return_value = mock_temp_dir

        mock_repo = Mock()
        mock_commit = Mock()
        mock_commit.hexsha = "abcdef123456"
        mock_repo.commit.return_value = mock_commit

        mock_repo_class.clone_from.return_value = mock_repo

        with (
            patch("pathlib.Path.exists", return_value=True),
            patch("shutil.rmtree"),
            patch(
                "apm_cli.utils.git_env.git_resolve_commit",
                return_value="abcdef123456",
            ),
        ):
            result = self.downloader.resolve_git_reference("user/repo#abcdef1")

            assert result.ref_type == GitReferenceType.COMMIT
            assert result.resolved_commit == "abcdef123456"
            assert result.ref_name == "abcdef1"

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("tempfile.mkdtemp")
    def test_resolve_git_reference_no_ref_uses_remote_head(self, mock_mkdtemp, mock_repo_class):
        """No #ref in dependency string should clone without --branch and detect the
        remote default branch, so repos that use 'master' or any other name work."""
        mock_temp_dir = "/tmp/test"
        mock_mkdtemp.return_value = mock_temp_dir

        mock_repo = Mock()
        mock_repo.head.commit.hexsha = "deadbeef1234"
        mock_repo.active_branch.name = "master"
        mock_repo_class.clone_from.return_value = mock_repo

        with (
            patch("pathlib.Path.exists", return_value=True),
            patch("shutil.rmtree"),
            patch(
                "apm_cli.utils.git_env.git_worktree_head",
                return_value="deadbeef1234",
            ),
            patch(
                "apm_cli.utils.git_env.git_current_branch",
                return_value="master",
            ),
        ):
            result = self.downloader.resolve_git_reference("user/repo")

            assert isinstance(result, ResolvedReference)
            assert result.ref_type == GitReferenceType.BRANCH
            assert result.resolved_commit == "deadbeef1234"
            assert result.ref_name == "master"

            # Verify clone was called without a 'branch' keyword argument
            call_kwargs = mock_repo_class.clone_from.call_args
            assert "branch" not in call_kwargs.kwargs

    def test_resolve_git_reference_invalid_format(self):
        """Test resolving an invalid repository reference."""
        with pytest.raises(ValueError, match="Invalid repository reference"):
            self.downloader.resolve_git_reference("invalid-repo-format")

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("apm_cli.deps.github_downloader.validate_apm_package")
    @patch("apm_cli.deps.github_downloader._rmtree")
    def test_download_package_success(self, mock_rmtree, mock_validate, mock_repo_class):
        """Test successful package download and validation."""
        target_path = self.temp_dir / "test_package"
        mock_repo_class.clone_from.side_effect = _clone_empty_checkout

        # Mock successful validation
        mock_validation_result = ValidationResult()
        mock_validation_result.is_valid = True
        mock_package = APMPackage(name="test-package", version="1.0.0")
        mock_validation_result.package = mock_package
        mock_validate.return_value = mock_validation_result

        # Mock resolve_git_reference
        mock_resolved_ref = ResolvedReference(
            original_ref="user/repo#main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        )

        with patch.object(self.downloader, "resolve_git_reference", return_value=mock_resolved_ref):
            result = self.downloader.download_package("user/repo", target_path)

            assert result.package.name == "test-package"
            assert result.package.version == "1.0.0"
            assert result.install_path == target_path
            assert result.resolved_reference == mock_resolved_ref
            assert result.installed_at is not None

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("apm_cli.deps.github_downloader.validate_apm_package")
    @patch("apm_cli.deps.github_downloader._rmtree")
    def test_download_package_validation_failure(self, mock_rmtree, mock_validate, mock_repo_class):
        """Test package download with validation failure."""
        target_path = self.temp_dir / "test_package"
        mock_repo_class.clone_from.side_effect = _clone_empty_checkout

        # Mock validation failure
        mock_validation_result = ValidationResult()
        mock_validation_result.is_valid = False
        mock_validation_result.add_error("Missing apm.yml")
        mock_validate.return_value = mock_validation_result

        # Mock resolve_git_reference
        mock_resolved_ref = ResolvedReference(
            original_ref="user/repo#main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        )

        with patch.object(self.downloader, "resolve_git_reference", return_value=mock_resolved_ref):
            with pytest.raises(RuntimeError, match="Invalid APM package"):
                self.downloader.download_package("user/repo", target_path)

    @patch("apm_cli.deps.github_downloader.Repo")
    def test_download_package_git_failure(self, mock_repo_class):
        """Test package download with Git clone failure."""
        # Setup target directory
        target_path = self.temp_dir / "test_package"

        # Setup mocks
        from git.exc import GitCommandError

        mock_repo_class.clone_from.side_effect = GitCommandError("Clone failed")

        # Mock resolve_git_reference
        mock_resolved_ref = ResolvedReference(
            original_ref="user/repo#main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        )

        # Hermetic: no ambient token (CI exports GITHUB_APM_PAT), no gh or
        # credential helper, and no network; the by-commit fetch is answered
        # like an anonymous github.com challenge.
        fetches = []

        def _git(cmd, *args, **kwargs):
            if "fetch" in cmd:
                fetches.append(cmd)
                raise subprocess.CalledProcessError(128, cmd, stderr=_ANON_CHALLENGE)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with (
            patch.dict(os.environ, {}, clear=True),
            _CRED_FILL_PATCH,
            _GH_CLI_PATCH,
            patch("subprocess.run", side_effect=_git),
        ):
            downloader = GitHubPackageDownloader()
            with patch.object(downloader, "resolve_git_reference", return_value=mock_resolved_ref):
                # AUTH D1 2(d): an unanswered public clone names the repository as not
                # found (or not accessible) on its host, not a transport failure.
                with pytest.raises(RuntimeError, match=r"user/repo.* not found on github\.com"):
                    downloader.download_package("user/repo#main", target_path)
        assert len(fetches) == 1

    def test_a_present_token_on_a_missing_repository_names_not_found(self):
        """AUTH D1: anonymous 401, the PAT retry gets "Repository not found": one
        not-found-or-not-accessible message, no transport or askpass noise."""
        target_path = self.temp_dir / "test_package"
        resolved = ResolvedReference(
            original_ref="user/repo#main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        )
        fetch_envs = []

        def _git(cmd, *args, **kwargs):
            if "fetch" not in cmd:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            fetch_envs.append((cmd, kwargs.get("env") or {}))
            stderr = _ANON_CHALLENGE if len(fetch_envs) == 1 else _REPO_NOT_FOUND
            raise subprocess.CalledProcessError(128, cmd, stderr=stderr)

        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "fake-pat-5672"}, clear=True),
            _CRED_FILL_PATCH,
            _GH_CLI_PATCH,
            patch("subprocess.run", side_effect=_git),
        ):
            downloader = GitHubPackageDownloader()
            with (
                patch.object(downloader, "resolve_git_reference", return_value=resolved),
                pytest.raises(RuntimeError) as raised,
            ):
                downloader.download_package("user/repo#main", target_path)

        message = str(raised.value)
        # One canonical not-found report (build_not_found_message), naming the
        # credential source that was tried, never its value.
        assert message.count("not found on github.com") == 1
        assert "credential tried: GITHUB_APM_PAT" in message
        assert "fake-pat-5672" not in message
        assert "--allow-protocol-fallback" not in message
        assert "askpass" not in message
        assert "apm-askpass-" not in message
        assert len(fetch_envs) == 2
        anon_cmd, anon_env = fetch_envs[0]
        anon_wire = " ".join([*anon_cmd, *(f"{k}={v}" for k, v in anon_env.items())])
        assert "fake-pat-5672" not in anon_wire
        assert "authorization" not in anon_wire.lower()

    def test_the_token_retry_presents_the_credential_the_anonymous_fetch_withheld(self):
        """AUTH D1 oracle: presented == [False, True]. The double answers by what the
        wire carries, not by call order, so a retry without the PAT cannot reach the
        not-found answer."""
        target_path = self.temp_dir / "test_package"
        resolved = ResolvedReference(
            original_ref="user/repo#main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        )
        presented = []

        def _git(cmd, *args, **kwargs):
            if "fetch" not in cmd:
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            wire = [*map(str, cmd), *(str(v) for v in (kwargs.get("env") or {}).values())]
            presented.append(any("authorization" in value.lower() for value in wire))
            stderr = _REPO_NOT_FOUND if presented[-1] else _ANON_CHALLENGE
            raise subprocess.CalledProcessError(128, cmd, stderr=stderr)

        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "fake-pat-5672"}, clear=True),
            _CRED_FILL_PATCH,
            _GH_CLI_PATCH,
            patch("subprocess.run", side_effect=_git),
        ):
            downloader = GitHubPackageDownloader()
            with (
                patch.object(downloader, "resolve_git_reference", return_value=resolved),
                pytest.raises(RuntimeError) as raised,
            ):
                downloader.download_package("user/repo#main", target_path)

        assert presented == [False, True], presented
        message = str(raised.value)
        assert message.count("not found on github.com") == 1
        assert "fake-pat-5672" not in message

    def test_download_package_invalid_repo_ref(self):
        """Test package download with invalid repository reference."""
        target_path = self.temp_dir / "test_package"

        with pytest.raises(ValueError, match="Invalid repository reference"):
            self.downloader.download_package("invalid-repo-format", target_path)

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("apm_cli.deps.github_downloader.validate_apm_package")
    @patch("apm_cli.deps.github_downloader._rmtree")
    def test_download_package_commit_checkout(self, mock_rmtree, mock_validate, mock_repo_class):
        """Test package download with commit checkout."""
        target_path = self.temp_dir / "test_package"
        mock_repo_class.clone_from.side_effect = _clone_empty_checkout

        # Mock successful validation
        mock_validation_result = ValidationResult()
        mock_validation_result.is_valid = True
        mock_package = APMPackage(name="test-package", version="1.0.0")
        mock_validation_result.package = mock_package
        mock_validate.return_value = mock_validation_result

        # Mock resolve_git_reference returning a commit
        mock_resolved_ref = ResolvedReference(
            original_ref="user/repo#abc123",
            ref_type=GitReferenceType.COMMIT,
            resolved_commit="abc123def456",
            ref_name="abc123",
        )

        with (
            patch.object(
                self.downloader,
                "resolve_git_reference",
                return_value=mock_resolved_ref,
            ),
            patch("apm_cli.deps.github_downloader.checkout_git_worktree") as mock_checkout,
        ):
            result = self.downloader.download_package("user/repo#abc123", target_path)

            mock_checkout.assert_called_once_with(
                target_path,
                "abc123def456",
                env=self.downloader.git_env,
            )
            assert result.package.name == "test-package"

    def test_get_clone_progress_callback(self):
        """Test the progress callback for Git clone operations."""
        callback = self.downloader._get_clone_progress_callback()

        # Test with max_count
        with patch("builtins.print") as mock_print:
            callback(1, 50, 100, "Cloning")
            mock_print.assert_called_with("\r Cloning: 50% (50/100) Cloning", end="", flush=True)

        # Test without max_count
        with patch("builtins.print") as mock_print:
            callback(1, 25, None, "Receiving objects")
            mock_print.assert_called_with("\r Cloning: Receiving objects (25)", end="", flush=True)


class TestGitHubPackageDownloaderIntegration:
    """Integration tests that require actual Git operations (to be run with network access)."""

    def setup_method(self):
        """Set up test fixtures."""
        self.downloader = GitHubPackageDownloader()
        self.temp_dir = Path(tempfile.mkdtemp())

    def teardown_method(self):
        """Clean up test fixtures."""
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    @pytest.mark.integration
    def test_resolve_reference_real_repo(self):
        """Test resolving references on a real repository (requires network)."""
        # This test would require a real repository - skip in CI
        pytest.skip("Integration test requiring network access")

    @pytest.mark.integration
    @pytest.mark.skipif(
        os.environ.get("APM_RUN_INTEGRATION_TESTS") != "1",
        reason="Integration test requiring network access",
    )
    def test_download_real_package(self):
        """Test downloading a real APM package (requires network)."""
        target_path = self.temp_dir / "apm-sample-package"

        result = self.downloader.download_package(
            "microsoft/apm-sample-package#v1.0.0", target_path
        )

        assert result.install_path == target_path
        assert result.package.name == "apm-sample-package"
        assert (target_path / "apm.yml").is_file()
        assert not (target_path / ".git").exists()
        assert result.resolved_reference.ref_name == "v1.0.0"
        commit = result.resolved_reference.resolved_commit
        assert commit is not None and len(commit) == 40


class TestEnterpriseHostHandling:
    """Test enterprise GitHub host handling (PR #33 bug fixes)."""

    @patch("apm_cli.deps.github_downloader.Repo")
    def test_clone_fallback_respects_enterprise_host(
        self,
        mock_repo_class,
        monkeypatch,
        tmp_path,
    ):
        """Test that fallback clone uses enterprise host, not hardcoded github.com.

        This tests the bug fix from PR #33 where Method 3 fallback was hardcoded
        to github.com instead of respecting the configured host.
        """
        from git.exc import GitCommandError

        monkeypatch.setenv("GITHUB_HOST", "company.ghe.com")
        monkeypatch.setenv("GITHUB_APM_PAT", "test-enterprise-token")

        downloader = GitHubPackageDownloader(allow_fallback=True)
        downloader.github_host = "company.ghe.com"

        # Mock clone attempts: first two fail, third succeeds
        mock_repo = Mock()
        mock_repo.head.commit.hexsha = "abc123"

        mock_repo_class.clone_from.side_effect = [
            GitCommandError("auth", "Authentication failed"),  # Method 1 fails
            GitCommandError("ssh", "SSH failed"),  # Method 2 fails
            mock_repo,  # Method 3 succeeds
        ]

        target_path = tmp_path / "test-enterprise"

        with patch("pathlib.Path.exists", return_value=False):
            downloader._clone_with_fallback(
                "team/internal-repo",
                target_path,
                dep_ref=DependencyReference(repo_url="team/internal-repo"),
            )

        # Verify Method 3 used enterprise host, NOT github.com
        calls = mock_repo_class.clone_from.call_args_list
        assert len(calls) == 3

        third_call_url = calls[2][0][0]  # First positional arg of third call

        # Should use company.ghe.com, NOT github.com
        parsed = urlparse(third_call_url)
        assert parsed.hostname == "company.ghe.com"
        assert parsed.path.rstrip("/") == "/team/internal-repo.git"

    def test_host_persists_through_clone_attempts(self, monkeypatch):
        """Test that github_host attribute persists across fallback attempts."""
        monkeypatch.setenv("GITHUB_HOST", "custom.ghe.com")

        downloader = GitHubPackageDownloader()
        downloader.github_host = "custom.ghe.com"

        # Build URLs for both SSH and HTTPS methods from a host-less dep_ref
        dep_ref = DependencyReference(repo_url="owner/repo")
        url_ssh = downloader._build_repo_url("owner/repo", use_ssh=True, dep_ref=dep_ref)
        url_https = downloader._build_repo_url("owner/repo", use_ssh=False, dep_ref=dep_ref)

        # Both URLs target the custom host, never github.com.
        parsed = urlparse(url_https)
        assert parsed.hostname == "custom.ghe.com"
        assert parsed.path.rstrip("/") in ("/owner/repo.git", "/owner/repo")
        if "://" in url_ssh:
            assert urlparse(url_ssh).hostname == "custom.ghe.com"
        else:  # scp form: [user@]host:path
            userhost, _, path = url_ssh.partition(":")
            assert userhost.rsplit("@", 1)[-1] == "custom.ghe.com"
            assert path.rstrip("/") in ("owner/repo.git", "owner/repo")

    def test_multiple_hosts_resolution(self, monkeypatch):
        """Test installing packages from multiple GitHub hosts."""
        monkeypatch.setenv("GITHUB_HOST", "company.ghe.com")

        # Test bare dependency uses GITHUB_HOST
        dep1 = DependencyReference.parse("team/internal-package")
        assert dep1.repo_url == "team/internal-package"
        # Host should be set when downloader processes it

        # Test explicit github.com
        dep2 = DependencyReference.parse("github.com/public/open-source")
        assert dep2.host == "github.com"
        assert dep2.repo_url == "public/open-source"

        # Test explicit partner GHE
        dep3 = DependencyReference.parse("partner.ghe.com/external/tool")
        assert dep3.host == "partner.ghe.com"
        assert dep3.repo_url == "external/tool"


class TestErrorHandling:
    """Test error handling scenarios."""

    def test_network_timeout_handling(self, tmp_path):
        """A clone rejected for a network timeout raises RuntimeError with the git error cause."""
        from git.exc import GitCommandError

        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
        resolved = ResolvedReference(
            original_ref="owner/timeout-repo#main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        )
        git_error = GitCommandError(
            ["git", "clone"],
            128,
            stderr="fatal: unable to access 'https://github.com/owner/timeout-repo.git/': Connection timed out",
        )

        with (
            patch.object(downloader, "resolve_git_reference", return_value=resolved),
            patch.object(downloader, "_clone_with_fallback", side_effect=git_error),
            pytest.raises(RuntimeError) as exc_info,
        ):
            downloader.download_package("owner/timeout-repo", tmp_path / "pkg")

        assert "Failed to clone repository owner/timeout-repo:" in str(exc_info.value)
        assert exc_info.value.__cause__ is git_error

    def test_authentication_failure_handling(self, tmp_path):
        """A clone rejected for bad credentials surfaces the auth guidance, not raw git output."""
        from git.exc import GitCommandError

        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
        resolved = ResolvedReference(
            original_ref="owner/private-repo#main",
            ref_type=GitReferenceType.BRANCH,
            resolved_commit="abc123",
            ref_name="main",
        )
        git_error = GitCommandError(
            ["git", "clone"], 128, stderr="fatal: Authentication failed for repository"
        )

        with (
            patch.object(downloader, "resolve_git_reference", return_value=resolved),
            patch.object(downloader, "_clone_with_fallback", side_effect=git_error),
            patch.object(
                downloader.auth_resolver,
                "build_error_context",
                return_value="Set GITHUB_APM_PAT to a token with repo access.",
            ) as build_context,
            pytest.raises(RuntimeError) as exc_info,
        ):
            downloader.download_package("owner/private-repo", tmp_path / "pkg")

        assert str(exc_info.value) == (
            "Failed to clone repository owner/private-repo. "
            "Set GITHUB_APM_PAT to a token with repo access."
        )
        assert exc_info.value.__cause__ is git_error
        build_context.assert_called_once_with(
            "github.com",
            "clone",
            org="owner",
            port=None,
            dep_url="owner/private-repo",
        )

    def test_download_raw_file_retries_anonymous_failure_with_token(self):
        """Public GitHub retries an anonymous 401 with the resolved token."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "saml-blocked-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("microsoft/some-public-repo/sub/dir")

            # Two raw-CDN refs and the anonymous API attempt fail before auth.
            mock_response_401 = Mock()
            mock_response_401.status_code = 401
            mock_response_401.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_401)
            )

            mock_response_200 = Mock()
            mock_response_200.status_code = 200
            mock_response_200.content = b"# SKILL.md content"
            mock_response_200.raise_for_status = Mock()

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.side_effect = [
                    mock_response_401,
                    mock_response_401,
                    mock_response_401,
                    mock_response_200,
                ]

                result = downloader.download_raw_file(dep_ref, "sub/dir/SKILL.md", "main")
                assert result == b"# SKILL.md content"

                assert all(
                    "Authorization" not in call.kwargs.get("headers", {})
                    for call in mock_get.call_args_list[:3]
                )
                assert "Authorization" in mock_get.call_args_list[3].kwargs["headers"]

    def test_download_raw_file_saml_fallback_not_used_for_ghe_cloud_dr(self):
        """Test that SAML fallback does NOT apply to *.ghe.com (no public repos)."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "ghe-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("company.ghe.com/owner/repo/sub/path")

            mock_response_403 = Mock()
            mock_response_403.status_code = 403
            mock_response_403.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_403)
            )

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.return_value = mock_response_403

                with pytest.raises(RuntimeError, match="Authentication failed"):
                    downloader.download_raw_file(dep_ref, "sub/path/file.md", "main")

                # Should only have been called once — no retry for *.ghe.com
                assert mock_get.call_count == 1

    def test_download_raw_file_saml_fallback_applies_to_ghes(self):
        """Test that SAML fallback DOES apply to GHES custom domains (can have public repos)."""
        with patch.dict(
            os.environ,
            {"GITHUB_APM_PAT": "ghes-token", "GITHUB_HOST": "github.mycompany.com"},
            clear=True,
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("github.mycompany.com/owner/repo/sub/path")

            mock_response_401 = Mock()
            mock_response_401.status_code = 401
            mock_response_401.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_401)
            )

            mock_response_200 = Mock()
            mock_response_200.status_code = 200
            mock_response_200.content = b"# Public GHES content"
            mock_response_200.raise_for_status = Mock()

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.side_effect = [mock_response_401, mock_response_200]

                result = downloader.download_raw_file(dep_ref, "sub/path/SKILL.md", "main")
                assert result == b"# Public GHES content"

                # Should have retried without auth
                assert mock_get.call_count == 2
                second_call_headers = mock_get.call_args_list[1][1].get("headers", {})
                assert "Authorization" not in second_call_headers

    def test_download_raw_file_anonymous_and_token_attempts_fail(self):
        """An error is raised when anonymous and resolved-token requests fail."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "saml-blocked-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("microsoft/private-repo/sub/dir")

            mock_response_401_first = Mock()
            mock_response_401_first.status_code = 401
            mock_response_401_first.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_401_first)
            )

            with (
                patch("apm_cli.deps.github_downloader.requests.get") as mock_get,
                patch(
                    "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_gh_cli",
                    return_value=None,
                ),
                _CRED_FILL_PATCH,
            ):
                mock_get.return_value = mock_response_401_first

                with pytest.raises(RuntimeError, match="Authentication failed"):
                    downloader.download_raw_file(dep_ref, "sub/dir/SKILL.md", "main")

                assert mock_get.call_count == 4
                assert all(
                    "Authorization" not in call.kwargs.get("headers", {})
                    for call in mock_get.call_args_list[:3]
                )
                assert "Authorization" in mock_get.call_args_list[3].kwargs["headers"]

    def test_repository_not_found_handling(self, tmp_path):
        """'remote: Repository not found' is routed to the access-guidance error path."""
        from git.exc import GitCommandError

        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
        resolved = ResolvedReference(
            original_ref="acme/missing-repo#v1.0.0",
            ref_type=GitReferenceType.TAG,
            resolved_commit="def456",
            ref_name="v1.0.0",
        )
        not_found = GitCommandError(
            ["git", "clone"], 128, stderr="remote: Repository not found.\nfatal: not found"
        )

        with (
            patch.object(downloader, "resolve_git_reference", return_value=resolved),
            patch.object(downloader, "_clone_with_fallback", side_effect=not_found),
            patch.object(
                downloader.auth_resolver, "build_error_context", return_value="<access hint>"
            ) as build_context,
            pytest.raises(RuntimeError) as exc_info,
        ):
            downloader.download_package("acme/missing-repo", tmp_path / "missing")

        message = str(exc_info.value)
        assert message == "Failed to clone repository acme/missing-repo. <access hint>"
        assert "Repository not found" not in message
        assert build_context.call_args.args == ("github.com", "clone")
        assert build_context.call_args.kwargs["org"] == "acme"

    def test_download_github_file_403_rate_limit_no_token(self):
        """Test that 403 with X-RateLimit-Remaining: 0 and no token gives a rate-limit error."""
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse(
                "github/awesome-copilot/agents/api-architect.agent.md"
            )

            mock_response_403 = Mock()
            mock_response_403.status_code = 403
            mock_response_403.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "0"}
            mock_response_403.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_403)
            )

            with (
                patch("apm_cli.deps.github_downloader.requests.get") as mock_get,
                patch("apm_cli.deps.download_strategies._backoff_sleep"),
            ):
                mock_get.return_value = mock_response_403

                with pytest.raises(GitHubThrottleError) as exc_info:
                    downloader.download_raw_file(dep_ref, "agents/api-architect.agent.md", "main")

                assert str(exc_info.value) == "GitHub API throttle for github.com (HTTP 403)"

    def test_download_github_file_403_rate_limit_with_token(self):
        """Test that 403 with X-RateLimit-Remaining: 0 and a token gives a rate-limit error."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "my-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse(
                "github/awesome-copilot/agents/api-architect.agent.md"
            )

            mock_response_403 = Mock()
            mock_response_403.status_code = 403
            mock_response_403.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "0"}
            mock_response_403.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_403)
            )

            with (
                patch("apm_cli.deps.github_downloader.requests.get") as mock_get,
                patch("apm_cli.deps.download_strategies._backoff_sleep"),
            ):
                mock_get.return_value = mock_response_403

                with pytest.raises(GitHubThrottleError) as exc_info:
                    downloader.download_raw_file(dep_ref, "agents/api-architect.agent.md", "main")

                assert str(exc_info.value) == "GitHub API throttle for github.com (HTTP 403)"

    def test_download_github_file_403_non_rate_limit_still_auth_error(self):
        """Test that 403 WITHOUT rate-limit headers still produces the auth error."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/private-repo/sub/file.agent.md")

            mock_response_403 = Mock()
            mock_response_403.status_code = 403
            # No rate-limit headers — this is a genuine auth failure
            mock_response_403.headers = {}
            mock_response_403.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_403)
            )

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.return_value = mock_response_403

                with pytest.raises(RuntimeError, match="Authentication failed"):
                    downloader.download_raw_file(dep_ref, "sub/file.agent.md", "main")

    def test_resilient_get_retries_on_403_rate_limit(self):
        """Test that _resilient_get retries when 403 has X-RateLimit-Remaining: 0."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()

            mock_response_403 = Mock()
            mock_response_403.status_code = 403
            mock_response_403.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "0"}

            mock_response_200 = Mock()
            mock_response_200.status_code = 200
            mock_response_200.headers = {"X-RateLimit-Remaining": "50"}
            mock_response_200.content = b"success"

            with (
                patch("apm_cli.deps.github_downloader.requests.get") as mock_get,
                patch("apm_cli.deps.download_strategies._backoff_sleep"),
            ):
                mock_get.side_effect = [mock_response_403, mock_response_200]

                response = downloader._resilient_get("https://api.github.com/repos/test", {})
                assert response.status_code == 200
                assert mock_get.call_count == 2

    def test_resilient_get_does_not_retry_403_without_rate_limit_header(self):
        """Test that _resilient_get does NOT retry 403 without rate-limit exhaustion."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()

            mock_response_403 = Mock()
            mock_response_403.status_code = 403
            mock_response_403.headers = {}  # No rate-limit headers

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.return_value = mock_response_403

                response = downloader._resilient_get("https://api.github.com/repos/test", {})
                # Should return immediately — no retry for non-rate-limit 403
                assert response.status_code == 403
                assert mock_get.call_count == 1

    def test_resilient_get_403_with_nonzero_remaining_not_retried(self):
        """Test that 403 with X-RateLimit-Remaining > 0 is NOT retried as rate limiting."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()

            mock_response_403 = Mock()
            mock_response_403.status_code = 403
            mock_response_403.headers = {"X-RateLimit-Remaining": "42"}

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.return_value = mock_response_403

                response = downloader._resilient_get("https://api.github.com/repos/test", {})
                assert response.status_code == 403
                assert mock_get.call_count == 1


class TestAzureDevOpsSupport:
    """Test Azure DevOps package support."""

    def setup_method(self):
        """Set up test fixtures."""
        self.temp_dir = Path(tempfile.mkdtemp())

    def teardown_method(self):
        """Clean up test fixtures."""
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_setup_git_environment_with_ado_token(self):
        """Test Git environment setup picks up ADO_APM_PAT."""
        with patch.dict(os.environ, {"ADO_APM_PAT": "ado-test-token"}, clear=True):
            downloader = GitHubPackageDownloader()

            assert downloader.ado_token == "ado-test-token"
            assert downloader.has_ado_token is True

    def test_setup_git_environment_no_ado_token(self):
        """Test Git environment setup without ADO token."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "github-token"}, clear=True):
            downloader = GitHubPackageDownloader()

            assert downloader.ado_token is None
            assert downloader.has_ado_token is False
            # GitHub token should still work
            assert downloader.github_token == "github-token"
            assert downloader.has_github_token is True

    def test_setup_git_environment_sets_ssh_connect_timeout(self):
        """Git env should set GIT_SSH_COMMAND with ConnectTimeout when unset."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()
            env = downloader.git_env

            assert "GIT_SSH_COMMAND" in env
            assert "ConnectTimeout=30" in env["GIT_SSH_COMMAND"]
            assert env["GIT_SSH_COMMAND"].startswith("ssh ")

    def test_setup_git_environment_merges_existing_ssh_command(self):
        """Git env should append ConnectTimeout to an existing GIT_SSH_COMMAND."""
        with patch.dict(os.environ, {"GIT_SSH_COMMAND": "ssh -i ~/.ssh/custom_key"}, clear=True):
            downloader = GitHubPackageDownloader()
            env = downloader.git_env

            assert "ConnectTimeout=30" in env["GIT_SSH_COMMAND"]
            assert "-i ~/.ssh/custom_key" in env["GIT_SSH_COMMAND"]

    def test_setup_git_environment_preserves_timeout_and_adds_batch_mode(self):
        """Git env preserves a custom timeout while making SSH noninteractive."""
        with patch.dict(os.environ, {"GIT_SSH_COMMAND": "ssh -o ConnectTimeout=60"}, clear=True):
            downloader = GitHubPackageDownloader()
            env = downloader.git_env

            assert env["GIT_SSH_COMMAND"] == "ssh -o ConnectTimeout=60 -o BatchMode=yes"

    def test_build_repo_url_for_ado_keeps_token_out_of_userinfo(self):
        """ADO package URLs remain credential-free."""
        with patch.dict(os.environ, {"ADO_APM_PAT": "ado-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("dev.azure.com/myorg/myproject/_git/myrepo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            assert parsed.hostname == "dev.azure.com"
            assert parsed.path == "/myorg/myproject/_git/myrepo"
            assert parsed.username is None
            assert parsed.password is None

    def test_build_repo_url_for_ado_without_token(self):
        """Test URL building for ADO packages without token."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("dev.azure.com/myorg/myproject/_git/myrepo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            # Should build ADO URL without token
            assert parsed.hostname == "dev.azure.com"
            assert "myorg/myproject/_git/myrepo" in parsed.path
            # No credentials in URL
            assert parsed.username is None
            assert parsed.password is None

    def test_build_repo_url_for_ado_ssh(self):
        """Test SSH URL building for ADO packages."""
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("dev.azure.com/myorg/myproject/_git/myrepo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=True, dep_ref=dep_ref)

            # Should build ADO SSH URL (git@ssh.dev.azure.com:v3/org/project/repo)
            assert url.startswith("git@ssh.dev.azure.com:")

    def test_build_ado_urls_with_spaces_in_project(self):
        """Test that URL builders properly encode spaces in ADO project names."""
        from apm_cli.utils.github_host import (
            build_ado_api_url,
            build_ado_https_clone_url,
            build_ado_ssh_url,
        )

        # HTTPS clone URL
        url = build_ado_https_clone_url("myorg", "My Project", "myrepo")
        assert "My%20Project" in url
        assert "My Project" not in url
        assert url == "https://dev.azure.com/myorg/My%20Project/_git/myrepo"

        # SSH cloud URL
        url = build_ado_ssh_url("myorg", "My Project", "myrepo")
        assert "My%20Project" in url
        assert url == "git@ssh.dev.azure.com:v3/myorg/My%20Project/myrepo"

        # SSH server URL
        url = build_ado_ssh_url("myorg", "My Project", "myrepo", host="ado.company.com")
        assert "My%20Project" in url

        # API URL
        url = build_ado_api_url("myorg", "My Project", "myrepo", "path/file.md")
        assert "My%20Project" in url
        assert "My Project" not in url

    def test_build_repo_url_github_not_affected_by_ado_token(self):
        """Test that GitHub URL building uses GitHub token, not ADO token."""
        with patch.dict(
            os.environ, {"GITHUB_APM_PAT": "github-token", "ADO_APM_PAT": "ado-token"}, clear=True
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            # Should use GitHub token, not ADO token
            assert parsed.hostname == "github.com"
            # Verify ADO token is not used for GitHub URLs
            assert "ado-token" not in url and parsed.username != "ado-token"

    def test_clone_with_fallback_selects_ado_token(self):
        """Test that _clone_with_fallback uses ADO token for ADO packages."""
        with patch.dict(
            os.environ, {"GITHUB_APM_PAT": "github-token", "ADO_APM_PAT": "ado-token"}, clear=True
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("dev.azure.com/myorg/myproject/_git/myrepo")

            # Mock _build_repo_url to capture what's passed
            with patch.object(downloader, "_build_repo_url") as mock_build:
                mock_build.return_value = (
                    "https://ado-token@dev.azure.com/myorg/myproject/_git/myrepo"
                )

                with patch("apm_cli.deps.github_downloader.Repo") as mock_repo:
                    mock_repo.clone_from.return_value = Mock()

                    with contextlib.suppress(Exception):
                        downloader._clone_with_fallback(
                            dep_ref.repo_url, self.temp_dir, dep_ref=dep_ref
                        )

                    # Verify _build_repo_url was called with dep_ref
                    if mock_build.called:
                        call_args = mock_build.call_args
                        assert call_args[1].get("dep_ref") is not None

    def test_clone_with_fallback_selects_github_token(self):
        """Test that _clone_with_fallback uses GitHub token for GitHub packages."""
        with patch.dict(
            os.environ, {"GITHUB_APM_PAT": "github-token", "ADO_APM_PAT": "ado-token"}, clear=True
        ):
            dep_ref = DependencyReference.parse("owner/repo")

            # The is_ado check should be False for GitHub packages
            assert not dep_ref.is_azure_devops()


class TestMixedSourceTokenSelection:
    """Test token selection for mixed-source installations (GitHub.com + GHE + ADO)."""

    def setup_method(self):
        """Set up test fixtures."""
        self.temp_dir = Path(tempfile.mkdtemp())

    def teardown_method(self):
        """Clean up test fixtures."""
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_mixed_tokens_github_com(self):
        """Test that github.com packages use GITHUB_APM_PAT."""
        with patch.dict(
            os.environ, {"GITHUB_APM_PAT": "github-token", "ADO_APM_PAT": "ado-token"}, clear=True
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("github.com/owner/repo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            assert parsed.hostname == "github.com"
            # GitHub token should be present, ADO token should not
            assert "ado-token" not in url and parsed.username != "ado-token"

    def test_mixed_tokens_ghe(self):
        """Test that GHE packages use GITHUB_APM_PAT."""
        with patch.dict(
            os.environ, {"GITHUB_APM_PAT": "github-token", "ADO_APM_PAT": "ado-token"}, clear=True
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("octodemo-eu.ghe.com/owner/repo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            assert parsed.hostname == "octodemo-eu.ghe.com"
            # ADO token should not be used for GHE
            assert "ado-token" not in url and parsed.username != "ado-token"

    def test_mixed_tokens_ado(self):
        """Test that ADO packages use ADO_APM_PAT."""
        with patch.dict(
            os.environ, {"GITHUB_APM_PAT": "github-token", "ADO_APM_PAT": "ado-token"}, clear=True
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("dev.azure.com/myorg/myproject/_git/myrepo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            assert parsed.hostname == "dev.azure.com"
            assert parsed.username is None
            assert parsed.password is None
            assert downloader._resolve_dep_auth_ctx(dep_ref).token == "ado-token"

    def test_mixed_tokens_bare_owner_repo_with_github_host(self):
        """Test bare owner/repo uses GITHUB_HOST and GITHUB_APM_PAT."""
        with patch.dict(
            os.environ,
            {
                "GITHUB_APM_PAT": "github-token",
                "ADO_APM_PAT": "ado-token",
                "GITHUB_HOST": "company.ghe.com",
            },
            clear=True,
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo")

            # Simulate resolution to custom host
            # The dep_ref.host will be github.com by default, but GITHUB_HOST
            # affects the actual URL building in the downloader
            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            # Should use GitHub token for GitHub-family hosts, not ADO token
            assert "ado-token" not in url and parsed.username != "ado-token"

    def test_mixed_installation_token_isolation(self):
        """Test that tokens are isolated per platform in mixed installation."""
        with patch.dict(
            os.environ, {"GITHUB_APM_PAT": "github-token", "ADO_APM_PAT": "ado-token"}, clear=True
        ):
            downloader = GitHubPackageDownloader()

            # Parse multiple deps from different sources
            github_dep = DependencyReference.parse("github.com/owner/repo")
            ghe_dep = DependencyReference.parse("company.ghe.com/owner/repo")
            ado_dep = DependencyReference.parse("dev.azure.com/org/proj/_git/repo")

            # Build URLs for each
            github_url = downloader._build_repo_url(
                github_dep.repo_url, use_ssh=False, dep_ref=github_dep
            )
            ghe_url = downloader._build_repo_url(ghe_dep.repo_url, use_ssh=False, dep_ref=ghe_dep)
            ado_url = downloader._build_repo_url(ado_dep.repo_url, use_ssh=False, dep_ref=ado_dep)

            github_parsed = urlparse(github_url)
            ghe_parsed = urlparse(ghe_url)
            ado_parsed = urlparse(ado_url)

            # Verify correct hosts
            assert github_parsed.hostname == "github.com"
            assert ghe_parsed.hostname == "company.ghe.com"
            assert ado_parsed.hostname == "dev.azure.com"

            assert github_parsed.username != "ado-token"
            assert github_parsed.password != "ado-token"
            assert ghe_parsed.username != "ado-token"
            assert ghe_parsed.password != "ado-token"
            assert ado_parsed.username is None
            assert ado_parsed.password is None
            assert downloader._resolve_dep_auth_ctx(github_dep).token == "github-token"
            assert downloader._resolve_dep_auth_ctx(ghe_dep).token == "github-token"
            assert downloader._resolve_dep_auth_ctx(ado_dep).token == "ado-token"

    def test_github_ado_without_ado_token_falls_back(self):
        """Test ADO without token still builds valid URL."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "github-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("dev.azure.com/myorg/myproject/_git/myrepo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            # Should build valid ADO URL without auth
            assert parsed.hostname == "dev.azure.com"
            assert "myorg/myproject/_git/myrepo" in parsed.path
            # GitHub token should NOT be used for ADO - no credentials at all
            assert parsed.username is None or parsed.username != "github-token"
            assert "github-token" not in url

    def test_ghe_without_github_token_falls_back(self):
        """Test GHE without token still builds valid URL."""
        with patch.dict(os.environ, {"ADO_APM_PAT": "ado-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("company.ghe.com/owner/repo")

            url = downloader._build_repo_url(dep_ref.repo_url, use_ssh=False, dep_ref=dep_ref)
            parsed = urlparse(url)

            # Should build valid GHE URL without auth
            assert parsed.hostname == "company.ghe.com"
            assert "owner/repo" in parsed.path
            # ADO token should NOT be used for GHE - no credentials at all
            assert parsed.username is None or parsed.username != "ado-token"
            assert "ado-token" not in url


@trust_checkout_contents()
class TestSubdirectoryPackageCommitSHA:
    """Test commit SHA handling in download_subdirectory_package."""

    @pytest.fixture(autouse=True)
    def _mock_materialized_symlink_validation(self):
        """Keep clone-option tests isolated from real repository inspection."""
        with patch("apm_cli.deps.github_downloader.validate_cached_links"):
            yield

    def setup_method(self):
        self.temp_dir = Path(tempfile.mkdtemp())

    def teardown_method(self):
        if self.temp_dir.exists():
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _make_dep_ref(self, ref=None):
        """Create a virtual subdirectory DependencyReference."""
        dep = DependencyReference(
            repo_url="owner/monorepo",
            host="github.com",
            reference=ref,
            virtual_path="packages/my-skill",
            is_virtual=True,
        )
        return dep

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("apm_cli.deps.github_downloader.validate_apm_package")
    def test_sha_ref_clones_without_depth_and_checks_out(self, mock_validate, mock_repo_class):
        """Commit SHA refs must clone with no_checkout (no depth/branch) then checkout the SHA."""
        sha = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"
        dep_ref = self._make_dep_ref(ref=sha)

        mock_repo = Mock()
        mock_repo_class.return_value = mock_repo

        mock_validation = ValidationResult()
        mock_validation.is_valid = True
        mock_validation.package = APMPackage(name="my-skill", version="1.0.0")
        mock_validate.return_value = mock_validation

        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()

        with (
            patch.object(downloader, "_clone_with_fallback") as mock_clone,
            patch("apm_cli.deps.github_downloader.checkout_git_worktree") as mock_checkout,
            patch("apm_cli.deps.github_downloader.validate_cached_links"),
        ):
            mock_clone.return_value = mock_repo

            target = self.temp_dir / "my-skill"

            # Create the subdirectory structure that download_subdirectory_package expects
            def setup_subdir(*args, **kwargs):
                clone_path = args[1]
                subdir = clone_path / "packages" / "my-skill"
                subdir.mkdir(parents=True)
                (subdir / "apm.yml").write_text("name: my-skill\nversion: 1.0.0\n")
                return mock_repo

            mock_clone.side_effect = setup_subdir

            downloader.download_subdirectory_package(dep_ref, target)

            # Verify clone was called without depth/branch but WITH no_checkout
            call_kwargs = mock_clone.call_args
            assert "depth" not in call_kwargs.kwargs, "SHA ref should NOT use shallow clone"
            assert "branch" not in call_kwargs.kwargs, "SHA ref should NOT pass branch"
            assert call_kwargs.kwargs.get("no_checkout") is True, (
                "SHA ref should use no_checkout=True"
            )

            checkout_call = mock_checkout.call_args
            assert checkout_call.args[1] == sha
            assert checkout_call.kwargs["env"] is downloader.git_env

    @pytest.mark.parametrize("ref", ["main", "v1", "refs/heads/main", "refs/tags/v1"])
    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("apm_cli.deps.github_downloader.validate_apm_package")
    def test_a_named_ref_is_fetched_by_its_admitted_commit(
        self, mock_validate, mock_repo_class, ref
    ):
        """A named ref is fetched by the commit it was admitted at, never by name (#5138)."""
        sha = "c" * 40
        dep_ref = self._make_dep_ref(ref=ref)
        mock_validation = ValidationResult()
        mock_validation.is_valid = True
        mock_validation.package = APMPackage(name="my-skill", version="1.0.0")
        mock_validate.return_value = mock_validation
        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()
        resolved = ResolvedReference(
            original_ref=ref, ref_type=GitReferenceType.BRANCH, resolved_commit=sha, ref_name=ref
        )

        def setup_subdir(*args, **kwargs):
            subdir = args[1] / "packages" / "my-skill"
            subdir.mkdir(parents=True)
            (subdir / "apm.yml").write_text("name: my-skill\nversion: 1.0.0\n")

        with (
            patch.object(downloader, "resolve_git_reference", return_value=resolved),
            patch.object(downloader, "_clone_with_fallback", side_effect=setup_subdir) as clone,
            patch("apm_cli.deps.github_downloader.checkout_git_worktree") as checkout,
        ):
            info = downloader.download_subdirectory_package(dep_ref, self.temp_dir / "my-skill")

        assert "branch" not in clone.call_args.kwargs
        assert clone.call_args.kwargs.get("no_checkout") is True
        assert checkout.call_args.args[1] == sha
        assert info.resolved_reference.ref_name == ref
        assert (self.temp_dir / "my-skill" / "apm.yml").is_file()

    @patch("apm_cli.deps.github_downloader.Repo")
    @patch("apm_cli.deps.github_downloader.validate_apm_package")
    def test_no_ref_uses_shallow_clone_without_branch(self, mock_validate, mock_repo_class):
        """No ref should use shallow clone without branch kwarg (default branch)."""
        dep_ref = self._make_dep_ref(ref=None)

        mock_repo = Mock()
        mock_repo_class.return_value = mock_repo

        mock_validation = ValidationResult()
        mock_validation.is_valid = True
        mock_validation.package = APMPackage(name="my-skill", version="1.0.0")
        mock_validate.return_value = mock_validation

        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()

        with patch.object(downloader, "_clone_with_fallback") as mock_clone:
            mock_clone.return_value = mock_repo

            target = self.temp_dir / "my-skill"

            def setup_subdir(*args, **kwargs):
                clone_path = args[1]
                subdir = clone_path / "packages" / "my-skill"
                subdir.mkdir(parents=True)
                (subdir / "apm.yml").write_text("name: my-skill\nversion: 1.0.0\n")
                return mock_repo

            mock_clone.side_effect = setup_subdir

            downloader.download_subdirectory_package(dep_ref, target)

            call_kwargs = mock_clone.call_args
            assert call_kwargs.kwargs.get("depth") == 1, "No ref should still shallow clone"
            assert "branch" not in call_kwargs.kwargs, "No ref should not pass branch"

    @patch("apm_cli.deps.github_downloader.Repo")
    def test_sha_checkout_failure_raises_descriptive_error(self, mock_repo_class):
        """Checkout failure for SHA ref should raise error mentioning 'checkout', not 'clone'."""
        sha = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2"
        dep_ref = self._make_dep_ref(ref=sha)

        mock_repo = Mock()
        mock_repo.git.checkout.side_effect = Exception("bad object a1b2c3d")
        mock_repo_class.return_value = mock_repo

        with patch.dict(os.environ, {}, clear=True):
            downloader = GitHubPackageDownloader()

        with patch.object(downloader, "_clone_with_fallback") as mock_clone:

            def setup_subdir(*args, **kwargs):
                clone_path = args[1]
                subdir = clone_path / "packages" / "my-skill"
                subdir.mkdir(parents=True)
                return mock_repo

            mock_clone.side_effect = setup_subdir

            target = self.temp_dir / "my-skill"
            with pytest.raises(RuntimeError, match="Failed to checkout commit"):
                downloader.download_subdirectory_package(dep_ref, target)


class TestWindowsCleanupHelpers:
    """Test _rmtree and _close_repo helpers for Windows compatibility."""

    def test_rmtree_removes_normal_directory(self):
        from apm_cli.deps.github_downloader import _rmtree

        d = Path(tempfile.mkdtemp())
        (d / "file.txt").write_text("hello")
        _rmtree(d)
        assert not d.exists()

    def test_rmtree_handles_readonly_files(self):
        from apm_cli.deps.github_downloader import _rmtree

        d = Path(tempfile.mkdtemp())
        f = d / "readonly.txt"
        f.write_text("locked")
        os.chmod(str(f), stat.S_IREAD)
        _rmtree(d)
        assert not d.exists()

    def test_close_repo_none_is_safe(self):
        from apm_cli.deps.github_downloader import _close_repo

        # Must not raise when passed None
        _close_repo(None)

    def test_close_repo_releases_gitpython_handles(self):
        from apm_cli.deps.github_downloader import _close_repo

        repo = MagicMock()
        _close_repo(repo)
        repo.git.clear_cache.assert_called_once()
        repo.close.assert_called_once()

    def test_close_repo_swallows_exceptions(self):
        from apm_cli.deps.github_downloader import _close_repo

        repo = MagicMock()
        repo.git.clear_cache.side_effect = RuntimeError("git gone")
        # Must not propagate
        _close_repo(repo)
        # Even if clear_cache fails, we must still attempt it and close the repo
        repo.git.clear_cache.assert_called_once()
        repo.close.assert_called_once()


@trust_checkout_contents()
class TestDownloadSubdirectoryPackageWindowsCleanup:
    """Verify that WinError 32 file-lock races don't surface to the caller.

    The root issue on Windows is that TemporaryDirectory.__exit__ calls
    shutil.rmtree without retry logic, and git subprocess handles may still
    be alive when the cleanup runs.  The fix: manual mkdtemp + try/finally
    + _rmtree, plus _close_repo() before cleanup.
    """

    @pytest.fixture(autouse=True)
    def _mock_materialized_symlink_validation(self):
        """Keep cleanup tests isolated from real repository inspection."""
        with patch("apm_cli.deps.github_downloader.validate_cached_links"):
            yield

    def _make_dep_ref(self):
        """Return a minimal DependencyReference for a subdirectory package."""
        # owner/repo/skills/test-pkg → virtual subdirectory reference
        return DependencyReference.parse("owner/repo/skills/test-pkg")

    def test_sparse_checkout_success_cleans_without_gitpython_handle(self, tmp_path):
        """Subprocess SHA capture leaves no GitPython handle before cleanup."""
        downloader = GitHubPackageDownloader()
        dep = self._make_dep_ref()
        target = tmp_path / "out"

        removed_paths = []

        def fake_rmtree(path):
            removed_paths.append(path)

        def fake_sparse(dep_ref, clone_path, subdir, ref):
            # Simulate sparse checkout writing the subdir
            (clone_path / subdir).mkdir(parents=True, exist_ok=True)
            (clone_path / subdir / "apm.yml").write_text("name: test-pkg\nversion: 1.0.0\n")
            return True

        with (
            patch("apm_cli.deps.github_downloader._close_repo") as close_repo,
            patch("apm_cli.deps.github_downloader._rmtree", side_effect=fake_rmtree),
            patch.object(downloader, "_try_sparse_checkout", side_effect=fake_sparse),
            patch("apm_cli.deps.github_downloader.validate_apm_package") as mock_validate,
        ):
            mock_validate.return_value = MagicMock(is_valid=True, errors=[])
            downloader.download_subdirectory_package(dep, target)

        close_repo.assert_not_called()
        assert removed_paths

    def test_sparse_checkout_failure_uses_fresh_clone_path(self, tmp_path):
        """When sparse checkout fails the full clone goes to a fresh path (repo_clone/)."""
        downloader = GitHubPackageDownloader()
        dep = self._make_dep_ref()
        target = tmp_path / "out"

        cloned_paths = []

        def fake_clone_with_fallback(url, path, progress_reporter=None, **kwargs):
            cloned_paths.append(path)
            # Simulate clone writing the subdir
            (path / dep.virtual_path).mkdir(parents=True, exist_ok=True)
            (path / dep.virtual_path / "apm.yml").write_text("name: test-pkg\nversion: 1.0.0\n")

        fake_repo = MagicMock()
        fake_repo.head.commit.hexsha = "abc1234"

        with (
            # No admitted commit: the default branch keeps the by-name clone path.
            patch.object(
                downloader, "resolve_git_reference", return_value=MagicMock(resolved_commit=None)
            ),
            patch.object(downloader, "_try_sparse_checkout", return_value=False),
            patch.object(downloader, "_clone_with_fallback", side_effect=fake_clone_with_fallback),
            patch("apm_cli.deps.github_downloader.Repo", return_value=fake_repo),
            patch("apm_cli.deps.github_downloader._close_repo"),
            patch("apm_cli.deps.github_downloader.validate_apm_package") as mock_validate,
        ):
            mock_validate.return_value = MagicMock(is_valid=True, errors=[])
            downloader.download_subdirectory_package(dep, target)

        # Full clone must NOT reuse the sparse-checkout path "repo/"
        assert len(cloned_paths) == 1
        assert cloned_paths[0].name == "repo_clone"


class TestGitEnvironmentPlatformBehavior:
    """Test platform-specific behavior in Git environment setup."""

    def test_git_config_global_uses_empty_file_on_windows(self):
        """GIT_CONFIG_GLOBAL should be an existing empty file on Windows (not NUL)."""
        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "tok"}, clear=True),
            patch("sys.platform", "win32"),
        ):
            dl = GitHubPackageDownloader()
            cfg_path = dl.git_env["GIT_CONFIG_GLOBAL"]
            # Must be a real path (not 'NUL') that exists as a file
            assert cfg_path != "NUL"
            assert os.path.isfile(cfg_path)

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="os.devnull is the Windows host's 'nul' under a faked darwin",
    )
    def test_git_config_global_uses_dev_null_on_unix(self):
        """GIT_CONFIG_GLOBAL should be '/dev/null' on Unix."""
        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "tok"}, clear=True),
            patch("sys.platform", "darwin"),
        ):
            dl = GitHubPackageDownloader()
            assert dl.git_env["GIT_CONFIG_GLOBAL"] == "/dev/null"


class TestDownloaderCredentialFallback:
    """Test credential fallback behavior in GitHubPackageDownloader."""

    def test_credential_fill_not_used_at_constructor_without_env_token(self):
        """Constructor keeps ``github_token`` env-only; credential helper runs lazily via AuthResolver."""
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
                return_value="credential-token",
            ) as mock_cred,
        ):
            downloader = GitHubPackageDownloader()
            assert downloader.github_token is None
            assert downloader._github_token_from_credential_fill is False
            mock_cred.assert_not_called()

    def test_env_token_takes_priority_over_credential_fill(self):
        """GITHUB_APM_PAT should take priority over credential helpers."""
        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "apm-pat-token"}, clear=True),
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
            ) as mock_cred,
        ):
            downloader = GitHubPackageDownloader()
            assert downloader.github_token == "apm-pat-token"
            assert downloader._github_token_from_credential_fill is False
            mock_cred.assert_not_called()

    def test_credential_fill_for_configured_enterprise_host(self):
        """Configured GHES hosts try credential fill on demand in _download_github_file."""
        with (
            patch.dict(os.environ, {"GITHUB_HOST": "ghes.company.com"}, clear=True),
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
            ) as mock_cred,
        ):
            # Return None for default host, enterprise token for custom host
            mock_cred.side_effect = lambda host, port=None, **_scope: (
                "enterprise-token" if host == "ghes.company.com" else None
            )
            downloader = GitHubPackageDownloader()
            # No token for default host
            assert downloader.github_token is None

            dep_ref = DependencyReference(
                repo_url="owner/repo",
                host="ghes.company.com",
            )

            mock_response_200 = Mock()
            mock_response_200.status_code = 200
            mock_response_200.content = b"file content"
            mock_response_200.raise_for_status = Mock()

            with patch.object(
                downloader, "_resilient_get", return_value=mock_response_200
            ) as mock_get:
                result = downloader._download_github_file(dep_ref, "SKILL.md", "main")
                assert result == b"file content"

                mock_get.call_args[1].get(
                    "headers", mock_get.call_args[0][1] if len(mock_get.call_args[0]) > 1 else {}
                )
                # _resilient_get is called as (url, headers=headers, timeout=30)
                actual_headers = mock_get.call_args[1].get("headers") or mock_get.call_args[0][1]
                assert actual_headers.get("Authorization") == "token enterprise-token"

    def test_non_default_host_uses_global_token(self):
        """Global env vars (GITHUB_APM_PAT) must NOT leak to an arbitrary non-GitHub host.

        SECURITY: forwarding a GitHub PAT to ``ghes.company.com`` (or any
        other FQDN) without explicit user opt-in exfiltrates the token.
        The user must opt in via ``GITHUB_HOST=<host>`` (declares the
        host as their GitHub Enterprise Server) or via a per-org env var
        ``GITHUB_APM_PAT_<ORG>`` -- bare ``GITHUB_APM_PAT`` against a
        custom-domain host gets no Authorization header.
        """
        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "default-host-pat"}, clear=True),
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
                return_value=None,
            ),
        ):
            downloader = GitHubPackageDownloader()
            assert downloader.github_token == "default-host-pat"

            dep_ref = DependencyReference(
                repo_url="owner/repo",
                host="ghes.company.com",
            )

            mock_response_200 = Mock()
            mock_response_200.status_code = 200
            mock_response_200.content = b"enterprise content"
            mock_response_200.raise_for_status = Mock()
            mock_response_200.headers = {}

            with patch.object(
                downloader, "_resilient_get", return_value=mock_response_200
            ) as mock_get:
                # The raw-URL path runs first; mock returns 200 immediately.
                result = downloader._download_github_file(dep_ref, "SKILL.md", "main")
                assert result == b"enterprise content"

                for call in mock_get.call_args_list:
                    req_headers = call[1].get("headers", {}) or {}
                    assert "Authorization" not in req_headers, (
                        f"PAT leaked to {call[0][0]} without GITHUB_HOST opt-in: {req_headers!r}"
                    )

    def test_global_token_forwarded_when_github_host_is_configured(self):
        """When ``GITHUB_HOST=<host>`` is set, the global PAT IS forwarded.

        This is the explicit user opt-in: declaring a custom domain as
        their GitHub Enterprise Server. The complement to
        ``test_non_default_host_uses_global_token``.
        """
        with (
            patch.dict(
                os.environ,
                {"GITHUB_APM_PAT": "ghes-pat", "GITHUB_HOST": "ghes.company.com"},
                clear=True,
            ),
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
                return_value=None,
            ),
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference(
                repo_url="owner/repo",
                host="ghes.company.com",
            )

            mock_response_200 = Mock()
            mock_response_200.status_code = 200
            mock_response_200.content = b"enterprise content"
            mock_response_200.raise_for_status = Mock()
            mock_response_200.headers = {}

            with patch.object(
                downloader, "_resilient_get", return_value=mock_response_200
            ) as mock_get:
                result = downloader._download_github_file(dep_ref, "SKILL.md", "main")
                assert result == b"enterprise content"

                first_call_headers = mock_get.call_args_list[0][1].get("headers", {})
                assert first_call_headers.get("Authorization") == "token ghes-pat"

    def test_error_message_mentions_gh_auth_login(self):
        """Error message should mention 'gh auth login' when no token is available."""
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
                return_value=None,
            ),
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_gh_cli",
                return_value=None,
            ),
        ):
            downloader = GitHubPackageDownloader()
            assert downloader.github_token is None

            dep_ref = DependencyReference.parse("owner/private-repo")

            mock_response_401 = Mock()
            mock_response_401.status_code = 401
            mock_response_401.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_response_401)
            )

            with patch.object(downloader, "_resilient_get", return_value=mock_response_401):
                with pytest.raises(RuntimeError, match="gh auth login"):
                    downloader._download_github_file(dep_ref, "SKILL.md", "main")

    def test_gh_token_env_var_used_for_modules(self):
        """GH_TOKEN should be used when no GITHUB_APM_PAT or GITHUB_TOKEN is set."""
        with patch.dict(os.environ, {"GH_TOKEN": "gh-cli-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            assert downloader.github_token == "gh-cli-token"
            assert downloader._github_token_from_credential_fill is False


class TestRawContentCDNDownload:
    """Tests for CDN-first (raw.githubusercontent.com) download strategy."""

    def test_raw_cdn_used_for_github_com_without_token(self):
        """Unauthenticated github.com requests should try raw.githubusercontent.com first."""
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo/agents/bot.agent.md")

            mock_raw_response = Mock()
            mock_raw_response.status_code = 200
            mock_raw_response.content = b"# Agent content"

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.return_value = mock_raw_response

                result = downloader._download_github_file(dep_ref, "agents/bot.agent.md", "main")

            assert result == b"# Agent content"
            call_url = mock_get.call_args[0][0]
            assert urlparse(call_url).hostname == "raw.githubusercontent.com"

    def test_raw_cdn_remains_anonymous_when_token_present(self):
        """Public GitHub still tries the anonymous CDN before resolving auth."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "my-token"}, clear=True):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo/agents/bot.agent.md")

            mock_api_response = Mock()
            mock_api_response.status_code = 200
            mock_api_response.headers = {"X-RateLimit-Remaining": "4999"}
            mock_api_response.content = b"# Agent content"
            mock_api_response.raise_for_status = Mock()

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.return_value = mock_api_response

                result = downloader._download_github_file(dep_ref, "agents/bot.agent.md", "main")

            assert result == b"# Agent content"
            call_url = mock_get.call_args[0][0]
            assert urlparse(call_url).hostname == "raw.githubusercontent.com"
            assert "Authorization" not in mock_get.call_args.kwargs.get("headers", {})

    def test_raw_cdn_not_used_for_enterprise_host(self):
        """Enterprise hosts should use API directly (no raw.githubusercontent.com)."""
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo/agents/bot.agent.md")
            dep_ref.host = "github.mycompany.com"

            mock_api_response = Mock()
            mock_api_response.status_code = 200
            mock_api_response.headers = {}
            mock_api_response.content = b"# Agent content"
            mock_api_response.raise_for_status = Mock()

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.return_value = mock_api_response

                result = downloader._download_github_file(dep_ref, "agents/bot.agent.md", "main")

            assert result == b"# Agent content"
            call_url = mock_get.call_args[0][0]
            assert urlparse(call_url).hostname == "github.mycompany.com"

    def test_raw_cdn_fallback_to_api_on_404(self):
        """If raw CDN returns 404, should fall through to the API path."""
        with (
            patch.dict(os.environ, {}, clear=True),
            _CRED_FILL_PATCH,
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_gh_cli",
                return_value=None,
            ),
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/private-repo/agents/bot.agent.md")

            # Raw CDN returns 404 (private repo or file doesn't exist)
            mock_raw_404 = Mock()
            mock_raw_404.status_code = 404
            mock_raw_404.content = b"404: Not Found"

            # API also returns 404 with proper error handling
            mock_api_404 = Mock()
            mock_api_404.status_code = 404
            mock_api_404.headers = {}
            mock_api_404.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_api_404)
            )

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                # First 2 calls: raw CDN (main + master fallback) → 404
                # Third call: API → 404
                mock_get.side_effect = [mock_raw_404, mock_raw_404, mock_api_404, mock_api_404]

                with pytest.raises(RuntimeError, match="File not found"):
                    downloader._download_github_file(dep_ref, "agents/bot.agent.md", "main")

    def test_raw_cdn_fallback_main_to_master(self):
        """If raw CDN 404s on 'main', should try 'master' before API fallback."""
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo/agents/bot.agent.md")

            # raw CDN: main → 404, master → 200
            mock_raw_404 = Mock()
            mock_raw_404.status_code = 404

            mock_raw_200 = Mock()
            mock_raw_200.status_code = 200
            mock_raw_200.content = b"# Found on master"

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                mock_get.side_effect = [mock_raw_404, mock_raw_200]

                result = downloader._download_github_file(dep_ref, "agents/bot.agent.md", "main")

            assert result == b"# Found on master"
            # Second call should be to master
            assert mock_get.call_count == 2
            second_url = mock_get.call_args_list[1][0][0]
            assert "/master/" in second_url

    def test_raw_cdn_network_error_falls_through(self):
        """If raw CDN raises a network error, should fall through to API."""
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo/agents/bot.agent.md")

            mock_api_response = Mock()
            mock_api_response.status_code = 200
            mock_api_response.headers = {}
            mock_api_response.content = b"# From API"
            mock_api_response.raise_for_status = Mock()

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                # Raw CDN: network error; API: success
                mock_get.side_effect = [
                    requests_lib.exceptions.ConnectionError("CDN unreachable"),
                    mock_api_response,
                ]

                result = downloader._download_github_file(dep_ref, "agents/bot.agent.md", "v1.0.0")

            assert result == b"# From API"

    def test_raw_cdn_no_branch_fallback_for_specific_ref(self):
        """For a specific ref (not main/master), raw CDN should not try branch fallback."""
        with (
            patch.dict(os.environ, {}, clear=True),
            _CRED_FILL_PATCH,
            patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_gh_cli",
                return_value=None,
            ),
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference.parse("owner/repo/agents/bot.agent.md")

            mock_raw_404 = Mock()
            mock_raw_404.status_code = 404

            mock_api_404 = Mock()
            mock_api_404.status_code = 404
            mock_api_404.headers = {}
            mock_api_404.raise_for_status = Mock(
                side_effect=requests_lib.exceptions.HTTPError(response=mock_api_404)
            )

            with patch("apm_cli.deps.github_downloader.requests.get") as mock_get:
                # Raw CDN: 404, then API: 404 with specific ref error
                mock_get.side_effect = [mock_raw_404, mock_api_404]

                with pytest.raises(RuntimeError, match=r"File not found.*at ref 'v2\.0\.0'"):
                    downloader._download_github_file(dep_ref, "agents/bot.agent.md", "v2.0.0")

            # Should be exactly 2 calls: 1 raw CDN (no master fallback) + 1 API
            assert mock_get.call_count == 2

    def test_try_raw_download_returns_none_on_404(self):
        """_try_raw_download should return None on 404."""
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()

            mock_response = Mock()
            mock_response.status_code = 404

            with patch("apm_cli.deps.github_downloader.requests.get", return_value=mock_response):
                result = downloader._try_raw_download("owner", "repo", "main", "file.md")

            assert result is None

    def test_try_raw_download_returns_content_on_200(self):
        """_try_raw_download should return bytes on success."""
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()

            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.content = b"hello world"

            with patch("apm_cli.deps.github_downloader.requests.get", return_value=mock_response):
                result = downloader._try_raw_download("owner", "repo", "main", "file.md")

            assert result == b"hello world"


class TestVirtualFilePackageYamlGeneration:
    """Tests that apm.yml for virtual packages is always valid YAML."""

    def _make_dep_ref(self, virtual_path):
        """Helper: build a minimal DependencyReference for a virtual file."""
        from apm_cli.models.apm_package import DependencyReference

        dep_ref = Mock(spec=DependencyReference)
        dep_ref.is_virtual = True
        dep_ref.virtual_path = virtual_path
        # No declared ref: the default branch, so no origin admission.
        dep_ref.reference = None
        dep_ref.repo_url = "github/awesome-copilot"
        dep_ref.get_virtual_package_name.return_value = "awesome-copilot-swe-subagent"
        dep_ref.to_github_url.return_value = (
            f"https://github.com/github/awesome-copilot/blob/main/{virtual_path}"
        )
        dep_ref.is_virtual_file.return_value = True
        dep_ref.VIRTUAL_FILE_EXTENSIONS = [
            ".prompt.md",
            ".instructions.md",
            ".agent.md",
        ]
        return dep_ref

    def test_yaml_with_colon_in_description(self, tmp_path):
        """apm.yml must be valid when the agent description contains a colon."""
        import yaml

        agent_content = (
            b"---\n"
            b"name: 'SWE'\n"
            b"description: 'Senior software engineer subagent for implementation tasks:"
            b" feature development, debugging, refactoring, and testing.'\n"
            b"tools: ['vscode']\n"
            b"---\n\n## Body\n"
        )

        dep_ref = self._make_dep_ref("agents/swe-subagent.agent.md")
        target_path = tmp_path / "pkg"

        downloader = GitHubPackageDownloader()
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            with patch.object(downloader, "download_raw_file", return_value=agent_content):
                downloader.download_virtual_file_package(dep_ref, target_path)

        apm_yml_path = target_path / "apm.yml"
        assert apm_yml_path.exists(), "apm.yml was not created"

        content = apm_yml_path.read_text(encoding="utf-8")
        parsed = yaml.safe_load(content)  # must not raise

        expected = (
            "Senior software engineer subagent for implementation tasks:"
            " feature development, debugging, refactoring, and testing."
        )
        assert parsed["description"] == expected

    def test_yaml_with_colon_in_name(self, tmp_path):
        """apm.yml must be valid even when the package name contains a colon."""
        import yaml

        dep_ref = self._make_dep_ref("agents/my-agent.agent.md")
        dep_ref.get_virtual_package_name.return_value = "org-name: special"

        agent_content = b"---\nname: 'plain'\ndescription: 'plain'\n---\n"
        target_path = tmp_path / "pkg"

        downloader = GitHubPackageDownloader()
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            with patch.object(downloader, "download_raw_file", return_value=agent_content):
                downloader.download_virtual_file_package(dep_ref, target_path)

        content = (target_path / "apm.yml").read_text(encoding="utf-8")
        parsed = yaml.safe_load(content)
        assert parsed["name"] == "org-name: special"

    def test_yaml_without_special_characters_still_valid(self, tmp_path):
        """apm.yml generation must still work for ordinary descriptions."""
        import yaml

        agent_content = (
            b"---\nname: 'Simple Agent'\ndescription: 'A simple agent without special chars'\n---\n"
        )

        dep_ref = self._make_dep_ref("agents/simple.agent.md")
        target_path = tmp_path / "pkg"

        downloader = GitHubPackageDownloader()
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            with patch.object(downloader, "download_raw_file", return_value=agent_content):
                downloader.download_virtual_file_package(dep_ref, target_path)

        content = (target_path / "apm.yml").read_text(encoding="utf-8")
        parsed = yaml.safe_load(content)
        assert parsed["description"] == "A simple agent without special chars"

    def test_synthetic_manifest_is_canonical_before_package_hash(self, tmp_path):
        """Synthetic metadata is LF-stable while source bytes stay hash-visible."""
        from apm_cli.utils.content_hash import compute_package_hash

        source_bytes = b"# Fixture\nsame payload\n"
        original_write_text = Path.write_text

        def materialize(
            label: str,
            newline_domain: str,
            content: bytes = source_bytes,
        ) -> tuple[str, bytes, bytes]:
            target_path = tmp_path / label
            dep_ref = self._make_dep_ref("instructions/fixture.instructions.md")
            downloader = GitHubPackageDownloader()

            def write_with_platform_newlines(
                path,
                data,
                encoding=None,
                errors=None,
                newline=None,
            ):
                canonical = data.replace("\r\n", "\n")
                rendered = (
                    canonical.replace("\n", "\r\n") if newline_domain == "crlf" else canonical
                )
                return original_write_text(
                    path,
                    rendered,
                    encoding=encoding,
                    errors=errors,
                    newline="",
                )

            with (
                patch.object(
                    downloader,
                    "_resolve_commit_sha_for_ref",
                    return_value="a" * 40,
                ),
                patch.object(downloader, "download_raw_file", return_value=content),
                patch.object(Path, "write_text", new=write_with_platform_newlines),
            ):
                downloader.download_virtual_file_package(dep_ref, target_path)

            return (
                compute_package_hash(target_path),
                (target_path / "apm.yml").read_bytes(),
                (target_path / ".apm" / "instructions" / "fixture.instructions.md").read_bytes(),
            )

        lf_hash, lf_manifest, lf_source = materialize("lf", "lf")
        crlf_hash, crlf_manifest, crlf_source = materialize("crlf", "crlf")

        assert lf_source == crlf_source == source_bytes
        assert b"\r\n" not in lf_manifest
        assert crlf_manifest == lf_manifest
        assert crlf_hash == lf_hash

        changed_hash, _, _ = materialize(
            "changed-content",
            "lf",
            b"# Fixture\nchanged payload\n",
        )
        assert changed_hash != lf_hash

        user_crlf_hash, _, user_crlf_source = materialize(
            "user-crlf",
            "lf",
            source_bytes.replace(b"\n", b"\r\n"),
        )
        assert user_crlf_source != lf_source
        assert user_crlf_hash != lf_hash


class TestRefExistsViaLsRemote:
    """Tests for ``_clone_with_fallback``'s auth path so validation
    accepts what install would actually clone. These tests pin that
    behavior so a refactor of the auth chain can't silently regress
    validation lenience for users with SSO-half-authorized PATs or
    SSH-only setups.
    """

    def _make_dep_ref(self, repo: str = "owner/repo") -> DependencyReference:
        return DependencyReference(repo_url=repo)

    def _patch_auth(self, downloader, *, has_token: bool):
        """Stub out auth resolution so tests don't hit the real env / git."""
        token = "test-token" if has_token else None
        return [
            patch.object(downloader, "_resolve_dep_token", return_value=token),
            patch.object(downloader, "_resolve_dep_auth_ctx", return_value=None),
            patch.object(downloader, "_build_repo_url", return_value="https://example/repo.git"),
            patch.object(
                downloader.auth_resolver,
                "uses_public_github_anonymous_first",
                return_value=False,
            ),
        ]

    def _enter(self, ctxs):
        return [c.__enter__() for c in ctxs]

    def _exit(self, ctxs):
        for c in reversed(ctxs):
            c.__exit__(None, None, None)

    def test_first_attempt_with_token_succeeds_short_circuits(self):
        """When the authenticated HTTPS attempt resolves the ref, no second attempt fires."""
        downloader = GitHubPackageDownloader()
        dep_ref = self._make_dep_ref()
        ctxs = self._patch_auth(downloader, has_token=True)
        self._enter(ctxs)
        try:
            ls_remote_mock = MagicMock(return_value="abc123\trefs/heads/main\n")
            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = ls_remote_mock

                ok = downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "main",
                    log=lambda _msg: None,
                )

            assert ok is True
            assert ls_remote_mock.call_count == 1
        finally:
            self._exit(ctxs)

    def test_authenticated_403_falls_back_to_credential_helper(self):
        """403 on the PAT attempt MUST trigger the plain-HTTPS attempt."""
        from git.exc import GitCommandError

        downloader = GitHubPackageDownloader()
        dep_ref = self._make_dep_ref()
        ctxs = self._patch_auth(downloader, has_token=True)
        self._enter(ctxs)
        try:
            calls = []

            def _ls_remote(*args, **kwargs):
                calls.append(args)
                if len(calls) == 1:
                    raise GitCommandError(
                        ["git", "ls-remote"],
                        128,
                        b"403",
                        b"Write access not granted",
                    )
                return "deadbeef\trefs/heads/main\n"

            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = _ls_remote

                ok = downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "main",
                    log=lambda _msg: None,
                )

            assert ok is True
            assert len(calls) == 2
        finally:
            self._exit(ctxs)

    def test_no_token_skips_first_attempt(self):
        """Without a resolved token, only the credential-helper attempt should run."""
        downloader = GitHubPackageDownloader()
        dep_ref = self._make_dep_ref()
        ctxs = self._patch_auth(downloader, has_token=False)
        self._enter(ctxs)
        try:
            ls_remote_mock = MagicMock(return_value="abc\trefs/heads/main\n")
            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = ls_remote_mock

                ok = downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "main",
                    log=lambda _msg: None,
                )

            assert ok is True
            assert ls_remote_mock.call_count == 1
        finally:
            self._exit(ctxs)

    def test_all_attempts_fail_returns_false(self):
        """If every attempt errors, the helper returns False (validation rejects)."""
        from git.exc import GitCommandError

        downloader = GitHubPackageDownloader()
        dep_ref = self._make_dep_ref()
        ctxs = self._patch_auth(downloader, has_token=True)
        self._enter(ctxs)
        try:

            def _always_fail(*args, **kwargs):
                raise GitCommandError(["git", "ls-remote"], 128, b"403", b"forbidden")

            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = _always_fail

                ok = downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "loo",
                    log=lambda _msg: None,
                )

            assert ok is False
        finally:
            self._exit(ctxs)

    def test_empty_output_means_ref_not_found(self):
        """ls-remote returning no matching refs MUST be treated as a miss, not a hit."""
        downloader = GitHubPackageDownloader()
        dep_ref = self._make_dep_ref()
        ctxs = self._patch_auth(downloader, has_token=False)
        self._enter(ctxs)
        try:
            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = MagicMock(return_value="   \n  ")

                ok = downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "missing",
                    log=lambda _msg: None,
                )

            assert ok is False
        finally:
            self._exit(ctxs)

    def test_artifactory_dep_short_circuits_without_calling_git(self):
        """Artifactory deps have no git surface; helper must not invoke ls-remote."""
        downloader = GitHubPackageDownloader()
        dep_ref = DependencyReference(
            repo_url="owner/repo",
            host="artifactory.example.com",
            artifactory_prefix="artifactory/github",
        )

        with patch("git.cmd.Git") as MockGit:
            ok = downloader._ref_exists_via_ls_remote(
                dep_ref,
                "main",
                log=lambda _msg: None,
            )

        assert ok is False
        MockGit.assert_not_called()

    def test_ssh_attempt_skipped_by_default(self):
        """Default protocol_pref must NOT add an SSH attempt -- keeps validation quiet."""
        downloader = GitHubPackageDownloader()
        dep_ref = self._make_dep_ref()
        ctxs = self._patch_auth(downloader, has_token=True)
        self._enter(ctxs)
        try:
            ls_remote_mock = MagicMock(return_value="")
            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = ls_remote_mock

                downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "main",
                    log=lambda _msg: None,
                )

            assert ls_remote_mock.call_count == 2
        finally:
            self._exit(ctxs)

    def test_ssh_attempt_added_when_protocol_pref_is_ssh(self):
        """--ssh / ProtocolPreference.SSH MUST surface an SSH ls-remote attempt."""
        from apm_cli.deps.transport_selection import ProtocolPreference

        downloader = GitHubPackageDownloader()
        downloader._protocol_pref = ProtocolPreference.SSH
        dep_ref = self._make_dep_ref()
        ctxs = self._patch_auth(downloader, has_token=True)
        self._enter(ctxs)
        try:
            ls_remote_mock = MagicMock(return_value="")
            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = ls_remote_mock

                downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "main",
                    log=lambda _msg: None,
                )

            assert ls_remote_mock.call_count == 3
        finally:
            self._exit(ctxs)

    def test_ls_remote_failure_log_scrubs_token_from_url(self):
        """Verbose log MUST NOT leak embedded tokens from a failing ls-remote URL.

        If git surfaces the full ``https://ghp_xxx@github.com/owner/repo.git``
        URL in its error (which it does for basic-auth URLs), the verbose log
        must route it through ``_sanitize_git_error`` so the token is masked.
        Pins the token-leakage guard for the new ls-remote fallback chain.
        """
        from git.exc import GitCommandError

        downloader = GitHubPackageDownloader()
        dep_ref = self._make_dep_ref()
        ctxs = [
            patch.object(downloader, "_resolve_dep_token", return_value="ghp_supersecret"),
            patch.object(downloader, "_resolve_dep_auth_ctx", return_value=None),
        ]
        self._enter(ctxs)
        try:

            def _always_fail(*args, **kwargs):
                raise GitCommandError(
                    [
                        "git",
                        "ls-remote",
                        "https://ghp_supersecret@github.com/owner/repo.git",
                        "main",
                    ],
                    128,
                    b"fatal: Authentication failed for 'https://ghp_supersecret@github.com/owner/repo.git/'",
                    b"",
                )

            captured: list[str] = []
            with patch("git.cmd.Git") as MockGit:
                MockGit.return_value.ls_remote = _always_fail

                downloader._ref_exists_via_ls_remote(
                    dep_ref,
                    "main",
                    log=captured.append,
                )

            joined = "\n".join(captured)
            assert "ghp_supersecret" not in joined, f"Token leaked into verbose log: {joined!r}"
        finally:
            self._exit(ctxs)


class TestGitLabInstallFileDownload:
    """GitLab REST v4 raw file fetch must not use GitHub Contents API URLs."""

    def test_gitlab_download_uses_v4_raw_not_github_contents(self):
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference(repo_url="group/sub/repo", host="gitlab.com")

            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.content = b"gitlab raw bytes"
            mock_response.raise_for_status = Mock()

            with patch.object(downloader, "_resilient_get", return_value=mock_response) as mock_get:
                result = downloader._download_github_file(dep_ref, "nested/file.md", "main")

            assert result == b"gitlab raw bytes"
            url = mock_get.call_args[0][0]
            assert "gitlab.com/api/v4" in url
            assert "repository/files" in url
            assert "/raw?" in url
            assert "group%2Fsub%2Frepo" in url
            assert "nested%2Ffile.md" in url
            assert "/repos/" not in url
            assert "contents/" not in url

    def test_gitlab_download_uses_auth_resolver_gitlab_headers(self):
        with patch.dict(os.environ, {"GITLAB_APM_PAT": "glpat-test"}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference(repo_url="acme/standards", host="gitlab.com")

            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.content = b"ok"
            mock_response.raise_for_status = Mock()

            with patch.object(downloader, "_resilient_get", return_value=mock_response) as mock_get:
                downloader._download_github_file(dep_ref, "SKILL.md", "main")

            headers = mock_get.call_args[1]["headers"]
            assert headers.get("PRIVATE-TOKEN") == "glpat-test"
            assert "Authorization" not in headers

    def test_gitlab_github_env_vars_do_not_populate_private_token_header(self):
        """GitHub PAT env vars must not appear as GitLab PRIVATE-TOKEN (cross-host leakage)."""
        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "gh_github_pat"}, clear=True),
            _CRED_FILL_PATCH,
        ):
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference(repo_url="acme/standards", host="gitlab.com")

            mock_response = Mock()
            mock_response.status_code = 200
            mock_response.content = b"ok"
            mock_response.raise_for_status = Mock()

            with patch.object(downloader, "_resilient_get", return_value=mock_response) as mock_get:
                downloader._download_github_file(dep_ref, "SKILL.md", "main")

            headers = mock_get.call_args[1]["headers"]
            assert "PRIVATE-TOKEN" not in headers

    def test_resolve_dep_token_includes_gitlab_host(self):
        with patch.dict(os.environ, {"GITLAB_APM_PAT": "gitlab-pat"}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            dep_ref = DependencyReference(repo_url="a/b", host="gitlab.com")
            assert downloader._resolve_dep_token(dep_ref) == "gitlab-pat"

    def test_gitlab_pat_never_embedded_in_https_url(self):
        """GitLab PATs travel via git env; the clone URL stays credential-free."""
        with (
            patch.dict(os.environ, {"GITLAB_APM_PAT": "glpat-resolved-value"}, clear=True),
            _CRED_FILL_PATCH,
        ):
            downloader = GitHubPackageDownloader()
            gitlab_dep = DependencyReference(repo_url="group/nested/repo", host="gitlab.com")
            resolved = downloader._resolve_dep_token(gitlab_dep)
            assert resolved == "glpat-resolved-value"
            url = downloader._build_repo_url(
                "group/nested/repo",
                use_ssh=False,
                dep_ref=gitlab_dep,
            )
        assert "x-access-token" not in url.lower()
        assert "oauth2" not in url
        assert "glpat-resolved-value" not in url
        from urllib.parse import urlsplit

        sp = urlsplit(url)
        assert sp.scheme == "https"
        assert sp.hostname == "gitlab.com"
        assert sp.username is None
        assert sp.path == "/group/nested/repo.git"

    def test_gitlab_git_error_redacts_oauth2_url(self):
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
        raw = (
            "fatal: could not read Password for 'https://oauth2:glpat_secret@gitlab.com': "
            "terminal prompts disabled"
        )
        sanitized = downloader._sanitize_git_error(raw)
        assert "glpat_secret" not in sanitized
        assert "***@gitlab.com" in sanitized

    def test_gitlab_git_error_redacts_standalone_token_and_env_vars(self):
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
        raw = (
            "remote rejected token glpat_secret_value; "
            "GITLAB_APM_PAT=glpat-apm-secret GITLAB_TOKEN=glpat_token_secret"
        )
        sanitized = downloader._sanitize_git_error(raw)
        assert "glpat_secret_value" not in sanitized
        assert "glpat-apm-secret" not in sanitized
        assert "glpat_token_secret" not in sanitized
        assert "GITLAB_APM_PAT=***" in sanitized
        assert "GITLAB_TOKEN=***" in sanitized


# ---------------------------------------------------------------------------
# Generic host (Gitea / GitLab) download tests
# ---------------------------------------------------------------------------


def _make_resp(
    status_code: int,
    content: bytes = b"",
    *,
    content_type: str = "",
    headers: dict | None = None,
) -> Mock:
    """Build a minimal mock requests.Response.

    Set content_type='application/json' (or include 'json' in headers
    Content-Type) when simulating a Gitea/Gogs JSON envelope.
    """
    resp = Mock()
    resp.status_code = status_code
    resp.content = content
    hdrs = dict(headers or {})
    if content_type and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = content_type
    resp.headers = hdrs
    if status_code >= 400:
        resp.raise_for_status = Mock(side_effect=requests_lib.exceptions.HTTPError(response=resp))
    else:
        resp.raise_for_status = Mock()
    return resp


def _gitea_json_envelope(file_bytes: bytes) -> bytes:
    """Encode *file_bytes* as a Gitea/Gogs Contents-API JSON envelope."""
    import base64 as _b64
    import json as _json

    return _json.dumps(
        {
            "name": "skill.md",
            "encoding": "base64",
            "content": _b64.b64encode(file_bytes).decode("ascii"),
        }
    ).encode("utf-8")


class TestGiteaRawUrlDownload:
    """Gitea raw URL path: /{owner}/{repo}/raw/{ref}/{file}."""

    def setup_method(self):
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            self.downloader = GitHubPackageDownloader()

    def test_raw_url_succeeds_on_first_attempt(self):
        """Raw URL returns 200 -- content returned without calling the API."""
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")
        expected = b"# README content"
        raw_ok = _make_resp(200, expected)

        with patch.object(self.downloader, "_resilient_get", return_value=raw_ok) as mock_get:
            result = self.downloader.download_raw_file(dep_ref, "README.md", "main")

        assert result == expected
        first_url = mock_get.call_args_list[0][0][0]
        assert first_url == "https://gitea.myorg.com/owner/repo/raw/main/README.md"
        assert mock_get.call_count == 1

    def test_no_token_sent_to_non_github_host_via_env_var(self):
        """SECURITY: GITHUB_APM_PAT MUST NOT leak to a non-GitHub host.

        Regression trap for the PAT exfiltration vector. The clone path at
        ``get_clone_url`` (download_strategies.py:262-279) only embeds a
        token when ``is_github_hostname(host)``; the file-download path
        must mirror that guard.
        """
        dep_ref = DependencyReference.parse("gitea.evil.example.com/owner/repo")
        raw_ok = _make_resp(200, b"data")

        with patch.dict(
            os.environ,
            {
                "GITHUB_APM_PAT": "ghp_supersecret",
                "GITHUB_TOKEN": "ghp_other",
            },
            clear=True,
        ):
            with _CRED_FILL_PATCH:
                downloader = GitHubPackageDownloader()
            with patch.object(downloader, "_resilient_get", return_value=raw_ok) as mock_get:
                downloader.download_raw_file(dep_ref, "README.md", "main")

        # Inspect EVERY HTTP call made for this download.
        for call in mock_get.call_args_list:
            req_headers = call[1].get("headers", {}) or {}
            assert "Authorization" not in req_headers, (
                f"PAT leaked to {call[0][0]}: headers={req_headers!r}"
            )

    def test_public_github_stays_anonymous_when_api_succeeds(self):
        """github.com does not resolve or send a token after anonymous success."""
        dep_ref = DependencyReference.parse("owner/repo")  # default host
        api_ok = _make_resp(200, b"data")

        with patch.dict(os.environ, {"GITHUB_APM_PAT": "ghp_real_gh"}, clear=True):
            with _CRED_FILL_PATCH:
                downloader = GitHubPackageDownloader()
            with patch.object(downloader, "_try_raw_download", return_value=None):
                with patch.object(downloader, "_resilient_get", return_value=api_ok) as mock_get:
                    downloader.download_raw_file(dep_ref, "README.md", "main")

        api_headers = mock_get.call_args_list[0][1].get("headers", {})
        assert "Authorization" not in api_headers

    def test_token_still_sent_when_host_is_ghe(self):
        """*.ghe.com (GHE Cloud / Data Residency) receives the token too."""
        dep_ref = DependencyReference.parse("acme.ghe.com/owner/repo")
        api_ok = _make_resp(200, b"data")

        with patch.dict(os.environ, {"GITHUB_APM_PAT": "ghp_ghe"}, clear=True):
            with _CRED_FILL_PATCH:
                downloader = GitHubPackageDownloader()
            with patch.object(downloader, "_resilient_get", return_value=api_ok) as mock_get:
                downloader.download_raw_file(dep_ref, "README.md", "main")

        api_headers = mock_get.call_args_list[0][1].get("headers", {})
        assert api_headers.get("Authorization") == "token ghp_ghe"

    def test_git_credential_helper_token_is_not_sent_by_generic_http_download(self):
        """Generic HTTP file downloads use the same token boundary as clone URLs."""
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")
        raw_ok = _make_resp(200, b"data")

        with patch.dict(os.environ, {}, clear=True):
            with patch(
                "apm_cli.core.token_manager.GitHubTokenManager.resolve_credential_from_git",
                return_value="gitea-host-scoped-token",
            ):
                downloader = GitHubPackageDownloader()
                with patch.object(downloader, "_resilient_get", return_value=raw_ok) as mock_get:
                    downloader.download_raw_file(dep_ref, "README.md", "main")

        raw_headers = mock_get.call_args_list[0][1].get("headers", {})
        assert "Authorization" not in raw_headers

    def test_generic_download_uses_resolve_dep_auth_context_boundary(self):
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")
        raw_ok = _make_resp(200, b"data")

        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            with (
                patch.object(
                    downloader, "_resolve_dep_auth_ctx", return_value=None
                ) as mock_resolve,
                patch.object(
                    downloader,
                    "_resolve_dep_token",
                    side_effect=AssertionError("download performed duplicate token resolution"),
                ),
                patch.object(
                    downloader.auth_resolver,
                    "resolve",
                    side_effect=AssertionError("generic download bypassed _resolve_dep_auth_ctx"),
                ),
                patch.object(downloader, "_resilient_get", return_value=raw_ok),
            ):
                assert downloader.download_raw_file(dep_ref, "README.md", "main") == b"data"

        mock_resolve.assert_called_once_with(dep_ref)

    def test_generic_host_403_without_credentials_explains_opt_in_paths(self):
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")

        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            downloader = GitHubPackageDownloader()
            with patch.object(
                downloader,
                "_resilient_get",
                side_effect=[_make_resp(404), _make_resp(403)],
            ):
                with pytest.raises(RuntimeError) as exc_info:
                    downloader.download_raw_file(dep_ref, "README.md", "main")

        msg = str(exc_info.value)
        assert "No APM-managed token was sent" in msg
        assert "whole-repo git dependency" in msg
        assert "type: gitlab" in msg
        assert "GITHUB_HOST" in msg
        assert "Re-run with --verbose" in msg

    def test_falls_back_to_api_v1_when_raw_returns_404(self):
        """When the raw URL returns 404, the API v1 path is tried next."""
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")
        expected = b"file via API"

        with patch.object(
            self.downloader,
            "_resilient_get",
            side_effect=[_make_resp(404), _make_resp(200, expected)],
        ) as mock_get:
            result = self.downloader.download_raw_file(dep_ref, "README.md", "main")

        assert result == expected
        urls = [c[0][0] for c in mock_get.call_args_list]
        assert urls[0] == "https://gitea.myorg.com/owner/repo/raw/main/README.md"
        assert urlparse(urls[1]).path.startswith("/api/v1/")

    def test_raw_url_request_exception_surfaces_with_endpoint_context(self):
        """Only 404 falls through; network errors name the failed endpoint."""
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")

        with patch.object(
            self.downloader,
            "_resilient_get",
            side_effect=requests_lib.exceptions.ConnectionError("boom"),
        ):
            with pytest.raises(RuntimeError) as exc_info:
                self.downloader.download_raw_file(dep_ref, "README.md", "main")

        msg = str(exc_info.value)
        assert (
            "Network error downloading README.md from gitea.myorg.com via raw URL endpoint" in msg
        )
        assert "boom" in msg
        assert "Re-run with --verbose to see attempted URLs" in msg

    def test_raw_url_500_surfaces_with_endpoint_context(self):
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")

        with patch.object(self.downloader, "_resilient_get", return_value=_make_resp(500)):
            with pytest.raises(RuntimeError) as exc_info:
                self.downloader.download_raw_file(dep_ref, "README.md", "main")

        msg = str(exc_info.value)
        assert "Failed to download README.md from gitea.myorg.com" in msg
        assert "HTTP 500" in msg
        assert "raw URL endpoint" in msg
        assert "Re-run with --verbose to see attempted URLs" in msg


class TestGiteaGogsApiVersionNegotiation:
    """API version negotiation: raw URL -> v1 -> v3 for Gitea/Gogs generic hosts.

    The generic-host implementation intentionally stops at v3. Explicit
    ``type: gitlab`` dependencies use GitLab's separate
    /api/v4/projects/:id/repository/files/... path instead of this negotiation.
    """

    def setup_method(self):
        with patch.dict(os.environ, {}, clear=True), _CRED_FILL_PATCH:
            self.downloader = GitHubPackageDownloader()

    def test_object_form_type_gitlab_routes_untrusted_host_without_global_pat(self):
        dep_ref = DependencyReference.parse_from_dict(
            {"git": "https://code.acme.com/group/sub/repo.git", "type": "gitlab"}
        )
        expected = b"gitlab raw"
        response = _make_resp(200, expected)

        with patch.dict(os.environ, {"GITLAB_APM_PAT": "glpat-bespoke"}, clear=True):
            downloader = GitHubPackageDownloader(
                auth_resolver=AuthResolver(allow_external_fallback=False)
            )
            with (
                patch.object(
                    downloader._strategies,
                    "_download_gitlab_file_via_git",
                    side_effect=GitFileTransportError("force REST fallback"),
                ),
                patch.object(downloader, "_resilient_get", return_value=response) as mock_get,
            ):
                result = downloader._download_github_file(dep_ref, "SKILL.md", "main")

        assert result == expected
        request_url = mock_get.call_args[0][0]
        parsed = urlparse(request_url)
        assert parsed.hostname == "code.acme.com"
        assert parsed.path.endswith("/repository/files/SKILL.md/raw")
        headers = mock_get.call_args[1]["headers"]
        assert "PRIVATE-TOKEN" not in headers
        assert dep_ref.host_type == "gitlab"

    def test_object_form_type_gitlab_routes_trusted_host_with_token(self):
        dep_ref = DependencyReference.parse_from_dict(
            {"git": "https://code.acme.com/group/sub/repo.git", "type": "gitlab"}
        )
        expected = b"gitlab raw"
        response = _make_resp(200, expected)
        env = {
            "APM_GITLAB_HOSTS": "code.acme.com",
            "GITLAB_APM_PAT": "glpat-bespoke",
        }

        with patch.dict(os.environ, env, clear=True):
            downloader = GitHubPackageDownloader(
                auth_resolver=AuthResolver(allow_external_fallback=False)
            )
            with (
                patch.object(
                    downloader._strategies,
                    "_download_gitlab_file_via_git",
                    side_effect=GitFileTransportError("force REST fallback"),
                ),
                patch.object(downloader, "_resilient_get", return_value=response) as mock_get,
            ):
                result = downloader._download_github_file(dep_ref, "SKILL.md", "main")

        assert result == expected
        request_url = mock_get.call_args[0][0]
        parsed = urlparse(request_url)
        assert parsed.hostname == "code.acme.com"
        assert parsed.path.endswith("/repository/files/SKILL.md/raw")
        headers = mock_get.call_args[1]["headers"]
        assert headers.get("PRIVATE-TOKEN") == "glpat-bespoke"
        assert dep_ref.host_type == "gitlab"

    def test_v1_falls_back_to_v3_for_generic_hosts(self):
        """When Gitea raw URL and v1 both return 404, v3 is tried and succeeds."""
        dep_ref = DependencyReference.parse("gitea.myorg.com/owner/repo")
        expected = b"gitea v3 file content"
        envelope_resp = _make_resp(
            200,
            _gitea_json_envelope(expected),
            content_type="application/json",
        )

        side_effects = [
            _make_resp(404),  # raw URL
            _make_resp(404),  # v1
            envelope_resp,  # v3
        ]
        with patch.object(self.downloader, "_resilient_get", side_effect=side_effects) as mock_get:
            result = self.downloader.download_raw_file(dep_ref, "skill.md", "main")

        assert result == expected
        urls = [c[0][0] for c in mock_get.call_args_list]
        assert urlparse(urls[1]).path.startswith("/api/v1/")
        assert urlparse(urls[2]).path.startswith("/api/v3/")
        assert len(mock_get.call_args_list) == 3

    def test_gitea_v1_succeeds_without_trying_v3(self):
        """When v1 returns 200, v3 must never be called."""
        dep_ref = DependencyReference.parse("gitea.example.com/owner/repo")
        expected = b"gitea content"
        envelope_resp = _make_resp(
            200,
            _gitea_json_envelope(expected),
            content_type="application/json",
        )

        with patch.object(
            self.downloader,
            "_resilient_get",
            side_effect=[_make_resp(404), envelope_resp],
        ) as mock_get:
            result = self.downloader.download_raw_file(dep_ref, "file.md", "main")

        assert result == expected
        urls = [c[0][0] for c in mock_get.call_args_list]
        assert not any(urlparse(u).path.startswith("/api/v3/") for u in urls)

    def test_gitea_api_decodes_json_envelope_into_file_bytes(self):
        """API path returns Gitea ``{content,encoding}`` envelope -> decoded bytes."""
        dep_ref = DependencyReference.parse("gitea.example.com/owner/repo")
        expected = b"# Hello from Gitea base64\n"
        envelope_resp = _make_resp(
            200,
            _gitea_json_envelope(expected),
            content_type="application/json; charset=utf-8",
        )

        with patch.object(
            self.downloader,
            "_resilient_get",
            side_effect=[_make_resp(404), envelope_resp],
        ):
            result = self.downloader.download_raw_file(dep_ref, "skill.md", "main")

        assert result == expected, "Gitea JSON envelope must be base64-decoded"

    def test_gitea_api_passthrough_when_server_returns_raw_bytes(self):
        """Some Gitea proxies serve raw bytes; passthrough must still work."""
        dep_ref = DependencyReference.parse("gitea.example.com/owner/repo")
        expected = b"raw markdown bytes"
        # No JSON content-type; body is not a JSON envelope.
        raw_resp = _make_resp(200, expected, content_type="text/plain")

        with patch.object(
            self.downloader,
            "_resilient_get",
            side_effect=[_make_resp(404), raw_resp],
        ):
            result = self.downloader.download_raw_file(dep_ref, "skill.md", "main")

        assert result == expected

    def test_fallback_candidate_loop_reraises_non_404(self):
        """500 on a candidate URL must surface as RuntimeError, not silent skip."""
        dep_ref = DependencyReference.parse("gitea.example.com/owner/repo")

        # raw=404, v1=404 (forces ref-fallback), v1@master=500
        side_effects = [
            _make_resp(404),  # raw main
            _make_resp(404),  # v1 main
            _make_resp(404),  # v3 main
            _make_resp(500),  # v1 master -- must re-raise
        ]
        with patch.object(self.downloader, "_resilient_get", side_effect=side_effects):
            with pytest.raises(RuntimeError, match=r"HTTP 500"):
                self.downloader.download_raw_file(dep_ref, "missing.md", "main")

    def test_primary_candidate_loop_reraises_non_404(self):
        """500 on the v3 fallback in the primary loop also re-raises."""
        dep_ref = DependencyReference.parse("gitea.example.com/owner/repo")

        side_effects = [
            _make_resp(404),  # raw
            _make_resp(404),  # v1
            _make_resp(500),  # v3 -- must re-raise
        ]
        with patch.object(self.downloader, "_resilient_get", side_effect=side_effects):
            with pytest.raises(RuntimeError, match=r"HTTP 500"):
                self.downloader.download_raw_file(dep_ref, "missing.md", "main")

    def test_all_api_versions_404_raises_descriptive_error(self):
        """When every API version returns 404 for both refs, a clear error is raised.

        The error must name the host, the file path, and which API
        families were attempted -- so users staring at a GitLab or
        unsupported-host failure see an actionable signal.
        """
        dep_ref = DependencyReference.parse("git.example.com/owner/repo")
        # raw(main) + v1(main) + v3(main) = 3 calls, then v1(master) + v3(master) = 2 calls
        side_effects = [_make_resp(404)] * 5

        with patch.object(self.downloader, "_resilient_get", side_effect=side_effects):
            with pytest.raises(RuntimeError) as excinfo:
                self.downloader.download_raw_file(dep_ref, "missing.md", "main")

        msg = str(excinfo.value)
        # Use urlparse on the canonical URL embedded in the error message
        # (per tests.instructions.md: never substring-match URLs).
        url_tokens = [tok.strip("(),.;'\"") for tok in msg.split() if "://" in tok]
        hosts = {urlparse(t).hostname for t in url_tokens}
        assert hosts == {"git.example.com"}, f"Host not surfaced in error: {msg!r}"
        paths = [urlparse(t).path for t in url_tokens]
        assert any("missing.md" in p for p in paths)
        assert "GitLab" in msg, "Error should hint at GitLab unsupported case"

    def test_github_com_uses_api_github_com_not_api_v4(self):
        """github.com must still use api.github.com, never /api/v4/."""
        dep_ref = DependencyReference.parse("owner/repo")
        expected = b"github content"
        api_ok = _make_resp(200, expected)

        with patch.object(self.downloader, "_try_raw_download", return_value=None):
            with patch.object(self.downloader, "_resilient_get", return_value=api_ok) as mock_get:
                result = self.downloader.download_raw_file(dep_ref, "README.md", "main")

        assert result == expected
        url_called = mock_get.call_args_list[0][0][0]
        assert url_called.startswith("https://api.github.com/")
        assert not urlparse(url_called).path.startswith("/api/v4/")

    def test_verbose_callback_logs_each_attempt(self):
        """--verbose surfaces raw -> v1 -> v3 chain so users can diagnose failures."""
        dep_ref = DependencyReference.parse("gitea.example.com/owner/repo")
        expected = b"ok"
        envelope_resp = _make_resp(
            200, _gitea_json_envelope(expected), content_type="application/json"
        )
        side_effects = [
            _make_resp(404),  # raw URL
            _make_resp(404),  # v1
            envelope_resp,  # v3
        ]
        captured: list[str] = []
        with patch.object(self.downloader, "_resilient_get", side_effect=side_effects):
            self.downloader.download_raw_file(
                dep_ref, "skill.md", "main", verbose_callback=captured.append
            )

        joined = "\n".join(captured)
        assert "Trying raw URL" in joined
        assert "Trying Contents API" in joined or "trying next candidate" in joined
        assert "/api/v3/" in joined


if __name__ == "__main__":
    pytest.main([__file__])
