"""Command error and display text renders through the shared redactor.

PROMISE: P-OWN-user-facing-output-diagnostics -- every diagnostic and stored
setting that shows an address renders it through the shared redactor.
Whatever an address's userinfo holds, each site below shows none of it, and
ordinary text stays byte-identical.
"""

from __future__ import annotations

import json

import click
import pytest
import requests

import apm_cli.config as config_mod
from apm_cli.deps.registry.auth import lookup_name_for_url
from apm_cli.deps.registry.url_scheme import registry_url_error
from apm_cli.models.dependency.mcp import MCPDependency
from apm_cli.registry.client import redact_mcp_registry_url
from apm_cli.utils.credential_rendering import (
    redact_embedded_urls,
    redact_url_userinfo,
    render_config_value,
)
from apm_cli.utils.http_credentials import origin_label

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics"),
]

# An address with '/' in its userinfo.
_SHAPE = "https://u:Pre0q/Suf0q@host.example/apm"
_PARTS = ("Pre0q", "Suf0q")


@pytest.mark.parametrize(
    ("url", "parts"),
    [
        (_SHAPE, _PARTS),
        ("https://u:Pa0q#Ss0q@host.example/x", ("Pa0q", "Ss0q")),
        ("https://u:Pa0q?Ss0q@host.example/x?k=v", ("Pa0q", "Ss0q")),
        ("https://u:Pa0q@Ss0q@host.example/x", ("Pa0q", "Ss0q")),
        ("https://user:Tok0q@host.example/x", ("Tok0q",)),
        ("ftp://u:Pa0q/Ss0q@h.example/", ("Pa0q", "Ss0q")),
        ("https://u:1234/Rest0q@h.example", ("Rest0q", "1234")),
    ],
)
def test_userinfo_is_masked_whatever_it_holds(url: str, parts: tuple[str, ...]) -> None:
    shown = redact_url_userinfo(url)
    for part in parts:
        assert part not in shown, shown
    assert "example" in shown, shown


@pytest.mark.parametrize("text", ["https://host.example/apm/x", "Error: nothing to see, 3 failed"])
def test_text_without_userinfo_is_byte_identical(text: str) -> None:
    assert redact_url_userinfo(text) == text
    assert redact_embedded_urls(text) == text


def test_origin_label_names_only_host_and_port() -> None:
    assert origin_label(_SHAPE) == "https://host.example"


def test_registry_prefix_lookup_never_repeats_the_authority() -> None:
    with pytest.raises(ValueError) as caught:
        lookup_name_for_url("https://host.example/apm/pkg", {"corp": _SHAPE})
    for part in _PARTS:
        assert part not in str(caught.value), caught.value


def test_config_display_renders_through_the_redactor() -> None:
    shown = render_config_value("registries.corp.url", _SHAPE)
    for part in _PARTS:
        assert part not in shown, shown


def test_mcp_dependency_scheme_error_names_no_userinfo() -> None:
    with pytest.raises(ValueError) as caught:
        MCPDependency.from_dict(
            {"name": "srv", "transport": "http", "url": "ftp://u:Pa0q/Ss0q@h.example/"}
        )
    for part in ("Pa0q", "Ss0q"):
        assert part not in str(caught.value), caught.value


def test_mcp_registry_display_delegates_to_the_redactor() -> None:
    shown = redact_mcp_registry_url("https://u:1234/Rest0q@h.example")
    assert "Rest0q" not in shown and "1234" not in shown, shown


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    config_dir = tmp_path / ".apm"
    monkeypatch.setenv("APM_HOME", str(config_dir))
    config_mod._invalidate_config_cache()
    yield config_dir / "config.json"
    config_mod._invalidate_config_cache()


@pytest.mark.parametrize("url", [_SHAPE, "https://u:1234/Rest0q@h.example"])
def test_config_set_refuses_an_ambiguous_authority_and_stores_nothing(isolated_config, url) -> None:
    for setter in (
        config_mod.set_mcp_registry_url,
        lambda u: config_mod.set_registry_url("corp", u),
    ):
        with pytest.raises(ValueError) as caught:
            setter(url)
        assert "invalid authority" in str(caught.value), caught.value
        for part in (*_PARTS, "Rest0q"):
            assert part not in str(caught.value)
    stored = isolated_config.read_text(encoding="utf-8") if isolated_config.exists() else ""
    for part in (*_PARTS, "Rest0q"):
        assert part not in stored, stored


