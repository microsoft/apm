"""Regression contracts for public github.com anonymous-first auth."""

from __future__ import annotations

import os
import subprocess
import sys
from base64 import b64decode
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.transport_selection import (
    NoOpInsteadOfResolver,
    ProtocolPreference,
    TransportSelector,
)
from apm_cli.models.dependency.reference import DependencyReference
from apm_cli.utils.git_env import get_git_executable, git_network_env, non_answering_askpass

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-OWN-host-credential-resolution", "P-OWN-single-file-package-materialization"
    ),
]

_GITHUB_TOKEN_ENV_NAMES = {
    "GH_TOKEN",
    "GITHUB_APM_PAT",
    "GITHUB_TOKEN",
}


class _HttpStatusError(RuntimeError):
    """Minimal HTTP-shaped failure consumed by AuthResolver."""

    def __init__(self, status_code: int) -> None:
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


_UNTRANSLATED_AUTH_STDERR = (
    "fatal: Authentication failed for 'https://github.com/acme/private.git/'"
)
_TRANSLATED_AUTH_STDERR = "fatal: Autentikasi gagal untuk 'https://github.com/acme/private.git/'"


def _localized_git_stderr(env: dict[str, str]) -> str:
    """Return git's auth failure the way gettext would render it under *env*.

    Git resolves its message catalogue from ``LANGUAGE`` first, then
    ``LC_ALL``; the ``C`` locale has no catalogue, so the untranslated
    source string surfaces. Reproducing that precedence here is what makes
    the retry contract fail when the locale is left inherited. The
    translated form is git's own ``id`` catalogue entry, chosen because it
    is a real translation that stays within printable ASCII.
    """
    catalogue = env.get("LANGUAGE") or env.get("LC_ALL") or ""
    if catalogue.startswith("C"):
        return _UNTRANSLATED_AUTH_STDERR
    return _TRANSLATED_AUTH_STDERR


def _indexed_git_config(env: dict[str, str]) -> list[tuple[str, str]]:
    """Return process-scoped Git config entries in declared order."""
    count = int(env.get("GIT_CONFIG_COUNT", "0"))
    return [
        (
            env.get(f"GIT_CONFIG_KEY_{index}", ""),
            env.get(f"GIT_CONFIG_VALUE_{index}", ""),
        )
        for index in range(count)
    ]


def _git_auth_entries(env: dict[str, str]) -> list[tuple[str, str]]:
    """Return only config entries that can carry an Authorization header."""
    return [
        (key, value)
        for key, value in _indexed_git_config(env)
        if (value and "extraheader" in key.lower())
        or value.strip().lower().startswith("authorization:")
    ]


def _poisoned_environment() -> dict[str, str]:
    """Return inherited auth state plus harmless Git policy entries."""
    return {
        "GH_TOKEN": "gh-token-must-not-leak",
        "GITHUB_APM_PAT": "apm-pat-must-not-leak",
        "GITHUB_APM_PAT_ACME": "org-pat-private-fallback",
        "GITHUB_TOKEN": "actions-token-must-not-leak",
        "GIT_HTTP_EXTRAHEADER": "Authorization: Bearer inherited-header",
        "GIT_TOKEN": "git-token-must-not-leak",
        "GIT_CONFIG_COUNT": "4",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic inherited-header",
        "GIT_CONFIG_KEY_1": "url.file:///fixture.git/.insteadOf",
        "GIT_CONFIG_VALUE_1": "https://github.com/acme/widgets",
        "GIT_CONFIG_KEY_2": "credential.interactive",
        "GIT_CONFIG_VALUE_2": "never",
        "GIT_CONFIG_KEY_3": "http.sslCAInfo",
        "GIT_CONFIG_VALUE_3": "/authorization/corporate-ca.pem",
    }


