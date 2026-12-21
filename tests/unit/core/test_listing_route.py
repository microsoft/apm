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
_PROBE = "apm_cli.core.listing_route.probe_listing_url"
_REWRITE = "apm_cli.utils.git_env.effective_git_url"


@pytest.fixture(autouse=True)
def _no_url_rewrite():
    """By default git applies no url.insteadOf rewrite."""
    with patch(_REWRITE, side_effect=lambda url, _env: url) as rewrite:
        yield rewrite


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
    assert probe_listing.call_args.args[0] == f"https://github.com/{_PATH}.git"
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


# -- R160: the probe asks the origin git contacts after url.insteadOf --

_MIRROR = "https://mirror.example.test/github"


def _mirrored(url: str, _env) -> str:
    return url.replace("https://github.com", _MIRROR, 1)


def test_the_probe_asks_the_mirror_a_rewrite_sends_git_to() -> None:
    listing = _Listing(_git_failure(403))
    with (
        patch(_REWRITE, side_effect=_mirrored),
        patch(_PROBE, return_value=ListingProbe.THROTTLED) as probe_listing,
        pytest.raises(GitHubThrottleError) as error,
    ):
        _run("github.com", listing)

    assert probe_listing.call_args.args[0] == f"{_MIRROR}/{_PATH}.git"
    assert listing.tokens == [None]
    assert "mirror.example.test" in str(error.value), "the refusing mirror is named"
    assert "APM_GITHUB_AUTH_FIRST" not in str(error.value)


def test_a_mirror_challenge_never_unlocks_the_rewritten_hosts_credential() -> None:
    from apm_cli.core.listing_route import MirrorChallengeError

    listing = _Listing(_git_failure(403))
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(_REWRITE, side_effect=_mirrored),
        patch(_PROBE, return_value=ListingProbe.CHALLENGE),
        pytest.raises(MirrorChallengeError) as error,
    ):
        resolver.try_with_fallback("github.com", listing, path=_PATH, unauth_first=True)

    message = str(error.value)
    assert message.startswith(f"{_PATH}: mirror.example.test, which git uses for github.com")
    assert "the github.com credential was not sent to it" in message
    assert message.count("Configure a git credential helper for mirror.example.test") == 1
    assert _resolutions(manager) == 0
    assert listing.tokens == [None]


def test_a_same_origin_rewrite_challenge_still_escalates_once() -> None:
    listing = _Listing(_git_failure(403))
    moved = "https://github.com/acme-mirror/widgets.git"
    with (
        patch(_REWRITE, side_effect=lambda _url, _env: moved),
        patch(_PROBE, return_value=ListingProbe.CHALLENGE) as probe_listing,
    ):
        result, manager = _run("github.com", listing)

    assert result == "refs"
    assert probe_listing.call_args.args[0] == moved
    assert manager.get_token_for_purpose.call_count == 1


@pytest.mark.parametrize(
    "rewritten",
    ["ssh://git@mirror.example.test/acme/widgets.git", "git@mirror.example.test:acme/widgets.git"],
)
def test_a_rewrite_off_https_sends_no_probe_and_no_credential(rewritten) -> None:
    listing = _Listing(_git_failure(403))
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(_REWRITE, side_effect=lambda _url, _env: rewritten),
        patch("requests.Session.send") as request,
        pytest.raises(GitHubThrottleError),
    ):
        resolver.try_with_fallback("github.com", listing, path=_PATH, unauth_first=True)

    assert request.call_count == 0
    assert _resolutions(manager) == 0
    assert listing.tokens == [None]


def test_an_unreadable_rewrite_config_sends_no_credential() -> None:
    listing = _Listing(_git_failure(403))
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(_REWRITE, side_effect=ValueError("unreadable")),
        patch("requests.Session.send") as request,
        pytest.raises(GitHubThrottleError),
    ):
        resolver.try_with_fallback("github.com", listing, path=_PATH, unauth_first=True)

    assert request.call_count == 0
    assert _resolutions(manager) == 0


def test_a_throttled_ghes_listing_resolves_no_credential() -> None:
    """#5672: GHES resolves no credential before the anonymous attempt is denied."""
    listing = _Listing(_git_failure(403))
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {"GITHUB_HOST": "ghes.example.test"}, clear=True),
        patch(_PROBE, return_value=ListingProbe.THROTTLED),
        pytest.raises(GitHubThrottleError),
    ):
        resolver.try_with_fallback("ghes.example.test", listing, path=_PATH, unauth_first=True)

    assert _resolutions(manager) == 0


def test_a_challenge_git_received_from_a_mirror_on_another_origin_resolves_nothing() -> None:
    """git's own 401 from a url.insteadOf mirror on another origin: no probe, no
    credential lookup, the mirror named with the remedy."""
    from apm_cli.core.listing_route import MirrorChallengeError

    listing = _Listing(_git_failure(401))
    resolver, manager = _resolver()
    with (
        patch.dict(os.environ, {}, clear=True),
        patch(_REWRITE, side_effect=_mirrored),
        patch(_PROBE) as probe_listing,
        pytest.raises(MirrorChallengeError) as error,
    ):
        resolver.try_with_fallback("github.com", listing, path=_PATH, unauth_first=True)

    assert probe_listing.call_count == 0
    assert _resolutions(manager) == 0
    assert listing.tokens == [None]
    assert str(error.value).count("Configure a git credential helper for mirror.example.test") == 1


def test_the_logical_listing_url_folds_the_host_case_as_before() -> None:
    """git matches ``url.<base>.insteadOf`` prefixes byte for byte, so the logical URL
    keeps main's lowercase host for a host written in capitals (#7236)."""
    from types import SimpleNamespace

    from apm_cli.core.listing_route import _effective_repository_url

    upper = _effective_repository_url(SimpleNamespace(host="GitHub.COM", port=None), "o/r", {})
    lower = _effective_repository_url(SimpleNamespace(host="github.com", port=None), "o/r", {})
    assert upper[0] == lower[0] == "https://github.com/o/r.git"
