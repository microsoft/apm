"""GHES is auth-first except the parse-failure validation fallback (#5679, QL R185c).

``install/validation.py::_validate_parse_failure_fallback`` probes the default
host's REST API anonymously first, as in v0.39.2. Under a GHES ``GITHUB_HOST``
it is the one anonymous-first GHES path: a success resolves no credential, a
challenge resolves exactly one, a rate limit resolves none. Credentials are
counted at the token-manager boundary; HTTP is answered at the session send.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest
import requests

from apm_cli.core.auth import AuthResolver
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.install.validation import _validate_parse_failure_fallback
from apm_cli.install.virtual_validation import _validate_virtual_package
from apm_cli.models.apm_package import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-host-credential-resolution", "P-LAW-auth.credentials_isolated"),
]

_GHES = "ghes.example.com"
_TOKEN = "ghp_" + "ParseFallbackSentinel".ljust(36, "0")
_REPO = "acme/rules"


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    manager.resolve_git_helper_credential.return_value = None
    return AuthResolver(token_manager=manager), manager


def _env_reads(manager: MagicMock) -> int:
    """AuthResolver's env reads (one argument); a downloader's environment setup
    reads its four purposes with an explicit env and is not a resolution."""
    return sum(1 for call in manager.get_token_for_purpose.call_args_list if len(call.args) == 1)


def _resolutions(manager: MagicMock) -> int:
    return (
        _env_reads(manager)
        + manager.resolve_credential_from_gh_cli.call_count
        + manager.resolve_credential_from_git.call_count
        + manager.resolve_git_helper_credential.call_count
    )


def _answer(status: int, headers: dict[str, str] | None = None) -> requests.Response:
    response = requests.Response()
    response.status_code = status
    response.reason = {
        200: "OK",
        401: "Unauthorized",
        403: "Forbidden",
        404: "Not Found",
        429: "Too Many Requests",
    }[status]
    response.headers.update(headers or {})
    response._content = b"{}"
    return response


class _Api:
    """Session-send seam: *anonymous* answers requests without Authorization,
    *credentialed* those with it. Records every request."""

    def __init__(self, anonymous: requests.Response, credentialed: requests.Response) -> None:
        self.anonymous, self.credentialed, self.sent = anonymous, credentialed, []

    def __call__(self, _session, request, **_kwargs):
        self.sent.append(request)
        answer = self.credentialed if "Authorization" in request.headers else self.anonymous
        answer.request, answer.url = request, request.url
        return answer


def _run(api: _Api) -> tuple[bool, MagicMock, list[str]]:
    """The parse-failure fallback under a GHES ``GITHUB_HOST``."""
    resolver, manager = _resolver()
    log: list[str] = []
    with (
        patch.dict(os.environ, {"GITHUB_HOST": _GHES}, clear=True),
        # A plain function binds as a method, so the seam receives the session.
        patch("requests.Session.send", lambda session, request, **kw: api(session, request, **kw)),
    ):
        result = _validate_parse_failure_fallback(_REPO, resolver, log.append, None)
    return result, manager, log


def _credentialed(api: _Api) -> list:
    return [r for r in api.sent if "Authorization" in r.headers]


def test_a_ghes_parse_failure_fallback_probe_that_succeeds_resolves_no_credential() -> None:
    api = _Api(_answer(200), _answer(200))
    result, manager, _log = _run(api)

    assert result is True
    assert _resolutions(manager) == 0
    assert _credentialed(api) == []
    assert api.sent and all(r.url.startswith(f"https://{_GHES}/api/v3/") for r in api.sent)


def test_a_ghes_parse_failure_fallback_challenge_resolves_exactly_one_credential() -> None:
    api = _Api(_answer(401), _answer(200))
    result, manager, _log = _run(api)

    assert result is True
    assert _resolutions(manager) == 1
    assert len(_credentialed(api)) == 1


@pytest.mark.parametrize(
    "throttle",
    [(403, {"X-RateLimit-Remaining": "0"}), (429, {})],
    ids=["403-remaining-zero", "429"],
)
def test_a_ghes_parse_failure_fallback_rate_limit_resolves_no_credential(throttle) -> None:
    api = _Api(_answer(*throttle), _answer(200))
    result, manager, _log = _run(api)

    assert result is True  # allowed through; the download step decides
    assert _resolutions(manager) == 0
    assert _credentialed(api) == []


@pytest.mark.parametrize(("credentialed", "expected"), [(200, True), (404, False)])
def test_a_ghes_parse_failure_fallback_masked_404_resolves_one_credential(
    credentialed: int, expected: bool
) -> None:
    """A private GHES repository answers 404 anonymously: one credential, then the
    repository (200) or, when it is truly missing, a failed validation."""
    api = _Api(_answer(404), _answer(credentialed))
    result, manager, _log = _run(api)

    assert _env_reads(manager) == 1
    assert len(_credentialed(api)) == 1
    assert result is expected
    # AUTH v1.6a (v0.39.2 parity): a presented token's 404 walks gh, then fill
    # only because gh yields nothing; neither found a credential to send.
    secondary = 0 if expected else 1
    assert manager.resolve_credential_from_gh_cli.call_count == secondary
    assert manager.resolve_credential_from_git.call_count == secondary


def test_a_verbose_github_com_virtual_dependency_resolves_no_credential() -> None:
    """validation.py's verbose auth line defers on public github.com: 0 resolutions."""
    resolver, manager = _resolver()
    log: list[str] = []
    with patch.dict(os.environ, {}, clear=True):
        dep = DependencyReference.parse("acme/rules/instructions/a.instructions.md")
        with patch(
            "apm_cli.deps.github_downloader.GitHubPackageDownloader.validate_virtual_package_exists",
            return_value=True,
        ):
            result = _validate_virtual_package(dep, resolver, True, log.append, str(dep), None)

    assert result is True
    assert _resolutions(manager) == 0
    assert any(line.startswith("Auth deferred: host=github.com") for line in log), log
