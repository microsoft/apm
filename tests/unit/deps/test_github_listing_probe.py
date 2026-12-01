"""A git-hidden anonymous 403 is typed by one anonymous info/refs probe (#5643, D1)."""

from __future__ import annotations

import io
import re
import subprocess
import urllib.parse
from types import SimpleNamespace

import pytest
import requests

from apm_cli.core.auth_outcome import hides_forbidden_body
from apm_cli.deps.github_rate_limit import (
    ListingProbe,
    listing_throttle_error,
    non_auth_failure_advice,
    probe_listing,
    probe_listing_url,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-github-api-throttle-classification"),
]

_GIT_403 = (
    "Cloning into '/tmp/x'...\n"
    "fatal: unable to access 'https://github.com/o/r.git/': "
    "The requested URL returned error: 403\n"
)


_REACH_AUTH = re.compile(
    r"Cannot verify that commit (?P<sha>[0-9a-f]{40}) of (?P<url>\S+) is reachable from a "
    r"branch or tag: (?P<host>\S+) requires authentication and no credential was "
    r"accepted\. Provide a token for (?P<named>\S+) \((?P<sources>[^)]*)\), then re-run\."
)


def _git_error(stderr: str) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(128, ["git", "ls-remote"], stderr=stderr)


def _answer(status: int, headers: dict[str, str] | None = None, body: bytes = b""):
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers or {})
    response._content = body
    response._content_consumed = True
    return response


