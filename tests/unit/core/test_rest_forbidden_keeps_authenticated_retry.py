"""#5643 (QL private ruling on #5679 thread PRRT_kwDOPyZEpc6917UQ): only a failed git
child's body-less 403 goes to the R160 listing probe.

A REST error that carries its own status (``_GitHubRestStatusError(403)``, the
commits-API ``RuntimeError`` with ``status_code=403``) keeps the v0.39.2 path:
one credential resolution and one authenticated retry, with no probe request
and no ListingThrottledError. A git 403 whose body git hid is still typed by
the anonymous probe (0 credentials), and a throttle never resolves one (D1).
Credential resolutions are counted at the token-manager boundary; requests at
``requests.Session.send``.
"""

from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

from apm_cli.core.auth import AuthResolver
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.core.listing_route import ListingThrottledError
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.install.validation import _GitHubRestStatusError

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-github-api-throttle-classification")]

_TOKEN = "ghp_" + "RestForbiddenSentinel".ljust(32, "0")
_GIT_403 = (
    "fatal: unable to access 'https://github.com/acme/rules.git/': "
    "The requested URL returned error: 403\n"
)
_GIT_429 = _GIT_403.replace("403", "429")


def _commits_api_403() -> RuntimeError:
    error = RuntimeError("GitHub API returned HTTP 403 for acme/rules")
    error.status_code = 403
    return error


def _rest_403() -> Exception:
    return _GitHubRestStatusError(403, "Forbidden")


def _git(stderr: str) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(128, ["git", "ls-remote"], stderr=stderr)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Every probe request; the probe is answered with a rate limit."""
    state = SimpleNamespace(sent=[])

    def send(self, request, **_kwargs):
        state.sent.append(request)
        response = requests.Response()
        response.status_code = 429
        response._content = b""
        response.request, response.url = request, request.url
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    return state


def _run(anonymous_error):
    """``try_with_fallback`` on github.com acme/rules; returns (tokens seen, reads, error)."""
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    manager.resolve_git_helper_credential.return_value = None
    seen: list[str | None] = []

    def operation(token, _env):
        seen.append(token)
        if token is None:
            raise anonymous_error()
        return "listed"

    failure = None
    with patch.dict(os.environ, {}, clear=True), invocation_scope():
        resolver = AuthResolver(token_manager=manager)
        before = len(manager.get_token_for_purpose.call_args_list)
        try:
            result = resolver.try_with_fallback(
                "github.com", operation, org="acme", path="acme/rules", unauth_first=True
            )
        except Exception as exc:
            failure, result = exc, None
    reads = sum(
        1
        for call in manager.get_token_for_purpose.call_args_list[before:]
        if len(call.args) < 2 and "env" not in call.kwargs
    )
    return seen, reads, failure, result


@pytest.mark.parametrize("error", [_rest_403, _commits_api_403], ids=["rest-status", "commits-api"])
def test_a_rest_403_keeps_its_authenticated_retry(wire: SimpleNamespace, error) -> None:
    seen, reads, failure, result = _run(error)

    assert failure is None, failure
    assert result == "listed"
    assert seen == [None, _TOKEN]
    assert reads == 1
    assert wire.sent == []


def test_a_git_403_without_its_body_is_typed_by_the_probe(wire: SimpleNamespace) -> None:
    seen, reads, failure, _result = _run(lambda: _git(_GIT_403))

    assert isinstance(failure, ListingThrottledError)
    assert seen == [None]
    assert reads == 0
    assert len(wire.sent) == 1
    assert "Authorization" not in wire.sent[0].headers


def test_a_throttle_resolves_no_credential(wire: SimpleNamespace) -> None:
    seen, reads, failure, _result = _run(lambda: _git(_GIT_429))

    assert failure is not None
    assert seen == [None]
    assert reads == 0
    assert wire.sent == []