def _assert_anonymous_attempt_env(env: dict[str, str]) -> None:
    """Assert the complete credential-free anonymous Git call shape."""
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ASKPASS"] == non_answering_askpass()
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["LC_ALL"] == "C"
    assert env["LANGUAGE"] == "C"
    if os.name == "nt":
        assert Path(env["GIT_CONFIG_GLOBAL"]).is_file()
    else:
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert "GIT_TOKEN" not in env
    assert "GIT_HTTP_EXTRAHEADER" not in env
    assert "GIT_CONFIG_PARAMETERS" not in env
    assert not (_GITHUB_TOKEN_ENV_NAMES & env.keys())
    assert not any(name.startswith("GITHUB_APM_PAT_") for name in env)
    assert _git_auth_entries(env) == []

    config = dict(_indexed_git_config(env))
    assert config["credential.helper"] == ""
    assert config["http.extraheader"] == ""
    assert config["credential.interactive"] == "never"
    assert config["url.file:///fixture.git/.insteadOf"] == ("https://github.com/acme/widgets")
    assert config["http.sslCAInfo"] == "/authorization/corporate-ca.pem"


@pytest.mark.windows_compat
def test_public_github_success_never_resolves_or_leaks_credentials() -> None:
    """A successful public request runs before every credential source."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.get_token_for_purpose.return_value = "eager-token"
    resolver = AuthResolver(token_manager=manager)
    attempts: list[tuple[str | None, dict[str, str]]] = []

    def operation(token: str | None, env: dict[str, str]) -> str:
        attempts.append((token, env))
        return "public-ok"

    with (
        patch.dict(os.environ, _poisoned_environment(), clear=True),
        patch.object(resolver, "resolve", wraps=resolver.resolve) as resolve,
    ):
        result = resolver.try_with_fallback(
            "github.com",
            operation,
            org="acme",
            path="acme/widgets",
            unauth_first=True,
        )

    assert result == "public-ok"
    assert len(attempts) == 1
    assert attempts[0][0] is None
    _assert_anonymous_attempt_env(attempts[0][1])
    resolve.assert_not_called()
    manager.get_token_for_purpose.assert_not_called()
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()


def test_public_github_preserves_caller_git_config_isolation(tmp_path: Path) -> None:
    git_config = tmp_path / "gitconfig"
    git_config.write_text(
        '[url "file:///fixture.git/"]\n\tinsteadOf = https://github.com/acme/widgets\n',
        encoding="ascii",
    )

    env = AuthResolver.build_public_github_anonymous_git_env(
        base_env={
            "GIT_CONFIG_GLOBAL": str(git_config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GITHUB_TOKEN": "must-not-leak",
        }
    )

    assert env["GIT_CONFIG_GLOBAL"] == str(git_config)
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert "GITHUB_TOKEN" not in env
    assert dict(_indexed_git_config(env))["credential.helper"] == ""


def test_public_github_fallback_preserves_caller_git_config_isolation(tmp_path: Path) -> None:
    """Anonymous and authenticated retries retain downloader-owned rewrites."""
    git_config = tmp_path / "gitconfig"
    git_config.write_text(
        '[url "file:///fixture.git/"]\n\tinsteadOf = https://github.com/acme/widgets\n',
        encoding="ascii",
    )
    base_env = {
        "GIT_CONFIG_GLOBAL": str(git_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file",
    }
    resolver = AuthResolver()
    attempts: list[tuple[str | None, dict[str, str]]] = []

    def operation(token: str | None, env: dict[str, str]) -> str:
        attempts.append((token, env))
        if token is None:
            raise _HttpStatusError(404)
        return "private-ok"

    with patch.dict(
        os.environ,
        {"GITHUB_APM_PAT_ACME": "private-token"},
        clear=True,
    ):
        result = resolver.try_with_fallback(
            "github.com",
            operation,
            org="acme",
            path="acme/widgets",
            unauth_first=True,
            base_env=base_env,
        )

    assert result == "private-ok"
    assert [token for token, _env in attempts] == [None, "private-token"]
    for _token, env in attempts:
        assert env["GIT_CONFIG_GLOBAL"] == str(git_config)
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_ALLOW_PROTOCOL"] == "file"
        assert "GITHUB_APM_PAT_ACME" not in env


def test_public_github_authenticated_retry_drops_header_after_real_ssh_rewrite(
    tmp_path: Path,
) -> None:
    """The authenticated retry keeps the rewrite but loses HTTP auth on SSH."""
    git_config = tmp_path / "gitconfig"
    git_config.write_text(
        '[url "git@github.com:"]\n\tinsteadOf = https://github.com/\n',
        encoding="ascii",
    )
    base_env = {
        "GIT_CONFIG_GLOBAL": str(git_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "PATH": os.environ["PATH"],
    }
    resolver = AuthResolver()
    attempts: list[tuple[str | None, dict[str, str], dict[str, str]]] = []
    remote_url = "https://github.com/acme/widgets"

    def operation(token: str | None, env: dict[str, str]) -> str:
        child = git_network_env(remote_url, env)
        attempts.append((token, env, child))
        if token is None:
            raise _HttpStatusError(404)
        return "private-ok"

    with patch.dict(
        os.environ,
        {"GITHUB_APM_PAT_ACME": "private-token", "PATH": os.environ["PATH"]},
        clear=True,
    ):
        result = resolver.try_with_fallback(
            "github.com",
            operation,
            org="acme",
            path="acme/widgets",
            unauth_first=True,
            base_env=base_env,
        )

    assert result == "private-ok"
    assert [token for token, _env, _child in attempts] == [None, "private-token"]
    auth_retry_env = attempts[1][1]
    auth_retry_child = attempts[1][2]
    assert any(
        key.lower().endswith("extraheader") and value.startswith("Authorization:")
        for key, value in _indexed_git_config(auth_retry_env)
    )
    assert _git_auth_entries(auth_retry_child) == []

    headers = subprocess.run(
        (
            get_git_executable(),
            "config",
            "--get-urlmatch",
            "http.extraHeader",
            remote_url,
        ),
        check=False,
        capture_output=True,
        text=True,
        env=auth_retry_child,
        cwd=tmp_path,
    )
    rewrites = subprocess.run(
        (
            get_git_executable(),
            "config",
            "--null",
            "--get-regexp",
            r"^url\..*\.insteadOf$",
        ),
        check=True,
        capture_output=True,
        env=auth_retry_child,
        cwd=tmp_path,
    )

    assert headers.returncode == 1
    assert headers.stdout == ""
    assert rewrites.stdout == b"url.git@github.com:.insteadof\nhttps://github.com/\0"


@pytest.mark.parametrize("secondary_source", ("gh", "git"))
def test_public_github_secondary_fallback_preserves_caller_git_config(
    tmp_path: Path,
    secondary_source: str,
) -> None:
    """Secondary credential retries retain isolated Git transport policy."""
    git_config = tmp_path / "gitconfig"
    git_config.write_text(
        '[url "file:///fixture.git/"]\n\tinsteadOf = https://github.com/acme/widgets\n',
        encoding="ascii",
    )
    base_env = {
        "GIT_CONFIG_GLOBAL": str(git_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file",
    }
    resolver = AuthResolver()
    attempts: list[tuple[str | None, dict[str, str]]] = []

    def operation(token: str | None, env: dict[str, str]) -> str:
        attempts.append((token, env))
        if token != "secondary-token":
            raise _HttpStatusError(404)
        return "private-ok"

    gh_token = "secondary-token" if secondary_source == "gh" else None
    git_token = "secondary-token" if secondary_source == "git" else None
    with (
        patch.dict(
            os.environ,
            {"GITHUB_APM_PAT_ACME": "primary-token"},
            clear=True,
        ),
        patch.object(
            resolver._token_manager,
            "resolve_credential_from_gh_cli",
            return_value=gh_token,
        ),
        patch.object(
            resolver._token_manager,
            "resolve_credential_from_git",
            return_value=git_token,
        ),
    ):
        result = resolver.try_with_fallback(
            "github.com",
            operation,
            org="acme",
            path="acme/widgets",
            unauth_first=True,
            base_env=base_env,
        )

    assert result == "private-ok"
    assert [token for token, _env in attempts] == [
        None,
        "primary-token",
        "secondary-token",
    ]
    for _token, env in attempts:
        assert env["GIT_CONFIG_GLOBAL"] == str(git_config)
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_ALLOW_PROTOCOL"] == "file"
        assert "GITHUB_APM_PAT_ACME" not in env


def test_ado_bearer_fallback_preserves_caller_git_config(tmp_path: Path) -> None:
    """ADO PAT and bearer attempts retain caller-owned Git isolation."""
    git_config = tmp_path / "gitconfig"
    git_config.write_text(
        '[url "file:///fixture.git/"]\n\tinsteadOf = https://dev.azure.com/acme/project/_git/repo\n',
        encoding="ascii",
    )
    base_env = {
        "GIT_CONFIG_GLOBAL": str(git_config),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "file",
    }
    resolver = AuthResolver()
    attempts: list[tuple[str | None, dict[str, str]]] = []

    def operation(token: str | None, env: dict[str, str]) -> str:
        attempts.append((token, env))
        if token == "stale-pat":
            raise RuntimeError("401 unauthorized")
        return "bearer-ok"

    with (
        patch.dict(os.environ, {"ADO_APM_PAT": "stale-pat"}, clear=True),
        patch("apm_cli.core.azure_cli.get_bearer_provider") as get_provider,
    ):
        get_provider.return_value.is_available.return_value = True
        get_provider.return_value.get_bearer_token.return_value = "bearer-token"
        result = resolver.try_with_fallback(
            "dev.azure.com",
            operation,
            base_env=base_env,
        )

    assert result == "bearer-ok"
    assert [token for token, _env in attempts] == ["stale-pat", "bearer-token"]
    for _token, env in attempts:
        assert env["GIT_CONFIG_GLOBAL"] == str(git_config)
        assert env["GIT_CONFIG_NOSYSTEM"] == "1"
        assert env["GIT_ALLOW_PROTOCOL"] == "file"
        assert env.get("ADO_APM_PAT") in {None, ""}


def test_public_github_ignores_ambient_git_config_isolation(tmp_path: Path) -> None:
    ambient_config = tmp_path / "ambient-gitconfig"
    ambient_config.write_text(
        '[http "https://github.com/"]\n\textraHeader = Authorization: secret\n',
        encoding="ascii",
    )

    with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(ambient_config)}, clear=True):
        env = AuthResolver.build_public_github_anonymous_git_env()

    assert env["GIT_CONFIG_GLOBAL"] != str(ambient_config)
    config = dict(_indexed_git_config(env))
    assert config["credential.helper"] == ""
    assert config["http.extraheader"] == ""


@pytest.mark.parametrize("status_code", (401, 403, 404))
def test_public_github_auth_status_resolves_once_then_retries(status_code: int) -> None:
    """Only an auth-shaped anonymous response unlocks credential resolution."""
    resolver = AuthResolver()
    attempts: list[tuple[str | None, dict[str, str]]] = []

    def operation(token: str | None, env: dict[str, str]) -> str:
        attempts.append((token, env))
        if token is None:
            raise _HttpStatusError(status_code)
        return "private-ok"

    with (
        patch.dict(
            os.environ,
            {**_poisoned_environment(), "GITHUB_APM_PAT": "private-token"},
            clear=True,
        ),
        patch.object(resolver, "resolve", wraps=resolver.resolve) as resolve,
        patch.object(
            GitHubTokenManager,
            "resolve_credential_from_gh_cli",
            side_effect=AssertionError("env token must short-circuit gh"),
        ),
        patch.object(
            GitHubTokenManager,
            "resolve_credential_from_git",
            side_effect=AssertionError("env token must short-circuit credential fill"),
        ),
    ):
        result = resolver.try_with_fallback(
            "github.com",
            operation,
            org="acme",
            path="acme/private",
            unauth_first=True,
        )

    assert result == "private-ok"
    assert [token for token, _env in attempts] == [None, "org-pat-private-fallback"]
    _assert_anonymous_attempt_env(attempts[0][1])
    resolve.assert_called_once_with(
        "github.com",
        "acme",
        port=None,
        host_type=None,
        path="acme/private",
    )


def test_public_github_auth_failure_classifier_reads_wrapped_git_stderr() -> None:
    """Cache wrappers do not hide the Git auth signal that unlocks fallback."""
    git_failure = subprocess.CalledProcessError(
        128,
        ("git", "clone"),
        stderr="fatal: could not read Username for 'https://github.com': terminal prompts disabled",
    )
    try:
        raise RuntimeError("persistent cache clone failed") from git_failure
    except RuntimeError as wrapped:
        assert AuthResolver.is_public_github_auth_failure(wrapped) is True


def test_translated_clone_failure_still_retries_with_a_token() -> None:
    """A localised git stderr stays classifiable, so the token retry happens."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.side_effect = lambda: dict(os.environ)
    manager.get_token_for_purpose.return_value = None
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = "private-token"
    resolver = AuthResolver(token_manager=manager)
    dep_ref = DependencyReference.parse("https://github.com/acme/private.git#main")
    calls: list[tuple[str, dict[str, str]]] = []

    def clone_action(url: str, env: dict[str, str], _target: Path) -> None:
        calls.append((url, env))
        if any(
            key.startswith("GIT_CONFIG_KEY_")
            and value == "http.extraheader"
            and env.get(key.replace("KEY", "VALUE"), "").startswith("Authorization: ")
            for key, value in env.items()
        ):
            return
        raise subprocess.CalledProcessError(
            128,
            ("git", "clone"),
            stderr=_localized_git_stderr(env),
        )

    with patch.dict(os.environ, {"LC_ALL": "id_ID.UTF-8", "LANGUAGE": "id_ID:id"}, clear=True):
        downloader = _public_downloader(resolver)
        downloader._execute_transport_plan(
            dep_ref.repo_url,
            Path("unused-target"),
            dep_ref=dep_ref,
            clone_action=clone_action,
        )

    assert len(calls) == 2
    assert urlparse(calls[0][0]).username is None
    assert urlparse(calls[1][0]).username is None


