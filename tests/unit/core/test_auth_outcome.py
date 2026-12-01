"""Contracts of the auth-outcome classifier and the Azure DevOps chain owner."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests

from apm_cli.core.auth import AuthResolver
from apm_cli.core.auth_chain import (
    AdoAuthChainExhaustedError,
    AuthAttemptLog,
    ado_helper_path,
    authorization_headers,
)
from apm_cli.core.auth_outcome import (
    CATALOG_HOST_KIND,
    AuthOutcomeKind,
    classify_auth_outcome,
    is_repository_not_found,
)
from apm_cli.core.token_manager import GitHubTokenManager

pytestmark = pytest.mark.unit


def _response(status: int, headers: dict[str, str] | None = None) -> SimpleNamespace:
    return SimpleNamespace(status_code=status, headers=headers or {}, history=[])


@pytest.mark.parametrize(
    ("response", "presented", "expected"),
    [
        (_response(401), True, AuthOutcomeKind.CREDENTIAL_REJECTED),
        (_response(401), False, AuthOutcomeKind.AUTH_REQUIRED),
        (_response(403), True, AuthOutcomeKind.CREDENTIAL_REJECTED),
        (
            _response(302, {"Location": "https://app.vssps.visualstudio.com/_signin?x=1"}),
            False,
            AuthOutcomeKind.AUTH_REQUIRED,
        ),
        (
            _response(302, {"Location": "https://login.microsoftonline.com/common/oauth2"}),
            True,
            AuthOutcomeKind.CREDENTIAL_REJECTED,
        ),
        (
            _response(302, {"Location": "https://elsewhere.example/path"}),
            True,
            AuthOutcomeKind.OTHER,
        ),
        (_response(200, {"Content-Type": "text/html"}), False, AuthOutcomeKind.AUTH_REQUIRED),
        (
            _response(203, {"Content-Type": "application/json"}),
            True,
            AuthOutcomeKind.CREDENTIAL_REJECTED,
        ),
        (_response(200, {"Content-Type": "application/json"}), True, AuthOutcomeKind.OK),
        (_response(404), True, AuthOutcomeKind.NOT_FOUND),
        (_response(429), True, AuthOutcomeKind.THROTTLED),
    ],
)
def test_ado_response_classification(response, presented: bool, expected) -> None:
    outcome = classify_auth_outcome(
        host_kind="ado", response=response, credential_presented=presented
    )
    assert outcome.kind is expected


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        ("fatal: could not read Username: terminal prompts disabled", True),
        ("fatal: Authentication failed for 'https://dev.azure.com/o/p/_git/r/'", True),
        ("The requested URL returned error: 403", True),
        ("remote: TF401019: The Git repository does not exist", False),
        ("fatal: unable to access: Could not resolve host: dev.azure.com", False),
        ("SSL certificate problem: unable to get local issuer certificate", False),
    ],
)
def test_ado_git_stderr_classification(error: str, expected: bool) -> None:
    outcome = classify_auth_outcome(host_kind="ado", error=error, credential_presented=True)
    assert outcome.is_auth_failure is expected


@pytest.mark.parametrize(
    ("kwargs", "verified"),
    [
        ({"response": _response(401)}, True),
        ({"error": "fatal: could not read Username: terminal prompts disabled"}, True),
        ({"error": "fatal: Authentication failed for 'https://dev.azure.com/o/'"}, True),
        ({"error": "The requested URL returned error: 401"}, True),
        ({"response": _response(403)}, False),
        ({"error": "The requested URL returned error: 403"}, False),
        ({"error": "remote: TF400813: unauthorized"}, False),
        (
            {"error": "fatal: repository 'https://dev.azure.com/o/team-401/_git/r/' not found"},
            False,
        ),
        (
            {"error": "fatal: unable to access 'https://x/team-401/': returned error: 404"},
            False,
        ),
        (
            {"error": "fatal: unable to access 'https://x/_git/http401/': returned error: 500"},
            False,
        ),
        (
            {"error": "fatal: could not read Username for 'http://proxy:3128': prompts disabled"},
            False,
        ),
        ({"error": "Received HTTP code 407 from proxy; HTTP 401"}, False),
        ({"error": "HTTP/2 403\nfatal: Authentication failed for 'https://dev.azure.com/'"}, False),
        ({"error": "HTTP/1.1 403 Forbidden; Authentication failed"}, False),
        ({"error": "HTTP/1.1 401 Unauthorized"}, True),
        (
            {
                "response": _response(
                    302, {"Location": "https://app.vssps.visualstudio.com/_signin"}
                )
            },
            False,
        ),
        ({"response": _response(203, {"Content-Type": "text/html"})}, False),
    ],
)
def test_only_a_401_for_a_presented_credential_verifies_rejection(kwargs, verified) -> None:
    """Only a verified rejection may erase a helper credential (#3765)."""
    host_info = AuthResolver.classify_host("dev.azure.com")
    presented = classify_auth_outcome(host_info=host_info, credential_presented=True, **kwargs)
    assert presented.is_auth_failure
    assert presented.is_verified_rejection is verified
    anonymous = classify_auth_outcome(host_info=host_info, credential_presented=False, **kwargs)
    assert not anonymous.is_verified_rejection


def test_rejection_naming_another_host_is_never_verified() -> None:
    """A 401 prompt for a different host never verifies the requested host's credential."""
    host_info = AuthResolver.classify_host("dev.azure.com")
    other = classify_auth_outcome(
        host_info=host_info,
        error="fatal: could not read Username for 'https://elsewhere.example': prompts disabled",
        credential_presented=True,
    )
    same = classify_auth_outcome(
        host_info=host_info,
        error="fatal: could not read Username for 'https://dev.azure.com': prompts disabled",
        credential_presented=True,
    )
    assert other.is_auth_failure and not other.is_verified_rejection
    assert same.is_verified_rejection


def test_rejection_naming_a_url_without_a_requested_host_is_never_verified() -> None:
    outcome = classify_auth_outcome(
        host_kind="ado",
        error="fatal: Authentication failed for 'https://dev.azure.com/o/'",
        credential_presented=True,
    )
    assert outcome.is_auth_failure and not outcome.is_verified_rejection


def test_rejection_on_another_port_or_scheme_is_never_verified() -> None:
    """Another port or plain HTTP is a different endpoint than the requested one."""
    with_port = AuthResolver.classify_host("dev.azure.com", port=8443)
    for url in (
        "https://dev.azure.com:443/o/",
        "https://dev.azure.com/o/",
        "http://dev.azure.com/o/",
    ):
        outcome = classify_auth_outcome(
            host_info=with_port,
            error=f"fatal: Authentication failed for '{url}'",
            credential_presented=True,
        )
        assert outcome.is_auth_failure and not outcome.is_verified_rejection, url
    same = classify_auth_outcome(
        host_info=with_port,
        error="fatal: Authentication failed for 'https://dev.azure.com:8443/o/'",
        credential_presented=True,
    )
    assert same.is_verified_rejection


def test_repository_names_never_hide_a_real_rejection() -> None:
    """A project named proxy or a repo named team-404 is a URL, not a signal."""
    outcome = classify_auth_outcome(
        host_info=AuthResolver.classify_host("dev.azure.com"),
        error="fatal: Authentication failed for 'https://dev.azure.com/o/proxy/_git/team-404/'",
        credential_presented=True,
    )
    assert outcome.is_verified_rejection


def test_401_after_a_followed_signin_redirect_is_never_verified() -> None:
    """A redirect helper without history still lands on the sign-in URL."""
    response = SimpleNamespace(
        status_code=401,
        headers={},
        history=[],
        url="https://dev.azure.com/_signin?realm=dev.azure.com",
    )
    outcome = classify_auth_outcome(host_kind="ado", response=response, credential_presented=True)
    assert outcome.is_auth_failure and not outcome.is_verified_rejection


def test_transport_errors_never_escalate() -> None:
    assert (
        classify_auth_outcome(host_kind="ado", error=requests.exceptions.ConnectionError("x")).kind
        is AuthOutcomeKind.NETWORK
    )
    assert (
        classify_auth_outcome(host_kind="ado", error=requests.exceptions.SSLError("x")).kind
        is AuthOutcomeKind.TLS
    )


def test_html_page_is_ok_outside_azure_devops() -> None:
    outcome = classify_auth_outcome(
        host_kind="github", response=_response(200, {"Content-Type": "text/html"})
    )
    assert outcome.kind is AuthOutcomeKind.OK


def test_public_github_anonymous_404_may_hide_a_private_repository() -> None:
    assert classify_auth_outcome(
        host_kind="github", response=_response(404), anonymous_leg=True
    ).is_auth_failure
    assert not classify_auth_outcome(host_kind="github", response=_response(404)).is_auth_failure


_GIT_404 = "fatal: repository 'https://github.com/o/missing.git/' not found"


@pytest.mark.parametrize(
    ("error", "not_found"),
    [
        (_GIT_404, True),
        (f"remote: Repository not found.\n{_GIT_404}", True),
        ("remote: TF401019: The Git repository with name or identifier r does not exist", True),
        (f"fatal: Authentication failed for 'https://github.com/o/r.git/'\n{_GIT_404}", False),
        ("fatal: unable to access 'https://github.com/o/r/': Could not resolve host", False),
        ("fatal: transport 'https' not allowed", False),
    ],
)
def test_repository_not_found_is_neither_network_nor_auth(error: str, not_found: bool) -> None:
    """#4199: Git's 404 wording is a missing repository, never a network error."""
    assert is_repository_not_found(RuntimeError(error)) is not_found


def test_public_github_anonymous_git_404_may_hide_a_private_repository() -> None:
    """The anonymous leg escalates on Git's 404 wording as it does on GitHub's."""
    assert classify_auth_outcome(
        host_kind="github", error=_GIT_404, anonymous_leg=True
    ).is_auth_failure


_GITLAB_404 = (
    "remote: The project you were looking for could not be found or you don't have "
    "permission to view it.\nfatal: repository 'https://gitlab.com/g/p.git/' not found"
)


@pytest.mark.parametrize(
    ("host_kind", "anonymous_leg", "credential_presented", "challenge"),
    [
        ("gitlab", True, False, True),
        ("generic", True, False, True),
        ("ghes", True, False, True),
        ("ado", True, False, False),
        ("gitlab", False, False, False),
        ("gitlab", True, True, False),
    ],
)
def test_only_a_masking_host_anonymous_leg_reads_404_as_a_challenge(
    host_kind: str, anonymous_leg: bool, credential_presented: bool, challenge: bool
) -> None:
    """#5672 R185: the provider decides; ADO and non-anonymous legs keep NOT_FOUND."""
    for error in (_GITLAB_404, None):
        outcome = classify_auth_outcome(
            host_kind=host_kind,
            error=error,
            response=None if error else _response(404),
            anonymous_leg=anonymous_leg,
            credential_presented=credential_presented,
        )
        assert outcome.is_auth_failure is challenge
        if not challenge:
            assert outcome.kind is AuthOutcomeKind.NOT_FOUND


def test_authorization_headers_use_last_active_extraheader() -> None:
    env = {
        "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_0": "http.extraheader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic stale",
        "GIT_CONFIG_KEY_1": "credential.helper",
        "GIT_CONFIG_VALUE_1": "",
        "GIT_CONFIG_KEY_2": "http.extraheader",
        "GIT_CONFIG_VALUE_2": "Authorization: Bearer fresh",
        "GIT_CONFIG_KEY_3": "http.extraheader",
        "GIT_CONFIG_VALUE_3": "Authorization: Basic beyond-count",
    }
    assert authorization_headers(env) == {"Authorization": "Bearer fresh"}
    assert authorization_headers({**env, "GIT_CONFIG_COUNT": "x"}) == {}
    assert (
        authorization_headers({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraheader"})
        == {}
    )


def test_ado_helper_path_matches_the_git_remote_path() -> None:
    assert ado_helper_path("org/proj/repo") == "org/proj/_git/repo"
    assert ado_helper_path("org/proj/_git/repo") == "org/proj/_git/repo"
    assert ado_helper_path(None) is None


@pytest.mark.parametrize("path", ["contoso/Platform/tools", "contoso/Platform/_git/tools"])
def test_legacy_visualstudio_helper_path_drops_the_host_org(path: str) -> None:
    """Git stores ``Platform/_git/tools`` for https://contoso.visualstudio.com/Platform/_git/tools."""
    assert ado_helper_path(path, "contoso.visualstudio.com") == "Platform/_git/tools"


def test_tenant_lookup_runs_once_under_concurrency(monkeypatch) -> None:
    """Parallel diagnostics share one ``az account show`` call."""
    import threading
    import time

    from apm_cli.core.azure_cli import AzureCliBearerProvider

    provider = AzureCliBearerProvider(az_command="/fixture/az")
    calls: list[int] = []

    def _slow_lookup() -> str:
        calls.append(1)
        time.sleep(0.05)
        return "tenant-0000"

    monkeypatch.setattr(provider, "_lookup_tenant_id", _slow_lookup)
    barrier = threading.Barrier(6)
    results: list[str | None] = []

    def _worker() -> None:
        barrier.wait()
        results.append(provider.get_current_tenant_id())

    threads = [threading.Thread(target=_worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert results == ["tenant-0000"] * 6
    assert len(calls) == 1


def test_ado_server_chain_skips_azure_cli(monkeypatch) -> None:
    monkeypatch.setenv("ADO_HOST", "ado.example.com")
    monkeypatch.setenv("ADO_APM_PAT", "stale")
    monkeypatch.setattr(
        "apm_cli.core.azure_cli.get_bearer_provider",
        lambda: pytest.fail("Azure DevOps Server must not consult az"),
    )
    monkeypatch.setattr(
        GitHubTokenManager, "resolve_git_helper_credential", staticmethod(lambda *a, **k: None)
    )
    attempts = AuthAttemptLog()

    def _rejected(_token, _env):
        raise RuntimeError("HTTP 401 Unauthorized")

    with pytest.raises(AdoAuthChainExhaustedError) as raised:
        AuthResolver().try_with_fallback(
            "ado.example.com", _rejected, path="coll/proj/repo", attempts=attempts
        )

    assert [a.step for a in attempts.snapshot()] == ["ADO_APM_PAT", "git credential fill"]
    assert "az CLI bearer" not in str(raised.value)
    assert raised.value.attempts is attempts


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (MagicMock(), AuthOutcomeKind.OTHER),
        (b"fatal: Authentication failed", AuthOutcomeKind.AUTH_REQUIRED),
    ],
    ids=["mock", "bytes"],
)
def test_classifier_never_raises_on_foreign_error_objects(error, expected) -> None:
    """Classification reads non-exception errors as text instead of raising."""
    outcome = classify_auth_outcome(host_info=MagicMock(), error=error)
    assert outcome.kind is expected


def test_catalog_html_page_after_redirect_is_a_sign_in() -> None:
    redirected = SimpleNamespace(
        status_code=200,
        headers={"Content-Type": "text/html; charset=utf-8"},
        history=[SimpleNamespace(status_code=302)],
    )
    direct = SimpleNamespace(status_code=200, headers={"Content-Type": "text/html"}, history=[])

    assert classify_auth_outcome(host_kind=CATALOG_HOST_KIND, response=redirected).is_auth_failure
    assert not classify_auth_outcome(host_kind=CATALOG_HOST_KIND, response=direct).is_auth_failure
    assert not classify_auth_outcome(host_kind="generic", response=redirected).is_auth_failure


class _ThrottleProbeError(Exception):
    def __init__(self, response: SimpleNamespace) -> None:
        self.response = response
        super().__init__(f"HTTP {response.status_code}")


@pytest.mark.parametrize(
    ("body", "headers", "expected"),
    (
        ("You have exceeded a secondary rate limit.", {}, "THROTTLED"),
        ("", {"X-RateLimit-Remaining": "0"}, "THROTTLED"),
        ('{"message":"Resource not accessible by integration"}', {}, "AUTH_REQUIRED"),
        ('{"message":"Bad credentials"}', {}, "AUTH_REQUIRED"),
        (
            "Resource protected by organization SAML enforcement. You must grant your "
            "Personal Access token access to this organization.",
            {},
            "AUTH_REQUIRED",
        ),
        ("Rate this repository", {}, "AUTH_REQUIRED"),
    ),
    ids=("secondary", "remaining-0", "integration", "bad-credentials", "saml", "rate-word"),
)
def test_github_403_is_a_throttle_only_on_documented_signals(
    body: str, headers: dict[str, str], expected: str
) -> None:
    """#5552 mutation partner: a non-throttle 403 still escalates exactly as before."""
    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    response = SimpleNamespace(status_code=403, headers=headers, text=body)
    outcome = classify_auth_outcome(
        host_kind="github",
        anonymous_leg=True,
        error=_ThrottleProbeError(response),
    )
    assert outcome.kind is AuthOutcomeKind[expected]


@pytest.mark.parametrize(
    "stderr",
    (
        "Cloning into '/work/throttle-cache/rules'...\n"
        "fatal: Authentication failed for 'https://github.com/acme/throttle-rules.git/'\n",
        "fatal: Authentication failed for https://github.com/acme/rate-limit-tools.git\n",
    ),
    ids=("quoted", "url"),
)
def test_a_repository_named_for_a_throttle_is_not_a_throttle(stderr: str) -> None:
    """Throttle wording in a URL or a quoted path is not a rate limit: the 401 escalates."""
    import subprocess

    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    error = subprocess.CalledProcessError(128, ["git", "clone"], output="", stderr=stderr)
    outcome = classify_auth_outcome(host_kind="github", anonymous_leg=True, error=error)

    assert outcome.kind is AuthOutcomeKind.AUTH_REQUIRED


def _raised_while_handling_a_throttle(error: BaseException) -> BaseException:
    """*error* raised inside ``except GitHubThrottleError`` (an implicit ``__context__``)."""
    from apm_cli.deps.github_rate_limit import GitHubThrottle, GitHubThrottleError

    try:
        try:
            raise GitHubThrottleError(GitHubThrottle(403, "remaining-zero"), "github.com")
        except GitHubThrottleError:
            raise error  # noqa: B904 -- the implicit context is the shape under test
    except BaseException as raised:
        return raised


def test_a_later_challenge_is_not_read_as_the_throttle_it_followed() -> None:
    """A git 401 raised while handling an earlier rate limit is a challenge (#3185)."""
    import subprocess

    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    challenge = subprocess.CalledProcessError(
        128,
        ["git", "clone"],
        output="",
        stderr="fatal: Authentication failed for 'https://github.com/acme/rules.git/'\n",
    )
    error = _raised_while_handling_a_throttle(challenge)

    assert error.__context__ is not None and error.__cause__ is None
    outcome = classify_auth_outcome(host_kind="github", anonymous_leg=True, error=error)
    assert outcome.kind is AuthOutcomeKind.AUTH_REQUIRED


def test_a_failure_without_its_own_challenge_keeps_the_throttle_it_followed() -> None:
    """D1: a wrapper with no challenge of its own still reads as the rate limit."""
    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    error = _raised_while_handling_a_throttle(RuntimeError("download failed"))

    outcome = classify_auth_outcome(host_kind="github", anonymous_leg=True, error=error)
    assert outcome.kind is AuthOutcomeKind.THROTTLED


def test_a_rest_refusal_raised_while_handling_a_throttle_is_its_own_answer() -> None:
    """W3: a REST 403 (SAML) raised in a throttle handler is classified by its own body."""
    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    response = requests.Response()
    response.status_code = 403
    response._content = (
        b'{"message": "Resource protected by organization SAML enforcement. You must '
        b'grant your Personal Access token access to this organization."}'
    )
    error = _raised_while_handling_a_throttle(requests.HTTPError(response=response))

    outcome = classify_auth_outcome(host_kind="github", anonymous_leg=True, error=error)
    assert outcome.kind is AuthOutcomeKind.AUTH_REQUIRED


def test_a_throttle_git_printed_is_still_a_throttle() -> None:
    """The URL and quoted-span rule never hides git's own ``remote:`` throttle line."""
    import subprocess

    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    error = subprocess.CalledProcessError(
        128,
        ["git", "ls-remote", "https://github.com/acme/rules.git"],
        output="",
        stderr="remote: API rate limit exceeded for 203.0.113.7.\n"
        "fatal: unable to access 'https://github.com/acme/rules.git/': "
        "The requested URL returned error: 403\n",
    )

    outcome = classify_auth_outcome(host_kind="github", anonymous_leg=True, error=error)
    assert outcome.kind is AuthOutcomeKind.THROTTLED


@pytest.mark.parametrize("public", (True, False), ids=("public-github", "managed"))
def test_a_prompt_git_could_not_answer_is_an_auth_challenge(public: bool) -> None:
    """K4: with no askpass answer, git's 401 reads "could not read Username"."""
    import subprocess

    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    error = subprocess.CalledProcessError(
        128,
        ["git", "ls-remote"],
        output="",
        stderr="fatal: could not read Username for 'https://github.com': "
        "terminal prompts disabled\n",
    )

    outcome = classify_auth_outcome(host_kind="github", anonymous_leg=public, error=error)
    assert outcome.kind is AuthOutcomeKind.AUTH_REQUIRED


def test_a_rate_limit_header_is_a_throttle_even_when_the_body_cannot_be_read() -> None:
    """The headers decide first: an unreadable streamed body never turns a confirmed
    rate limit into an auth failure."""
    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    class _Unreadable:
        status_code = 403
        headers = {"X-RateLimit-Remaining": "0"}  # noqa: RUF012 -- a fixed fake

        @property
        def text(self) -> str:
            raise requests.exceptions.ChunkedEncodingError("connection broken")

    outcome = classify_auth_outcome(
        host_kind="github",
        public_github_anonymous=True,
        error=_ThrottleProbeError(_Unreadable()),
    )
    assert outcome.kind is AuthOutcomeKind.THROTTLED
