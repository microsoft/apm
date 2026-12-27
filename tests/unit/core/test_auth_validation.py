"""Unit tests for apm_cli.core.auth.

Focuses on:
- HostInfo.display_name with various ports
- AuthContext construction
- detect_token_type / gitlab_rest_headers
- resolve() caching and port discrimination
- resolve_for_dep()
- try_with_fallback() all branches (unauth_first, no-token, ghe_cloud, ado bearer, credential fallback)
- build_error_context() non-ADO paths (gitlab, generic, ghe_cloud, github, ghes, port hint)
- _resolve_token() all host-class branches
- _purpose_for_host / _identify_env_source
- _build_git_env no-token path
- emit_stale_pat_diagnostic with logger wired
- _diagnostics_or_none
- notify_auth_source various paths
- _org_to_env_suffix
- set_logger
"""

from __future__ import annotations

import os
import subprocess
from threading import Thread
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core import azure_cli as _azure_cli_mod
from apm_cli.core.auth import (
    AdoAuthChainExhaustedError,
    AuthContext,
    AuthResolver,
    HostInfo,
    _org_to_env_suffix,
)
from apm_cli.core.token_manager import GitHelperCredential, GitHubTokenManager
from apm_cli.models.dependency.host_virtual import UnsupportedHostQualifiedVirtualPackageError
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.utils.git_env import non_answering_askpass

pytestmark = pytest.mark.unit

# ---------------------------------------------------------------------------
# Autouse fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_bearer_singleton():
    _azure_cli_mod._provider_singleton = None
    yield
    _azure_cli_mod._provider_singleton = None


@pytest.fixture(autouse=True)
def _disable_gh_cli():
    with patch.object(GitHubTokenManager, "resolve_credential_from_gh_cli", return_value=None):
        yield


@pytest.fixture(autouse=True)
def _disable_git_credential():
    with patch.object(GitHubTokenManager, "resolve_credential_from_git", return_value=None):
        yield


# ---------------------------------------------------------------------------
# HostInfo.display_name
# ---------------------------------------------------------------------------


class TestHostInfoDisplayName:
    @pytest.mark.parametrize(
        ("host", "kind", "port", "expected"),
        [
            ("example.com", "generic", None, "example.com"),
            ("github.com", "github", None, "github.com"),
            ("bb.corp.com", "generic", 7990, "bb.corp.com:7990"),
            ("git.corp.com", "generic", 7999, "git.corp.com:7999"),
            ("bitbucket.corp.com", "generic", 7999, "bitbucket.corp.com:7999"),
            ("github.com", "github", 443, "github.com"),
            ("github.com", "github", 80, "github.com"),
            ("github.com", "github", 22, "github.com"),
            ("gitlab.com", "generic", 22, "gitlab.com"),
            ("internal.git", "generic", 80, "internal.git"),
        ],
        ids=[
            "no-port-generic",
            "no-port-github",
            "port-7990",
            "port-7999",
            "port-7999-bitbucket",
            "port-443-suppressed",
            "port-80-suppressed",
            "port-22-suppressed",
            "port-22-suppressed-generic",
            "port-80-suppressed-generic",
        ],
    )
    def test_display_name(self, host, kind, port, expected) -> None:
        hi = HostInfo(host=host, kind=kind, has_public_repos=True, api_base="x", port=port)
        assert hi.display_name == expected


# ---------------------------------------------------------------------------
# AuthContext construction
# ---------------------------------------------------------------------------


class TestAuthContextConstruction:
    def test_fields_accessible(self) -> None:
        hi = HostInfo(
            host="github.com",
            kind="github",
            has_public_repos=True,
            api_base="https://api.github.com",
        )
        ctx = AuthContext(
            token="ghp_test",
            source="GITHUB_TOKEN",
            token_type="classic",
            host_info=hi,
            git_env={"GIT_TOKEN": "ghp_test"},
        )
        assert ctx.token == "ghp_test"
        assert ctx.source == "GITHUB_TOKEN"
        assert ctx.token_type == "classic"
        assert ctx.host_info is hi
        assert ctx.auth_scheme == "basic"

    def test_repr_hides_token(self) -> None:
        hi = HostInfo(host="github.com", kind="github", has_public_repos=True, api_base="x")
        ctx = AuthContext(
            token="super_secret_token", source="env", token_type="classic", host_info=hi, git_env={}
        )
        assert "super_secret_token" not in repr(ctx)


# ---------------------------------------------------------------------------
# detect_token_type
# ---------------------------------------------------------------------------


