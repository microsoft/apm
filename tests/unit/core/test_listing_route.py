"""An anonymous GitHub git failure whose 403 body git hid is probed before any
credential lookup; only an auth challenge resolves a credential (#5643, #3185)."""

from __future__ import annotations

import os
import subprocess
from unittest.mock import MagicMock, patch

import pytest
import requests

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_rate_limit import GitHubThrottleError, ListingProbe

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-host-credential-resolution")]

_TOKEN = "fixture-" + "ListingRouteToken".ljust(32, "0")
_PATH = "acme/widgets"
_PROBE = "apm_cli.core.listing_route.probe_listing"


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    return AuthResolver(token_manager=manager), manager


def _git_failure(status: int) -> subprocess.CalledProcessError:
    stderr = (
        f"fatal: unable to access 'https://github.com/{_PATH}/': "
        f"The requested URL returned error: {status}\n"
    )
    return subprocess.CalledProcessError(128, ["git", "ls-remote"], output="", stderr=stderr)


class _Listing:
    """``operation(token, env)``: anonymous attempts fail with *failure* (``fails`` times);
    a credentialed attempt succeeds. Records every token offered."""

    def __init__(self, failure: BaseException, fails: int = 99) -> None:
        self.failure, self.fails, self.tokens = failure, fails, []

    def __call__(self, token, _env):
        self.tokens.append(token)
        if token is None and self.fails > 0:
            self.fails -= 1
            raise self.failure
        return "refs"


def _run(host: str, listing: _Listing) -> tuple[object, MagicMock]:
    resolver, manager = _resolver()
    with patch.dict(os.environ, {}, clear=True):
        result = resolver.try_with_fallback(host, listing, path=_PATH, unauth_first=True)
    return result, manager


def _resolutions(manager: MagicMock) -> int:
    return (
        manager.get_token_for_purpose.call_count
        + manager.resolve_credential_from_gh_cli.call_count
        + manager.resolve_credential_from_git.call_count
    )


@pytest.mark.parametrize("host", ["github.com", "github.com.", "GITHUB.COM"])
@pytest.mark.parametrize("probe", [ListingProbe.THROTTLED, ListingProbe.UNKNOWN])
def test_a_hidden_403_that_is_not_an_auth_challenge_resolves_no_credential(host, probe) -> None:
    """Throttled, a 403 without a signal, a 404, a timeout (all UNKNOWN or THROTTLED):
    a typed throttle error, 0 credential resolutions, 0 credentialed attempts."""
    listing = _Listing(_git_failure(403))
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(_PROBE, return_value=probe) as probe_listing,
        pytest.raises(GitHubThrottleError) as error,
    ):
        resolver.try_with_fallback(host, listing, path=_PATH, unauth_first=True)

    assert probe_listing.call_count == 1
    assert _resolutions(manager) == 0
    assert listing.tokens == [None]
    assert error.value.args[0].startswith(f"{_PATH}: ")
    assert "APM_GITHUB_AUTH_FIRST=1" in str(error.value)


def test_an_open_repository_is_listed_again_anonymously() -> None:
    listing = _Listing(_git_failure(403), fails=1)
    with patch(_PROBE, return_value=ListingProbe.OPEN):
        result, manager = _run("github.com", listing)

    assert result == "refs"
    assert _resolutions(manager) == 0
    assert listing.tokens == [None, None]


def test_an_open_repository_that_still_refuses_reports_a_throttle() -> None:
    listing = _Listing(_git_failure(403))
    with (
        patch(_PROBE, return_value=ListingProbe.OPEN),
        pytest.raises(GitHubThrottleError),
    ):
        _run("github.com", listing)

    assert listing.tokens == [None, None]


def test_an_open_repository_whose_retry_fails_otherwise_reports_that_failure() -> None:
    """A retry that fails for another reason (a missing ref) is not reported as a
    rate limit."""
    missing = subprocess.CalledProcessError(2, ["git", "ls-remote"], output="", stderr="")

    def listing(token, _env):
        listing.tokens.append(token)
        raise _git_failure(403) if len(listing.tokens) == 1 else missing

    listing.tokens = []
    with (
        patch(_PROBE, return_value=ListingProbe.OPEN),
        pytest.raises(subprocess.CalledProcessError) as error,
    ):
        _run("github.com", listing)

    assert error.value is missing
    assert listing.tokens == [None, None]


def test_an_auth_challenge_resolves_one_credential_for_the_same_host() -> None:
    listing = _Listing(_git_failure(403))
    with patch(_PROBE, return_value=ListingProbe.CHALLENGE) as probe_listing:
        result, manager = _run("github.com", listing)

    assert result == "refs"
    assert probe_listing.call_args.args[0] == "github.com"
    assert manager.get_token_for_purpose.call_count == 1
    assert listing.tokens == [None, _TOKEN]


def test_a_401_escalates_once_without_a_probe() -> None:
    """#3185 control: a real auth challenge from git still escalates, exactly once."""
    listing = _Listing(_git_failure(401))
    with patch(_PROBE) as probe_listing:
        result, manager = _run("github.com", listing)

    assert result == "refs"
    assert probe_listing.call_count == 0
    assert manager.get_token_for_purpose.call_count == 1
    assert listing.tokens == [None, _TOKEN]


def test_an_http_403_whose_body_was_read_is_not_probed() -> None:
    response = requests.Response()
    response.status_code = 403
    response.headers["X-RateLimit-Remaining"] = "0"
    response._content = b'{"message": "API rate limit exceeded"}'
    listing = _Listing(requests.HTTPError(response=response))
    with patch(_PROBE) as probe_listing, pytest.raises(requests.HTTPError):
        _run("github.com", listing)

    assert probe_listing.call_count == 0
    assert listing.tokens == [None]


@pytest.mark.parametrize("host", ["github.com.", "GITHUB.COM", "GitHub.com"])
def test_github_host_forms_classify_as_github_com(host) -> None:
    info = AuthResolver.classify_host(host)
    assert (info.kind, info.api_base) == ("github", "https://api.github.com")


def test_a_lookalike_host_stays_generic() -> None:
    assert AuthResolver.classify_host("github.com.example.test").kind == "generic"
