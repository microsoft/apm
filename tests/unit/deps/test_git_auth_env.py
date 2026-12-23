"""Unit tests for ``apm_cli.deps.git_auth_env``.

Cover the three flavours of git env the downloader needs:

1. ``setup_environment`` -- auth-bearing primary env for git ops.
2. ``noninteractive_env`` -- pop-then-conditionally-restore credential-helper
   fence for unauthenticated fallback attempts.
3. ``subprocess_env_dict`` -- sanitized base env merged with auth env for
   cache-layer subprocess calls.

Tagged secure-by-default: silent drift here would pass a wrong env dict to
the git subprocess with no test failing.
"""

from __future__ import annotations

import os
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))

from apm_cli.deps.git_auth_env import GitAuthEnvBuilder
from apm_cli.utils.git_env import non_answering_askpass


class _FakeTokenManager:
    """Mimic GitHubTokenManager.setup_environment() return value."""

    def __init__(self, env: dict | None = None) -> None:
        self._env = env or {}

    def setup_environment(self) -> dict:
        return dict(self._env)


# ---------------------------------------------------------------------------
# setup_environment
# ---------------------------------------------------------------------------


class TestSetupEnvironment:
    def test_strips_repository_locating_state(self):
        tm = _FakeTokenManager(
            {
                "GIT_DIR": "/hook/repo.git",
                "GIT_WORK_TREE": "/hook/worktree",
                "GIT_OBJECT_DIRECTORY": "/hook/objects",
            }
        )

        env = GitAuthEnvBuilder(tm).setup_environment()

        assert "GIT_DIR" not in env
        assert "GIT_WORK_TREE" not in env
        assert "GIT_OBJECT_DIRECTORY" not in env

    def test_pat_path_sets_git_askpass_and_fence_vars(self):
        # Token manager already injected GITHUB_APM_PAT-style env.
        tm = _FakeTokenManager(
            {
                "GITHUB_TOKEN": "ghp_xxx",
                "GIT_CREDENTIAL_USERNAME": "x-access-token",
            }
        )
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("GIT_SSH_COMMAND", None)
            env = GitAuthEnvBuilder(tm).setup_environment()

        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_ASKPASS"] == non_answering_askpass()
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        # Token-manager-provided keys preserved.
        assert env["GITHUB_TOKEN"] == "ghp_xxx"
        # ConnectTimeout and BatchMode always added.
        assert "ConnectTimeout=30" in env["GIT_SSH_COMMAND"]
        assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]

    def test_bearer_path_preserves_token_manager_env(self):
        # ADO bearer flow: token_manager publishes Authorization-style
        # signal via env (e.g. GIT_HTTP_EXTRAHEADER on ADO bearer paths).
        tm = _FakeTokenManager(
            {
                "GIT_HTTP_EXTRAHEADER": "Authorization: Bearer aad_jwt_xyz",
            }
        )
        env = GitAuthEnvBuilder(tm).setup_environment()
        assert env["GIT_HTTP_EXTRAHEADER"] == "Authorization: Bearer aad_jwt_xyz"
        # Bearer/PAT distinction is at token_manager layer; the fence still
        # disables interactive prompts.
        assert env["GIT_ASKPASS"] == non_answering_askpass()
        assert env["GIT_TERMINAL_PROMPT"] == "0"

    def test_empty_token_manager_still_produces_sanitized_env(self):
        env = GitAuthEnvBuilder(_FakeTokenManager()).setup_environment()
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_ASKPASS"] == non_answering_askpass()
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert "GIT_CONFIG_GLOBAL" in env
        assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]

    def test_existing_ssh_command_preserves_existing_connecttimeout(self):
        tm = _FakeTokenManager()
        with patch.dict(os.environ, {"GIT_SSH_COMMAND": "ssh -o ConnectTimeout=5"}, clear=False):
            env = GitAuthEnvBuilder(tm).setup_environment()
        # Existing ConnectTimeout NOT overridden (case-insensitive check),
        # but BatchMode=yes is still appended since it was absent.
        assert "ConnectTimeout=5" in env["GIT_SSH_COMMAND"]
        assert "ConnectTimeout=30" not in env["GIT_SSH_COMMAND"]
        assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]

    def test_existing_ssh_command_preserves_existing_batchmode(self):
        tm = _FakeTokenManager()
        with patch.dict(os.environ, {"GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}, clear=False):
            env = GitAuthEnvBuilder(tm).setup_environment()
        # User-set BatchMode preserved; ConnectTimeout appended; no duplicate BatchMode.
        # Use case-insensitive count to match the production idempotency contract.
        assert env["GIT_SSH_COMMAND"].lower().count("batchmode") == 1
        assert "ConnectTimeout=30" in env["GIT_SSH_COMMAND"]

    def test_existing_ssh_command_appends_connecttimeout(self):
        tm = _FakeTokenManager()
        with patch.dict(
            os.environ, {"GIT_SSH_COMMAND": "ssh -o StrictHostKeyChecking=no"}, clear=False
        ):
            env = GitAuthEnvBuilder(tm).setup_environment()
        assert "StrictHostKeyChecking=no" in env["GIT_SSH_COMMAND"]
        assert "ConnectTimeout=30" in env["GIT_SSH_COMMAND"]
        assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]

    def test_git_config_global_set_to_devnull_on_unix(self):
        if sys.platform == "win32":
            return  # platform-specific; Windows path tested separately
        env = GitAuthEnvBuilder(_FakeTokenManager()).setup_environment()
        assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"

    def test_caller_git_config_global_is_preserved(self):
        env = GitAuthEnvBuilder(
            _FakeTokenManager(
                {
                    "GIT_CONFIG_GLOBAL": "/caller/gitconfig",
                    "GIT_CONFIG_NOSYSTEM": "1",
                }
            )
        ).setup_environment()

        assert env["GIT_CONFIG_GLOBAL"] == "/caller/gitconfig"
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"


class TestSetupEnvironmentWin32:
    """Cover the win32 branch in setup_environment (lines 66-74)."""

    def test_win32_creates_empty_gitconfig_and_sets_global(self, monkeypatch):
        """Lines 66-72: on win32, a temp empty gitconfig file is created and
        GIT_CONFIG_GLOBAL is pointed at it."""
        tm = _FakeTokenManager()

        # Patch sys.platform globally (monkeypatch restores automatically).
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)

        with patch("apm_cli.config.get_apm_temp_dir", return_value=None):
            env = GitAuthEnvBuilder(tm).setup_environment()

        cfg_path = env.get("GIT_CONFIG_GLOBAL", "")
        assert cfg_path.endswith(".apm_empty_gitconfig"), cfg_path
        assert os.path.isfile(cfg_path)

    def test_win32_uses_get_apm_temp_dir_when_available(self, monkeypatch, tmp_path):
        """get_apm_temp_dir() return value is preferred over tempfile.gettempdir()."""
        tm = _FakeTokenManager()
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)

        with patch("apm_cli.config.get_apm_temp_dir", return_value=str(tmp_path)):
            env = GitAuthEnvBuilder(tm).setup_environment()

        expected = os.path.join(str(tmp_path), ".apm_empty_gitconfig")
        assert env["GIT_CONFIG_GLOBAL"] == expected
        assert os.path.isfile(expected)