@pytest.fixture(autouse=True)
def _no_url_rewrite(monkeypatch: pytest.MonkeyPatch) -> None:
    """Git applies no url.insteadOf rewrite unless a test says so."""
    monkeypatch.setattr("apm_cli.utils.git_env.effective_git_url", lambda url, _env: url)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Every request the probe sends (``wire.sent``); the answer is set per test."""
    state = SimpleNamespace(sent=[], answer=None)

    def send(self, request, **kwargs):
        state.sent.append(request)
        if isinstance(state.answer, Exception):
            raise state.answer
        state.answer.request = request
        state.answer.url = request.url
        return state.answer

    monkeypatch.setattr(requests.Session, "send", send)
    return state


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (_answer(403, body=b"You have exceeded a secondary rate limit"), ListingProbe.THROTTLED),
        (_answer(403, {"X-RateLimit-Remaining": "0"}), ListingProbe.THROTTLED),
        (_answer(403, {"Retry-After": "30"}), ListingProbe.THROTTLED),
        (_answer(429), ListingProbe.THROTTLED),
        (_answer(200), ListingProbe.OPEN),
        (_answer(401, {"WWW-Authenticate": 'Basic realm="GitHub"'}), ListingProbe.CHALLENGE),
        (_answer(401), ListingProbe.CHALLENGE),
        (_answer(403, body=b"Repository access blocked"), ListingProbe.UNKNOWN),
        (_answer(404), ListingProbe.UNKNOWN),
        (requests.exceptions.Timeout("read timed out"), ListingProbe.UNKNOWN),
        (requests.exceptions.ConnectionError("refused"), ListingProbe.UNKNOWN),
    ],
    ids=[
        "body-throttle",
        "remaining-zero",
        "retry-after",
        "429",
        "open",
        "www-authenticate",
        "401",
        "403-no-signal",
        "404",
        "timeout",
        "network",
    ],
)
def test_the_probe_types_the_anonymous_answer_and_never_sends_a_credential(
    wire: SimpleNamespace, answer: object, expected: ListingProbe
) -> None:
    wire.answer = answer

    assert probe_listing("github.com", None, "o/r") is expected

    (request,) = wire.sent
    assert "Authorization" not in request.headers
    parts = urllib.parse.urlsplit(request.url)
    assert (parts.scheme, parts.netloc, parts.path) == ("https", "github.com", "/o/r.git/info/refs")
    assert urllib.parse.parse_qs(parts.query) == {"service": ["git-upload-pack"]}


@pytest.mark.parametrize("host", ["github.com.", "GITHUB.COM", "GitHub.Com."])
def test_the_probe_asks_the_normalised_origin_for_every_host_form(
    wire: SimpleNamespace, host: str
) -> None:
    wire.answer = _answer(403, body=b"API rate limit exceeded")

    assert probe_listing(host, None, "/o/r.git/") is ListingProbe.THROTTLED

    (request,) = wire.sent
    assert urllib.parse.urlsplit(request.url).netloc == "github.com"
    assert "Authorization" not in request.headers


def test_a_probe_without_an_owner_and_repo_sends_nothing(wire: SimpleNamespace) -> None:
    assert probe_listing("github.com", None, "only-one") is ListingProbe.UNKNOWN
    assert wire.sent == []


@pytest.mark.parametrize(
    ("error", "hidden"),
    [
        (_git_error(_GIT_403), True),
        (_git_error("fatal: HTTP 403 from https://github.com/o/r.git\n"), True),
        (_git_error(_GIT_403.replace("403", "401")), False),
        (_git_error("remote: API rate limit exceeded\n" + _GIT_403), False),
        (_git_error("fatal: unable to access 'https://github.com/team-403/r.git/': x\n"), False),
        (requests.HTTPError("403", response=_answer(403)), False),
        (listing_throttle_error(ListingProbe.THROTTLED, "github.com"), False),
    ],
    ids=["git-403", "http-403", "git-401", "throttle-text", "403-in-url", "http-response", "typed"],
)
def test_only_a_git_403_without_its_body_needs_the_probe(error: object, hidden: bool) -> None:
    assert hides_forbidden_body(error) is hidden


_NON_CHALLENGE = (ListingProbe.THROTTLED, ListingProbe.OPEN, ListingProbe.UNKNOWN)


@pytest.mark.parametrize("probe", _NON_CHALLENGE)
def test_a_non_challenge_probe_stands_for_a_typed_throttle(probe: ListingProbe) -> None:
    from apm_cli.core.auth_outcome import AuthOutcomeKind, classify_auth_outcome

    error = listing_throttle_error(probe, "github.com")

    assert classify_auth_outcome(host_kind="github", error=error).kind is AuthOutcomeKind.THROTTLED
    assert error.throttle.signal == f"listing-probe-{probe.value}"


@pytest.mark.parametrize(
    ("probe", "cause"),
    [
        (ListingProbe.THROTTLED, "GitHub rate-limited the anonymous request to github.com (HTTP"),
        (ListingProbe.UNKNOWN, "GitHub refused the anonymous request to github.com (HTTP 403)"),
        (ListingProbe.OPEN, "GitHub refused the anonymous request to github.com (HTTP 403)"),
    ],
)
def test_a_withheld_listing_names_its_cause_and_the_auth_first_opt_in(
    probe: ListingProbe, cause: str
) -> None:
    """D1(b): never "network error, not an auth failure"; never a rate limit it did not see."""
    advice = non_auth_failure_advice(listing_throttle_error(probe, "github.com"), "github.com")

    assert advice.startswith(cause)
    assert "Set APM_GITHUB_AUTH_FIRST=1" in advice
    assert "network error" not in advice


def test_a_connectivity_failure_keeps_the_network_advice() -> None:
    advice = non_auth_failure_advice(requests.exceptions.ConnectionError("refused"), "github.com")

    assert advice.startswith("Could not connect to github.com (network error, not an auth failure)")


def test_a_throttled_origin_withholds_every_later_repository_without_a_new_probe(
    wire: SimpleNamespace,
) -> None:
    """QL third leg: an origin-wide rate limit covers the origin for the whole command."""
    from apm_cli.core.invocation_memo import invocation_scope

    wire.answer = _answer(403, {"X-RateLimit-Remaining": "0"})
    with invocation_scope():
        first = probe_listing("github.com", None, "o/r")
        later = probe_listing("GITHUB.COM.", None, "other/repo")

    assert (first, later) == (ListingProbe.THROTTLED, ListingProbe.THROTTLED)
    assert len(wire.sent) == 1


@pytest.mark.parametrize(
    ("answer", "throttled"),
    [
        (_answer(403, body=b"You have exceeded a secondary rate limit"), True),
        (_answer(401, {"WWW-Authenticate": 'Basic realm="GitHub"'}), False),
    ],
    ids=["throttle", "challenge"],
)
def test_a_hidden_403_on_the_reachability_listing_names_the_throttle(
    wire: SimpleNamespace, answer: object, throttled: bool
) -> None:
    """RT clone leg: never "needs network access once" for a rate limit (D1(b))."""
    from apm_cli.cache.commit_reachability import _throttled_listing

    wire.answer = answer
    url, sha = "https://github.com/o/r.git", "a" * 40

    message = _throttled_listing(sha, url, url, _git_error(_GIT_403))

    (request,) = wire.sent
    assert "Authorization" not in request.headers
    if not throttled:
        assert message is None
        return
    assert message.startswith(
        f"GitHub rate-limited the anonymous request to github.com while verifying that "
        f"commit {sha} of {url} is reachable (HTTP 403 rate limit)"
    )
    assert message.count("APM_GITHUB_AUTH_FIRST") == 1
    assert "network access" not in message


@pytest.mark.parametrize(
    ("url", "stderr", "sources"),
    [
        (
            "https://github.com/o/r.git",
            "fatal: could not read Username for 'https://github.com': terminal prompts disabled\n",
            "GITHUB_APM_PAT, GITHUB_TOKEN, GH_TOKEN, or a git credential helper",
        ),
        (
            "https://gitlab.com/o/r.git",
            "fatal: Authentication failed for 'https://gitlab.com/o/r.git/'\n",
            "GITLAB_APM_PAT, GITLAB_TOKEN, or a git credential helper",
        ),
        (
            "https://git.example.com/o/r.git",
            "fatal: Authentication failed for 'https://git.example.com/o/r.git/'\n",
            "a git credential helper",
        ),
    ],
    ids=["github-401", "gitlab-401", "generic-401"],
)
def test_a_challenged_reachability_check_is_named_as_auth_not_network(
    wire: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, url: str, stderr: str, sources: str
) -> None:
    """RT F-LF1: a private origin's 401 with no credential is an auth condition, worded
    once with the host's own token variables (from the precedence owner); naming them
    resolves nothing: 0 resolve, 0 gh, 0 credential fill, 0 requests."""
    from apm_cli.cache.commit_reachability import _unreachable_cause
    from apm_cli.core.auth import AuthResolver
    from apm_cli.core.token_manager import GitHubTokenManager

    calls: list[str] = []
    for owner, name in (
        (AuthResolver, "resolve"),
        (GitHubTokenManager, "resolve_credential_from_git"),
        (GitHubTokenManager, "resolve_git_helper_credential"),
        (GitHubTokenManager, "resolve_credential_from_gh_cli"),
        (GitHubTokenManager, "get_token_for_purpose"),
    ):
        monkeypatch.setattr(
            owner, name, lambda *_a, _name=name, **_k: calls.append(_name), raising=True
        )
    sha = "c" * 40

    message = _unreachable_cause(sha, url, url, _git_error(stderr), {})

    parsed = _REACH_AUTH.fullmatch(message or "")
    assert parsed is not None, message
    expected, reported = urllib.parse.urlsplit(url), urllib.parse.urlsplit(parsed["url"])
    assert (reported.scheme, reported.hostname, reported.path) == (
        expected.scheme,
        expected.hostname,
        expected.path,
    )
    assert parsed["sha"] == sha
    assert parsed["host"] == parsed["named"] == expected.hostname
    assert parsed["sources"] == sources
    assert calls == []
    assert wire.sent == []


def test_a_transport_failure_on_the_reachability_check_keeps_the_network_wording(
    wire: SimpleNamespace,
) -> None:
    from apm_cli.cache.commit_reachability import _unreachable_cause

    url = "https://github.com/o/r.git"
    failure = _git_error(f"fatal: unable to access '{url}/': Could not resolve host: github.com\n")

    assert _unreachable_cause("d" * 40, url, url, failure, {}) is None
    assert wire.sent == []


def test_a_throttle_git_printed_on_the_reachability_listing_needs_no_probe(
    wire: SimpleNamespace,
) -> None:
    """RT: "remote: You have exceeded a secondary rate limit" is a throttle as printed."""
    from apm_cli.cache.commit_reachability import _throttled_listing

    url, sha = "https://github.com/o/r.git", "b" * 40
    printed = _git_error("remote: You have exceeded a secondary rate limit\n" + _GIT_403)

    message = _throttled_listing(sha, url, url, printed)

    assert wire.sent == []
    assert message.startswith("GitHub rate-limited the anonymous request to github.com")
    assert f"commit {sha} of {url}" in message
    assert message.count("APM_GITHUB_AUTH_FIRST") == 1


def test_a_body_only_throttle_never_masks_another_repositorys_challenge(
    wire: SimpleNamespace,
) -> None:
    """R160 M2: repository A's body-only throttle is A's alone; repository B on the same
    origin is probed and its own 401 is a challenge (one credential, same origin)."""
    from apm_cli.core.invocation_memo import invocation_scope

    answers = iter(
        [
            _answer(403, body=b"You have exceeded a secondary rate limit"),
            _answer(401, {"WWW-Authenticate": 'Basic realm="GitHub"'}),
        ]
    )
    with invocation_scope():
        wire.answer = next(answers)
        first = probe_listing("github.com", None, "o/a")
        wire.answer = next(answers)
        later = probe_listing("github.com", None, "o/b")
        again = probe_listing("github.com", None, "o/a")

    assert (first, later, again) == (
        ListingProbe.THROTTLED,
        ListingProbe.CHALLENGE,
        ListingProbe.THROTTLED,
    )
    assert [urllib.parse.urlsplit(r.url).path for r in wire.sent] == [
        "/o/a.git/info/refs",
        "/o/b.git/info/refs",
    ]


def test_an_auth_challenge_is_typed_before_any_throttle_header(wire: SimpleNamespace) -> None:
    """R160 M1: a URL's own 401 is a challenge even when it carries rate-limit headers."""
    wire.answer = _answer(
        401, {"WWW-Authenticate": 'Basic realm="GitHub"', "X-RateLimit-Remaining": "0"}
    )

    assert probe_listing("github.com", None, "o/r") is ListingProbe.CHALLENGE


