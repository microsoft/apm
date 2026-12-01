"""Anonymous-first attempts resolve no credential until the same origin challenges (#5672).

Every credential source the resolver can consult (environment, gh, git
credential helper) is counted through the token manager boundary.
"""

from __future__ import annotations

import os
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-host-credential-resolution")]

_TOKEN = "fixture-" + "LazyResolutionToken".ljust(32, "0")
_PATH = "acme/widgets"
_GHES = "ghes.example.com"


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    return AuthResolver(token_manager=manager), manager


def _resolutions(manager: MagicMock) -> int:
    return (
        manager.get_token_for_purpose.call_count
        + manager.resolve_credential_from_gh_cli.call_count
        + manager.resolve_credential_from_git.call_count
    )


def _challenge(host: str) -> subprocess.CalledProcessError:
    stderr = (
        f"fatal: unable to access 'https://{host}/{_PATH}/': "
        "The requested URL returned error: 401\n"
    )
    return subprocess.CalledProcessError(128, ["git", "ls-remote"], output="", stderr=stderr)


class _Operation:
    """Anonymous attempts fail with *failure* while ``fails`` lasts; records every token."""

    def __init__(self, failure: BaseException | None = None, fails: int = 0) -> None:
        self.failure, self.fails, self.tokens = failure, fails, []

    def __call__(self, token, _env):
        self.tokens.append(token)
        if token is None and self.fails > 0:
            self.fails -= 1
            raise self.failure
        return "refs"


def _run(host: str, operation: _Operation, *, unauth_first: bool = True) -> MagicMock:
    resolver, manager = _resolver()
    env = {"GITHUB_HOST": _GHES} if host == _GHES else {}
    with patch.dict(os.environ, env, clear=True):
        result = resolver.try_with_fallback(
            host, operation, org="acme", path=_PATH, unauth_first=unauth_first
        )
    assert result == "refs"
    return manager


@pytest.mark.parametrize("host", [_GHES, "gitlab.com", "github.com", "git.example.com"])
def test_an_anonymous_success_resolves_no_credential(host: str) -> None:
    operation = _Operation()

    manager = _run(host, operation)

    assert operation.tokens == [None]
    assert _resolutions(manager) == 0


@pytest.mark.parametrize("host", [_GHES, "gitlab.com", "github.com"])
def test_a_challenge_from_the_origin_resolves_exactly_one_credential(host: str) -> None:
    operation = _Operation(_challenge(host), fails=1)

    manager = _run(host, operation)

    assert operation.tokens == [None, _TOKEN]
    assert _resolutions(manager) == 1


def test_an_auth_first_attempt_still_resolves_up_front() -> None:
    """Auth-first paths are unchanged: the first attempt carries the credential."""
    operation = _Operation()

    manager = _run(_GHES, operation, unauth_first=False)

    assert operation.tokens == [_TOKEN]
    assert _resolutions(manager) == 1


@pytest.mark.parametrize("host", [_GHES, "github.com"])
def test_a_throttled_anonymous_attempt_resolves_no_credential(host: str) -> None:
    """QL R160 (3): a throttle is never a challenge, so nothing is resolved (D1(a))."""
    from apm_cli.deps.github_rate_limit import GitHubThrottleError, ListingProbe

    forbidden = subprocess.CalledProcessError(
        128,
        ["git", "ls-remote"],
        output="",
        stderr=f"fatal: unable to access 'https://{host}/{_PATH}/': "
        "The requested URL returned error: 403\n",
    )
    operation = _Operation(forbidden, fails=1)
    resolver, manager = _resolver()
    env = {"GITHUB_HOST": _GHES} if host == _GHES else {}
    with (
        patch.dict(os.environ, env, clear=True),
        patch("apm_cli.core.listing_route.probe_listing_url", return_value=ListingProbe.THROTTLED),
        pytest.raises(GitHubThrottleError),
    ):
        resolver.try_with_fallback(host, operation, org="acme", path=_PATH, unauth_first=True)

    assert operation.tokens == [None]
    assert _resolutions(manager) == 0


def test_a_ghe_cloud_host_stays_auth_only_and_resolves_up_front() -> None:
    """*.ghe.com has no public repositories: one credential, before the first attempt."""
    operation = _Operation()

    manager = _run("acme.ghe.com", operation)

    assert operation.tokens == [_TOKEN]
    assert _resolutions(manager) == 1
