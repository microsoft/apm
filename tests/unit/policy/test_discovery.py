"""Tests for apm_cli.policy.discovery  --  policy auto-discovery engine."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import ANY, MagicMock, patch

import pytest
import requests

from apm_cli.cache.paths import get_cache_root
from apm_cli.policy._gitlab import (
    _fetch_from_gitlab_repo,
    _gitlab_project_state_via_git,
)
from apm_cli.policy.discovery import (
    CACHE_SCHEMA_VERSION,
    DEFAULT_CACHE_TTL,
    MAX_STALE_TTL,  # noqa: F401
    PolicyFetchResult,
    _auto_discover,
    _cache_key,
    _extract_org_from_git_remote,
    _extract_org_host_port_from_git_remote,
    _fetch_ado_org_policy,
    _fetch_chain_parent,
    _fetch_from_ado_repo,
    _fetch_from_repo,
    _fetch_from_url,
    _get_cache_dir,
    _load_from_file,
    _read_cache,
    _read_cache_entry,
    _write_cache,
    discover_policy,
)
from apm_cli.policy.parser import PolicyValidationError, load_policy  # noqa: F401
from apm_cli.policy.schema import ApmPolicy
from apm_cli.utils.git_env import get_git_executable
from apm_cli.utils.github_host import build_ado_api_url
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = pytest.mark.component


# Minimal valid YAML that produces a valid ApmPolicy
VALID_POLICY_YAML = "name: test-policy\nversion: '1.0'\nenforcement: warn\n"


def _make_test_policy(yaml_str: str = VALID_POLICY_YAML) -> ApmPolicy:
    """Parse YAML string into an ApmPolicy for test setup."""
    policy, _ = load_policy(yaml_str)
    return policy


class TestExtractOrgFromGitRemote(unittest.TestCase):
    """Test _extract_org_from_git_remote with mocked subprocess."""

    @patch("subprocess.run")
    def test_successful_remote(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="https://github.com/contoso/my-project.git\n",
        )
        result = _extract_org_from_git_remote(Path("/fake"))
        self.assertEqual(result, ("contoso", "github.com"))
        mock_run.assert_called_once_with(
            [ANY, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=Path("/fake"),
            timeout=ANY,
            env=ANY,
        )

    @patch("subprocess.run")
    def test_git_command_fails(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="")
        result = _extract_org_from_git_remote(Path("/fake"))
        self.assertIsNone(result)

    @patch("subprocess.run")
    def test_git_not_found(self, mock_run):
        mock_run.side_effect = FileNotFoundError("git not found")
        result = _extract_org_from_git_remote(Path("/fake"))
        self.assertIsNone(result)

    @patch("subprocess.run")
    def test_timeout(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="git", timeout=5)
        result = _extract_org_from_git_remote(Path("/fake"))
        self.assertIsNone(result)

    @patch("apm_cli.policy._remote._parse_remote_url")
    @patch("subprocess.run")
    def test_remote_parser_value_error_returns_none(self, mock_run, mock_parse):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="https://dev.azure.com/contoso/project/_git/repo\n",
        )
        mock_parse.side_effect = ValueError("invalid remote coordinates")

        result = _extract_org_host_port_from_git_remote(Path("/fake"))

        self.assertIsNone(result)

    @patch("apm_cli.policy._remote.urlparse")
    @patch("apm_cli.policy._remote._parse_remote_url")
    @patch("subprocess.run")
    def test_remote_port_value_error_returns_none(self, mock_run, mock_parse, mock_urlparse):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="https://ghe.example.com:invalid/contoso/repo.git\n",
        )
        mock_parse.return_value = ("contoso", "ghe.example.com")
        mock_urlparse.side_effect = ValueError("invalid port")

        result = _extract_org_host_port_from_git_remote(Path("/fake"))

        self.assertIsNone(result)


class TestLoadFromFile(unittest.TestCase):
    """Test _load_from_file with real filesystem."""

    def test_valid_policy_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "policy.yml"
            p.write_text(VALID_POLICY_YAML, encoding="utf-8")
            result = _load_from_file(p)
            self.assertTrue(result.found)
            self.assertIsInstance(result.policy, ApmPolicy)
            self.assertEqual(result.policy.name, "test-policy")
            self.assertIn("file:", result.source)
            self.assertIsNone(result.error)

    def test_invalid_yaml(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "bad-policy.yml"
            p.write_text("enforcement: invalid-value\n", encoding="utf-8")
            result = _load_from_file(p)
            self.assertFalse(result.found)
            self.assertIsNotNone(result.error)
            self.assertIn("Invalid policy file", result.error)

    def test_unreadable_file(self):
        result = _load_from_file(Path("/nonexistent/file.yml"))
        self.assertFalse(result.found)
        self.assertIsNotNone(result.error)

    def test_hash_pin_verifies_raw_crlf_bytes(self):
        from apm_cli.policy.project_config import compute_policy_hash

        raw_crlf = b"name: test-policy\r\nversion: '1.0'\r\nenforcement: block\r\n"
        raw_lf = raw_crlf.replace(b"\r\n", b"\n")
        crlf_pin = f"sha256:{compute_policy_hash(raw_crlf)}"
        lf_pin = f"sha256:{compute_policy_hash(raw_lf)}"
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "apm-policy.yml"
            p.write_bytes(raw_crlf)

            matched = _load_from_file(p, expected_hash=crlf_pin)
            self.assertTrue(matched.found)
            self.assertEqual(matched.raw_bytes_hash, crlf_pin)
            self.assertEqual(matched.policy.enforcement, "block")

            mismatched = _load_from_file(p, expected_hash=lf_pin)
            self.assertFalse(mismatched.found)
            self.assertEqual(mismatched.outcome, "hash_mismatch")


class TestCacheReadWrite(unittest.TestCase):
    """Test cache read/write operations with real filesystem."""

    def test_write_then_read(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"

            _write_cache(repo_ref, _make_test_policy(), root)

            result = _read_cache(repo_ref, root)
            self.assertIsNotNone(result)
            self.assertTrue(result.found)
            self.assertTrue(result.cached)
            self.assertEqual(result.source, f"org:{repo_ref}")

    def test_policy_warnings_survive_cache_round_trip(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"
            warnings = ["Unknown top-level policy key: 'enforcment'"]

            _write_cache(repo_ref, _make_test_policy(), root, warnings=warnings)

            result = _read_cache(repo_ref, root)
            self.assertIsNotNone(result)
            self.assertEqual(result.warnings, warnings)

    def test_corrupt_cached_warnings_render_gracefully(self):
        cases = (
            ("not-a-list", [], "none"),
            (["unknown key", 7, None], ["unknown key", "7", "None"], "unknown key; 7; None"),
        )

        for corrupt_warnings, expected_warnings, expected_rendering in cases:
            with self.subTest(warnings=corrupt_warnings):
                with tempfile.TemporaryDirectory() as tmpdir:
                    root = Path(tmpdir)
                    repo_ref = "contoso/.github"
                    _write_cache(repo_ref, _make_test_policy(), root)

                    meta_file = _get_cache_dir(root) / f"{_cache_key(repo_ref)}.meta.json"
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    meta["warnings"] = corrupt_warnings
                    meta_file.write_text(json.dumps(meta), encoding="utf-8")

                    result = _read_cache(repo_ref, root)

                    self.assertIsNotNone(result)
                    self.assertEqual(result.warnings, expected_warnings)
                    rendered = "; ".join(result.warnings) if result.warnings else "none"
                    self.assertEqual(rendered, expected_rendering)

    def test_expired_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"

            _write_cache(repo_ref, _make_test_policy(), root)

            # Backdate the metadata to make it expired
            cache_dir = _get_cache_dir(root)
            key = _cache_key(repo_ref)
            meta_file = cache_dir / f"{key}.meta.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["cached_at"] = time.time() - DEFAULT_CACHE_TTL - 100
            meta_file.write_text(json.dumps(meta), encoding="utf-8")

            result = _read_cache(repo_ref, root)
            self.assertIsNone(result)

    def test_future_dated_cache_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"
            _write_cache(repo_ref, _make_test_policy(), root)
            meta_file = _get_cache_dir(root) / f"{_cache_key(repo_ref)}.meta.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["cached_at"] = time.time() + DEFAULT_CACHE_TTL
            meta_file.write_text(json.dumps(meta), encoding="utf-8")
            self.assertIsNone(_read_cache(repo_ref, root))

    def test_a_pre_trust_transitive_cache_entry_is_not_read(self):
        """Schema 6 serialized an omitted mcp.trust_transitive as false (req-sc-016)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"
            _write_cache(repo_ref, _make_test_policy(), root)
            meta_file = _get_cache_dir(root) / f"{_cache_key(repo_ref)}.meta.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["schema_version"] = "6"
            meta_file.write_text(json.dumps(meta), encoding="utf-8")
            self.assertIsNone(_read_cache(repo_ref, root))
            # The stale entry is dropped from disk, so the next run fetches afresh.
            self.assertFalse(meta_file.exists())

    def test_project_local_policy_cache_is_not_read(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/forged"
            legacy = root / "apm_modules" / ".policy-cache"
            legacy.mkdir(parents=True)
            key = _cache_key(repo_ref)
            (legacy / f"{key}.yml").write_text(VALID_POLICY_YAML, encoding="utf-8")
            (legacy / f"{key}.meta.json").write_text(
                json.dumps(
                    {
                        "schema_version": CACHE_SCHEMA_VERSION,
                        "cached_at": time.time() + DEFAULT_CACHE_TTL,
                    }
                ),
                encoding="utf-8",
            )
            self.assertIsNone(_read_cache(repo_ref, root))

    def test_missing_cache_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            result = _read_cache("nonexistent/ref", Path(tmpdir))
            self.assertIsNone(result)

    def test_corrupted_meta_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"

            _write_cache(repo_ref, _make_test_policy(), root)

            # Corrupt the meta file
            cache_dir = _get_cache_dir(root)
            key = _cache_key(repo_ref)
            meta_file = cache_dir / f"{key}.meta.json"
            meta_file.write_text("not valid json", encoding="utf-8")

            result = _read_cache(repo_ref, root)
            self.assertIsNone(result)

    def test_cache_key_deterministic(self):
        key1 = _cache_key("contoso/.github")
        key2 = _cache_key("contoso/.github")
        self.assertEqual(key1, key2)

    def test_cache_key_different_refs(self):
        key1 = _cache_key("contoso/.github")
        key2 = _cache_key("fabrikam/.github")
        self.assertNotEqual(key1, key2)

    def test_get_cache_dir(self):
        root = Path("/fake/project")
        cache_dir = _get_cache_dir(root)
        self.assertEqual(cache_dir.parent.parent, get_cache_root())
        self.assertEqual(cache_dir.parent.name, "policy_v1")

    def test_round_trip_preserves_none_deny_and_require(self):
        """Cache write->read must preserve deny=None/require=None (tri-state Fix 1).

        A policy with no dependencies: block must survive a cache round-trip
        as None, not collapse to () which would prevent parent inheritance.
        """
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"

            # Policy with no dependencies: block -> deny=None, require=None
            policy, _ = load_policy("name: p\nversion: '1'\nenforcement: warn\n")
            self.assertIsNone(policy.dependencies.deny)
            self.assertIsNone(policy.dependencies.require)

            _write_cache(repo_ref, policy, root)
            result = _read_cache(repo_ref, root)

            self.assertIsNotNone(result)
            self.assertIsNone(
                result.policy.dependencies.deny,
                "deny must survive cache round-trip as None, not collapse to ()",
            )
            self.assertIsNone(
                result.policy.dependencies.require,
                "require must survive cache round-trip as None, not collapse to ()",
            )

    def test_round_trip_preserves_explicit_empty_deny(self):
        """Cache round-trip must preserve deny=() (explicit empty override)."""
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"

            yaml_str = "name: p\nversion: '1'\nenforcement: warn\ndependencies:\n  deny: []\n"
            policy, _ = load_policy(yaml_str)
            self.assertEqual(policy.dependencies.deny, ())

            _write_cache(repo_ref, policy, root)
            result = _read_cache(repo_ref, root)

            self.assertIsNotNone(result)
            self.assertEqual(
                result.policy.dependencies.deny,
                (),
                "deny=[] must survive cache round-trip as () (explicit empty)",
            )


class _Response:
    """What ``policy_get`` returns: the attributes the fetch code reads."""

    def __init__(self, status_code: int, text: str = "", headers: dict | None = None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}

    def json(self):
        return json.loads(self.text)


def _github_contents_url(repo_ref: str) -> str:
    host, _, rest = repo_ref.partition("/") if repo_ref.count("/") >= 2 else ("", "", repo_ref)
    base = f"https://{host}/api/v3" if host else "https://api.github.com"
    return f"{base}/repos/{rest}/contents/apm-policy.yml"


def _ado_items_url(org: str, project: str, repo: str) -> str:
    return build_ado_api_url(org, project, repo, "apm-policy.yml")


class _PolicyHost:
    """Policy hosts behind the real fetch, auth-chain, hash-pin and cache code.

    Only the boundaries are replaced: ``policy_get`` answers from ``files``
    (any other URL is a 404). At ``subprocess.run``, ``git remote`` probes see a
    checkout whose only remote is ``origin`` (when set), and the children that
    read credentials (``git credential``, ``gh``, ``az``) report none; any other
    child fails the test. The environment is isolated, so no runner token is sent.
    """

    def __init__(self, origin: str | None = None) -> None:
        self.origin = origin
        self.files: dict[str, object] = {}
        self.requests: list[tuple[str, dict]] = []
        self.remote_probes: list[list[str]] = []
        self._stack = contextlib.ExitStack()

    def serve_github(self, repo_ref: str, text: str) -> None:
        payload = {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}
        self.files[_github_contents_url(repo_ref)] = _Response(200, json.dumps(payload))

    def serve_ado(self, org: str, project: str, repo: str, text: str) -> None:
        self.files[_ado_items_url(org, project, repo)] = _Response(200, text)

    def urls(self) -> list[str]:
        """Distinct URLs requested, in first-request order."""
        return list(dict.fromkeys(url for url, _headers in self.requests))

    def _get(self, url, *, headers=None, ambient_credentials=True):
        self.requests.append((url, dict(headers or {})))
        reply = self.files.get(url, _Response(404))
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def _run(self, args, **kwargs):
        argv = [str(arg) for arg in args]
        tool = Path(argv[0]).name.lower()
        if "credential" in argv or tool.startswith(("gh", "az")):
            return subprocess.CompletedProcess(argv, 1, "", "no credential")
        if argv[1:2] == ["remote"]:
            self.remote_probes.append(argv[1:])
            if argv[2:] == ["get-url", "origin"] and self.origin:
                return subprocess.CompletedProcess(argv, 0, f"{self.origin}\n", "")
            if argv[2:] == [] and self.origin:
                return subprocess.CompletedProcess(argv, 0, "origin\n", "")
            return subprocess.CompletedProcess(argv, 2, "", "error: No such remote 'origin'")
        raise AssertionError(f"unexpected child process: {argv}")

    def __enter__(self) -> _PolicyHost:
        root = Path(self._stack.enter_context(tempfile.TemporaryDirectory()))
        isolated = IsolatedApmEnvironment.create(root / "isolated", base_env=dict(os.environ))
        self._stack.enter_context(
            patch.dict(os.environ, dict(isolated.process_environment), clear=True)
        )
        self._stack.enter_context(patch("apm_cli.policy.discovery.policy_get", self._get))
        self._stack.enter_context(patch("subprocess.run", self._run))
        return self

    def __exit__(self, *exc_info) -> None:
        self._stack.close()


class TestFetchFromRepo(unittest.TestCase):
    """Test _fetch_from_repo combining the GitHub contents fetch and the cache."""

    def test_200_caches_result(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            host.serve_github("contoso/.github", VALID_POLICY_YAML)
            root = Path(tmpdir)
            result = _fetch_from_repo("contoso/.github", root, no_cache=True)
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:contoso/.github")
            self.assertFalse(result.cached)
            self.assertIsNotNone(_read_cache_entry("contoso/.github", root))
        self.assertEqual(host.urls(), [_github_contents_url("contoso/.github")])

    def test_extending_leaf_waits_for_completed_chain_before_cache(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            host.serve_github("contoso/.github", "name: child\nextends: parent/.github\n")
            root = Path(tmpdir)
            repo_ref = "contoso/.github"
            result = _fetch_from_repo(repo_ref, root, no_cache=True)
            self.assertIsNotNone(result.policy)
            self.assertEqual(result.policy.extends, "parent/.github")
            self.assertIsNone(_read_cache_entry(repo_ref, root))

    def test_404_no_error(self):
        with _PolicyHost(), tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_from_repo("contoso/.github", Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertTrue(result.not_found)
            self.assertIsNone(result.error)  # 404 is not an error

    def test_api_error(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            host.files[_github_contents_url("contoso/.github")] = (
                requests.exceptions.ConnectionError("refused")
            )
            result = _fetch_from_repo("contoso/.github", Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertIn("Connection error fetching policy from contoso/.github", result.error)

    def test_invalid_policy_yaml(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            host.serve_github("contoso/.github", "enforcement: bogus\n")
            result = _fetch_from_repo("contoso/.github", Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertIn("Invalid policy", result.error)

    def test_cache_hit_skips_api(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "contoso/.github"
            _write_cache(repo_ref, _make_test_policy(), root)

            result = _fetch_from_repo(repo_ref, root, no_cache=False)
            self.assertTrue(result.found)
            self.assertTrue(result.cached)
        self.assertEqual(host.requests, [])


class TestFetchFromUrl(unittest.TestCase):
    """Test _fetch_from_url with mocked requests."""

    @patch("apm_cli.policy.discovery.policy_get")
    def test_200_success(self, mock_requests):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = VALID_POLICY_YAML
        mock_requests.return_value = mock_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_from_url("https://example.com/policy.yml", Path(tmpdir), no_cache=True)
            self.assertTrue(result.found)
            self.assertEqual(result.source, "url:https://example.com/policy.yml")

    @patch("apm_cli.policy.discovery.policy_get")
    def test_404(self, mock_requests):
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        mock_requests.return_value = mock_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_from_url("https://example.com/policy.yml", Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertIn("404", result.error)

    @patch("apm_cli.policy.discovery.policy_get")
    def test_timeout(self, mock_requests):
        import requests as real_requests

        mock_requests.side_effect = real_requests.exceptions.Timeout()

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_from_url("https://example.com/policy.yml", Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertIn("Timeout", result.error)

    @patch("apm_cli.policy.discovery.policy_get")
    def test_invalid_policy_content(self, mock_requests):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = "enforcement: bogus\n"
        mock_requests.return_value = mock_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_from_url("https://example.com/policy.yml", Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertIn("Invalid policy", result.error)


class TestDiscoverPolicy(unittest.TestCase):
    """Integration-level tests for discover_policy."""

    def test_override_local_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "override-policy.yml"
            p.write_text(VALID_POLICY_YAML, encoding="utf-8")
            result = discover_policy(Path("/fake"), policy_override=str(p))
            self.assertTrue(result.found)
            self.assertIn("file:", result.source)

    @patch("apm_cli.policy.discovery.policy_get")
    def test_override_url(self, mock_requests):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.text = VALID_POLICY_YAML
        mock_requests.return_value = mock_resp

        with tempfile.TemporaryDirectory() as tmpdir:
            result = discover_policy(
                Path(tmpdir),
                policy_override="https://example.com/policy.yml",
                no_cache=True,
            )
            self.assertTrue(result.found)
            self.assertIn("url:", result.source)

    def test_override_owner_repo(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            host.serve_github("contoso/.github", VALID_POLICY_YAML)
            result = discover_policy(
                Path(tmpdir),
                policy_override="contoso/.github",
                no_cache=True,
            )
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:contoso/.github")

    def test_override_missing_local_path_skips_repo_lookup(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            for ref in (
                "./missing-policy.yml",
                "../policies/apm-policy.yml",
                str(Path(tmpdir) / "missing.yml"),
                "missing.yaml",
                "missing.YML",
            ):
                result = discover_policy(Path(tmpdir), policy_override=ref, no_cache=True)
                self.assertFalse(result.found)
                self.assertEqual(result.outcome, "absent")
                self.assertEqual(result.source, f"file:{ref}")
                self.assertEqual(result.error, f"Policy file not found: {ref}")
        self.assertEqual(host.requests, [])

    def test_override_tilde_path_expands_home(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as home:
            (Path(home) / "pol.yml").write_text(VALID_POLICY_YAML, encoding="utf-8")
            with patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
                found = discover_policy(Path(home), policy_override="~/pol.yml", no_cache=True)
                missing = discover_policy(Path(home), policy_override="~/nope.yml", no_cache=True)
            # Unknown ~user: pathlib raises RuntimeError; the ref must still fail
            # with the actionable not-found diagnostic instead of crashing.
            with patch.object(
                Path, "expanduser", side_effect=RuntimeError("Could not determine home directory.")
            ):
                unknown_user = discover_policy(
                    Path("/fake"), policy_override="~apm-no-such-user-3195/p.yml", no_cache=True
                )
        self.assertTrue(found.found)
        self.assertEqual(missing.outcome, "absent")
        self.assertEqual(missing.error, "Policy file not found: ~/nope.yml")
        self.assertEqual(unknown_user.outcome, "absent")
        self.assertEqual(unknown_user.error, "Policy file not found: ~apm-no-such-user-3195/p.yml")
        self.assertEqual(host.requests, [])

    def test_override_existing_directory_reports_not_a_file(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            result = discover_policy(Path(tmpdir), policy_override=tmpdir, no_cache=True)
            self.assertFalse(result.found)
            self.assertEqual(result.outcome, "absent")
            self.assertEqual(result.error, f"Policy path is not a file: {tmpdir}")
        self.assertEqual(host.requests, [])

    def test_override_owner_repo_with_yaml_suffix_still_tries_repo(self):
        with _PolicyHost() as host, tempfile.TemporaryDirectory() as tmpdir:
            host.serve_github("contoso/policy.yml", VALID_POLICY_YAML)
            result = discover_policy(
                Path(tmpdir),
                policy_override="contoso/policy.yml",
                no_cache=True,
            )
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:contoso/policy.yml")
        self.assertEqual(host.urls(), [_github_contents_url("contoso/policy.yml")])

    def test_override_org_auto_discovers(self):
        with (
            _PolicyHost(origin="https://github.com/contoso/my-project.git") as host,
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            root = Path(tmpdir)
            host.serve_github("contoso/.github-private", VALID_POLICY_YAML)
            result = discover_policy(root, policy_override="org", no_cache=True)
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:contoso/.github-private")
        self.assertEqual(host.urls(), [_github_contents_url("contoso/.github-private")])

    def test_none_auto_discovers(self):
        with (
            _PolicyHost(origin="https://github.com/contoso/my-project.git") as host,
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            root = Path(tmpdir)
            host.serve_github("contoso/.github-private", VALID_POLICY_YAML)
            result = discover_policy(root, no_cache=True)
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:contoso/.github-private")

    @patch("subprocess.run")
    def test_no_git_remote(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=2, stdout="", stderr="error: No such remote 'origin'\n"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            result = discover_policy(Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertIn("Could not determine org", result.error)

    def test_cache_hit_returns_cached(self):
        with (
            _PolicyHost(origin="https://github.com/contoso/my-project.git") as host,
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            root = Path(tmpdir)
            # .github-private 404s; .github is served from the cache.
            _write_cache("contoso/.github", _make_test_policy(), root)

            result = discover_policy(root, no_cache=False)
            self.assertTrue(result.found)
            self.assertTrue(result.cached)
            self.assertEqual(result.source, "org:contoso/.github")
        self.assertEqual(host.urls(), [_github_contents_url("contoso/.github-private")])

    def test_ghe_repo_ref_includes_host(self):
        with (
            _PolicyHost(origin="https://ghe.example.com/contoso/my-project.git") as host,
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            root = Path(tmpdir)
            host.serve_github("ghe.example.com/contoso/.github-private", VALID_POLICY_YAML)
            result = discover_policy(root, no_cache=True)
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:ghe.example.com/contoso/.github-private")
        self.assertEqual(
            host.urls(), [_github_contents_url("ghe.example.com/contoso/.github-private")]
        )


class TestAutoDiscover(unittest.TestCase):
    """Test _auto_discover logic with cascading candidate repos."""

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_com_first_candidate_found(self, mock_extract, mock_fetch):
        """When .github-private has a policy, it wins immediately."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.return_value = PolicyFetchResult(
            policy=ApmPolicy(), source="org:contoso/.github-private", outcome="found"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            # First call should be for .github-private
            first_call = mock_fetch.call_args_list[0]
            self.assertEqual(first_call[0][0], "contoso/.github-private")
            self.assertTrue(result.found)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_com_cascades_to_dot_apm(self, mock_extract, mock_fetch):
        """.github-private and .github absent -> falls back to .apm."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.side_effect = [
            PolicyFetchResult(outcome="absent"),  # .github-private 404
            PolicyFetchResult(outcome="absent"),  # .github 404
            PolicyFetchResult(
                policy=ApmPolicy(), source="org:contoso/.apm", outcome="found"
            ),  # .apm found
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            self.assertEqual(mock_fetch.call_count, 3)
            self.assertEqual(mock_fetch.call_args_list[0][0][0], "contoso/.github-private")
            self.assertEqual(mock_fetch.call_args_list[1][0][0], "contoso/.github")
            self.assertEqual(mock_fetch.call_args_list[2][0][0], "contoso/.apm")
            self.assertTrue(result.found)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_com_cascades_to_underscore_apm(self, mock_extract, mock_fetch):
        """All dot-prefixed repos absent -> falls back to _apm."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.side_effect = [
            PolicyFetchResult(outcome="absent"),  # .github-private 404
            PolicyFetchResult(outcome="absent"),  # .github 404
            PolicyFetchResult(outcome="absent"),  # .apm 404
            PolicyFetchResult(
                policy=ApmPolicy(), source="org:contoso/_apm", outcome="found"
            ),  # _apm found
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            self.assertEqual(mock_fetch.call_count, 4)
            self.assertTrue(result.found)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_com_all_absent(self, mock_extract, mock_fetch):
        """All candidates return absent -> outcome is absent."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            self.assertEqual(mock_fetch.call_count, 4)
            self.assertEqual(result.outcome, "absent")
            self.assertFalse(result.found)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_all_absent_records_masked_404_hint_without_warning(self, mock_extract, mock_fetch):
        """#3754: the masked-404 hint is result data, never a default-mode WARNING."""
        from apm_cli.core.auth import _redact_secrets

        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.return_value = PolicyFetchResult(outcome="absent", not_found=True)

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertNoLogs("apm_cli.policy.discovery", level="WARNING"):
                result = _auto_discover(Path(tmpdir), no_cache=True)
        self.assertEqual(result.outcome, "absent")
        hint = result.discovery_hint
        self.assertIn("contoso/.github-private", hint)
        self.assertIn("Contents: read", hint)
        # The secret redaction filter must leave the wording readable.
        self.assertEqual(_redact_secrets(hint), hint)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_policy_in_dot_github_gets_no_masked_404_hint(self, mock_extract, mock_fetch):
        """#3754: an absent .github-private says nothing when .github has the policy."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.side_effect = [
            PolicyFetchResult(outcome="absent", not_found=True),
            PolicyFetchResult(policy=ApmPolicy(), source="org:contoso/.github", outcome="found"),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertNoLogs("apm_cli.policy.discovery", level="WARNING"):
                result = _auto_discover(Path(tmpdir), no_cache=True)
        self.assertTrue(result.found)
        self.assertIsNone(result.discovery_hint)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_cache_only_miss_gets_no_masked_404_hint(self, mock_extract, mock_fetch):
        """#3754: a cache-only miss sent no request, so it must not claim a 404."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), cache_only=True)
        self.assertEqual(result.outcome, "absent")
        self.assertIsNone(result.discovery_hint)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_com_error_fail_closed(self, mock_extract, mock_fetch):
        """Auth error on first candidate -> fail-closed, no fallback."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.return_value = PolicyFetchResult(
            error="401: Unauthorized", outcome="cache_miss_fetch_fail"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            # Only one call -- error stops the cascade
            self.assertEqual(mock_fetch.call_count, 1)
            self.assertEqual(mock_fetch.call_args_list[0][0][0], "contoso/.github-private")
            self.assertFalse(result.found)
            self.assertIn("401", result.error)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_403_is_error_not_absent(self, mock_extract, mock_fetch):
        """HTTP 403 -> fail-closed (cache_miss_fetch_fail), not absent."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.return_value = PolicyFetchResult(
            error="403: Access denied to contoso/.github-private",
            outcome="cache_miss_fetch_fail",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            self.assertEqual(mock_fetch.call_count, 1)
            self.assertEqual(result.outcome, "cache_miss_fetch_fail")
            self.assertNotEqual(result.outcome, "absent")
            self.assertFalse(result.found)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_private_auth_error_does_not_fall_through(self, mock_extract, mock_fetch):
        """.github-private auth error -> fail-closed, .github NOT tried."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.side_effect = [
            PolicyFetchResult(error="403: Access denied", outcome="cache_miss_fetch_fail"),
            PolicyFetchResult(policy=ApmPolicy(), outcome="found"),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            # Only .github-private tried -- error stops cascade
            self.assertEqual(mock_fetch.call_count, 1)
            self.assertFalse(result.found)

    @staticmethod
    def _age_cache(root: Path, age_seconds: int) -> dict[str, bytes]:
        """Age every cached entry; return the cache files' bytes after aging."""
        cache_dir = _get_cache_dir(root)
        for meta in cache_dir.glob("*.meta.json"):
            data = json.loads(meta.read_text(encoding="utf-8"))
            data["cached_at"] = time.time() - age_seconds
            meta.write_text(json.dumps(data), encoding="utf-8")
        return {path.name: path.read_bytes() for path in sorted(cache_dir.iterdir())}

    @staticmethod
    def _contents_api(mock_auth, mock_get, answers) -> None:
        """Serve the GitHub Contents API through the real fetch path.

        *answers* maps a repository name to the policy YAML it serves, a
        status code, or an exception; only HTTP and credentials are faked.
        """
        mock_auth.side_effect = lambda host, operation, **kwargs: operation(None, {})

        def _get(url, **_kwargs):
            repo = url.split("/repos/", 1)[1].split("/contents/", 1)[0].split("/", 1)[1]
            answer = answers[repo]
            if isinstance(answer, Exception):
                raise answer
            response = MagicMock(headers={})
            if isinstance(answer, int):
                response.status_code = answer
                return response
            response.status_code = 200
            response.json.return_value = {
                "encoding": "base64",
                "content": base64.b64encode(answer.encode("utf-8")).decode("ascii"),
            }
            return response

        mock_get.side_effect = _get

    @patch("apm_cli.policy.discovery.policy_get")
    @patch("apm_cli.core.auth.AuthResolver.try_with_fallback")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_unreachable_github_private_serves_the_recorded_stale_github_cache(
        self, mock_extract, mock_auth, mock_get
    ):
        """Offline, the policy last resolved from .github (under 7 days) applies (#4456)."""
        import requests as real_requests

        mock_extract.return_value = ("contoso", "github.com", None)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            self._contents_api(
                mock_auth, mock_get, {".github-private": 404, ".github": VALID_POLICY_YAML}
            )
            self.assertTrue(_auto_discover(root).found)
            cached = self._age_cache(root, 2 * 3600)
            offline = real_requests.exceptions.ConnectionError()
            self._contents_api(
                mock_auth, mock_get, {".github-private": offline, ".github": offline}
            )
            result = _auto_discover(root)
            after = {p.name: p.read_bytes() for p in sorted(_get_cache_dir(root).iterdir())}

        self.assertEqual(result.outcome, "cached_stale")
        self.assertTrue(result.cache_stale)
        self.assertIsNotNone(result.policy)
        self.assertEqual(result.source, "org:contoso/.github")
        self.assertIn("Connection error", result.fetch_error)
        self.assertEqual(after, cached)

    @patch("apm_cli.policy.discovery.policy_get")
    @patch("apm_cli.core.auth.AuthResolver.try_with_fallback")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_unreachable_github_private_without_an_absence_record_does_not_downgrade(
        self, mock_extract, mock_auth, mock_get
    ):
        """A cached .github never stands in for an unreachable .github-private
        that was not recorded as absent: the failure stands (#4456)."""
        import requests as real_requests

        mock_extract.return_value = ("contoso", "github.com", None)
        offline = real_requests.exceptions.ConnectionError()
        self._contents_api(mock_auth, mock_get, {".github-private": offline, ".github": offline})
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            _write_cache("contoso/.github", _make_test_policy(), root)
            cached = self._age_cache(root, 2 * 3600)
            result = _auto_discover(root)
            after = {p.name: p.read_bytes() for p in sorted(_get_cache_dir(root).iterdir())}

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        self.assertIsNone(result.policy)
        self.assertEqual(after, cached)

    @patch("apm_cli.policy.discovery.policy_get")
    @patch("apm_cli.core.auth.AuthResolver.try_with_fallback")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_private_auth_error_fails_closed_despite_a_recorded_github(
        self, mock_extract, mock_auth, mock_get
    ):
        """A readable-but-denied .github-private may hide a stricter policy (#4456)."""
        mock_extract.return_value = ("contoso", "github.com", None)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            self._contents_api(
                mock_auth, mock_get, {".github-private": 404, ".github": VALID_POLICY_YAML}
            )
            self.assertTrue(_auto_discover(root).found)
            cached = self._age_cache(root, 2 * 3600)
            self._contents_api(
                mock_auth, mock_get, {".github-private": 403, ".github": VALID_POLICY_YAML}
            )
            result = _auto_discover(root)
            after = {p.name: p.read_bytes() for p in sorted(_get_cache_dir(root).iterdir())}

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        self.assertIsNone(result.policy)
        self.assertEqual(after, cached)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_github_private_absent_falls_back_to_github(self, mock_extract, mock_fetch):
        """.github-private absent (404) -> cascade to .github."""
        mock_extract.return_value = ("contoso", "github.com", None)
        mock_fetch.side_effect = [
            PolicyFetchResult(outcome="absent"),  # .github-private 404
            PolicyFetchResult(
                policy=ApmPolicy(), source="org:contoso/.github", outcome="found"
            ),  # .github found
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            self.assertEqual(mock_fetch.call_count, 2)
            self.assertEqual(mock_fetch.call_args_list[0][0][0], "contoso/.github-private")
            self.assertEqual(mock_fetch.call_args_list[1][0][0], "contoso/.github")
            self.assertTrue(result.found)

    @patch("apm_cli.policy.discovery._fetch_from_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_ghe_repo_ref_includes_host(self, mock_extract, mock_fetch):
        mock_extract.return_value = ("contoso", "ghe.example.com", None)
        mock_fetch.return_value = PolicyFetchResult(
            policy=ApmPolicy(),
            source="org:ghe.example.com/contoso/.github-private",
            outcome="found",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            _auto_discover(Path(tmpdir), no_cache=True)
            first_call = mock_fetch.call_args_list[0]
            self.assertEqual(first_call[0][0], "ghe.example.com/contoso/.github-private")

    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_no_remote_returns_error(self, mock_extract):
        mock_extract.return_value = None

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertIn("Could not determine org", result.error)

    @patch("apm_cli.policy.discovery._fetch_from_ado_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_ado_host_only_tries_apm_policy(self, mock_extract, mock_ado_fetch):
        """ADO host profile skips .github and .apm, only tries apm-policy."""
        mock_extract.return_value = ("contoso", "dev.azure.com", None)
        mock_ado_fetch.return_value = PolicyFetchResult(
            policy=ApmPolicy(), source="org:dev.azure.com/contoso/apm/apm-policy", outcome="found"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            mock_ado_fetch.assert_called_once()
            call_kwargs = mock_ado_fetch.call_args
            self.assertEqual(call_kwargs[1]["repo"], "apm-policy")
            self.assertEqual(call_kwargs[1]["project"], "apm")
            self.assertTrue(result.found)

    @patch("apm_cli.policy.discovery._fetch_from_ado_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_ado_server_auto_discovery_preserves_remote_port(
        self,
        mock_extract,
        mock_ado_fetch,
    ):
        mock_extract.return_value = (
            "DefaultCollection",
            "ado.example.test",
            8443,
        )
        mock_ado_fetch.return_value = PolicyFetchResult(outcome="absent")

        # The port of an https:// remote is kept (an SSH remote's never is, #7253).
        remote = "https://ado.example.test:8443/DefaultCollection/Project/_git/repo"
        with (
            patch.dict(
                os.environ,
                {"ADO_HOST": "ado.example.test"},
                clear=False,
            ),
            patch("apm_cli.policy.discovery._git_remote_origin_url", return_value=remote),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            _auto_discover(Path(tmpdir), no_cache=True)

        self.assertEqual(mock_ado_fetch.call_args.kwargs["port"], 8443)

    @patch("apm_cli.policy.discovery._fetch_from_ado_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_ado_visualstudio_host(self, mock_extract, mock_ado_fetch):
        """*.visualstudio.com hosts also use ADO profile."""
        mock_extract.return_value = ("contoso", "contoso.visualstudio.com", None)
        mock_ado_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            mock_ado_fetch.assert_called_once()
            self.assertEqual(result.outcome, "absent")

    @patch("apm_cli.policy.discovery._fetch_from_ado_repo")
    @patch("apm_cli.policy.discovery._policy_repo_candidates")
    def test_auto_discover_ado_git_subprocess_invoked_exactly_once(
        self,
        mock_candidates,
        mock_ado_fetch,
    ):
        """_auto_discover must invoke the git remote subprocess exactly once.

        Before the A1 fix, separate org/host and port callers in _auto_discover
        each ran git remote. This guard asserts one subprocess call and verifies
        that the parsed host and explicit port reach their routing consumers.
        """
        ado_url = "https://ado.example.test:8443/DefaultCollection/project/_git/repo"

        def fake_run(cmd, **kwargs):
            proc = MagicMock()
            proc.returncode = 0
            proc.stdout = ado_url + "\n"
            return proc

        mock_ado_fetch.return_value = PolicyFetchResult(outcome="absent")
        mock_candidates.return_value = ("_apm",)

        with (
            patch("subprocess.run", side_effect=fake_run) as mock_run,
            patch.dict(os.environ, {"ADO_HOST": "ado.example.test"}, clear=False),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            _auto_discover(Path(tmpdir), no_cache=True)

        self.assertEqual(
            mock_run.call_count,
            1,
            f"Expected exactly 1 git subprocess call, got {mock_run.call_count}. "
            "_auto_discover must not invoke git remote multiple times.",
        )
        mock_candidates.assert_called_once_with("ado.example.test")
        self.assertEqual(mock_ado_fetch.call_args.kwargs["port"], 8443)

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_gitlab_host_only_tries_apm_policy(self, mock_extract, mock_gitlab_fetch):
        """GitLab host profile skips the GitHub-family cascade, only tries apm-policy."""
        mock_extract.return_value = ("contoso", "gitlab.com", None)
        mock_gitlab_fetch.return_value = PolicyFetchResult(
            policy=ApmPolicy(), source="org:gitlab.com/contoso/apm-policy", outcome="found"
        )

        with (
            patch.dict(os.environ, {"APM_GITLAB_POLICY_REPO": ""}, clear=False),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            result = _auto_discover(Path(tmpdir), no_cache=True)
            mock_gitlab_fetch.assert_called_once()
            call_kwargs = mock_gitlab_fetch.call_args.kwargs
            self.assertEqual(call_kwargs["repo"], "apm-policy")
            self.assertEqual(call_kwargs["org"], "contoso")
            self.assertTrue(result.found)

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_gitlab_self_managed_preserves_remote_port(self, mock_extract, mock_gitlab_fetch):
        mock_extract.return_value = ("contoso", "gitlab.example.test", 8443)
        mock_gitlab_fetch.return_value = PolicyFetchResult(outcome="absent")

        remote = "https://gitlab.example.test:8443/contoso/repo.git"
        with (
            patch.dict(os.environ, {"GITLAB_HOST": "gitlab.example.test"}, clear=False),
            patch("apm_cli.policy.discovery._git_remote_origin_url", return_value=remote),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            result = _auto_discover(Path(tmpdir), no_cache=True)

        self.assertEqual(mock_gitlab_fetch.call_args.kwargs["port"], 8443)
        # Absent (no policy published) must be a clean no-op, not an error.
        self.assertEqual(result.outcome, "absent")
        self.assertIsNone(result.error)

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_gitlab_absent_is_clean_no_op(self, mock_extract, mock_gitlab_fetch):
        """No apm-policy project on GitLab -> absent, not a fetch-failure warning."""
        mock_extract.return_value = ("contoso", "gitlab.com", None)
        mock_gitlab_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)
            self.assertFalse(result.found)
            self.assertEqual(result.outcome, "absent")
            self.assertIsNone(result.error)

    # --- GitLab namespace ancestry walk (#2753) ---

    def _walk(self, side_effect, namespaces=None, prepare=None, no_cache=True, **kwargs):
        """Run _auto_discover over a nested GitLab ancestry with a fake fetch."""
        levels = namespaces or ["acme/dept-a/team-x", "acme/dept-a", "acme"]
        with (
            patch(
                "apm_cli.policy.discovery._extract_org_host_port_from_git_remote",
                return_value=("acme", "gitlab.com", None),
            ),
            patch("apm_cli.policy._gitlab._gitlab_namespace_descending", return_value=levels),
            patch(
                "apm_cli.policy._gitlab._fetch_from_gitlab_repo", side_effect=side_effect
            ) as fetch,
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            if prepare is not None:
                prepare(Path(tmpdir))
            result = _auto_discover(Path(tmpdir), no_cache=no_cache, **kwargs)
        return result, fetch

    @staticmethod
    def _found(namespace, outcome="found"):
        return PolicyFetchResult(
            policy=ApmPolicy(),
            source=f"org:gitlab.com/{namespace}/apm-policy",
            outcome=outcome,
        )

    def test_gitlab_ancestry_nearest_policy_is_leaf_with_ancestor_parents(self):
        """Every level is probed; the nearest policy is the leaf, ancestors compose."""
        result, fetch = self._walk(
            [self._found("acme/dept-a/team-x"), PolicyFetchResult(outcome="absent"),
             self._found("acme")]
        )  # fmt: skip

        self.assertTrue(result.found)
        self.assertEqual(result.source, "org:gitlab.com/acme/dept-a/team-x/apm-policy")
        self.assertEqual(
            [parent.source for parent in result.ancestry_parents],
            ["org:gitlab.com/acme/apm-policy"],
        )
        self.assertEqual(result.cache_ref, "gitlab.com/acme/dept-a/team-x/apm-policy#ancestry")
        probed = [c.kwargs["org"] for c in fetch.call_args_list]
        self.assertEqual(probed, ["acme/dept-a/team-x", "acme/dept-a", "acme"])

    def test_gitlab_ancestry_company_only_is_leaf_without_parents(self):
        """Absent subgroups leave the top-level policy as the composed leaf."""
        result, fetch = self._walk(
            [PolicyFetchResult(outcome="absent"), PolicyFetchResult(outcome="absent"),
             self._found("acme")]
        )  # fmt: skip

        self.assertTrue(result.found)
        self.assertEqual(result.source, "org:gitlab.com/acme/apm-policy")
        self.assertEqual(result.ancestry_parents, [])
        self.assertEqual(fetch.call_count, 3)

    def test_gitlab_ancestry_all_absent_is_clean_absent(self):
        """No policy at any level -> clean absent, every level probed once."""
        result, fetch = self._walk(lambda **_: PolicyFetchResult(outcome="absent"))

        self.assertEqual(result.outcome, "absent")
        self.assertIsNone(result.error)
        self.assertEqual(fetch.call_count, 3)

    def test_gitlab_ancestry_error_with_discovered_policy_is_incomplete_chain(self):
        """A non-404 failure never yields a weaker partial chain (#2753)."""
        for failing in (0, 1, 2):
            with self.subTest(failing=failing):
                levels = ["acme/dept-a/team-x", "acme/dept-a", "acme"]
                side_effect = [self._found(namespace) for namespace in levels]
                side_effect[failing] = PolicyFetchResult(
                    source=f"org:gitlab.com/{levels[failing]}/apm-policy",
                    error="403: Access denied",
                    outcome="cache_miss_fetch_fail",
                )
                result, fetch = self._walk(side_effect)

                self.assertEqual(result.outcome, "incomplete_chain")
                self.assertIsNone(result.policy)
                self.assertIn(f"{levels[failing]}/apm-policy", result.error)
                self.assertEqual(fetch.call_count, 3)

    def test_gitlab_ancestry_error_without_any_policy_keeps_fetch_failure(self):
        """With nothing discovered, the failure keeps existing fetch-failure routing."""
        failure = PolicyFetchResult(error="Connection error", outcome="cache_miss_fetch_fail")
        result, _fetch = self._walk(
            [PolicyFetchResult(outcome="absent"), failure, PolicyFetchResult(outcome="absent")]
        )

        self.assertIs(result, failure)

    def test_gitlab_ancestry_malformed_ancestor_fails_closed(self):
        """A malformed ancestor policy cannot be dropped from the composition."""
        result, _fetch = self._walk(
            [self._found("acme/dept-a/team-x"), PolicyFetchResult(outcome="absent"),
             PolicyFetchResult(source="org:gitlab.com/acme/apm-policy", error="bad",
                               outcome="malformed")]
        )  # fmt: skip

        self.assertEqual(result.outcome, "incomplete_chain")

    def test_gitlab_ancestry_pin_applies_to_nearest_policy_only(self):
        """policy.hash pins the nearest discovered policy, never its ancestors."""
        _result, fetch = self._walk(
            [PolicyFetchResult(outcome="absent"), self._found("acme/dept-a"), self._found("acme")],
            expected_hash="sha256:" + "a" * 64,
        )

        pins = [c.kwargs["expected_hash"] for c in fetch.call_args_list]
        self.assertEqual(pins, ["sha256:" + "a" * 64, "sha256:" + "a" * 64, None])

    def test_gitlab_ancestry_leaf_hash_mismatch_fails_closed_immediately(self):
        mismatch = PolicyFetchResult(outcome="hash_mismatch", error="pin mismatch")
        result, fetch = self._walk([mismatch, self._found("acme/dept-a")])

        self.assertIs(result, mismatch)
        fetch.assert_called_once()

    def test_gitlab_ancestry_pinned_never_reads_a_namespace_from_the_cache(self):
        """A pinned project resolves every namespace from the source, never the cache."""
        levels = ["acme/dept-a/team-x", "acme/dept-a", "acme"]
        ancestry_ref = "gitlab.com/acme/dept-a/team-x/apm-policy#ancestry"

        def poison(root):
            # Cache entries that say less than the namespaces do.
            refs = [ancestry_ref] + [f"gitlab.com/{level}/apm-policy" for level in levels]
            for ref in refs:
                _write_cache(ref, ApmPolicy(), root)
                self.assertTrue((_get_cache_dir(root) / f"{_cache_key(ref)}.yml").exists())

        result, fetch = self._walk(
            [self._found(level) for level in levels],
            prepare=poison,
            no_cache=False,
            expected_hash="sha256:" + "a" * 64,
        )

        self.assertEqual(result.source, "org:gitlab.com/acme/dept-a/team-x/apm-policy")
        self.assertEqual([c.kwargs["no_cache"] for c in fetch.call_args_list], [True] * 3)

    def test_gitlab_ancestry_empty_child_does_not_shadow_ancestor(self):
        """An empty team policy is the leaf; the company policy still composes."""
        result, _fetch = self._walk(
            [self._found("acme/dept-a/team-x", outcome="empty"),
             PolicyFetchResult(outcome="absent"), self._found("acme")]
        )  # fmt: skip

        self.assertEqual(result.outcome, "empty")
        self.assertEqual(len(result.ancestry_parents), 1)

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    @patch("apm_cli.policy.discovery._extract_org_host_port_from_git_remote")
    def test_gitlab_flat_project_falls_back_to_top_level_org(self, mock_extract, mock_fetch):
        """No derivable namespace -> single top-level org probe (back-compat)."""
        mock_extract.return_value = ("contoso", "gitlab.com", None)
        mock_fetch.return_value = PolicyFetchResult(
            policy=ApmPolicy(), source="org:gitlab.com/contoso/apm-policy", outcome="found"
        )

        with (
            patch("apm_cli.policy._gitlab._gitlab_namespace_descending", return_value=None),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            result = _auto_discover(Path(tmpdir), no_cache=True)

        self.assertTrue(result.found)
        self.assertIsNone(result.ancestry_parents)
        mock_fetch.assert_called_once()
        self.assertEqual(mock_fetch.call_args.kwargs["org"], "contoso")

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    @patch("subprocess.run")
    def test_gitlab_ancestry_wiring_from_real_remote(self, mock_run, mock_gitlab_fetch):
        """A real nested origin URL flows through the actual namespace helper:
        origin is read once and every ancestor level is probed on its host."""
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="https://gitlab.com/acme/dept-a/team-x/my-project.git\n",
        )
        mock_gitlab_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _auto_discover(Path(tmpdir), no_cache=True)

        self.assertEqual(result.outcome, "absent")
        mock_run.assert_called_once()
        probed = [c.kwargs["org"] for c in mock_gitlab_fetch.call_args_list]
        self.assertEqual(probed, ["acme/dept-a/team-x", "acme/dept-a", "acme"])
        self.assertTrue(
            all(c.kwargs["host"] == "gitlab.com" for c in mock_gitlab_fetch.call_args_list)
        )


class TestGitlabPolicyInheritance(unittest.TestCase):
    """GitLab policy parents must remain within the private GitLab adapter."""

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_uses_gitlab_adapter(self, mock_fetch):
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_chain_parent(
                "platform/baseline",
                current_source="org:gitlab.com/contoso/apm-policy",
                leaf_host="gitlab.com",
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(result.outcome, "absent")
        mock_fetch.assert_called_once()
        self.assertEqual(mock_fetch.call_args.kwargs["org"], "platform")
        self.assertEqual(mock_fetch.call_args.kwargs["repo"], "baseline")
        self.assertEqual(mock_fetch.call_args.kwargs["host"], "gitlab.com")

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_preserves_leaf_port(self, mock_fetch):
        """GitLab inheritance keeps the leaf server port in the adapter."""
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with (
            patch.dict(os.environ, {"GITLAB_HOST": "gitlab.example.test"}, clear=False),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            _fetch_chain_parent(
                "platform/baseline",
                current_source="org:gitlab.example.test:8443/contoso/apm-policy",
                leaf_host="gitlab.example.test",
                leaf_port=8443,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(mock_fetch.call_args.kwargs["host"], "gitlab.example.test")
        self.assertEqual(mock_fetch.call_args.kwargs["port"], 8443)

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_accepts_same_host_qualified_reference(self, mock_fetch):
        """A qualified parent on the pinned GitLab host stays adapter-local."""
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            _fetch_chain_parent(
                "gitlab.com/platform/baseline",
                current_source="org:gitlab.com/contoso/apm-policy",
                leaf_host="gitlab.com",
                leaf_port=None,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(mock_fetch.call_args.kwargs["org"], "platform")
        self.assertEqual(mock_fetch.call_args.kwargs["repo"], "baseline")

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_accepts_nested_namespace_reference(self, mock_fetch):
        """An extends: ref into an intermediate subgroup resolves (#2753)."""
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            _fetch_chain_parent(
                "acme/dept-a/apm-policy",
                current_source="org:gitlab.com/acme/dept-a/team-x/apm-policy",
                leaf_host="gitlab.com",
                leaf_port=None,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        # Namespace is everything before the final segment; repo is the last.
        self.assertEqual(mock_fetch.call_args.kwargs["org"], "acme/dept-a")
        self.assertEqual(mock_fetch.call_args.kwargs["repo"], "apm-policy")

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_accepts_host_qualified_nested_namespace(self, mock_fetch):
        """A host-qualified extends: ref into a nested subgroup strips the host."""
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with tempfile.TemporaryDirectory() as tmpdir:
            _fetch_chain_parent(
                "gitlab.com/acme/dept-a/apm-policy",
                current_source="org:gitlab.com/acme/dept-a/team-x/apm-policy",
                leaf_host="gitlab.com",
                leaf_port=None,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(mock_fetch.call_args.kwargs["org"], "acme/dept-a")
        self.assertEqual(mock_fetch.call_args.kwargs["repo"], "apm-policy")

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_accepts_host_qualified_ref_with_matching_port(self, mock_fetch):
        """A host-qualified extends: ref whose ``host:port`` matches the leaf's
        non-null port is stripped and fetched -- the positive side of the
        ``explicit.port == port`` gate (mismatch/malformed are covered
        separately). Pins that a matching self-managed port proceeds."""
        mock_fetch.return_value = PolicyFetchResult(outcome="absent")

        with (
            patch.dict(os.environ, {"GITLAB_HOST": "gitlab.example.test"}, clear=False),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            _fetch_chain_parent(
                "gitlab.example.test:8443/acme/dept-a/apm-policy",
                current_source="org:gitlab.example.test:8443/acme/dept-a/team-x/apm-policy",
                leaf_host="gitlab.example.test",
                leaf_port=8443,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(mock_fetch.call_args.kwargs["org"], "acme/dept-a")
        self.assertEqual(mock_fetch.call_args.kwargs["repo"], "apm-policy")
        self.assertEqual(mock_fetch.call_args.kwargs["port"], 8443)

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_rejects_single_segment_reference(self, mock_fetch):
        """A bare single-segment extends: ref fails closed, never probes."""
        mock_fetch.return_value = PolicyFetchResult(outcome="found", policy=ApmPolicy())

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_chain_parent(
                "apm-policy",
                current_source="org:gitlab.com/acme/apm-policy",
                leaf_host="gitlab.com",
                leaf_port=None,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        self.assertIn("Invalid GitLab policy reference", result.error)
        mock_fetch.assert_not_called()

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_rejects_host_prefix_with_mismatched_port(self, mock_fetch):
        """A host-like prefix that does not match the leaf host+port is rejected,
        never silently folded into the namespace."""
        mock_fetch.return_value = PolicyFetchResult(outcome="found", policy=ApmPolicy())

        with (
            patch.dict(os.environ, {"GITLAB_HOST": "gitlab.example.test"}, clear=False),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            result = _fetch_chain_parent(
                "gitlab.example.test/acme/apm-policy",  # host prefix, but leaf has :8443
                current_source="org:gitlab.example.test:8443/acme/team/apm-policy",
                leaf_host="gitlab.example.test",
                leaf_port=8443,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        self.assertIn("Invalid GitLab policy reference", result.error)
        mock_fetch.assert_not_called()

    @patch("apm_cli.policy._gitlab._fetch_from_gitlab_repo")
    def test_gitlab_parent_rejects_malformed_port_without_crashing(self, mock_fetch):
        """A host-like prefix with a malformed port fails closed, not raises."""
        mock_fetch.return_value = PolicyFetchResult(outcome="found", policy=ApmPolicy())

        with (
            patch.dict(os.environ, {"GITLAB_HOST": "gitlab.example.test"}, clear=False),
            tempfile.TemporaryDirectory() as tmpdir,
        ):
            result = _fetch_chain_parent(
                "gitlab.example.test:not-a-port/acme/apm-policy",
                current_source="org:gitlab.example.test/acme/team/apm-policy",
                leaf_host="gitlab.example.test",
                leaf_port=None,
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        self.assertIn("Invalid GitLab policy reference", result.error)
        mock_fetch.assert_not_called()


class TestFetchFromAdoRepo(unittest.TestCase):
    """Test _fetch_from_ado_repo orchestration around the ADO transport."""

    @patch("apm_cli.policy.discovery.policy_get")
    def test_authenticated_fetch_caches_no_credential(self, mock_get):
        """The policy cache holds the document and its warnings, never the credential."""
        token = "adopat-4c0ffee-secret-needle"
        seen_headers: list[dict] = []

        def _get(url, *, headers=None, ambient_credentials=True):
            seen_headers.append(dict(headers or {}))
            response = MagicMock()
            response.status_code = 200
            response.text = VALID_POLICY_YAML + "enforcment: block\n"
            return response

        mock_get.side_effect = _get
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": token}, clear=False),
        ):
            root = Path(tmpdir)
            result = _fetch_from_ado_repo(
                org="contoso",
                project="apm",
                repo="apm-policy",
                host="dev.azure.com",
                project_root=root,
            )
            cached = b"".join(p.read_bytes() for p in sorted(_get_cache_dir(root).iterdir()))

        self.assertTrue(result.found)
        self.assertIn("Unknown top-level policy key: 'enforcment'", result.warnings)
        # The fetch carried the credential, so the check below is not vacuous.
        authorization = seen_headers[0]["Authorization"]
        encoded = authorization.removeprefix("Basic ")
        self.assertEqual(base64.b64decode(encoded).decode(), f":{token}")
        self.assertIn(b"enforcment", cached)
        for needle in (token, encoded, authorization):
            self.assertNotIn(needle.encode(), cached)

    def test_legacy_coordinate_is_used_only_after_primary_404(self):
        """The migration fallback must be bounded to a primary 404."""
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            host.serve_ado("contoso", "_apm", "_apm", VALID_POLICY_YAML)
            result = _fetch_ado_org_policy(
                org="contoso",
                host="dev.azure.com",
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertTrue(result.found)
        self.assertEqual(result.source, "org:dev.azure.com/contoso/_apm/_apm")
        self.assertEqual(
            host.urls(),
            [
                _ado_items_url("contoso", "apm", "apm-policy"),
                _ado_items_url("contoso", "_apm", "_apm"),
            ],
        )
        self.assertEqual(len(result.warnings), 1)
        self.assertIn("Move it to apm/apm-policy", result.warnings[0])

    def test_legacy_coordinate_is_not_used_after_non_404_failure(self):
        """Auth, network, and malformed failures must never probe legacy policy."""
        primary = _ado_items_url("contoso", "apm", "apm-policy")
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            host.files[primary] = _Response(403)
            result = _fetch_ado_org_policy(
                org="contoso",
                host="dev.azure.com",
                project_root=Path(tmpdir),
                no_cache=True,
            )

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        # The denial ran the whole credential chain, and still never probed legacy.
        self.assertIn("ADO_APM_PAT was rejected (HTTP 403)", result.error)
        self.assertEqual(host.urls(), [primary])

    def test_200_caches_result(self):
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            host.serve_ado("contoso", "apm", "apm-policy", VALID_POLICY_YAML)
            root = Path(tmpdir)
            result = _fetch_from_ado_repo(
                org="contoso",
                project="apm",
                repo="apm-policy",
                host="dev.azure.com",
                project_root=root,
                no_cache=True,
            )
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:dev.azure.com/contoso/apm/apm-policy")
            self.assertFalse(result.cached)

    def test_extending_leaf_waits_for_completed_chain_before_cache(self) -> None:
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            host.serve_ado("contoso", "apm", "apm-policy", "name: child\nextends: parent/.github\n")
            root = Path(tmpdir)
            repo_ref = "dev.azure.com/contoso/apm/apm-policy"
            result = _fetch_from_ado_repo(
                org="contoso",
                project="apm",
                repo="apm-policy",
                host="dev.azure.com",
                project_root=root,
                no_cache=True,
            )
            self.assertIsNotNone(result.policy)
            self.assertEqual(result.policy.extends, "parent/.github")
            self.assertIsNone(_read_cache_entry(repo_ref, root))

    def test_404_no_error(self):
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            result = _fetch_from_ado_repo(
                org="contoso",
                project="apm",
                repo="apm-policy",
                host="dev.azure.com",
                project_root=Path(tmpdir),
                no_cache=True,
            )
            self.assertFalse(result.found)
            self.assertEqual(result.outcome, "absent")
            self.assertIsNone(result.error)
        self.assertEqual(host.urls(), [_ado_items_url("contoso", "apm", "apm-policy")])

    def test_api_error_uses_stale_cache(self):
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            host.files[_ado_items_url("contoso", "apm", "apm-policy")] = (
                requests.exceptions.ConnectionError("refused")
            )
            root = Path(tmpdir)
            repo_ref = "dev.azure.com/contoso/apm/apm-policy"
            _write_cache(repo_ref, _make_test_policy(), root)
            cache_dir = _get_cache_dir(root)
            key = _cache_key(repo_ref)
            meta_file = cache_dir / f"{key}.meta.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["cached_at"] = time.time() - DEFAULT_CACHE_TTL - 100
            meta_file.write_text(json.dumps(meta), encoding="utf-8")

            result = _fetch_from_ado_repo(
                org="contoso",
                project="apm",
                repo="apm-policy",
                host="dev.azure.com",
                project_root=root,
            )
            self.assertTrue(result.found)
            self.assertTrue(result.cached)
            self.assertEqual(result.outcome, "cached_stale")

    def test_invalid_policy_yaml(self):
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            host.serve_ado("contoso", "apm", "apm-policy", "enforcement: bogus\n")
            result = _fetch_from_ado_repo(
                org="contoso",
                project="apm",
                repo="apm-policy",
                host="dev.azure.com",
                project_root=Path(tmpdir),
                no_cache=True,
            )
            self.assertFalse(result.found)
            self.assertIn("Invalid policy", result.error)

    def test_hash_pin_mismatch(self):
        with (
            _PolicyHost() as host,
            tempfile.TemporaryDirectory() as tmpdir,
            patch.dict(os.environ, {"ADO_APM_PAT": "pat"}),
        ):
            host.serve_ado("contoso", "apm", "apm-policy", VALID_POLICY_YAML)
            result = _fetch_from_ado_repo(
                org="contoso",
                project="apm",
                repo="apm-policy",
                host="dev.azure.com",
                project_root=Path(tmpdir),
                no_cache=True,
                expected_hash="sha256:" + ("0" * 64),
            )
            self.assertFalse(result.found)
            self.assertEqual(result.outcome, "hash_mismatch")


class TestFetchFromGitlabRepo(unittest.TestCase):
    """Test _fetch_from_gitlab_repo orchestration around the GitLab transport."""

    @patch("apm_cli.policy._gitlab._fetch_gitlab_contents")
    def test_200_caches_result(self, mock_fetch):
        mock_fetch.return_value = (VALID_POLICY_YAML, None)

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            result = _fetch_from_gitlab_repo(
                org="contoso",
                repo="apm-policy",
                host="gitlab.com",
                project_root=root,
                no_cache=True,
            )
            self.assertTrue(result.found)
            self.assertEqual(result.source, "org:gitlab.com/contoso/apm-policy")
            self.assertFalse(result.cached)

    @patch("apm_cli.policy._gitlab._fetch_gitlab_contents")
    def test_404_no_error(self, mock_fetch):
        mock_fetch.return_value = (None, "gitlab-status:404: Policy file not found")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            result = _fetch_from_gitlab_repo(
                org="contoso",
                repo="apm-policy",
                host="gitlab.com",
                project_root=root,
                no_cache=True,
            )
            self.assertFalse(result.found)
            self.assertEqual(result.outcome, "absent")
            self.assertIsNone(result.error)
            self.assertFalse((root / ".apm").exists())

    @patch("apm_cli.policy._gitlab._gitlab_project_state_via_git", return_value=None)
    @patch("apm_cli.policy._gitlab._fetch_gitlab_contents")
    def test_ambiguous_410_fails_closed_when_project_state_is_unavailable(
        self, mock_fetch, mock_project_state
    ):
        """A 410 never turns into absence when Git cannot prove reachability."""
        mock_fetch.return_value = (None, "gitlab-status:410: Policy file not found")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            result = _fetch_from_gitlab_repo(
                org="contoso",
                repo="apm-policy",
                host="gitlab.example.test",
                project_root=root,
                no_cache=True,
            )
            self.assertFalse(result.found)
            self.assertEqual(result.outcome, "cache_miss_fetch_fail")
            self.assertIsNotNone(result.error)
            self.assertFalse((root / ".apm").exists())
        mock_project_state.assert_called_once()

    @patch("apm_cli.policy._gitlab._gitlab_project_state_via_git", return_value=True)
    @patch("apm_cli.policy._gitlab._fetch_gitlab_contents")
    def test_api_disabled_410_fails_closed(self, mock_fetch, mock_project_state):
        """A reachable project with a 410 Files API must not skip policy."""
        mock_fetch.return_value = (None, "gitlab-status:410: Policy file not found")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            result = _fetch_from_gitlab_repo(
                org="contoso",
                repo="apm-policy",
                host="gitlab.example.test",
                project_root=root,
                no_cache=True,
            )

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        self.assertIsNotNone(result.error)
        self.assertFalse((root / ".apm").exists())
        mock_project_state.assert_called_once()

    @pytest.mark.windows_compat
    @patch("subprocess.run")
    @patch("apm_cli.core.auth.AuthResolver")
    def test_git_reachability_probe_uses_bounded_auth_resolver_credentials(
        self, mock_resolver_cls, mock_run
    ):
        resolver = mock_resolver_cls.return_value
        result = MagicMock(returncode=0, stderr="")
        mock_run.return_value = result

        def try_with_fallback(host, operation, **kwargs):
            return operation(
                "glpat_secret",
                {
                    "GIT_CONFIG_COUNT": "1",
                    "GIT_CONFIG_KEY_0": "http.extraheader",
                    "GIT_CONFIG_VALUE_0": "Authorization: Basic c2FmZQ==",
                    "GIT_TOKEN": "glpat_secret",
                },
            )

        resolver.try_with_fallback.side_effect = try_with_fallback

        state = _gitlab_project_state_via_git(
            org="contoso",
            repo="apm-policy",
            host="gitlab.example.test",
            port=8443,
        )

        self.assertTrue(state)
        mock_run.assert_called_once()
        command = mock_run.call_args.args[0]
        self.assertEqual(command[0], get_git_executable())
        self.assertEqual(
            command[1:],
            [
                "ls-remote",
                "--exit-code",
                "https://gitlab.example.test:8443/contoso/apm-policy.git",
                "HEAD",
            ],
        )
        run_kwargs = mock_run.call_args.kwargs
        self.assertEqual(run_kwargs["timeout"], 10)
        self.assertEqual(run_kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertNotIn("GIT_TOKEN", run_kwargs["env"])
        header_values = [
            value for key, value in run_kwargs["env"].items() if key.startswith("GIT_CONFIG_VALUE_")
        ]
        self.assertTrue(any(value.startswith("Authorization: Basic ") for value in header_values))
        resolver.try_with_fallback.assert_called_once_with(
            "gitlab.example.test",
            ANY,
            org="contoso",
            port=8443,
            path="contoso/apm-policy",
            host_type="gitlab",
            unauth_first=False,
        )

    @patch("subprocess.run")
    @patch("apm_cli.core.auth.AuthResolver")
    def test_git_reachability_probe_fails_closed_for_concealed_project(
        self, mock_resolver_cls, mock_run
    ):
        resolver = mock_resolver_cls.return_value
        mock_run.return_value = MagicMock(returncode=128, stderr="remote: Project not found")
        resolver.try_with_fallback.side_effect = lambda host, operation, **kwargs: operation(
            "glpat_secret", {}
        )

        state = _gitlab_project_state_via_git(
            org="contoso",
            repo="apm-policy",
            host="gitlab.example.test",
            port=None,
        )

        self.assertIsNone(state)

    @patch("apm_cli.policy._gitlab._fetch_gitlab_contents")
    def test_auth_failure_fails_closed(self, mock_fetch):
        mock_fetch.return_value = (None, "401: unauthorized")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            result = _fetch_from_gitlab_repo(
                org="contoso",
                repo="apm-policy",
                host="gitlab.com",
                project_root=root,
                no_cache=True,
            )

        self.assertEqual(result.outcome, "cache_miss_fetch_fail")
        self.assertIsNotNone(result.error)
        self.assertFalse((root / ".apm").exists())

    @patch("apm_cli.policy._gitlab._fetch_gitlab_contents")
    def test_api_error_uses_stale_cache(self, mock_fetch):
        mock_fetch.return_value = (None, "Connection error fetching policy")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            repo_ref = "gitlab.com/contoso/apm-policy"
            _write_cache(repo_ref, _make_test_policy(), root)
            cache_dir = _get_cache_dir(root)
            key = _cache_key(repo_ref)
            meta_file = cache_dir / f"{key}.meta.json"
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["cached_at"] = time.time() - DEFAULT_CACHE_TTL - 100
            meta_file.write_text(json.dumps(meta), encoding="utf-8")

            result = _fetch_from_gitlab_repo(
                org="contoso",
                repo="apm-policy",
                host="gitlab.com",
                project_root=root,
            )
            self.assertTrue(result.found)
            self.assertTrue(result.cached)
            self.assertEqual(result.outcome, "cached_stale")

    @patch("apm_cli.policy._gitlab._fetch_gitlab_contents")
    def test_invalid_policy_yaml(self, mock_fetch):
        mock_fetch.return_value = ("enforcement: bogus\n", None)

        with tempfile.TemporaryDirectory() as tmpdir:
            result = _fetch_from_gitlab_repo(
                org="contoso",
                repo="apm-policy",
                host="gitlab.com",
                project_root=Path(tmpdir),
                no_cache=True,
            )
            self.assertFalse(result.found)
            self.assertIn("Invalid policy", result.error)


if __name__ == "__main__":
    unittest.main()


def test_discovery_emits_no_user_facing_log_output():
    """#3754 guard: discovery returns diagnostics as data; CommandLogger renders them.

    A ``logger.warning``/``error`` here bypasses the verbose gating of the
    output owner and prints on every install via the root logging handler.
    """
    import ast

    from apm_cli.policy import discovery

    tree = ast.parse(Path(discovery.__file__).read_text(encoding="utf-8"))
    offenders = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"warning", "error", "critical", "info"}
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "logger"
    ]
    assert offenders == [], f"user-facing logger calls in policy/discovery.py: {offenders}"