def test_the_reachability_probe_asks_the_url_git_contacts(
    wire: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R160 M4: a url.insteadOf rewrite moves the reachability probe to the mirror."""
    from apm_cli.cache.commit_reachability import _throttled_listing

    monkeypatch.setattr(
        "apm_cli.utils.git_env.effective_git_url",
        lambda url, _env: url.replace("github.com/o/", "github.com/mirror/", 1),
    )
    wire.answer = _answer(403, {"X-RateLimit-Remaining": "0"})
    url, sha = "https://github.com/o/r.git", "c" * 40

    message = _throttled_listing(sha, url, url, _git_error(_GIT_403))

    (request,) = wire.sent
    assert urllib.parse.urlsplit(request.url).path == "/mirror/r.git/info/refs"
    assert "Authorization" not in request.headers
    assert message is not None and message.count("APM_GITHUB_AUTH_FIRST") == 1


@pytest.mark.parametrize(
    "answer",
    [
        _answer(403, {"WWW-Authenticate": 'Basic realm="GitHub"', "X-RateLimit-Remaining": "0"}),
        _answer(429, {"WWW-Authenticate": 'Basic realm="GitHub"'}),
        _answer(
            403,
            {"WWW-Authenticate": 'Basic realm="GitHub"'},
            body=b"You have exceeded a secondary rate limit",
        ),
    ],
    ids=["403-remaining-zero", "429", "403-body"],
)
def test_a_throttle_with_an_auth_header_stays_a_throttle(
    wire: SimpleNamespace, answer: object
) -> None:
    """D1(a): a rate-limit answer never unlocks a credential, even with WWW-Authenticate."""
    wire.answer = answer

    assert probe_listing("github.com", None, "o/r") is ListingProbe.THROTTLED


def _pkt(line: str) -> bytes:
    data = line.encode("ascii")
    return b"%04x" % (len(data) + 4) + data


class _Raw:
    def __init__(self, body: bytes) -> None:
        self._body = io.BytesIO(body)

    def read1(self, size: int, decode_content: bool = True) -> bytes:
        return self._body.read1(size)

    def close(self) -> None:
        self._body.close()


_ADVERTISED = (
    _pkt("# service=git-upload-pack\n")
    + b"0000"
    + _pkt(f"{'a' * 40} HEAD\0multi_ack symref=HEAD:refs/heads/main\n")
    + _pkt(f"{'a' * 40} refs/heads/main\n")
    + _pkt(f"{'b' * 40} refs/tags/v1\n")
    + b"0000"
)


@pytest.mark.parametrize(
    ("answer", "reused"),
    [
        ("advertisement", True),
        ("challenge", False),
        ("dumb", False),
    ],
)
def test_the_listing_after_an_open_probe_reuses_its_advertisement(
    wire: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, answer: str, reused: bool
) -> None:
    """#5691: on the transient-403 path the probe's anonymous info/refs answer is the
    listing that follows (1 request, no Authorization); a challenge or a response that
    is not a smart-HTTP advertisement keeps git's own listing."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.utils import git_env

    if answer == "advertisement":
        response = _answer(200, {"Content-Type": "application/x-git-upload-pack-advertisement"})
        response._content_consumed = False
        response._content = False
        response.raw = _Raw(_ADVERTISED)
    elif answer == "challenge":
        response = _answer(401, {"WWW-Authenticate": 'Basic realm="GitHub"'})
    else:
        response = _answer(200, {"Content-Type": "text/plain"}, body=b"refs\n")
    wire.answer = response
    ran: list[list[str]] = []

    def git(command, **_kwargs):
        ran.append(list(command))
        return subprocess.CompletedProcess(command, 0, "from-git\n", "")

    monkeypatch.setattr(git_env, "run_git_text", git)
    url = "https://github.com/o/r.git"

    with invocation_scope():
        probe_listing_url(url)
        listed = git_env.git_remote_refs(url, env={}, options=("--tags", "--heads"))

    (request,) = wire.sent
    assert "Authorization" not in request.headers
    if reused:
        assert ran == []
        assert listed.stdout == f"{'a' * 40}\trefs/heads/main\n{'b' * 40}\trefs/tags/v1\n"
    else:
        assert len(ran) == 1
        assert listed.stdout == "from-git\n"