class TestDetectTokenType:
    @pytest.mark.parametrize(
        "token,expected",
        [
            ("github_pat_abc", "fine-grained"),
            ("ghp_classicpat", "classic"),
            ("ghu_oauthuser", "oauth"),
            ("gho_oauthapp", "oauth"),
            ("ghs_appinstall", "github-app"),
            ("ghr_refreshtoken", "github-app"),
            ("some_random_token", "unknown"),
            ("", "unknown"),
            ("github_pat_abc123", "fine-grained"),
            ("ghp_abc123", "classic"),
            ("ghu_abc123", "oauth"),
            ("gho_abc123", "oauth"),
            ("ghs_abc123", "github-app"),
            ("ghr_abc123", "github-app"),
            ("some-random-token", "unknown"),
            ("anunknown_token", "unknown"),
            ("Bearer eyJxxx", "unknown"),
        ],
    )
    def test_token_prefixes(self, token: str, expected: str) -> None:
        assert AuthResolver.detect_token_type(token) == expected


# ---------------------------------------------------------------------------
# gitlab_rest_headers
# ---------------------------------------------------------------------------


class TestGitlabRestHeaders:
    @pytest.mark.parametrize(
        ("token", "oauth_bearer", "expected"),
        [
            (None, False, {}),
            ("", False, {}),
            ("mytoken", False, {"PRIVATE-TOKEN": "mytoken"}),
            ("glpat-secret", False, {"PRIVATE-TOKEN": "glpat-secret"}),
            ("mytoken", True, {"Authorization": "Bearer mytoken"}),
            ("oauth-access-token", True, {"Authorization": "Bearer oauth-access-token"}),
        ],
        ids=["none", "empty", "pat", "glpat", "oauth-bearer", "oauth-access-token"],
    )
    def test_headers(self, token, oauth_bearer, expected) -> None:
        if oauth_bearer:
            assert AuthResolver.gitlab_rest_headers(token, oauth_bearer=True) == expected
        else:
            assert AuthResolver.gitlab_rest_headers(token) == expected


@pytest.mark.parametrize(
    ("builder", "token", "expected"),
    [
        (AuthResolver.github_rest_headers, None, {}),
        (AuthResolver.github_rest_headers, "", {}),
        (AuthResolver.github_rest_headers, "tok", {"Authorization": "token tok"}),
        (AuthResolver.bearer_headers, None, {}),
        (AuthResolver.bearer_headers, "", {}),
        (AuthResolver.bearer_headers, "tok", {"Authorization": "Bearer tok"}),
    ],
)
def test_rest_credential_header_builders(builder, token, expected) -> None:
    assert builder(token) == expected


# ---------------------------------------------------------------------------
# _org_to_env_suffix
# ---------------------------------------------------------------------------


class TestOrgToEnvSuffix:
    @pytest.mark.parametrize(
        ("org", "expected"),
        [("myorg", "MYORG"), ("my-org", "MY_ORG"), ("AcmeCorp", "ACMECORP"), ("a-b-c", "A_B_C")],
        ids=["simple", "hyphen", "mixed-case", "multiple-hyphens"],
    )
    def test_suffix(self, org, expected) -> None:
        assert _org_to_env_suffix(org) == expected


# ---------------------------------------------------------------------------
# set_logger
# ---------------------------------------------------------------------------


class TestSetLogger:
    def test_set_logger_idempotent(self) -> None:
        resolver = AuthResolver()
        logger = MagicMock()
        resolver.set_logger(logger)
        assert resolver._logger is logger
        resolver.set_logger(logger)
        assert resolver._logger is logger

    def test_set_logger_overwrites(self) -> None:
        resolver = AuthResolver()
        l1 = MagicMock()
        l2 = MagicMock()
        resolver.set_logger(l1)
        resolver.set_logger(l2)
        assert resolver._logger is l2


# ---------------------------------------------------------------------------
# resolve() — caching and port discrimination
# ---------------------------------------------------------------------------


