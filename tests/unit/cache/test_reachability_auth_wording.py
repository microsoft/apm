"""RT F-LF1: a pinned-commit reachability check the origin challenged is worded as
authentication, with the host's own token variables, and naming them resolves
nothing. gh, ``git credential fill`` and HTTP are counted at their boundaries."""

from __future__ import annotations

import re
import subprocess
import urllib.parse
from types import SimpleNamespace

import pytest
import requests

from apm_cli.cache.commit_reachability import _unreachable_cause

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-github-api-throttle-classification"),
]

_REACH_AUTH = re.compile(
    r"Cannot verify that commit (?P<sha>[0-9a-f]{40}) of (?P<url>\S+) is reachable from a "
    r"branch or tag: (?P<host>\S+) requires authentication and no credential was "
    r"accepted\. Provide a token for (?P<named>\S+) \((?P<sources>[^)]*)\), then re-run\."
)


def _git_error(stderr: str) -> subprocess.CalledProcessError:
    return subprocess.CalledProcessError(128, ["git", "ls-remote"], stderr=stderr)


@pytest.fixture
def boundary(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Credential lookups (gh, ``git credential``) and HTTP requests, as attempted."""
    state = SimpleNamespace(lookups=[], sent=[])
    real_run, real_popen = subprocess.run, subprocess.Popen

    def _lookup(command) -> bool:
        argv = [str(part) for part in (command if isinstance(command, list | tuple) else [])]
        names = [part.rsplit("/", 1)[-1].rsplit("\\", 1)[-1] for part in argv]
        return "credential" in argv or any(name in {"gh", "gh.exe"} for name in names)

    def run(command, *args, **kwargs):
        if _lookup(command):
            state.lookups.append(list(command))
            raise AssertionError(f"a credential lookup ran: {command}")
        return real_run(command, *args, **kwargs)

    def popen(command, *args, **kwargs):
        if _lookup(command):
            state.lookups.append(list(command))
            raise AssertionError(f"a credential lookup ran: {command}")
        return real_popen(command, *args, **kwargs)

    def send(self, request, **_kwargs):
        state.sent.append(request)
        raise AssertionError(f"a request was sent: {request.url}")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(requests.Session, "send", send)
    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "GITLAB_APM_PAT", "GITLAB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return state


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
    boundary: SimpleNamespace, url: str, stderr: str, sources: str
) -> None:
    """A private origin's 401 with no credential is an auth condition, worded once with
    the host's own token variables (from the precedence owner): 0 gh, 0 credential
    fill, 0 requests."""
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
    assert boundary.lookups == []
    assert boundary.sent == []


def test_a_transport_failure_on_the_reachability_check_keeps_the_network_wording(
    boundary: SimpleNamespace,
) -> None:
    url = "https://github.com/o/r.git"
    failure = _git_error(
        "fatal: unable to access 'https://github.com/o/r.git/': "
        "Could not resolve host: github.com\n"
    )

    assert _unreachable_cause("d" * 40, url, url, failure, {}) is None
    assert boundary.lookups == []
    assert boundary.sent == []