def test_a_stored_ambiguous_registry_address_is_refused_at_load(isolated_config) -> None:
    isolated_config.parent.mkdir(parents=True)
    isolated_config.write_text(json.dumps({"mcp_registry_url": _SHAPE}), encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        config_mod.get_mcp_registry_url()
    assert "invalid authority" in str(caught.value)
    for part in _PARTS:
        assert part not in str(caught.value), caught.value


def test_registry_address_owner_refuses_an_ambiguous_authority() -> None:
    error = registry_url_error("corp", _SHAPE) or ""
    assert "invalid authority" in error, error
    for part in _PARTS:
        assert part not in error, error


def _main_stderr(monkeypatch, capsys, exc: Exception) -> str:
    """Run ``apm config get x`` through ``main()``; a collaborator raises *exc*."""
    import sys

    from apm_cli.cli import main

    def boom(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr("apm_cli.commands.config._get_config_getters", boom)
    monkeypatch.setattr(sys, "argv", ["apm", "config", "get", "target"])
    with pytest.raises(SystemExit):
        main()
    return capsys.readouterr().err


def test_the_cli_backstop_keeps_ordinary_error_text_byte_identical(monkeypatch, capsys) -> None:
    from apm_cli.commands._helpers import ERROR, RESET

    message = "could not read apm.yml: 3 errors (see --verbose)"
    assert _main_stderr(monkeypatch, capsys, RuntimeError(message)) == click.unstyle(
        f"{ERROR}Error: {message}{RESET}\n"
    )


def test_the_cli_backstop_renders_error_text_through_the_redactor(monkeypatch, capsys) -> None:
    err = _main_stderr(monkeypatch, capsys, RuntimeError(f"request to {_SHAPE} failed"))
    assert "host.example" in err
    for part in _PARTS:
        assert part not in err, err


def test_click_usage_of_the_registry_flag_names_no_userinfo() -> None:
    from apm_cli.install.mcp.registry import validate_registry_url

    with pytest.raises(click.UsageError) as caught:
        validate_registry_url("https://u:1234/Rest0q@h.example")
    assert "Rest0q" not in str(caught.value.message), caught.value.message


# Per entry point, what main does with each authority shape decides the verdict:
# '/', '?' or '#' before the last '@' cannot be used on main, so it
# is refused; an extra '@' in the userinfo works on main, so it warns and proceeds.
_REFUSED = {
    "slash": "https://u:Pa0q/Ss0q@reg.example/apm",
    "digits-first": "https://u:12/Ss0q@reg.example/apm",
    "query": "https://u:Pa0q?Ss0q@reg.example/apm",
    "fragment": "https://u:Pa0q#Ss0q@reg.example/apm",
}
_WARNED = "https://u:Pa0q@Ss0q@reg.example/apm"
_SEGMENTS = ("pa0q", "ss0q")


def _entry_points(isolated_config):
    from apm_cli.deps.registry.auth import RegistryAuthContext
    from apm_cli.deps.registry.client import RegistryClient
    from apm_cli.install.mcp.registry import validate_registry_url

    def stored(url):
        isolated_config.parent.mkdir(parents=True, exist_ok=True)
        isolated_config.write_text(json.dumps({"mcp_registry_url": url}), encoding="utf-8")
        config_mod._invalidate_config_cache()
        return config_mod.get_mcp_registry_url()

    def declared(url):
        error = registry_url_error("corp", url)
        if error is not None:
            raise ValueError(error)

    auth = RegistryAuthContext(registry_name="corp", token=None, username=None, password=None)
    return {
        "config load": stored,
        "--registry": validate_registry_url,
        "registries url": declared,
        "transport": lambda url: RegistryClient(url, auth),
    }


@pytest.mark.parametrize("shape", sorted(_REFUSED))
@pytest.mark.parametrize("entry", ["config load", "--registry", "registries url", "transport"])
def test_address_entry_points_refuse_what_main_cannot_use(isolated_config, shape, entry) -> None:
    with pytest.raises((ValueError, click.UsageError)) as caught:
        _entry_points(isolated_config)[entry](_REFUSED[shape])
    text = str(getattr(caught.value, "message", caught.value)).lower()
    assert "percent-encode" in text, text
    for segment in _SEGMENTS:
        assert segment not in text, text


@pytest.mark.parametrize("entry", ["config load", "registries url"])
def test_address_entry_points_warn_and_proceed_on_an_extra_at(
    isolated_config, capsys, entry
) -> None:
    address = _WARNED.replace("://u:", f"://{entry.split()[0]}:")
    _entry_points(isolated_config)[entry](address)
    err = capsys.readouterr().err
    assert "%40" in err, err
    for segment in _SEGMENTS:
        assert segment not in err.lower(), err
    assert "ss0q" not in redact_url_userinfo(address).lower()


def test_entry_points_main_already_refuses_keep_their_refusal(isolated_config) -> None:
    from apm_cli.deps.registry.auth import RegistryAuthContext
    from apm_cli.deps.registry.client import RegistryClient

    with pytest.raises(ValueError, match="embedded credentials"):
        config_mod.set_mcp_registry_url(_WARNED)
    from apm_cli.install.mcp.registry import validate_registry_url

    with pytest.raises(click.UsageError, match="embedded credentials"):
        validate_registry_url(_WARNED)
    auth = RegistryAuthContext(registry_name="corp", token=None, username=None, password=None)
    with pytest.raises(ValueError, match="must not contain credentials"):
        RegistryClient(_WARNED, auth)


class _Unreachable(requests.Session):
    def request(self, *_args, **_kwargs):
        raise requests.ConnectionError(f"Max retries exceeded with url: {_REFUSED['slash']}/v0")


def test_registry_and_publish_errors_name_no_address_part() -> None:
    from apm_cli.commands.publish import _handle_publish_error
    from apm_cli.deps.registry.auth import RegistryAuthContext
    from apm_cli.deps.registry.client import RegistryClient, RegistryError

    auth = RegistryAuthContext(registry_name="corp", token=None, username=None, password=None)
    client = RegistryClient("https://reg.example", auth, session=_Unreachable())
    with pytest.raises(RegistryError) as raised:
        client._request("GET", "/v0/packages")
    with pytest.raises(click.ClickException) as shown:
        _handle_publish_error(raised.value, "o", "r", "1.0.0", "corp", "https://reg.example")
    for text in (str(raised.value).lower(), shown.value.format_message().lower()):
        for segment in _SEGMENTS:
            assert segment not in text, text


def test_install_with_a_registry_flag_shows_no_address_part(tmp_path, monkeypatch) -> None:
    from click.testing import CliRunner

    from apm_cli.cli import cli

    (tmp_path / "apm.yml").write_text("name: demo\nversion: 1.0.0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        cli,
        ["install", "--mcp", "srv", "--target", "copilot", "--registry", _REFUSED["digits-first"]],
    )
    for stream in (result.stdout, result.stderr):
        for segment in _SEGMENTS:
            assert segment not in stream.lower(), stream


class _Shown:
    """A non-string value whose text holds an address."""

    def __str__(self) -> str:
        return _SHAPE


@pytest.mark.parametrize("value", [42, _Shown()], ids=["int", "object"])
def test_every_entry_point_accepts_any_value(value) -> None:
    from apm_cli.utils.credential_rendering import authority_problem, authority_verdict

    for shown in (redact_url_userinfo(value), redact_embedded_urls(value)):
        assert isinstance(shown, str)
        for part in _PARTS:
            assert part not in shown, shown
    assert redact_mcp_registry_url(value) is not None
    verdict = authority_verdict(value)
    assert verdict == ("refuse" if isinstance(value, _Shown) else None)
    problem = authority_problem("probe", value) or ""
    for part in _PARTS:
        assert part not in problem, problem