class TestResolveCache:
    def test_cache_hit_returns_same_object(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            ctx1 = resolver.resolve("github.com")
            ctx2 = resolver.resolve("github.com")
            assert ctx1 is ctx2

    def test_same_host_different_ports_are_different_keys(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            ctx_a = resolver.resolve("git.corp.com", port=7990)
            ctx_b = resolver.resolve("git.corp.com", port=7999)
            assert ctx_a is not ctx_b

    def test_same_host_different_orgs_are_different_keys(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            ctx_a = resolver.resolve("github.com", org="acme")
            ctx_b = resolver.resolve("github.com", org="betacorp")
            assert ctx_a is not ctx_b

    def test_case_insensitive_host(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            ctx_a = resolver.resolve("GitHub.com")
            ctx_b = resolver.resolve("github.com")
            assert ctx_a is ctx_b


# ---------------------------------------------------------------------------
# resolve_for_dep()
# ---------------------------------------------------------------------------


class TestResolveForDep:
    def _make_dep_ref(self, host: str, repo_url: str | None = None, port: int | None = None):
        dep = MagicMock()
        dep.host = host
        dep.repo_url = repo_url
        dep.port = port
        dep.host_type = None
        return dep

    def test_resolve_for_dep_uses_host(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            dep = self._make_dep_ref("github.com", "myorg/myrepo")
            ctx = resolver.resolve_for_dep(dep)
            assert ctx.host_info.kind == "github"

    def test_resolve_for_dep_extracts_org_from_repo_url(self) -> None:
        with patch.dict(os.environ, {"GITHUB_APM_PAT_MYORG": "ghp_perorg"}, clear=True):
            resolver = AuthResolver()
            dep = self._make_dep_ref("github.com", "myorg/myrepo")
            ctx = resolver.resolve_for_dep(dep)
            assert ctx.token == "ghp_perorg"
            assert ctx.source == "GITHUB_APM_PAT_MYORG"

    def test_resolve_for_dep_no_repo_url_no_org(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            dep = self._make_dep_ref("github.com", None)
            ctx = resolver.resolve_for_dep(dep)
            assert ctx.host_info.kind == "github"
            assert ctx.token is None

    def test_resolve_for_dep_threads_port(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            dep = self._make_dep_ref("git.corp.com", None, port=7990)
            ctx = resolver.resolve_for_dep(dep)
            assert ctx.host_info.port == 7990

    def test_resolve_for_dep_threads_host_type(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            dep = self._make_dep_ref("code.acme.com", "group/repo")
            dep.host_type = "gitlab"
            ctx = resolver.resolve_for_dep(dep)
            assert ctx.host_info.kind == "gitlab"
            assert ctx.host_info.api_base == "https://code.acme.com/api/v4"

    @pytest.mark.parametrize(
        ("reference", "env", "expected_source"),
        [
            (
                "github.com/acme/repo",
                {"GITHUB_APM_PAT_ACME": "ghp_org", "GITHUB_APM_PAT": "ghp_global"},
                "GITHUB_APM_PAT_ACME",
            ),
            (
                "github.corp.example.com/acme/repo",
                {"GITHUB_HOST": "github.corp.example.com", "GITHUB_APM_PAT_ACME": "ghp_ghes"},
                "GITHUB_APM_PAT_ACME",
            ),
            (
                "dev.azure.com/acme/project/repo",
                {"ADO_APM_PAT": "ado_pat"},
                "ADO_APM_PAT",
            ),
            (
                "dev.azure.com/acme/My%20Project/_git/repo",
                {"ADO_APM_PAT": "ado_pat"},
                "ADO_APM_PAT",
            ),
            (
                "acme.visualstudio.com/project/_git/repo",
                {"ADO_APM_PAT": "ado_pat"},
                "ADO_APM_PAT",
            ),
            (
                "gitlab.corp.example.com/group/subgroup/repo",
                {
                    "GITLAB_HOST": "gitlab.corp.example.com",
                    "GITLAB_APM_PAT": "glpat_token",
                    "GITHUB_APM_PAT_GROUP": "ghp_wrong",
                    "GITHUB_APM_PAT": "ghp_wrong_global",
                },
                "GITLAB_APM_PAT",
            ),
            (
                "bitbucket.org/team/repo",
                {},
                "git-credential-fill",
            ),
        ],
    )
    def test_resolve_for_dep_preserves_credential_source_by_host_shape(
        self,
        reference: str,
        env: dict[str, str],
        expected_source: str,
    ) -> None:
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_credential_from_git",
                return_value="helper-token",
            ),
        ):
            resolver = AuthResolver()
            dep = DependencyReference.parse(reference)
            ctx = resolver.resolve_for_dep(dep)

        assert ctx.source == expected_source

    def test_unknown_platform_package_host_resolves_no_credential_source(self) -> None:
        reference = "github.corp.example.com/acme/internal-skills/.agents/skills/jdk-installer"
        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT": "ghp_must_not_use"}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_credential_from_git",
                return_value="helper-token",
            ) as fill,
        ):
            with pytest.raises(UnsupportedHostQualifiedVirtualPackageError) as exc:
                DependencyReference.parse(reference)

        assert exc.value.host == "github.corp.example.com"
        fill.assert_not_called()

    def test_nested_host_in_virtual_path_does_not_reroute_credentials(self) -> None:
        with (
            patch.dict(os.environ, {"GITHUB_APM_PAT_USER": "ghp_must_not_use"}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_credential_from_git",
                return_value="helper-token",
            ) as fill,
        ):
            with pytest.raises(ValueError):
                DependencyReference.parse("evil.com/github.com/user/repo/prompts/file.prompt.md")

        fill.assert_not_called()


# ---------------------------------------------------------------------------
# _purpose_for_host / _identify_env_source
# ---------------------------------------------------------------------------


class TestPurposeForHost:
    def test_ado_host(self) -> None:
        hi = HostInfo(host="dev.azure.com", kind="ado", has_public_repos=True, api_base="x")
        assert AuthResolver._purpose_for_host(hi) == "ado_modules"

    def test_gitlab_host(self) -> None:
        hi = HostInfo(host="gitlab.com", kind="gitlab", has_public_repos=True, api_base="x")
        assert AuthResolver._purpose_for_host(hi) == "gitlab_modules"

    def test_generic_host(self) -> None:
        hi = HostInfo(host="bb.corp.com", kind="generic", has_public_repos=True, api_base="x")
        assert AuthResolver._purpose_for_host(hi) == "generic_modules"

    def test_github_host(self) -> None:
        hi = HostInfo(host="github.com", kind="github", has_public_repos=True, api_base="x")
        assert AuthResolver._purpose_for_host(hi) == "modules"


class TestIdentifyEnvSource:
    def test_returns_var_name_when_set(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "tok"}, clear=True):
            resolver = AuthResolver()
            source = resolver._identify_env_source("modules")
            assert source == "GITHUB_TOKEN"

    def test_returns_env_when_none_set(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            source = resolver._identify_env_source("modules")
            assert source == "env"


# ---------------------------------------------------------------------------
# _build_git_env — no-token path
# ---------------------------------------------------------------------------


class TestBuildGitEnvNoToken:
    def test_no_token_still_sets_terminal_prompt_off(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            env = AuthResolver._build_git_env(None, scheme="basic", host_kind="github")
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert env["GIT_ASKPASS"] == non_answering_askpass()
        assert "GIT_TOKEN" not in env

    def test_github_bearer_token_uses_header_transport(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            env = AuthResolver._build_git_env("mytoken", scheme="bearer", host_kind="github")
        assert "GIT_TOKEN" not in env
        assert any(
            value.startswith("Authorization: ")
            for key, value in env.items()
            if key.startswith("GIT_CONFIG_VALUE_")
        )


# ---------------------------------------------------------------------------
# _diagnostics_or_none
# ---------------------------------------------------------------------------


class TestDiagnosticsOrNone:
    def test_no_logger_returns_none(self) -> None:
        resolver = AuthResolver()
        assert resolver._diagnostics_or_none() is None

    def test_logger_without_diagnostics_attr_returns_none(self) -> None:
        resolver = AuthResolver()
        logger = MagicMock(spec=[])  # no 'diagnostics' attribute
        resolver.set_logger(logger)
        assert resolver._diagnostics_or_none() is None

    def test_logger_with_diagnostics_returns_it(self) -> None:
        resolver = AuthResolver()
        diag = MagicMock()
        logger = MagicMock()
        logger.diagnostics = diag
        resolver.set_logger(logger)
        assert resolver._diagnostics_or_none() is diag


# ---------------------------------------------------------------------------
# emit_stale_pat_diagnostic — with logger wired
# ---------------------------------------------------------------------------


class TestEmitStalePATDiagnosticWithLogger:
    def test_emits_via_diagnostics_when_logger_wired(self) -> None:
        resolver = AuthResolver()
        diag = MagicMock()
        logger = MagicMock()
        logger.diagnostics = diag
        resolver.set_logger(logger)

        resolver.emit_stale_pat_diagnostic("dev.azure.com")

        diag.warn.assert_called_once()
        args, _ = diag.warn.call_args
        assert "ADO_APM_PAT" in args[0]

    def test_emits_only_once_per_host_with_logger(self) -> None:
        resolver = AuthResolver()
        diag = MagicMock()
        logger = MagicMock()
        logger.diagnostics = diag
        resolver.set_logger(logger)

        resolver.emit_stale_pat_diagnostic("dev.azure.com")
        resolver.emit_stale_pat_diagnostic("dev.azure.com")

        diag.warn.assert_called_once()

    def test_private_alias_works(self) -> None:
        resolver = AuthResolver()
        diag = MagicMock()
        logger = MagicMock()
        logger.diagnostics = diag
        resolver.set_logger(logger)

        resolver._emit_stale_pat_diagnostic("contoso.visualstudio.com")

        diag.warn.assert_called_once()


# ---------------------------------------------------------------------------
# notify_auth_source
# ---------------------------------------------------------------------------


class TestNotifyAuthSource:
    def test_empty_host_is_noop(self, capsys: pytest.CaptureFixture[str]) -> None:
        resolver = AuthResolver()
        # A real source, so only the empty host can keep the line from being written.
        resolver.notify_auth_source("", MagicMock(source="env", auth_scheme=None))
        assert capsys.readouterr().err == ""
        assert resolver._verbose_auth_logged_hosts == set()

    def test_source_none_is_noop(self, capsys: pytest.CaptureFixture[str]) -> None:
        resolver = AuthResolver()
        ctx = MagicMock()
        ctx.source = "none"
        resolver.notify_auth_source("github.com", ctx)
        # Does not write to stderr (the fallback when no logger is wired)...
        assert capsys.readouterr().err == ""
        # ...or to a verbose logger, on another host so dedup does not hide it.
        resolver.set_logger(MagicMock(verbose=True))
        with patch("apm_cli.utils.console._rich_echo") as echo:
            resolver.notify_auth_source("gitlab.com", ctx)
        echo.assert_not_called()

    def test_dedup_same_host(self) -> None:
        resolver = AuthResolver()
        ctx = MagicMock()
        ctx.source = "GITHUB_TOKEN"
        ctx.auth_scheme = "basic"

        import sys
        from io import StringIO

        captured = StringIO()
        with patch.object(sys, "stderr", captured):
            resolver.notify_auth_source("github.com", ctx)
            resolver.notify_auth_source("github.com", ctx)

        output = captured.getvalue()
        # Should only appear once even if called twice
        assert output.count("github.com") == 1

    def test_bearer_scheme_emits_bearer_message(self) -> None:
        resolver = AuthResolver()
        ctx = MagicMock()
        ctx.source = "az-bearer"
        ctx.auth_scheme = "bearer"

        import sys
        from io import StringIO

        captured = StringIO()
        with patch.object(sys, "stderr", captured):
            resolver.notify_auth_source("dev.azure.com", ctx)

        assert "bearer" in captured.getvalue().lower()

    def test_with_verbose_logger_routes_via_rich_echo(self) -> None:
        resolver = AuthResolver()
        logger = MagicMock()
        logger.verbose = True
        resolver.set_logger(logger)

        ctx = MagicMock()
        ctx.source = "GITHUB_TOKEN"
        ctx.auth_scheme = "basic"

        with patch("apm_cli.utils.console._rich_echo") as mock_echo:
            resolver.notify_auth_source("github.com", ctx)

        mock_echo.assert_called_once()

    def test_ctx_none_is_noop(self) -> None:
        resolver = AuthResolver()
        # ctx=None → source check does getattr(None, "source", "none") == "none" → return
        resolver.notify_auth_source("github.com", None)

    def test_empty_host_with_verbose_logger_emits_nothing(self) -> None:
        resolver = AuthResolver()
        resolver.set_logger(MagicMock(verbose=True))
        ctx = MagicMock(source="env", auth_scheme=None)
        with patch("apm_cli.utils.console._rich_echo") as echo:
            resolver.notify_auth_source("", ctx)
        echo.assert_not_called()
        # No exception expected


# ---------------------------------------------------------------------------
# try_with_fallback — unauth_first path
# ---------------------------------------------------------------------------


class TestTryWithFallbackUnauthFirst:
    def test_unauth_first_succeeds_on_first_try(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            op = MagicMock(return_value="unauth_result")
            result = resolver.try_with_fallback("github.com", op, unauth_first=True)
            assert result == "unauth_result"
            # called once with (None, env)
            op.assert_called_once()
            token_arg = op.call_args[0][0]
            assert token_arg is None

    def test_unauth_first_fallback_to_token_when_unauth_fails(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_tok"}, clear=True):
            resolver = AuthResolver()
            call_count = [0]

            def _op(token, env):
                call_count[0] += 1
                if token is None:
                    # Only an authentication challenge escalates (#5672, AUTH G2).
                    raise RuntimeError("HTTP 401 Unauthorized")
                return "auth_result"

            result = resolver.try_with_fallback("github.com", _op, unauth_first=True)
            assert result == "auth_result"
            assert call_count[0] == 2

    def test_unauth_first_no_token_re_raises(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()

            def _op(token, env):
                raise RuntimeError("always fail")

            with pytest.raises(RuntimeError, match="always fail"):
                resolver.try_with_fallback("github.com", _op, unauth_first=True)

    def test_no_token_calls_operation_unauthenticated(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            op = MagicMock(return_value="anon_result")
            result = resolver.try_with_fallback("github.com", op)
            assert result == "anon_result"


# ---------------------------------------------------------------------------
# try_with_fallback — auth_first with public repo fallback
# ---------------------------------------------------------------------------


class TestTryWithFallbackAuthFirst:
    def test_auth_fails_then_unauthenticated_succeeds(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_tok"}, clear=True):
            resolver = AuthResolver()
            call_count = [0]

            def _op(token, env):
                call_count[0] += 1
                if token:
                    raise RuntimeError("auth_fail")
                return "unauth_success"

            result = resolver.try_with_fallback("github.com", _op)
            assert result == "unauth_success"
            assert call_count[0] == 2

    def test_verbose_callback_is_invoked(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_tok"}, clear=True):
            resolver = AuthResolver()
            messages: list[str] = []
            result = resolver.try_with_fallback(
                "github.com",
                lambda token, env: "ok",
                verbose_callback=messages.append,
            )
            assert result == "ok"
            assert len(messages) >= 1  # at least one log message


# ---------------------------------------------------------------------------
# try_with_fallback — ghe_cloud (auth-only)
# ---------------------------------------------------------------------------


class TestTryWithFallbackGheCloud:
    def test_ghe_cloud_auth_only_success(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_ghe"}, clear=True):
            resolver = AuthResolver()
            op = MagicMock(return_value="ghe_result")
            result = resolver.try_with_fallback("contoso.ghe.com", op)
            assert result == "ghe_result"


# ---------------------------------------------------------------------------
# try_with_fallback — credential fallback (non-ADO, non-secondary source)
# ---------------------------------------------------------------------------


class TestTryWithFallbackCredentialChain:
    def test_credential_fill_fallback_skipped_for_secondary_source(self) -> None:
        """If the source is already 'gh-auth-token', credential fallback should re-raise."""
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            # Force gh-auth-token as source by pre-resolving via gh cli
            with patch.object(
                GitHubTokenManager, "resolve_credential_from_gh_cli", return_value="ghp_gh_cli"
            ):
                resolver.resolve("github.com")

            resolver._cache.clear()

            # Now simulate the operation failing; the fallback should NOT retry because
            # auth source was gh-auth-token
            with patch.object(
                GitHubTokenManager, "resolve_credential_from_gh_cli", return_value="ghp_gh_cli"
            ):

                def _op(token, env):
                    raise RuntimeError("fail")

                with pytest.raises(RuntimeError, match="fail"):
                    resolver.try_with_fallback("github.com", _op)

    def test_ado_rejected_bearer_falls_back_to_repository_credential(self) -> None:
        provider = MagicMock()
        provider.is_available.return_value = True
        provider.get_bearer_token.return_value = "eyJ" + "x" * 120
        attempts: list[tuple[str | None, dict[str, str]]] = []

        def _op(token, env):
            attempts.append((token, env))
            if token == "gcm-token":
                return "ok"
            raise RuntimeError("401 Unauthorized")

        with (
            patch.dict(os.environ, {}, clear=True),
            patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=provider),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=_helper_credential("gcm-token"),
            ) as credential_fill,
        ):
            resolver = AuthResolver()
            result = resolver.try_with_fallback(
                "dev.azure.com",
                _op,
                org="contoso",
                path="contoso/platform/tools",
            )

        assert result == "ok"
        assert [token for token, _env in attempts] == [
            provider.get_bearer_token.return_value,
            "gcm-token",
        ]
        credential_fill.assert_called_once_with(
            "dev.azure.com",
            port=None,
            path="contoso/platform/_git/tools",
        )
        gcm_env = attempts[-1][1]
        count = int(gcm_env.get("GIT_CONFIG_COUNT", "0"))
        pairs = [
            (gcm_env[f"GIT_CONFIG_KEY_{i}"], gcm_env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(count)
        ]
        assert any(
            key == "http.extraheader" and value.startswith("Authorization: Basic ")
            for key, value in pairs
        )

    def test_ado_wrapped_git_stderr_falls_back_to_repository_credential(self) -> None:
        inner = subprocess.CalledProcessError(
            128,
            ["git", "clone"],
            stderr=b"fatal: unable to access: The requested URL returned error: 401",
        )
        wrapped = RuntimeError("git clone failed")
        wrapped.__cause__ = inner
        attempts: list[str | None] = []

        def _op(token, _env):
            attempts.append(token)
            if token == "gcm-token":
                return "ok"
            raise wrapped

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=_helper_credential("gcm-token"),
            ) as credential_fill,
        ):
            resolver = AuthResolver()
            result = resolver.try_with_fallback("dev.azure.com", _op, path="org/proj/_git/repo")

        assert result == "ok"
        assert attempts[-1] == "gcm-token"
        credential_fill.assert_called_once()

    def test_ado_tf401_does_not_probe_credential_helper(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=_helper_credential("gcm-token"),
            ) as credential_fill,
        ):
            resolver = AuthResolver()

            def _op(_token, _env):
                raise RuntimeError("TF401019: The Git repository does not exist")

            with pytest.raises(RuntimeError, match="TF401019"):
                resolver.try_with_fallback("dev.azure.com", _op)

        credential_fill.assert_not_called()

    def test_ado_empty_fill_logs_and_wraps_terminal_error(self) -> None:
        logs: list[str] = []

        def _op(_token, _env):
            raise RuntimeError("401 Unauthorized")

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=None,
            ),
        ):
            resolver = AuthResolver()
            with pytest.raises(AdoAuthChainExhaustedError, match="git credential fill"):
                resolver.try_with_fallback(
                    "dev.azure.com",
                    _op,
                    verbose_callback=logs.append,
                )

        assert any("git credential fill returned no credential" in line for line in logs)

    def test_ado_server_exhausted_omits_az_login(self) -> None:
        def _op(_token, _env):
            raise RuntimeError("401 Unauthorized")

        with (
            patch.dict(os.environ, {"ADO_HOST": "ado.example.com"}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=None,
            ),
        ):
            resolver = AuthResolver()
            with pytest.raises(AdoAuthChainExhaustedError) as raised:
                resolver.try_with_fallback("ado.example.com", _op)

        message = str(raised.value)
        assert "git credential fill" in message
        assert "ADO_APM_PAT" in message
        assert "az login" not in message
        assert "ADO_APM_PAT was" not in message

    def test_ado_services_exhausted_names_only_attempted_steps(self) -> None:
        def _op(_token, _env):
            raise RuntimeError("401 Unauthorized")

        unavailable = MagicMock()
        unavailable.is_available.return_value = False

        with (
            patch.dict(os.environ, {"ADO_APM_PAT": "stale-pat"}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=None,
            ),
            patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=unavailable),
        ):
            resolver = AuthResolver()
            with pytest.raises(AdoAuthChainExhaustedError) as raised:
                resolver.try_with_fallback("dev.azure.com", _op)

        message = str(raised.value)
        steps = [
            message.find("ADO_APM_PAT was rejected"),
            message.find("az CLI bearer was not available"),
            message.find("git credential fill returned no credential"),
        ]
        assert all(position >= 0 for position in steps), message
        assert steps == sorted(steps), message
        assert "az login" in message

    def test_ado_fill_non_auth_failure_is_not_wrapped(self) -> None:
        def _op(token, _env):
            if token == "gcm-token":
                raise RuntimeError("network timeout")
            raise RuntimeError("401 Unauthorized")

        unavailable = MagicMock()
        unavailable.is_available.return_value = False

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=_helper_credential("gcm-token"),
            ),
            patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=unavailable),
        ):
            resolver = AuthResolver()
            with pytest.raises(RuntimeError, match="network timeout") as raised:
                resolver.try_with_fallback("dev.azure.com", _op)
        assert type(raised.value) is RuntimeError
        assert not isinstance(raised.value, AdoAuthChainExhaustedError)

    def test_ado_fill_auth_failure_is_wrapped(self) -> None:
        def _op(_token, _env):
            raise RuntimeError("401 Unauthorized")

        unavailable = MagicMock()
        unavailable.is_available.return_value = False

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=_helper_credential("gcm-token"),
            ),
            patch("apm_cli.core.azure_cli.get_bearer_provider", return_value=unavailable),
        ):
            resolver = AuthResolver()
            with pytest.raises(AdoAuthChainExhaustedError, match="git credential fill"):
                resolver.try_with_fallback("dev.azure.com", _op)

    def test_ado_network_failure_does_not_probe_credential_helper(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                GitHubTokenManager,
                "resolve_git_helper_credential",
                return_value=_helper_credential("gcm-token"),
            ) as credential_fill,
        ):
            resolver = AuthResolver()

            def _op(_token, _env):
                raise RuntimeError("network timeout")

            with pytest.raises(RuntimeError, match="network timeout"):
                resolver.try_with_fallback("dev.azure.com", _op)

        credential_fill.assert_not_called()