def _public_downloader(resolver: AuthResolver) -> GitHubPackageDownloader:
    """Build a deterministic HTTPS-only downloader for clone-engine tests."""
    return GitHubPackageDownloader(
        auth_resolver=resolver,
        transport_selector=TransportSelector(NoOpInsteadOfResolver()),
        protocol_pref=ProtocolPreference.HTTPS,
        allow_fallback=False,
    )


@pytest.mark.windows_compat
def test_public_github_clone_is_anonymous_before_inherited_pat() -> None:
    """The download transport does not resolve or present an inherited PAT."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.side_effect = lambda: dict(os.environ)
    manager.get_token_for_purpose.return_value = "eager-token"
    resolver = AuthResolver(token_manager=manager)
    dep_ref = DependencyReference.parse("https://github.com/acme/widgets.git#main")
    calls: list[tuple[str, dict[str, str]]] = []

    def clone_action(url: str, env: dict[str, str], _target: Path) -> None:
        calls.append((url, env))

    with patch.dict(os.environ, _poisoned_environment(), clear=True):
        downloader = _public_downloader(resolver)
        manager.reset_mock()
        downloader._execute_transport_plan(
            dep_ref.repo_url,
            Path("unused-target"),
            dep_ref=dep_ref,
            clone_action=clone_action,
        )

    assert len(calls) == 1
    parsed = urlparse(calls[0][0])
    assert parsed.scheme == "https"
    assert parsed.hostname == "github.com"
    assert parsed.username is None
    assert parsed.password is None
    _assert_anonymous_attempt_env(calls[0][1])
    manager.get_token_for_purpose.assert_not_called()
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()


def test_public_github_clone_connectivity_failure_does_not_resolve() -> None:
    """Clone error rendering preserves a network failure without auth lookup."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.side_effect = lambda: dict(os.environ)
    manager.get_token_for_purpose.return_value = None
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    resolver = AuthResolver(token_manager=manager)
    dep_ref = DependencyReference.parse("https://github.com/acme/widgets.git#main")

    def clone_action(
        _url: str,
        _env: dict[str, str],
        _target: Path,
    ) -> None:
        raise subprocess.CalledProcessError(
            128,
            ("git", "clone"),
            stderr="fatal: could not resolve host: github.com",
        )

    with patch.dict(os.environ, {}, clear=True):
        downloader = _public_downloader(resolver)
        manager.reset_mock()
        with pytest.raises(
            RuntimeError,
            match="network error, not an auth failure",
        ):
            downloader._execute_transport_plan(
                dep_ref.repo_url,
                Path("unused-target"),
                dep_ref=dep_ref,
                clone_action=clone_action,
            )

    manager.get_token_for_purpose.assert_not_called()
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()


