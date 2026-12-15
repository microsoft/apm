"""#5567: a throttled commits API on GHE Cloud or GHES recovers through ``git ls-remote``.

Order per host (D1 ruling): the commits-API call with the host's existing
credential; on a confirmed throttle, ``git ls-remote`` against the same git
host reusing that call's credential and AuthContext; if that also fails, a
typed error naming the dependency. A throttle alone never resolves a new
credential (no resolve, resolve_for_dep, gh or credential fill). No network.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlparse

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.deps.github_rate_limit import CommitResolutionThrottledError
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-OWN-github-api-throttle-classification",
        "P-OWN-host-credential-resolution",
        "P-LAW-auth.credentials_isolated",
    ),
]

_SHA = "0123456789abcdef0123456789abcdef01234567"
_SECRET = "ghp_" + "Enterprise5567Sentinel".ljust(36, "0")


def _carries_credential(env: dict[str, str]) -> bool:
    """The token in any form git could send: raw, base64 Basic, or any Authorization header."""
    import base64

    joined = "\n".join(f"{k}={v}" for k, v in env.items())
    encoded = {
        base64.b64encode(f"{user}:{_SECRET}".encode()).decode()
        for user in ("x-access-token", "oauth2", "")
    }
    encoded.add(base64.b64encode(_SECRET.encode()).decode())
    return (
        _SECRET in joined
        or any(token in joined for token in encoded)
        or "authorization" in joined.lower()
    )


_THROTTLES = {
    "403-remaining-0": (403, {"X-RateLimit-Remaining": "0"}, b""),
    "429": (429, {}, b""),
    "403-secondary-body": (
        403,
        {},
        b'{"message": "You have exceeded a secondary rate limit. Please wait."}',
    ),
}
# host -> (environment that makes APM classify it, commits API host, API path prefix)
_HOSTS = {
    "ghe-cloud": ("acme.ghe.com", {}, "api.acme.ghe.com", "/repos/"),
    "ghes": (
        "ghes.example.com",
        {"GITHUB_HOST": "ghes.example.com"},
        "ghes.example.com",
        "/api/v3/repos/",
    ),
}
_CELLS = [
    pytest.param(host, throttle, id=f"{host}-{name}")
    for host in _HOSTS
    for name, throttle in _THROTTLES.items()
]


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    from apm_cli.cache.commit_reachability import open_verdict_stage

    open_verdict_stage().discard()
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_anonymously", lambda *a, **k: None
    )
    monkeypatch.setattr(
        "apm_cli.deps.anonymous_ref_listing.list_refs_authenticated", lambda *a, **k: None
    )


def _dep(host: str) -> DependencyReference:
    return DependencyReference(
        repo_url="acme/widgets",
        host=host,
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )


def _response(status: int, headers: dict[str, str], body: bytes) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status
    resp.headers = headers
    resp.content = body
    resp.text = body.decode()
    return resp


def _resolver(token: str | None = _SECRET) -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = token
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    return AuthResolver(token_manager=manager), manager


def _commits_api(name: str, throttle, *, token: str | None):
    _host, _env, api_host, prefix = _HOSTS[name]

    def get(url: str, **kwargs: object) -> MagicMock:
        parsed = urlparse(url)
        assert parsed.hostname == api_host, url
        assert parsed.path.startswith(prefix) and "/commits/" in parsed.path, url
        authorization = (kwargs.get("headers") or {}).get("Authorization")
        assert bool(authorization) == bool(token), "the REST call keeps the host's auth rule"
        return _response(*throttle)

    return get


@contextmanager
def _no_new_credential(resolver: AuthResolver, manager: MagicMock, downloader):
    """After the REST call resolved once, the throttle resolves nothing more."""
    manager.reset_mock()
    with (
        patch.object(resolver, "resolve", wraps=resolver.resolve) as resolve,
        patch.object(
            resolver, "resolve_for_dep", side_effect=AssertionError("resolve_for_dep")
        ) as for_dep,
        patch.object(downloader, "_resolve_dep_token", side_effect=AssertionError("token")),
        patch.object(downloader, "_resolve_dep_auth_ctx", side_effect=AssertionError("ctx")),
    ):
        yield resolve
    assert resolve.call_count == 1, "only the REST call resolves; the throttle adds none"
    assert not for_dep.called
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()


def _run(name: str, throttle, ls_remote, *, token: str | None = _SECRET, extra_env=None):
    host, env, _api, _prefix = _HOSTS[name]
    resolver, manager = _resolver(token)
    environment = {**env, **(extra_env or {})}
    with (
        patch.dict(os.environ, environment, clear=True),
        patch("requests.get", side_effect=_commits_api(name, throttle, token=token)) as get,
        patch("requests.Session.get", get),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        # The dependency's repository-scoped resolution (#5672): the REST call reuses it.
        ctx = resolver.resolve(host, "acme", path="acme/widgets")
        expected_env = (
            resolver.git_env_for_context(ctx, base_env=downloader.git_env) if token else None
        )
        with _no_new_credential(resolver, manager, downloader):
            try:
                return downloader._resolve_commit_sha_for_ref(_dep(host), "main"), (
                    downloader,
                    expected_env,
                )
            except CommitResolutionThrottledError as error:
                return error, (downloader, expected_env)


@pytest.mark.parametrize(("name", "throttle"), _CELLS)
def test_enterprise_throttle_resolves_the_commit_through_ls_remote(name, throttle) -> None:
    """Throttled REST -> ls-remote on the same git host with the same credential and env."""
    calls: list[tuple[str, dict[str, str]]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        calls.append((url, dict(env)))
        return MagicMock(returncode=0, stdout=f"{_SHA}\trefs/heads/main\n", stderr="")

    result, (downloader, expected_env) = _run(name, throttle, ls_remote)

    assert result == _SHA
    assert not downloader.unresolved_commit_repositories()
    assert calls
    for url, env in calls:
        assert urlparse(url).hostname == _HOSTS[name][0]
        assert env.items() >= expected_env.items(), "the listing env is the REST attempt's"
    # Positive control for the credential oracle: the same-host listing carries it.
    assert all(_carries_credential(env) for _url, env in calls)


@pytest.mark.parametrize(("name", "throttle"), _CELLS)
def test_enterprise_throttle_and_failed_listing_raise_naming_the_dependency(name, throttle) -> None:
    """Both legs fail -> typed error naming the dep, no auth-first hint, repo recorded."""

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        return MagicMock(returncode=128, stdout="", stderr="fatal: unable to access")

    error, (downloader, _env) = _run(name, throttle, ls_remote)

    assert isinstance(error, CommitResolutionThrottledError)
    message = str(error)
    assert "acme/widgets" in message
    assert "APM_GITHUB_AUTH_FIRST" not in message
    assert _SECRET not in message
    host = _HOSTS[name][0]
    assert set(downloader.unresolved_commit_repositories()) == {(host, "acme/widgets")}


def test_tokenless_ghes_throttle_lists_without_any_credential() -> None:
    """GHES with no credential: the listing stays credential-free and the error has no hint."""
    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        envs.append(dict(env))
        return MagicMock(returncode=128, stdout="", stderr="fatal: Authentication failed")

    error, _ = _run("ghes", _THROTTLES["429"], ls_remote, token=None)

    assert isinstance(error, CommitResolutionThrottledError)
    assert "APM_GITHUB_AUTH_FIRST" not in str(error)
    assert envs
    assert all("Authorization" not in "".join(env.values()) for env in envs)


def test_https_insteadof_to_another_origin_never_carries_the_token() -> None:
    """A cross-origin HTTPS rewrite is refused before git runs; it surfaces as the typed error."""
    rewrite = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.https://mirror.example/.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://acme.ghe.com/",
    }
    calls: list[tuple[str, dict[str, str]]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        calls.append((url, dict(env)))
        return MagicMock(returncode=0, stdout=f"{_SHA}\trefs/heads/main\n", stderr="")

    error, _ = _run("ghe-cloud", _THROTTLES["429"], ls_remote, extra_env=rewrite)

    assert isinstance(error, CommitResolutionThrottledError)
    assert "acme/widgets" in str(error)
    assert all(urlparse(url).hostname != "mirror.example" for url, _env in calls)
    assert all(
        not _carries_credential(env)
        for url, env in calls
        if urlparse(url).hostname != "acme.ghe.com"
    )


def test_ssh_insteadof_clears_the_token_and_resolves_nothing() -> None:
    """An HTTPS->SSH rewrite lists over SSH with the auth env cleared."""
    rewrite = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.git@acme.ghe.com:.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://acme.ghe.com/",
    }
    envs: list[dict[str, str]] = []

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        envs.append(dict(env))
        return MagicMock(returncode=0, stdout=f"{_SHA}\trefs/heads/main\n", stderr="")

    result, _ = _run("ghe-cloud", _THROTTLES["429"], ls_remote, extra_env=rewrite)

    assert result == _SHA
    assert envs and not any(_carries_credential(env) for env in envs)


def test_generic_host_throttle_recovers_through_its_own_listing() -> None:
    # R63 (regent 14:42): every-host lockfile; supersedes the enterprise-only
    # gate (#5567) for a throttle on the dependency's own host.
    from apm_cli.deps.git_reference_resolver import _throttle_recovery_host
    from apm_cli.deps.github_rate_limit import GitHubThrottleError

    throttle = MagicMock(spec=GitHubThrottleError)
    throttle.host = "git.example.com"
    with patch.dict(os.environ, {}, clear=True):
        assert _throttle_recovery_host(_dep("git.example.com"), throttle) is True


def test_a_throttle_on_another_host_still_fails_closed_without_a_listing() -> None:
    """The same-host rule: a throttle recorded for another host never lists."""
    from apm_cli.deps.git_reference_resolver import _throttle_recovery_host
    from apm_cli.deps.github_rate_limit import GitHubThrottleError

    throttle = MagicMock(spec=GitHubThrottleError)
    throttle.host = "ghes.example.com"
    with patch.dict(os.environ, {"GITHUB_HOST": "ghes.example.com"}, clear=True):
        assert _throttle_recovery_host(_dep("acme.ghe.com"), throttle) is False


def test_github_auth_first_https_insteadof_to_another_origin_never_carries_the_token() -> None:
    """C4: github.com auth-first throttle + cross-origin HTTPS rewrite -> typed error, no mirror."""
    resolver, manager = _resolver()
    env = {
        "APM_GITHUB_AUTH_FIRST": "1",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.https://mirror.example/.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/",
    }
    calls: list[tuple[str, dict[str, str]]] = []

    def get(url: str, **kwargs: object) -> MagicMock:
        assert urlparse(url).hostname == "api.github.com", url
        assert (kwargs.get("headers") or {}).get("Authorization"), "auth-first sends the token"
        return _response(403, {"X-RateLimit-Remaining": "0"}, b"")

    def ls_remote(
        url: str, *_patterns: str, env: dict[str, str], options: tuple[str, ...]
    ) -> MagicMock:
        calls.append((url, dict(env)))
        return MagicMock(returncode=0, stdout=f"{_SHA}\trefs/heads/main\n", stderr="")

    dep = DependencyReference(
        repo_url="acme/widgets",
        virtual_path="prompts/example.prompt.md",
        is_virtual=True,
    )
    with (
        patch.dict(os.environ, env, clear=True),
        patch("requests.get", side_effect=get) as http_get,
        patch("requests.Session.get", http_get),
        patch("apm_cli.utils.git_env.git_remote_refs", side_effect=ls_remote),
    ):
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(CommitResolutionThrottledError, match=r"acme/widgets"):
            downloader._resolve_commit_sha_for_ref(dep, "main")

    assert all(urlparse(url).hostname != "mirror.example" for url, _env in calls)
    assert not any(_carries_credential(e) for url, e in calls if "mirror" in url)
    manager.resolve_credential_from_gh_cli.assert_not_called()
    manager.resolve_credential_from_git.assert_not_called()