# ---------------------------------------------------------------------------
# build_error_context — non-ADO paths
# ---------------------------------------------------------------------------


class TestDescribeCredentialTried:
    """Diagnostics name the credential source tried, never its value (#4174)."""

    def test_names_the_resolved_source_not_the_value(self) -> None:
        with patch.dict(os.environ, {"GITHUB_APM_PAT_ACME": "sentinel-acme-value"}, clear=True):
            resolver = AuthResolver()
            resolver.resolve("acme.ghe.com", org="acme")
            text = resolver.describe_credential_tried("acme.ghe.com", "acme")
        assert text == "credential tried: GITHUB_APM_PAT_ACME"

    def test_never_resolves_to_render(self) -> None:
        # GITHUB_APM_PAT would resolve; an unresolved host still reports no credential.
        with patch.dict(os.environ, {"GITHUB_APM_PAT": "sentinel"}, clear=True):
            text = AuthResolver().describe_credential_tried("github.com", "acme")
        assert text == "no credential sent"

    def test_lists_sources_checked_when_none_held_a_credential(self, tmp_path) -> None:
        # An empty PATH leaves neither gh nor a git credential helper to answer.
        with patch.dict(os.environ, {"PATH": str(tmp_path), "HOME": str(tmp_path)}, clear=True):
            resolver = AuthResolver()
            resolver.resolve("github.com", org="acme")
            text = resolver.describe_credential_tried("github.com", "acme")
        assert text == (
            "no credential found in GITHUB_APM_PAT_ACME, GITHUB_APM_PAT, GITHUB_TOKEN, "
            "GH_TOKEN, gh auth token, git credential helper"
        )

    def test_names_secondary_sources_tried_in_order_without_values(self) -> None:
        """#4322: a PAT refused, then a credential helper answering 404, names both."""
        with patch.dict(os.environ, {"GITHUB_APM_PAT_ACME": "sentinel-acme-value"}, clear=True):
            resolver = AuthResolver()
            with (
                patch.object(
                    resolver._token_manager, "resolve_credential_from_gh_cli", return_value=None
                ),
                patch.object(
                    resolver._token_manager,
                    "resolve_credential_from_git",
                    return_value="sentinel-helper-value",
                ),
            ):

                def _op(token, _env):
                    if token == "sentinel-acme-value":
                        raise RuntimeError("fatal: Authentication failed (HTTP 401)")
                    raise RuntimeError("fatal: repository not found")

                with pytest.raises(RuntimeError, match="not found"):
                    resolver.try_with_fallback("acme.ghe.com", _op, org="acme")
            text = resolver.describe_credential_tried("acme.ghe.com", "acme")
        assert text == "credentials tried: GITHUB_APM_PAT_ACME, git credential helper"
        assert "sentinel" not in text


