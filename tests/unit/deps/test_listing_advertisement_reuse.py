"""#5691: the listing after an OPEN probe reuses the probe's ref advertisement.

Requests are counted at the HTTP boundary (``requests.Session.send``) and git
listings at the process boundary (``subprocess.run``); the owners run for real.
"""

from __future__ import annotations

import io
import os
import subprocess
from types import SimpleNamespace

import pytest
import requests

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.deps.github_rate_limit import ListingProbe, probe_listing_url
from apm_cli.utils.git_env import git_remote_refs

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-github-api-throttle-classification"),
]

_ADVERTISEMENT_TYPE = "application/x-git-upload-pack-advertisement"


def _pkt(line: str) -> bytes:
    data = line.encode("ascii")
    return b"%04x" % (len(data) + 4) + data


_ADVERTISED = (
    _pkt("# service=git-upload-pack\n")
    + b"0000"
    + _pkt(f"{'a' * 40} HEAD\0multi_ack symref=HEAD:refs/heads/main\n")
    + _pkt(f"{'a' * 40} refs/heads/main\n")
    + _pkt(f"{'b' * 40} refs/tags/v1\n")
    + b"0000"
)


class _Raw:
    def __init__(self, body: bytes) -> None:
        self._body = io.BytesIO(body)

    def read1(self, size: int, decode_content: bool = True) -> bytes:
        return self._body.read1(size)

    def close(self) -> None:
        self._body.close()


_EMPTY = {
    # Service header and flush only (RT's probe shape): no ref section at all.
    "empty-truncated": _pkt("# service=git-upload-pack\n") + b"0000",
    # Service header, flush, and an empty ref section.
    "empty-flushed": _pkt("# service=git-upload-pack\n") + b"0000" + b"0000",
}


def _response(kind: str) -> requests.Response:
    response = requests.Response()
    if kind == "advertisement" or kind in _EMPTY:
        response.status_code = 200
        response.headers["Content-Type"] = _ADVERTISEMENT_TYPE
        response.raw = _Raw(_ADVERTISED if kind == "advertisement" else _EMPTY[kind])
    elif kind == "challenge":
        response.status_code = 401
        response.headers["WWW-Authenticate"] = 'Basic realm="GitHub"'
        response._content = b""
    else:  # a dumb-HTTP style answer: not a smart ref advertisement
        response.status_code = 200
        response.headers["Content-Type"] = "text/plain"
        response._content = b"refs\n"
    return response


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Every HTTP request (``wire.sent``) and every git listing (``wire.listed``)."""
    state = SimpleNamespace(sent=[], listed=[], kind="advertisement")
    real_run = subprocess.run

    def send(self, request, **_kwargs):
        state.sent.append(request)
        response = _response(state.kind)
        response.request, response.url = request, request.url
        return response

    def run(command, *args, **kwargs):
        if "ls-remote" in list(command):
            state.listed.append(list(command))
            return subprocess.CompletedProcess(command, 0, "from-git\n", "")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(subprocess, "run", run)
    return state


def _plain_env(tmp_path) -> dict[str, str]:
    """No user or system git config: git applies no url.insteadOf rewrite."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }


@pytest.mark.parametrize(
    ("kind", "reused"),
    [("advertisement", True), ("challenge", False), ("dumb", False)],
)
def test_the_listing_after_an_open_probe_reuses_its_advertisement(
    wire: SimpleNamespace, tmp_path, kind: str, reused: bool
) -> None:
    """On the transient-403 path the probe's anonymous info/refs answer is the listing
    that follows: 1 request, no Authorization, no git listing. A challenge or an answer
    that is not a smart-HTTP advertisement keeps git's own listing."""
    wire.kind = kind
    url = "https://github.com/o/r.git"

    with invocation_scope():
        probe_listing_url(url)
        listed = git_remote_refs(url, env=_plain_env(tmp_path), options=("--tags", "--heads"))

    (request,) = wire.sent
    assert "Authorization" not in request.headers
    if reused:
        assert wire.listed == []
        assert listed.stdout == f"{'a' * 40}\trefs/heads/main\n{'b' * 40}\trefs/tags/v1\n"
    else:
        assert len(wire.listed) == 1
        assert listed.stdout == "from-git\n"


def test_a_credentialed_listing_never_reuses_an_anonymous_advertisement(
    wire: SimpleNamespace, tmp_path
) -> None:
    url = "https://github.com/o/r.git"
    env = {
        **_plain_env(tmp_path),
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": "Authorization: Basic eDp5",
    }

    with invocation_scope():
        probe_listing_url(url)
        listed = git_remote_refs(url, env=env, options=("--tags", "--heads"))

    assert len(wire.listed) == 1
    assert listed.stdout == "from-git\n"


@pytest.mark.parametrize(
    ("host", "probes"),
    [("git.example.com", 2), ("github.com", 1)],
    ids=["case-sensitive-host", "github"],
)
def test_repositories_that_differ_only_in_case_share_a_memo_only_on_github(
    wire: SimpleNamespace, host: str, probes: int
) -> None:
    """A case-sensitive host or mirror may serve /Org/Repo and /org/repo as two
    repositories: each gets its own probe and answer; GitHub folds case."""
    with invocation_scope():
        first = probe_listing_url(f"https://{host}/Org/Repo.git")
        second = probe_listing_url(f"https://{host}/org/repo.git")

    assert (first, second) == (ListingProbe.OPEN, ListingProbe.OPEN)
    assert len(wire.sent) == probes


@pytest.mark.parametrize("kind", sorted(_EMPTY))
def test_an_open_probe_with_no_refs_is_never_served_as_an_empty_listing(
    wire: SimpleNamespace, tmp_path, kind: str
) -> None:
    """AUTH ruling (A): an OPEN probe whose advertisement carries no ref falls back to
    git's own listing; it is never answered as "no branches or tags"."""
    wire.kind = kind
    url = "https://github.com/o/r.git"

    with invocation_scope():
        assert probe_listing_url(url) is ListingProbe.OPEN
        listed = git_remote_refs(url, env=_plain_env(tmp_path), options=("--tags", "--heads"))

    (request,) = wire.sent
    assert "Authorization" not in request.headers
    assert len(wire.listed) == 1
    assert listed.stdout == "from-git\n"
