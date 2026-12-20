"""Policy fetches route through the origin-bounded HTTP owner (filesystem, process and CLI boundary cases)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-cached-policy-shape")]


def test_url_credentials_become_an_explicit_basic_header(tmp_path) -> None:
    """A policy URL with user:pass is sent once, credentials moved to a header."""
    import base64

    import requests

    from apm_cli.policy.discovery import _fetch_from_url

    sent: list[requests.PreparedRequest] = []

    def _send(_adapter, request, **_kwargs):
        sent.append(request)
        response = requests.Response()
        response.status_code = 200
        response._content = b"name: org-policy\nversion: '1.0'\n"
        response.url = request.url
        response.request = request
        return response

    raw = "https://alice:s%40cret@policy.example.com/apm-policy.yml?sig=x"
    with patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=_send):
        result = _fetch_from_url(raw, tmp_path, no_cache=True)

    assert result.error is None
    assert len(sent) == 1
    assert sent[0].url == "https://policy.example.com/apm-policy.yml?sig=x"
    expected = base64.b64encode(b"alice:s@cret").decode("ascii")
    assert sent[0].headers["Authorization"] == f"Basic {expected}"


def test_a_silent_policy_host_is_not_contacted_again_in_the_same_command() -> None:
    """#7222: once host A times out, later fetches to A in the command fail at once,
    while host B is still asked and answers; a new command asks A again."""
    import requests

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.policy._policy_http import policy_get

    sent: list[str] = []

    def _send(_adapter, request, **_kwargs):
        host = requests.utils.urlparse(request.url).hostname
        sent.append(host)
        if host == "silent.example.com":
            raise requests.exceptions.ReadTimeout("no answer")
        response = requests.Response()
        response.status_code = 200
        response._content = b"name: org-policy\n"
        response.url = request.url
        response.request = request
        return response

    a, b = "https://silent.example.com/p.yml", "https://answers.example.com/p.yml"
    with patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=_send):
        with invocation_scope():
            for url in (a, a):
                with pytest.raises(requests.exceptions.Timeout):
                    policy_get(url)
            answers = [policy_get(b).text, policy_get(b).text]
        with invocation_scope(), pytest.raises(requests.exceptions.Timeout):
            policy_get(a)

    assert answers == ["name: org-policy\n"] * 2
    assert sent == [
        "silent.example.com",
        "answers.example.com",
        "answers.example.com",
        "silent.example.com",
    ]


def test_another_port_on_a_silent_host_is_still_asked() -> None:
    """#7222: the record is per origin; a timeout on one port leaves another port askable."""
    import requests

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.policy._policy_http import policy_get

    sent: list[str] = []

    def _send(_adapter, request, **_kwargs):
        sent.append(request.url)
        if ":8443/" in request.url:
            raise requests.exceptions.ReadTimeout("no answer")
        response = requests.Response()
        response.status_code = 200
        response._content = b"name: org-policy\n"
        response.url = request.url
        response.request = request
        return response

    silent, answering = (
        "https://policy.example.com:8443/p.yml",
        "https://policy.example.com:9443/p.yml",
    )
    with patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=_send):
        with invocation_scope():
            for _ in range(2):
                with pytest.raises(requests.exceptions.Timeout):
                    policy_get(silent)
            answer = policy_get(answering).text

    assert answer == "name: org-policy\n"
    assert sent == [silent, answering]


def test_a_refused_policy_host_is_still_asked_each_time() -> None:
    """#7222 control: only a timeout is remembered; a refused connection fails fast already."""
    import requests

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.policy._policy_http import policy_get

    sent: list[str] = []

    def _send(_adapter, request, **_kwargs):
        sent.append(request.url)
        raise requests.exceptions.ConnectionError("refused")

    with patch("requests.adapters.HTTPAdapter.send", autospec=True, side_effect=_send):
        with invocation_scope():
            for _ in range(2):
                with pytest.raises(requests.exceptions.ConnectionError) as raised:
                    policy_get("https://refused.example.com/p.yml")
                assert not isinstance(raised.value, requests.exceptions.Timeout)

    assert len(sent) == 2