# ---------------------------------------------------------------------------
# noninteractive_env
# ---------------------------------------------------------------------------


class TestNoninteractiveEnv:
    def _base(self) -> dict[str, str]:
        return {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": "echo",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GITHUB_TOKEN": "ghp_xxx",
        }

    def test_default_pops_askpass_and_drops_config_isolation(self):
        # HTTPS/SSH unauthenticated fallback: let user credential helpers
        # resolve naturally (default credential.helper, Keychain, SSH agent).
        env = GitAuthEnvBuilder.noninteractive_env(self._base())
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert "GIT_ASKPASS" not in env
        assert "GIT_CONFIG_NOSYSTEM" not in env
        assert "GIT_CONFIG_GLOBAL" not in env
        # Token left as-is for subprocess to ignore; no leak via env.
        assert env["GITHUB_TOKEN"] == "ghp_xxx"

    def test_strips_repository_locating_state(self):
        base = {
            **self._base(),
            "GIT_DIR": "/hook/repo.git",
            "GIT_WORK_TREE": "/hook/worktree",
            "GIT_OBJECT_DIRECTORY": "/hook/objects",
        }

        env = GitAuthEnvBuilder.noninteractive_env(base)

        assert "GIT_DIR" not in env
        assert "GIT_WORK_TREE" not in env
        assert "GIT_OBJECT_DIRECTORY" not in env

    def test_preserve_config_isolation_keeps_global_and_nosystem(self):
        env = GitAuthEnvBuilder.noninteractive_env(self._base(), preserve_config_isolation=True)
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_CONFIG_GLOBAL"] == "/dev/null"
        # Askpass still cleared (this is the noninteractive contract).
        assert "GIT_ASKPASS" not in env

    def test_suppress_credential_helpers_sets_full_fence(self):
        # HTTP transport: block credential.helper, askpass, system config.
        base = self._base()
        base.update(
            {
                "GIT_CONFIG_PARAMETERS": "'credential.helper=store'",
                "GIT_HTTP_EXTRAHEADER": "Authorization: Basic secret",
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_0": "credential.helper",
                "GIT_CONFIG_VALUE_0": "cache",
                "GIT_CONFIG_KEY_1": "http.extraheader",
                "GIT_CONFIG_VALUE_1": "Authorization: Bearer secret",
            }
        )
        env = GitAuthEnvBuilder.noninteractive_env(base, suppress_credential_helpers=True)
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_ASKPASS"] == non_answering_askpass()
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_CONFIG_COUNT"] == "1"
        assert env["GIT_CONFIG_KEY_0"] == "credential.helper"
        assert env["GIT_CONFIG_VALUE_0"] == ""
        assert "GIT_CONFIG_PARAMETERS" not in env
        assert "GIT_HTTP_EXTRAHEADER" not in env
        assert "GIT_CONFIG_KEY_1" not in env
        assert "GIT_CONFIG_VALUE_1" not in env

    def test_suppress_credential_helpers_is_effective_in_real_git(self, tmp_path):
        base = {
            **os.environ,
            **self._base(),
            "GIT_CONFIG_PARAMETERS": (
                "'credential.helper=store' 'http.extraheader=Authorization: Basic inherited-secret'"
            ),
        }
        env = GitAuthEnvBuilder.noninteractive_env(base, suppress_credential_helpers=True)

        helpers = subprocess.run(
            ["git", "config", "--get-all", "credential.helper"],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        headers = subprocess.run(
            ["git", "config", "--get-all", "http.extraheader"],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

        assert helpers.stdout.splitlines() == [""]
        assert headers.stdout == ""

    def test_default_clears_credential_helper_fence_keys(self):
        base = self._base()
        base["GIT_CONFIG_COUNT"] = "1"
        base["GIT_CONFIG_KEY_0"] = "credential.helper"
        base["GIT_CONFIG_VALUE_0"] = ""
        env = GitAuthEnvBuilder.noninteractive_env(base)
        assert "GIT_CONFIG_COUNT" not in env
        assert "GIT_CONFIG_KEY_0" not in env
        assert "GIT_CONFIG_VALUE_0" not in env

    def test_default_preserves_git_config_url_rewrite(self):
        base = self._base()
        base.update(
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "url.https://github.com/.insteadOf",
                "GIT_CONFIG_VALUE_0": "git@github.com:",
            }
        )
        env = GitAuthEnvBuilder.noninteractive_env(base)
        assert env["GIT_CONFIG_COUNT"] == "1"
        assert env["GIT_CONFIG_KEY_0"] == "url.https://github.com/.insteadOf"
        assert env["GIT_CONFIG_VALUE_0"] == "git@github.com:"

    def test_default_strips_helpers_and_auth_while_reindexing_rewrites(self):
        base = self._base()
        base.update(
            {
                "APM_GIT_HELPER_FENCE_INTENT": "1",
                "GIT_CONFIG_COUNT": "3",
                "GIT_CONFIG_KEY_0": "credential.helper",
                "GIT_CONFIG_VALUE_0": "store",
                "GIT_CONFIG_KEY_1": "http.extraheader",
                "GIT_CONFIG_VALUE_1": "Authorization: Bearer secret",
                "GIT_CONFIG_KEY_2": "url.https://github.com/.insteadOf",
                "GIT_CONFIG_VALUE_2": "git@github.com:",
                "GIT_CONFIG_KEY_9": "foo",
                "GIT_CONFIG_VALUE_9": "bar",
            }
        )
        env = GitAuthEnvBuilder.noninteractive_env(base)
        assert env["GIT_CONFIG_COUNT"] == "1"
        assert env["GIT_CONFIG_KEY_0"] == "url.https://github.com/.insteadOf"
        assert env["GIT_CONFIG_VALUE_0"] == "git@github.com:"
        for absent in (
            "GIT_CONFIG_KEY_1",
            "GIT_CONFIG_VALUE_1",
            "GIT_CONFIG_KEY_2",
            "GIT_CONFIG_VALUE_2",
            "GIT_CONFIG_KEY_9",
            "GIT_CONFIG_VALUE_9",
            "APM_GIT_HELPER_FENCE_INTENT",
        ):
            assert absent not in env

    def test_default_url_rewrite_is_effective_in_real_git(self, tmp_path):
        base = {
            **os.environ,
            **self._base(),
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "url.https://github.com/.insteadOf",
            "GIT_CONFIG_VALUE_0": "git@github.com:",
        }
        env = GitAuthEnvBuilder.noninteractive_env(base)
        configured = subprocess.run(
            ["git", "config", "--get", "url.https://github.com/.insteadOf"],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert configured.returncode == 0, configured.stderr
        assert configured.stdout.strip() == "git@github.com:"

    def test_default_keeps_parameters_url_rewrite_and_strips_its_auth(self):
        base = self._base()
        base["GIT_CONFIG_PARAMETERS"] = (
            "'url.https://github.com/.insteadOf'='git@github.com:' "
            "'http.extraheader'='Authorization: Bearer inherited-secret' "
            "'credential.helper'='store'"
        )
        env = GitAuthEnvBuilder.noninteractive_env(base)
        assert env["GIT_CONFIG_PARAMETERS"] == (
            "'url.https://github.com/.insteadOf'='git@github.com:'"
        )

    def test_default_drops_parameters_carrying_only_auth(self):
        base = self._base()
        base["GIT_CONFIG_PARAMETERS"] = (
            "'http.extraheader'='Authorization: Bearer inherited-secret' "
            "'credential.helper'='store'"
        )
        env = GitAuthEnvBuilder.noninteractive_env(base)
        assert "GIT_CONFIG_PARAMETERS" not in env

    def test_default_parameters_url_rewrite_is_effective_in_real_git(self, tmp_path):
        base = {
            **os.environ,
            **self._base(),
            "GIT_CONFIG_PARAMETERS": (
                "'url.https://github.com/.insteadOf'='git@github.com:' "
                "'http.extraheader'='Authorization: Bearer inherited-secret'"
            ),
        }
        env = GitAuthEnvBuilder.noninteractive_env(base)

        def git_config(key: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", "config", "--get-all", key],
                env=env,
                cwd=tmp_path,
                capture_output=True,
                text=True,
                check=False,
            )

        rewrite = git_config("url.https://github.com/.insteadOf")
        header = git_config("http.extraheader")
        assert rewrite.returncode == 0, rewrite.stderr
        assert rewrite.stdout.strip() == "git@github.com:"
        assert "inherited-secret" not in header.stdout


# ---------------------------------------------------------------------------
# subprocess_env_dict
# ---------------------------------------------------------------------------


class TestSubprocessEnvDict:
    def test_merges_auth_env_over_sanitized_base(self):
        # Pre-existing GIT_DIR / GIT_CEILING_DIRECTORIES would bias cache
        # operations; git_subprocess_env() removes them. The merge then
        # overlays auth env on top.
        with patch.dict(
            os.environ,
            {
                "GIT_DIR": "/some/biased/dir",
                "GIT_CEILING_DIRECTORIES": "/oops",
                "GIT_HTTP_EXTRAHEADER": "Authorization: Bearer ambient-secret",
            },
            clear=False,
        ):
            base = {
                "GITHUB_TOKEN": "ghp_xxx",
                "GIT_ASKPASS": "echo",
                "GIT_DIR": "/also/biased",
                "GIT_CEILING_DIRECTORIES": "/also/oops",
            }
            env = GitAuthEnvBuilder.subprocess_env_dict(base)
        assert env["GITHUB_TOKEN"] == "ghp_xxx"
        assert env["GIT_ASKPASS"] == non_answering_askpass()
        # Sanitized base must not propagate ambient GIT_DIR.
        assert "GIT_DIR" not in env
        assert "GIT_CEILING_DIRECTORIES" not in env
        assert "GIT_HTTP_EXTRAHEADER" not in env

    def test_skips_non_string_values(self):
        # Defensive: dicts with non-string vals don't raise; only strings
        # get merged in.
        base = {"GITHUB_TOKEN": "ghp_xxx", "BAD": 42}  # type: ignore[dict-item]
        env = GitAuthEnvBuilder.subprocess_env_dict(base)
        assert env["GITHUB_TOKEN"] == "ghp_xxx"
        assert "BAD" not in env