def test_private_github_clone_resolves_one_path_scoped_fallback() -> None:
    """A private-repo-shaped failure retries through one scoped credential fill."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.side_effect = lambda: dict(os.environ)
    manager.get_token_for_purpose.return_value = None
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = "private-token"
    resolver = AuthResolver(token_manager=manager)
    dep_ref = DependencyReference.parse("https://github.com/acme/private.git#main")
    calls: list[tuple[str, dict[str, str]]] = []

    def clone_action(url: str, env: dict[str, str], _target: Path) -> None:
        calls.append((url, env))
        has_auth_header = any(
            key.startswith("GIT_CONFIG_KEY_")
            and value == "http.extraheader"
            and env.get(key.replace("KEY", "VALUE"), "").startswith("Authorization: ")
            for key, value in env.items()
        )
        if not has_auth_header:
            raise subprocess.CalledProcessError(
                128,
                ("git", "clone"),
                stderr="remote: Repository not found\nfatal: HTTP 404",
            )

    inherited = _poisoned_environment()
    for name in tuple(inherited):
        if name in _GITHUB_TOKEN_ENV_NAMES or name.startswith("GITHUB_APM_PAT_"):
            inherited.pop(name)
    with patch.dict(os.environ, inherited, clear=True):
        downloader = _public_downloader(resolver)
        downloader._execute_transport_plan(
            dep_ref.repo_url,
            Path("unused-target"),
            dep_ref=dep_ref,
            clone_action=clone_action,
        )

    assert len(calls) == 2
    anonymous_url = urlparse(calls[0][0])
    authenticated_url = urlparse(calls[1][0])
    assert anonymous_url.hostname == authenticated_url.hostname == "github.com"
    assert anonymous_url.username is None
    assert authenticated_url.username is None
    _assert_anonymous_attempt_env(calls[0][1])
    manager.resolve_credential_from_git.assert_called_once_with(
        "github.com",
        port=None,
        path="acme/private",
    )


@pytest.mark.windows_compat
def test_private_github_subdirectory_cache_retries_with_scoped_credential(
    tmp_path: Path,
) -> None:
    """Persistent sparse cache uses the same anonymous-first auth owner as clone."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.side_effect = lambda: dict(os.environ)
    manager.get_token_for_purpose.return_value = None
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = "private-token"
    resolver = AuthResolver(token_manager=manager)
    dep_ref = MagicMock()
    dep_ref.host = "github.com"
    dep_ref.port = None
    dep_ref.host_type = None
    dep_ref.repo_url = "acme/private"
    dep_ref.is_insecure = False
    dep_ref.is_virtual = True
    dep_ref.virtual_path = "packages/my-pkg"
    dep_ref.reference = "main"
    dep_ref.is_virtual_subdirectory.return_value = True
    dep_ref.to_github_url.return_value = "https://github.com/acme/private"

    cached_checkout = tmp_path / "cached"
    package_dir = cached_checkout / dep_ref.virtual_path
    package_dir.mkdir(parents=True)
    (package_dir / "apm.yml").write_text("name: my-pkg\nversion: 1.0.0\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(cached_checkout)], check=True)
    # Keep the committed blobs byte-identical to the files on every host.
    subprocess.run(
        ["git", "-C", str(cached_checkout), "config", "core.autocrlf", "false"], check=True
    )
    subprocess.run(
        ["git", "-C", str(cached_checkout), "config", "user.email", "test@example.com"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(cached_checkout), "config", "user.name", "APM Test"],
        check=True,
    )
    subprocess.run(["git", "-C", str(cached_checkout), "add", "."], check=True)
    subprocess.run(
        ["git", "-C", str(cached_checkout), "commit", "-q", "-m", "fixture"],
        check=True,
    )
    head = subprocess.run(
        ["git", "-C", str(cached_checkout), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    # The persistent cache keys each checkout by its commit (checkouts_v1/<shard>/<sha>/<variant>).
    (tmp_path / head).mkdir()
    cached_checkout = cached_checkout.rename(tmp_path / head / "full")
    cache_calls: list[tuple[str, dict[str, object]]] = []

    def cache_checkout(url: str, _ref: str, **kwargs: object) -> Path:
        cache_calls.append((url, kwargs))
        env = kwargs["env"]
        assert isinstance(env, dict)
        assert kwargs["sparse_paths"] == [dep_ref.virtual_path]
        assert "GIT_HTTP_EXTRAHEADER" not in env
        assert env["LD_LIBRARY_PATH"] == "/user/lib"
        assert "LD_LIBRARY_PATH_ORIG" not in env
        if len(cache_calls) == 1:
            assert env["GIT_ASKPASS"] == non_answering_askpass()
            assert env["GIT_TERMINAL_PROMPT"] == "0"
            assert dict(_indexed_git_config(env))["credential.helper"] == ""
            git_failure = subprocess.CalledProcessError(
                128,
                ("git", "clone", "--filter=blob:none"),
                stderr=(
                    "fatal: could not read Username for 'https://github.com': "
                    "terminal prompts disabled"
                ),
            )
            raise RuntimeError("persistent cache clone failed") from git_failure
        assert "GIT_TOKEN" not in env
        assert "GIT_DIR" not in env
        auth_entries = _git_auth_entries(env)
        assert len(auth_entries) == 1
        key, value = auth_entries[0]
        assert key == "http.extraheader"
        scheme, encoded = value.removeprefix("Authorization: ").split(" ", 1)
        assert scheme == "Basic"
        assert b64decode(encoded).decode() == "x-access-token:private-token"
        return cached_checkout

    persistent_cache = MagicMock()
    persistent_cache.get_checkout.side_effect = cache_checkout
    downloader = _public_downloader(resolver)
    downloader.git_env["GIT_DIR"] = str(tmp_path / "ambient-repository")
    downloader.git_env["LD_LIBRARY_PATH"] = "/bundle/internal"
    downloader.git_env["LD_LIBRARY_PATH_ORIG"] = "/user/lib"
    downloader.shared_clone_cache = None
    downloader.persistent_git_cache = persistent_cache
    resolved = MagicMock(resolved_commit=head)
    validation = MagicMock(is_valid=True, package=MagicMock(), package_type=MagicMock())
    process_environment = {
        name: os.environ[name]
        for name in ("PATH", "PATHEXT", "SystemRoot", "ComSpec")
        if name in os.environ
    }

    with (
        patch.dict(
            os.environ,
            {"GIT_HTTP_EXTRAHEADER": "Authorization: Bearer ambient-must-not-leak"},
            clear=True,
        ),
        patch.dict(os.environ, process_environment),
        patch.object(sys, "frozen", True, create=True),
        patch.object(downloader, "resolve_git_reference", return_value=resolved),
        patch.object(
            downloader,
            "_try_sparse_checkout",
            side_effect=AssertionError("credential-aware cache retry was bypassed"),
        ),
        patch("apm_cli.deps.github_downloader.validate_apm_package", return_value=validation),
        patch("apm_cli.deps.package_validator.stamp_plugin_version"),
        patch("apm_cli.deps.github_downloader._rmtree"),
    ):
        downloader.download_subdirectory_package(dep_ref, tmp_path / "target")

    assert len(cache_calls) == 2
    assert cache_calls[0][0] == cache_calls[1][0] == "https://github.com/acme/private"
    manager.resolve_credential_from_git.assert_called_once_with(
        "github.com",
        port=None,
        path="acme/private",
    )
