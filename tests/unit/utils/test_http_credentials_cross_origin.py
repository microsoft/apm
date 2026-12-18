"""Off-origin redirects follow only under the owner's anonymous policy (#6989).

``origin_bounded_request(cross_origin=AnonymousCrossOriginFollow(...))`` is the
one place that decides whether a redirect may leave the configured origin
(an OCI blob on a CDN): HTTPS only, plain HTTP only between loopback hosts,
the caller's ``allow_host`` hook, and no credentials for the rest of the chain.
"""

from __future__ import annotations

from urllib.parse import urlparse

import pytest

from apm_cli.utils.http_credentials import (
    AnonymousCrossOriginFollow,
    RedirectRefusedError,
    origin_bounded_request,
)

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-credential-origin-scope")]

_BASE = "https://registry.example.com/apm"


class _ScriptedResponse:
    def __init__(self, status: int, location: str | None = None) -> None:
        self.status_code = status
        self.headers = {"Location": location} if location is not None else {}

    def close(self) -> None:
        return None


class _ScriptedSession:
    """Answer each hop from a script and record what every hop carried."""

    def __init__(self, *responses: _ScriptedResponse) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def request(self, method: str, *, url: str, **kwargs: object) -> _ScriptedResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        return self._responses.pop(0)


def test_policy_follows_an_off_origin_https_hop_without_credentials() -> None:
    session = _ScriptedSession(
        _ScriptedResponse(307, "https://cdn.example.net/blob?sig=s"),
        _ScriptedResponse(302, "https://registry.example.com/apm/again"),
        _ScriptedResponse(200),
    )
    hosts: list[str] = []
    policy = AnonymousCrossOriginFollow(allow_host=lambda host: hosts.append(host) or True)

    response = origin_bounded_request(
        session,
        "GET",
        f"{_BASE}/v1/x",
        base_url=_BASE,
        headers={"Authorization": "Bearer t", "Accept": "x"},
        cross_origin=policy,
    )

    assert response.status_code == 200
    # Credentials reach the configured origin only; once the chain leaves it,
    # it stays anonymous even when it comes back.
    assert [c["headers"] for c in session.calls] == [
        {"Authorization": "Bearer t", "Accept": "x"},
        {"Accept": "x"},
        {"Accept": "x"},
    ]
    assert hosts == ["cdn.example.net"]


@pytest.mark.parametrize(
    ("allow", "location", "reason"),
    [
        (True, "http://cdn.example.net/b", "insecure-transport"),
        (False, "https://cdn.example.net/b", "host-not-allowed"),
    ],
)
def test_policy_refuses_a_hop_before_contacting_it(allow, location, reason) -> None:
    session = _ScriptedSession(_ScriptedResponse(302, location))
    policy = AnonymousCrossOriginFollow(loopback_http=True, allow_host=lambda _host: allow)

    with pytest.raises(RedirectRefusedError) as excinfo:
        origin_bounded_request(
            session,
            "GET",
            "http://127.0.0.1:5000/v2/x",
            base_url="http://127.0.0.1:5000/",
            cross_origin=policy,
        )

    assert excinfo.value.reason == reason
    assert urlparse(excinfo.value.target_origin).hostname == "cdn.example.net"
    assert len(session.calls) == 1


def test_policy_allows_plain_http_only_between_loopback_hosts() -> None:
    session = _ScriptedSession(
        _ScriptedResponse(302, "http://localhost:6000/b"), _ScriptedResponse(200)
    )

    origin_bounded_request(
        session,
        "GET",
        "http://127.0.0.1:5000/v2/x",
        base_url="http://127.0.0.1:5000/",
        cross_origin=AnonymousCrossOriginFollow(loopback_http=True),
    )

    assert [c["url"] for c in session.calls][-1] == "http://localhost:6000/b"


def test_policy_refuses_an_insecure_first_request_without_sending_it() -> None:
    session = _ScriptedSession()

    with pytest.raises(RedirectRefusedError) as excinfo:
        origin_bounded_request(
            session,
            "GET",
            "http://auth.example.com/token",
            base_url="http://auth.example.com/",
            cross_origin=AnonymousCrossOriginFollow(loopback_http=True),
        )

    assert (excinfo.value.reason, excinfo.value.response) == ("insecure-transport", None)
    assert session.calls == []


def test_legacy_follow_keeps_its_out_of_bound_reason() -> None:
    session = _ScriptedSession(_ScriptedResponse(302, "http://cdn.example.net/blob"))

    with pytest.raises(RedirectRefusedError) as excinfo:
        origin_bounded_request(
            session,
            "GET",
            "http://127.0.0.1:5000/apm/x",
            base_url="http://127.0.0.1:5000/apm",
            follow_cross_origin_without_credentials=True,
        )

    assert excinfo.value.reason == "outside-origin"
