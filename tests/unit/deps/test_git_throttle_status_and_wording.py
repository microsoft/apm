"""#5643 (AUTH): a git 429 is a throttle by its status; the throttle [x] names who was throttled.

(1) Git prints only "The requested URL returned error: 429" for an HTTP 429:
    status-anchored, it types THROTTLED whatever the wording. A "429" inside a
    URL, path or quoted span is never a status. On the anonymous github.com
    leg a 429 resolves no credential and the clone stops with a named [x].
(2) The throttle advice follows the presented state: an authenticated request
    that was throttled gets no APM_GITHUB_AUTH_FIRST advice.
Cost: 0 requests (classification and wording only).
"""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from apm_cli.core.auth import AuthResolver
from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome
from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.core.token_manager import GitHubTokenManager
from apm_cli.deps.github_downloader import GitHubPackageDownloader
from apm_cli.models.apm_package import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-github-api-throttle-classification")]

_URL = "https://github.com/acme/private.git/"
_GIT_429 = f"fatal: unable to access '{_URL}': The requested URL returned error: 429"
_CHALLENGE = "fatal: could not read Username for 'https://github.com': terminal prompts disabled"
_TOKEN = "ghp_" + "ThrottleWordingSentinel".ljust(32, "0")


def _git_error(stderr: str) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(128, ["git", "clone"], stderr=stderr)


@pytest.mark.parametrize("presented", [False, True], ids=["anonymous", "credential"])
def test_a_bare_git_429_is_a_throttle_by_its_status(presented: bool) -> None:
    outcome = classify_auth_outcome(
        host_kind="github", error=_git_error(_GIT_429), credential_presented=presented
    )

    assert outcome.kind is AuthOutcomeKind.THROTTLED


@pytest.mark.parametrize(
    "stderr",
    [
        "remote: Repository not found.\n"
        "fatal: repository 'https://github.com/acme/rules-429.git/' not found",
        "fatal: repository 'https://github.com/acme/429/' not found",
    ],
    ids=["429-in-repo-name", "429-in-url-path"],
)
def test_a_429_inside_a_url_never_reads_as_a_status(stderr: str) -> None:
    outcome = classify_auth_outcome(error=_git_error(stderr), credential_presented=True)

    assert outcome.kind is AuthOutcomeKind.NOT_FOUND


def test_a_429_answer_stands_alone_over_the_challenge_it_followed() -> None:
    """Own-answer precedence: the 429 is not read as the 401 it was raised after."""
    try:
        try:
            raise _git_error(_CHALLENGE)
        except subprocess.CalledProcessError:
            raise _git_error(_GIT_429)  # noqa: B904 - the implicit context is the point
    except subprocess.CalledProcessError as throttled:
        outcome = classify_auth_outcome(
            host_kind="github", error=throttled, credential_presented=True
        )

    assert outcome.kind is AuthOutcomeKind.THROTTLED


def _resolver() -> tuple[AuthResolver, MagicMock]:
    manager = MagicMock(spec=GitHubTokenManager)
    manager.setup_environment.return_value = {}
    manager.get_token_for_purpose.return_value = _TOKEN
    manager.resolve_credential_from_gh_cli.return_value = None
    manager.resolve_credential_from_git.return_value = None
    manager.resolve_git_helper_credential.return_value = None
    return AuthResolver(token_manager=manager), manager


def _presented(env: dict[str, str]) -> bool:
    for value in env.values():
        if str(value).startswith("Authorization: Basic "):
            return bool(base64.b64decode(str(value).split(" ", 2)[2]))
    return False


def _clone(anonymous: str, credentialed: str):
    """Clone github.com ``acme/private``; returns ``(error, attempts, env reads, manager)``.

    Env reads are counted at the token-manager boundary: the resolver asks for one
    purpose; the downloader's construction-time snapshot passes ``env`` and is skipped.
    """
    attempts: list[bool] = []

    def clone(url: str, env: dict[str, str], _target: Path) -> None:
        attempts.append(_presented(env))
        raise _git_error(credentialed if attempts[-1] else anonymous)

    resolver, manager = _resolver()
    with patch.dict(os.environ, {}, clear=True), invocation_scope():
        downloader = GitHubPackageDownloader(auth_resolver=resolver)
        with pytest.raises(RuntimeError) as failure:
            downloader._execute_transport_plan(
                "acme/private",
                Path("unused-target"),
                dep_ref=DependencyReference(repo_url="acme/private", reference="main"),
                clone_action=clone,
            )
    reads = sum(
        1
        for call in manager.get_token_for_purpose.call_args_list
        if len(call.args) < 2 and "env" not in call.kwargs
    )
    return str(failure.value), attempts, reads, manager


def test_an_anonymous_git_429_resolves_nothing_and_names_the_throttle() -> None:
    message, attempts, walks, manager = _clone(_GIT_429, "unused")

    assert attempts == [False]
    assert walks == 0
    assert manager.resolve_credential_from_gh_cli.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0
    assert "rate-limited the anonymous request to github.com (HTTP 429)" in message
    assert "APM_GITHUB_AUTH_FIRST=1" in message


def test_a_throttled_authenticated_request_is_named_as_authenticated() -> None:
    message, attempts, walks, manager = _clone(_CHALLENGE, _GIT_429)

    assert attempts == [False, True]
    assert walks == 1
    assert manager.resolve_credential_from_gh_cli.call_count == 0
    assert manager.resolve_credential_from_git.call_count == 0
    assert (
        "The GitHub API rate limit for github.com is exhausted for the authenticated "
        "request; retry after it resets"
    ) in message
    assert "anonymous request" not in message
    assert "APM_GITHUB_AUTH_FIRST" not in message