class TestBuildErrorContextNonADO:
    def test_github_com_with_token_mentions_saml(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_tok"}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("github.com", "clone", org="myorg")
            # Token is set, org passed -> should get per-org hint
            assert "GITHUB_APM_PAT_MYORG" in msg

    def test_github_com_without_token_suggests_github_token(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("github.com", "clone")
            assert "GITHUB_APM_PAT" in msg or "GITHUB_TOKEN" in msg

    def test_gitlab_com_with_token_mentions_gitlab_guidance(self) -> None:
        with patch.dict(os.environ, {"GITLAB_TOKEN": "glpat_tok"}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("gitlab.com", "clone")
            assert "gitlab" in msg.lower()

    def test_gitlab_com_without_token_suggests_gitlab_pat(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("gitlab.com", "clone")
            assert "GITLAB_APM_PAT" in msg or "GITLAB_TOKEN" in msg

    def test_generic_host_with_token_mentions_credential_helper(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            # Force generic auth context by patching resolve
            with patch.object(
                AuthResolver,
                "resolve",
                return_value=AuthContext(
                    token="sometoken",
                    source="git-credential-fill",
                    token_type="unknown",
                    host_info=HostInfo(
                        host="bb.corp.com",
                        kind="generic",
                        has_public_repos=True,
                        api_base="x",
                    ),
                    git_env={},
                ),
            ):
                msg = resolver.build_error_context("bb.corp.com", "clone")
            assert "credential" in msg.lower() or "helper" in msg.lower()

    def test_generic_host_without_token_mentions_git_credential_fill(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("bb.corp.com", "clone")
            assert (
                "credential" in msg.lower()
                or "git credential" in msg.lower()
                or "GITHUB" not in msg
            )

    def test_ghe_cloud_with_token_mentions_enterprise_scoped(self) -> None:
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_tok"}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("contoso.ghe.com", "clone")
            assert "enterprise" in msg.lower() or "ghe" in msg.lower() or "token" in msg.lower()

    def test_host_with_port_appends_port_hint(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("git.corp.com", "clone", port=7990)
            assert "7990" in msg or "port" in msg.lower()

    def test_always_mentions_verbose_flag(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            msg = resolver.build_error_context("github.com", "clone")
            assert "--verbose" in msg


# ---------------------------------------------------------------------------
# classify_host — ghes requires valid FQDN
# ---------------------------------------------------------------------------


class TestClassifyHostGhes:
    def test_invalid_fqdn_falls_through_to_generic(self) -> None:
        with patch.dict(os.environ, {"GITHUB_HOST": "notafqdn"}, clear=True):
            # "notafqdn" is not a valid FQDN (no dot) so is_valid_fqdn returns False
            hi = AuthResolver.classify_host("notafqdn")
            assert hi.kind == "generic"

    def test_ghes_host_env_must_match_exactly(self) -> None:
        with patch.dict(os.environ, {"GITHUB_HOST": "github.mycompany.com"}, clear=True):
            hi_match = AuthResolver.classify_host("github.mycompany.com")
            hi_other = AuthResolver.classify_host("other.mycompany.com")
            assert hi_match.kind == "ghes"
            assert hi_other.kind == "generic"

    def test_ghes_host_github_com_excluded(self) -> None:
        with patch.dict(os.environ, {"GITHUB_HOST": "github.com"}, clear=True):
            hi = AuthResolver.classify_host("github.com")
            # github.com is excluded from GHES classification
            assert hi.kind == "github"


# ---------------------------------------------------------------------------
# Thread safety — resolve() under contention
# ---------------------------------------------------------------------------


class TestResolveThreadSafety:
    def test_concurrent_resolves_produce_same_context(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            resolver = AuthResolver()
            results: list[AuthContext] = []
            errors: list[Exception] = []

            def _resolve():
                try:
                    results.append(resolver.resolve("github.com"))
                except Exception as exc:
                    errors.append(exc)

            threads = [Thread(target=_resolve) for _ in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert not errors
            assert len(results) == 20
            # All should be the same cached object
            assert all(r is results[0] for r in results)


def _helper_credential(password: str) -> GitHelperCredential:
    return GitHelperCredential(host="dev.azure.com", password=password, username="helper-user")
