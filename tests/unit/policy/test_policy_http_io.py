"""Policy fetches route through the origin-bounded HTTP owner (filesystem, process and CLI boundary cases)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-cached-policy-shape")]

_CANARY_USER = "canary-user"
_CANARY_PASSWORD = "canary-netrc-secret-5793"
_EXPLICIT_USER = "alice"
_EXPLICIT_PASSWORD = "explicit-url-secret-5793"
_POLICY_BODY = b"name: test-policy\nversion: '1.0'\nenforcement: warn\n"


def _capture_adapter(sent, status: int = 200):
    import requests

    def _send(_adapter, request, **_kwargs):
        sent.append(request)
        response = requests.Response()
        response.status_code = status
        response._content = _POLICY_BODY
        response.url = request.url
        response.request = request
        return response

    return _send


def _netrc_for_host_a(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    netrc = tmp_path / "netrc"
    netrc.write_text(
        f"machine host-a.example login {_CANARY_USER} password {_CANARY_PASSWORD}\n",
        encoding="utf-8",
    )
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    return netrc


def _assert_no_ambient_credential(sent, result) -> None:
    import base64

    assert result.error is None
    assert len(sent) == 1
    assert "Authorization" not in sent[0].headers
    canary_basic = base64.b64encode(f"{_CANARY_USER}:{_CANARY_PASSWORD}".encode()).decode("ascii")
    assert canary_basic not in sent[0].headers.values()
    assert _CANARY_PASSWORD not in result.source


def _assert_explicit_credential_sent(sent, result) -> None:
    import base64

    assert result.error is None
    assert len(sent) == 1
    expected = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_PASSWORD}".encode()).decode("ascii")
    assert sent[0].headers["Authorization"] == f"Basic {expected}"
    assert _EXPLICIT_PASSWORD not in result.source
    assert _CANARY_PASSWORD not in result.source
    assert expected not in result.source


def _assert_named_refusal(
    message: str,
    status: int,
    *,
    policy_flag: str = "--policy",
    selected_source: str | None = None,
) -> None:
    assert f"HTTP {status}" in message
    parsed_urls = [
        urlparse(match.group(0).rstrip(":")) for match in re.finditer(r"https://[^\s]+", message)
    ]
    assert any(
        parsed.hostname == "policy.example.com" and parsed.path == "/apm-policy.yml"
        for parsed in parsed_urls
    ), message
    assert "private raw policy URL with no explicit credential" in message
    assert "explicit credential in this URL" in message
    if selected_source == "APM_POLICY_SOURCE":
        assert "unset APM_POLICY_SOURCE and rerun this command" in message
        assert "apm config unset policy-source" not in message
        assert f"with the {policy_flag} option" not in message
    elif selected_source is not None:
        assert (
            "run 'apm config unset policy-source' to remove the user-scope policy-source "
            "setting and rerun this command" in message
        )
        assert "unset APM_POLICY_SOURCE" not in message
        assert f"with the {policy_flag} option" not in message
    else:
        assert f"forge source (owner/repo) with the {policy_flag} option" in message
        assert "unset APM_POLICY_SOURCE" not in message
        assert "apm config set policy-source" not in message


def _assert_generic_refusal(message: str) -> None:
    import base64

    assert "401" in message
    assert "private raw policy URL" not in message
    assert _EXPLICIT_PASSWORD not in message
    explicit_basic = base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_PASSWORD}".encode()).decode(
        "ascii"
    )
    assert explicit_basic not in message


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


@pytest.mark.skipif(os.name == "nt", reason="POSIX netrc permissions")
@pytest.mark.parametrize(
    "url",
    [
        "https://host-a.example/apm-policy.yml",
        "https://host-a.example:8443/apm-policy.yml",
        "https://host-b.example/apm-policy.yml",
    ],
)
def test_raw_policy_url_sends_no_ambient_netrc_canary(tmp_path, monkeypatch, url) -> None:
    """A netrc credential for host A is never sent to a raw policy URL (#5793)."""
    import requests

    from apm_cli.policy.discovery import _fetch_from_url

    _netrc_for_host_a(tmp_path, monkeypatch)
    sent: list[requests.PreparedRequest] = []
    with patch(
        "requests.adapters.HTTPAdapter.send",
        autospec=True,
        side_effect=_capture_adapter(sent),
    ):
        result = _fetch_from_url(url, tmp_path, no_cache=True)

    _assert_no_ambient_credential(sent, result)


@pytest.mark.skipif(os.name == "nt", reason="POSIX netrc permissions")
def test_raw_policy_url_keeps_explicit_url_credential_and_hides_secrets(
    tmp_path, monkeypatch
) -> None:
    """Userinfo in the URL is still sent explicitly; no secret lands in the source label."""
    import requests

    from apm_cli.policy.discovery import _fetch_from_url

    _netrc_for_host_a(tmp_path, monkeypatch)
    raw = f"https://{_EXPLICIT_USER}:{_EXPLICIT_PASSWORD}@host-a.example:8443/apm-policy.yml"
    sent: list[requests.PreparedRequest] = []
    with patch(
        "requests.adapters.HTTPAdapter.send",
        autospec=True,
        side_effect=_capture_adapter(sent),
    ):
        result = _fetch_from_url(raw, tmp_path, no_cache=True)

    _assert_explicit_credential_sent(sent, result)


@pytest.mark.parametrize("status", [401, 403])
def test_private_raw_policy_url_without_explicit_credential_gets_named_error(
    tmp_path, status
) -> None:
    """A private raw URL with no URL credential fails with the named, actionable error (#5793)."""
    import requests

    from apm_cli.policy.discovery import _fetch_from_url

    sent: list[requests.PreparedRequest] = []
    with patch(
        "requests.adapters.HTTPAdapter.send",
        autospec=True,
        side_effect=_capture_adapter(sent, status=status),
    ):
        result = _fetch_from_url(
            "https://policy.example.com/apm-policy.yml", tmp_path, no_cache=True
        )

    message = result.error or result.fetch_error or ""
    _assert_named_refusal(message, status)


def test_named_refusal_names_the_running_command_flag_and_selection() -> None:
    """One builder names the running command flag and the actual selection (#7402 review)."""
    from apm_cli.policy.discovery_support import raw_policy_url_credential_refusal

    url = "https://policy.example.com/apm-policy.yml"
    status_form = raw_policy_url_credential_refusal(401, url, url, policy_flag="--policy-source")
    assert status_form is not None
    _assert_named_refusal(status_form, 401, policy_flag="--policy-source")

    env_form = raw_policy_url_credential_refusal(403, url, url, selected_source="APM_POLICY_SOURCE")
    assert env_form is not None
    _assert_named_refusal(env_form, 403, selected_source="APM_POLICY_SOURCE")

    user_form = raw_policy_url_credential_refusal(
        401, url, url, selected_source="config policy-source"
    )
    assert user_form is not None
    _assert_named_refusal(user_form, 401, selected_source="config policy-source")


def test_rejected_explicit_url_credential_keeps_generic_error(tmp_path) -> None:
    """With an explicit URL credential, a 401 stays the generic HTTP error, not the named one."""
    import requests

    from apm_cli.policy.discovery import _fetch_from_url

    sent: list[requests.PreparedRequest] = []
    raw = f"https://{_EXPLICIT_USER}:{_EXPLICIT_PASSWORD}@policy.example.com/apm-policy.yml"
    with patch(
        "requests.adapters.HTTPAdapter.send",
        autospec=True,
        side_effect=_capture_adapter(sent, status=401),
    ):
        result = _fetch_from_url(raw, tmp_path, no_cache=True)

    message = result.error or result.fetch_error or ""
    _assert_generic_refusal(message)


@pytest.mark.skipif(os.name == "nt", reason="POSIX netrc permissions")
def test_raw_policy_fetch_leaves_no_secret_in_cache_or_error(tmp_path, monkeypatch) -> None:
    """With the cache enabled, no canary or explicit secret (plain or base64) is persisted (#5793)."""
    import base64

    import requests

    from apm_cli.policy.discovery import _fetch_from_url

    cache_root = tmp_path / "cache"
    monkeypatch.setenv("APM_CACHE_DIR", str(cache_root))
    monkeypatch.delenv("APM_NO_CACHE", raising=False)
    _netrc_for_host_a(tmp_path, monkeypatch)

    sent: list[requests.PreparedRequest] = []
    raw = f"https://{_EXPLICIT_USER}:{_EXPLICIT_PASSWORD}@host-a.example:8443/apm-policy.yml"
    with patch(
        "requests.adapters.HTTPAdapter.send",
        autospec=True,
        side_effect=_capture_adapter(sent),
    ):
        result = _fetch_from_url(raw, tmp_path, no_cache=False)

    assert result.error is None, result.error
    assert len(sent) == 1
    cache_files = [path for path in cache_root.rglob("*") if path.is_file()]
    assert cache_files, "the successful fetch wrote no cache entry to scan"
    cached_text = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore") for path in cache_files
    )

    forbidden = [
        _CANARY_PASSWORD,
        _EXPLICIT_PASSWORD,
        base64.b64encode(_CANARY_PASSWORD.encode()).decode("ascii"),
        base64.b64encode(_EXPLICIT_PASSWORD.encode()).decode("ascii"),
        base64.b64encode(f"{_CANARY_USER}:{_CANARY_PASSWORD}".encode()).decode("ascii"),
        base64.b64encode(f"{_EXPLICIT_USER}:{_EXPLICIT_PASSWORD}".encode()).decode("ascii"),
    ]
    for secret_form in forbidden:
        assert secret_form not in cached_text

    sent.clear()
    with patch(
        "requests.adapters.HTTPAdapter.send",
        autospec=True,
        side_effect=_capture_adapter(sent, status=401),
    ):
        refused = _fetch_from_url(
            "https://elsewhere.example.com/apm-policy.yml", tmp_path, no_cache=False
        )

    message = refused.error or refused.fetch_error or ""
    assert message, "the refused fetch produced no error to scan"
    for secret_form in forbidden:
        assert secret_form not in message
    cached_text = "\n".join(
        path.read_text(encoding="utf-8", errors="ignore")
        for path in cache_root.rglob("*")
        if path.is_file()
    )
    for secret_form in forbidden:
        assert secret_form not in cached_text
