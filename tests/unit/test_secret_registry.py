"""No resolved credential value is ever printed: every resolution point registers
the value with one registry, and the redaction owner masks it (#6768).

The mutation cell resolves a random secret that matches NO credential shape, so
only the registry can keep it out of output. Each resolution point is driven
through its real code with only the outside world (env, subprocess) stubbed.
"""

from __future__ import annotations

import base64
import secrets
import subprocess
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from tests.utils.credential_popen import credential_popen

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics"),
]


def _random_secret() -> str:
    """A value no credential pattern recognises; '+', '/' and '=' change when URL-encoded."""
    return f"q{secrets.token_hex(5)}+{secrets.token_hex(4)}/z{secrets.token_hex(3)}="


def _redact(text: str) -> str:
    from apm_cli.utils.credential_rendering import redact_secrets

    return redact_secrets(text)


def _sentence(value: str) -> str:
    return f"fetch failed: remote replied {value} at step 2 (exit 128)"


def _env_precedence(monkeypatch, secret: str) -> None:
    from apm_cli.core.token_manager import GitHubTokenManager

    GitHubTokenManager().get_token_for_purpose("modules", env={"GITHUB_APM_PAT": secret})


def _git_credential_fill(monkeypatch, secret: str) -> None:
    from apm_cli.core import token_manager

    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=f"username=alice\npassword={secret}\n")

    # The credential child runs through Popen (run_credential_command, #5490).
    monkeypatch.setattr(subprocess, "Popen", credential_popen(fake_run))
    token_manager.GitHubTokenManager.resolve_git_helper_credential("git.example.com")


def _git_credential_fill_token_username(monkeypatch, secret: str) -> None:
    """Copilot token_manager:373: a helper returns the token as the username beside a
    dummy password, as Git sends it in a Basic header."""
    from apm_cli.core import token_manager

    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=f"username={secret}\npassword=x-oauth-basic\n")

    # The credential child runs through Popen (run_credential_command, #5490).
    monkeypatch.setattr(subprocess, "Popen", credential_popen(fake_run))
    token_manager.GitHubTokenManager.resolve_git_helper_credential("git.example.com")


def _gh_auth_token(monkeypatch, secret: str) -> None:
    from apm_cli.core import token_manager

    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=f"{secret}\n", stderr="")

    monkeypatch.setattr(token_manager.subprocess, "run", fake_run)
    token_manager.GitHubTokenManager.resolve_credential_from_gh_cli("github.com")


def _resolver_per_org_env(monkeypatch, secret: str) -> None:
    from apm_cli.core.auth import AuthResolver

    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_APM_PAT_ACME", secret)
    AuthResolver().resolve("github.com", "acme")


def _resolver_ado_pat(monkeypatch, secret: str) -> None:
    from apm_cli.core.auth import AuthResolver

    monkeypatch.setenv("ADO_APM_PAT", secret)
    AuthResolver().resolve("dev.azure.com", "acme")


def _azure_cli_bearer(monkeypatch, secret: str) -> None:
    from apm_cli.core.azure_cli import AzureCliBearerProvider

    provider = AzureCliBearerProvider()
    monkeypatch.setattr(provider, "is_available", lambda: True)
    monkeypatch.setattr(provider, "_run_get_access_token", lambda: (secret, None))
    provider.get_bearer_token()


def _catalog_credential(monkeypatch, secret: str) -> None:
    from apm_cli.core.catalog_credentials import (
        CatalogCredentialVariables,
        resolve_catalog_credential,
    )

    variables = CatalogCredentialVariables.for_name("corp")
    resolve_catalog_credential(
        marketplace="corp",
        binding_url="https://catalog.example.com/index.json",
        peer_names=(),
        environ={variables.user: "alice", variables.password: secret},
    )


def _registry_proxy(monkeypatch, secret: str) -> None:
    from apm_cli.deps.registry_proxy import RegistryConfig

    monkeypatch.setenv("PROXY_REGISTRY_URL", "https://proxy.example.com/artifactory/api")
    monkeypatch.setenv("PROXY_REGISTRY_TOKEN", secret)
    RegistryConfig.from_env()


def _package_registry_token(monkeypatch, secret: str) -> None:
    from apm_cli.deps.registry.auth import registry_token_env_var, resolve_registry_token

    monkeypatch.setenv(registry_token_env_var("corp-main"), secret)
    resolve_registry_token("corp-main")


def _url_userinfo(monkeypatch, secret: str) -> None:
    from apm_cli.utils.http_credentials import split_url_credentials

    split_url_credentials(f"https://alice:{quote(secret, safe='')}@registry.example.com/simple")


def _url_username_only(monkeypatch, secret: str) -> None:
    from apm_cli.utils.http_credentials import split_url_credentials

    split_url_credentials(f"https://{quote(secret, safe='')}@registry.example.com/simple")


def _url_token_username_dummy_password(monkeypatch, secret: str) -> None:
    from apm_cli.utils.http_credentials import split_url_credentials

    split_url_credentials(f"https://{quote(secret, safe='')}:x-oauth-basic@registry.example.com/")


def _github_mcp_compatibility_token(monkeypatch, secret: str) -> None:
    from apm_cli.core.auth import AuthResolver

    for name in ("GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "GITHUB_COPILOT_PAT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GITHUB_PERSONAL_ACCESS_TOKEN", secret)
    resolver = AuthResolver()
    monkeypatch.setattr(
        resolver._token_manager, "get_token_for_purpose", lambda *a, **k: None, raising=False
    )
    resolver.resolve_github_mcp_token()


def _registry_basic_username_token(monkeypatch, secret: str) -> None:
    from apm_cli.deps.registry.auth import _env_key_pass, _env_key_user, resolve_registry_basic

    monkeypatch.setenv(_env_key_user("corp-main"), secret)
    monkeypatch.setenv(_env_key_pass("corp-main"), "")
    resolve_registry_basic("corp-main")


def _catalog_username_token(monkeypatch, secret: str) -> None:
    import contextlib

    from apm_cli.core.catalog_credentials import (
        CatalogCredentialVariables,
        resolve_catalog_credential,
    )

    variables = CatalogCredentialVariables.for_name("corp")
    with contextlib.suppress(Exception):  # registration happens before validation
        resolve_catalog_credential(
            marketplace="corp",
            binding_url="https://catalog.example.com/index.json",
            peer_names=(),
            environ={variables.user: secret, variables.password: ""},
        )


_RESOLUTION_POINTS = {
    "token_manager env precedence": _env_precedence,
    "git credential fill": _git_credential_fill,
    "git credential fill token username with a dummy password": (
        _git_credential_fill_token_username
    ),
    "gh auth token": _gh_auth_token,
    "AuthResolver per-org env": _resolver_per_org_env,
    "AuthResolver ADO_APM_PAT": _resolver_ado_pat,
    "Azure CLI bearer": _azure_cli_bearer,
    "catalog credential": _catalog_credential,
    "registry proxy token": _registry_proxy,
    "package registry token": _package_registry_token,
    "URL userinfo": _url_userinfo,
    "URL username-only token": _url_username_only,
    "URL token username with a dummy password": _url_token_username_dummy_password,
    "GitHub MCP compatibility token": _github_mcp_compatibility_token,
    "registry Basic username-only token": _registry_basic_username_token,
    "catalog Basic username-only token": _catalog_username_token,
}


@pytest.mark.parametrize("point", sorted(_RESOLUTION_POINTS))
def test_a_resolved_secret_of_no_known_shape_never_reaches_output(monkeypatch, point):
    secret = _random_secret()
    assert _redact(_sentence(secret)) == _sentence(secret), "the secret must match no pattern"
    _RESOLUTION_POINTS[point](monkeypatch, secret)
    shown = _redact(_sentence(secret))
    assert secret not in shown, shown
    assert shown == _sentence("[REDACTED]")


def test_every_form_apm_builds_from_a_secret_is_masked(monkeypatch):
    secret = "q7f3a91c0e+5d2b8e44/zc19a0b="
    forms = [
        quote(secret, safe=""),
        base64.b64encode(f"x-access-token:{secret}".encode()).decode(),
        base64.b64encode(f"oauth2:{secret}".encode()).decode(),
        base64.b64encode(f"alice:{secret}".encode()).decode(),
        base64.b64encode(f":{secret}".encode()).decode(),
    ]
    for form in forms:
        assert _redact(f"sent {form} to the remote") == f"sent {form} to the remote", form
    _git_credential_fill(monkeypatch, secret)
    for form in forms:
        assert _redact(f"sent {form} to the remote") == "sent [REDACTED] to the remote", form


def test_a_username_only_url_credential_masks_its_transmitted_basic_form(monkeypatch):
    """Copilot secret_registry:45: https://<token>@host sends Basic base64("<token>:")."""
    secret = _random_secret()
    sent = base64.b64encode(f"{secret}:".encode()).decode()
    assert _redact(f"sent {sent} to the remote") == f"sent {sent} to the remote"

    _url_username_only(monkeypatch, secret)

    assert _redact(f"sent {sent} to the remote") == "sent [REDACTED] to the remote"
    assert _redact(_sentence(secret)) == _sentence("[REDACTED]")


def test_a_value_shorter_than_eight_characters_is_never_masked(monkeypatch):
    _env_precedence(monkeypatch, "q1+2/3=")
    text = "the q1+2/3= step and q1+2/3=x stay as written"
    assert _redact(text) == text


def test_a_run_without_credentials_renders_every_byte(monkeypatch):
    text = "[x] Could not reach https://example.com/acme/repo (exit 128)\n"
    assert _redact(text) == text
    from apm_cli.utils import secret_registry

    assert secret_registry.registered_secret_count() == 0


def _console_sink(monkeypatch, text: str) -> str:
    import io

    from apm_cli.utils import console

    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    console._reset_console()
    console._rich_echo(text)
    console._reset_console()
    return out.getvalue()


def _logging_sink(monkeypatch, text: str) -> str:
    import io
    import logging

    from apm_cli.core.auth_outcome import SecretRedactionFilter

    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.addFilter(SecretRedactionFilter())
    logger = logging.getLogger("apm_cli.test_secret_registry")
    logger.addHandler(handler)
    try:
        logger.warning("%s", text)
    finally:
        logger.removeHandler(handler)
    return out.getvalue()


def _json_sink(monkeypatch, text: str) -> str:
    import io

    from apm_cli.core import json_envelope

    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    json_envelope.emit({"errors": [{"message": text}]})
    return out.getvalue()


def _git_stderr_sink(monkeypatch, text: str) -> str:
    from apm_cli.utils.git_env import redact_git_diagnostic

    return redact_git_diagnostic(text)


def _process_stream_sink(monkeypatch, text: str) -> str:
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream

    out = io.StringIO()
    _MaskingStream(out).write(text)
    return out.getvalue()


def _script_log_sink(monkeypatch, text: str) -> str:
    import tempfile
    from pathlib import Path

    from apm_cli.core.script_executors import _append_to_script_log

    home = Path(tempfile.mkdtemp(prefix="apm-scripts-log-"))
    monkeypatch.setenv("APM_HOME", str(home))
    _append_to_script_log("post-install", "command", "echo", stdout=text, exit_code=0)
    return "".join(p.read_text(encoding="utf-8") for p in home.rglob("scripts.log"))


_SINKS = {
    "scripts.log": _script_log_sink,
    "console helper": _console_sink,
    "logging filter": _logging_sink,
    "JSON document": _json_sink,
    "captured git stderr": _git_stderr_sink,
    "process output stream": _process_stream_sink,
}


@pytest.mark.parametrize("sink", sorted(_SINKS))
@pytest.mark.parametrize("point", sorted(_RESOLUTION_POINTS))
def test_a_resolved_secret_never_reaches_any_sink(monkeypatch, point, sink):
    secret = _random_secret()
    _RESOLUTION_POINTS[point](monkeypatch, secret)
    shown = _SINKS[sink](monkeypatch, _sentence(secret))
    assert shown, "the sink wrote nothing"
    assert secret not in shown, shown


@pytest.mark.parametrize("sink", sorted(_SINKS))
def test_a_sink_without_credentials_writes_every_byte(monkeypatch, sink):
    text = _sentence("q-plain-word")
    assert text in _SINKS[sink](monkeypatch, text)


def test_a_secret_json_escapes_is_masked_in_the_json_document(monkeypatch):
    secret = 'q7f3a"91c0e\\5d2b8e44'
    _env_precedence(monkeypatch, secret)
    shown = _json_sink(monkeypatch, _sentence(secret))
    assert "7f3a" not in shown, shown


@pytest.mark.parametrize("point", sorted(_RESOLUTION_POINTS))
def test_a_raw_print_of_a_resolved_secret_is_masked_by_the_process_stream(monkeypatch, point):
    """The 311 ratcheted direct print/echo sites write through the stream cli.main installs."""
    import io

    from apm_cli.utils.credential_rendering import mask_process_output

    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    mask_process_output()
    secret = _random_secret()
    _RESOLUTION_POINTS[point](monkeypatch, secret)
    print(_sentence(secret))
    assert out.getvalue() == _sentence("[REDACTED]") + "\n"


def test_a_registry_still_being_imported_masks_nothing_and_never_raises(monkeypatch):
    """Parallel resolution: one thread imports the registry while another renders output."""
    import sys
    import types

    from apm_cli.utils.credential_rendering import redact_secrets

    monkeypatch.setitem(sys.modules, "apm_cli.utils.secret_registry", types.ModuleType("partial"))
    text = _sentence("q-plain-word")
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    "secret",
    ["12345678", 'q7f3a91c",":z+9/=', "q7f3a91c\\n\\t}{"],
    ids=["numeric", "json-punctuation", "escapes"],
)
def test_the_json_document_stays_valid_json_when_a_secret_collides(monkeypatch, secret):
    """Copilot json_envelope:267: masking is JSON-aware, so a numeric field equal to a
    secret or a secret holding JSON punctuation never breaks the document."""
    import io
    import json

    from apm_cli.core import json_envelope
    from apm_cli.utils.credential_rendering import _MaskingStream

    _git_credential_fill(monkeypatch, secret)
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", _MaskingStream(out))
    doc = {"count": int(secret) if secret.isdigit() else 3, "message": f"x {secret} y", secret: 1}

    json_envelope.emit(doc)

    shown = out.getvalue()
    parsed = json.loads(shown)
    assert secret not in shown, shown
    assert parsed["message"] == "x [REDACTED] y"
    assert "[REDACTED]" in parsed


def _split_writes(secret: str, at: int, prefix: str = "token: ") -> str:
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream

    out = io.StringIO()
    stream = _MaskingStream(out)
    text = f"{prefix}{secret} done\n"
    stream.write(text[: len(prefix) + at])
    stream.write(text[len(prefix) + at :])
    stream.drain()
    return out.getvalue()


def test_a_secret_split_across_two_writes_is_masked_at_every_offset(monkeypatch):
    """Copilot credential_rendering:1216: a resolved value split at any byte between two
    write() calls never reaches the underlying stream."""
    secret = _random_secret()
    _git_credential_fill(monkeypatch, secret)

    shown = [_split_writes(secret, at) for at in range(1, len(secret))]

    assert all(secret not in s and s == "token: [REDACTED] done\n" for s in shown), shown


def test_writelines_masks_a_secret_split_across_lines_items(monkeypatch):
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream

    secret = _random_secret()
    _git_credential_fill(monkeypatch, secret)
    out = io.StringIO()
    stream = _MaskingStream(out)

    stream.writelines(["a ", secret[:5], secret[5:], " b\n"])
    stream.drain()

    assert out.getvalue() == "a [REDACTED] b\n"


def test_a_write_that_cannot_end_inside_a_secret_is_forwarded_at_once(monkeypatch):
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream

    _git_credential_fill(monkeypatch, "q7f3a91c0e+5d2b8e44/zc19a0b=")
    out = io.StringIO()
    stream = _MaskingStream(out)

    stream.write("plain progress line\n")

    assert out.getvalue() == "plain progress line\n"


def test_an_env_credential_never_reaches_the_json_document(monkeypatch):
    """Copilot json_envelope:269: --json output goes through the one masking owner with
    the full set; an opaque GITHUB_APM_PAT that no resolver registered is masked by value."""
    import io
    import json

    from apm_cli.core import json_envelope
    from apm_cli.utils.credential_rendering import _MaskingStream

    pat = _random_secret()
    monkeypatch.setenv("GITHUB_APM_PAT", pat)
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", _MaskingStream(out))

    json_envelope.emit({"errors": [{"message": f"remote replied {pat}"}]})

    shown = out.getvalue()
    assert pat not in shown, shown
    assert json.loads(shown)["errors"][0]["message"] == "remote replied [REDACTED]"


def _stream_out(writes: list[str]) -> str:
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream

    out = io.StringIO()
    stream = _MaskingStream(out)
    for chunk in writes:
        stream.write(chunk)
    stream.drain()
    return out.getvalue()


def test_a_self_overlapping_secret_is_never_split_by_the_holdback(monkeypatch):
    """Copilot credential_rendering:1280: with "abcabcabc" registered, no write emits
    any part of it: written whole, split at every offset, repeated or overlapping."""
    secret = "abcabcabc"
    _git_credential_fill(monkeypatch, secret)

    whole = _stream_out([secret])
    split = [_stream_out([secret[:at], secret[at:]]) for at in range(1, len(secret))]
    repeated = _stream_out(["x ", secret, " y ", secret, " z\n"])
    overlapping = _stream_out(["pre ", "abcabcabcabc", " post\n"])

    assert whole == "[REDACTED]"
    assert set(split) == {"[REDACTED]"}, split
    assert repeated == "x [REDACTED] y [REDACTED] z\n"
    assert overlapping == "pre [REDACTED] post\n"


@pytest.mark.parametrize(
    "point", ["registry Basic username-only token", "catalog Basic username-only token"]
)
def test_a_username_only_basic_pair_masks_its_sent_form(monkeypatch, point):
    """Copilot registry/auth:136 and catalog_credentials:198: base64("<token>:") too."""
    secret = _random_secret()
    sent = base64.b64encode(f"{secret}:".encode()).decode()

    _RESOLUTION_POINTS[point](monkeypatch, secret)

    assert _redact(f"sent {sent} to the remote") == "sent [REDACTED] to the remote"


def test_drain_masks_a_held_suffix_registered_after_it_was_held(monkeypatch):
    """Copilot credential_rendering:1298: the held suffix is masked again at drain."""
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream
    from apm_cli.utils.secret_registry import register_secret

    first = "abcdefgh12345678"
    _git_credential_fill(monkeypatch, first)
    out = io.StringIO()
    stream = _MaskingStream(out)
    stream.write("x abcdefgh")  # held: a prefix of the registered form
    register_secret("abcdefgh")  # a credential resolved later

    stream.drain()

    assert out.getvalue() == "x [REDACTED]", out.getvalue()


def test_a_token_username_with_a_dummy_password_masks_the_token_and_its_sent_pair(monkeypatch):
    """Copilot secret_registry:52: ``<token>:x-oauth-basic@host`` sends the token as the user."""
    secret = _random_secret()
    sent = base64.b64encode(f"{secret}:x-oauth-basic".encode()).decode()

    _url_token_username_dummy_password(monkeypatch, secret)

    for form in (secret, quote(secret, safe=""), sent):
        assert _redact(f"sent {form} to the remote") == "sent [REDACTED] to the remote", form


def test_a_well_known_basic_user_beside_a_password_is_never_masked(monkeypatch):
    from apm_cli.utils.secret_registry import register_userinfo

    register_userinfo("x-access-token", _random_secret())

    assert _redact("user x-access-token") == "user x-access-token"


def test_an_account_name_beside_a_real_password_stays_visible(monkeypatch):
    """QL on #6770 FXzuI: only a username beside an empty or known-dummy password, or a
    token-shaped one, is a secret; an account name beside its real password is not."""
    from apm_cli.utils.secret_registry import register_userinfo

    password = _random_secret()
    register_userinfo("danielmeppiel", password)

    assert _redact(f"user danielmeppiel pass {password}") == "user danielmeppiel pass [REDACTED]"


def test_a_token_shaped_username_beside_a_real_password_is_masked(monkeypatch):
    from apm_cli.utils.secret_registry import register_userinfo

    token = "ghp_" + secrets.token_hex(18)
    register_userinfo(token, _random_secret())

    assert token not in _redact(f"user {token}")


def test_a_mixed_quote_secret_logged_with_repr_is_masked(monkeypatch):
    """Copilot secret_registry:38: %r escapes one quote of a token holding both, so
    the repr-escaped body is a form of the secret the registry masks by value."""
    secret = f"q{secrets.token_hex(4)}'x\"{secrets.token_hex(4)}"
    _env_precedence(monkeypatch, secret)

    shown = _redact(f"retrying with value={secret!r}")

    assert repr(secret)[1:-1] not in shown, shown
    assert shown == "retrying with value='[REDACTED]'", shown


def test_click_echo_over_an_ascii_stream_never_writes_a_secret(monkeypatch):
    """Copilot credential_rendering:1330: Click rebuilds an ASCII stdout over its buffer."""
    import io

    import click

    from apm_cli.utils.credential_rendering import mask_process_output

    raw = io.BytesIO()
    monkeypatch.setattr("sys.stdout", io.TextIOWrapper(raw, encoding="ascii", write_through=True))
    monkeypatch.setattr("sys.stderr", io.StringIO())
    mask_process_output()
    secret = _random_secret()
    _env_precedence(monkeypatch, secret)

    click.echo(_sentence(secret))
    click.echo(_sentence(secret).encode())

    written = raw.getvalue()
    assert secret.encode() not in written, written
    # Windows' text layer may end a line with CRLF; the content is what is checked.
    assert written.replace(b"\r\n", b"\n") == (_sentence("[REDACTED]") + "\n").encode() * 2


def test_click_never_hands_a_masked_stream_to_its_windows_console_writer(monkeypatch):
    """Copilot credential_rendering:1330: Click's Windows console writer bypasses sys.stdout."""
    import io

    import click
    from click import _compat

    from apm_cli.utils.credential_rendering import mask_process_output

    console = io.StringIO()  # what WriteConsoleW would put on the screen
    monkeypatch.setattr(_compat, "_get_windows_console_stream", lambda f, enc, err: console)
    out = io.StringIO()
    monkeypatch.setattr("sys.stdout", out)
    monkeypatch.setattr("sys.stderr", io.StringIO())
    mask_process_output()
    secret = _random_secret()
    _env_precedence(monkeypatch, secret)

    click.echo(_sentence(secret))

    assert secret not in console.getvalue() + out.getvalue()
    assert out.getvalue() == _sentence("[REDACTED]") + "\n"


def test_click_private_console_hook_keeps_the_contract_the_masker_routes():
    """QL: the masker reroutes click._compat._get_windows_console_stream, a PRIVATE
    API of the locked Click 8.2.1. A Click upgrade that renames it, changes its
    signature or stops resolving it by module global from the text-stream getters
    would silently reopen the WriteConsoleW bypass, so this cell fails loudly."""
    import inspect

    from click import _compat

    hook = getattr(_compat, "_get_windows_console_stream", None)
    assert callable(hook), "click._compat._get_windows_console_stream is gone: re-route Click"
    assert list(inspect.signature(hook).parameters) == ["f", "encoding", "errors"]
    for name in ("stdout", "stderr"):
        getter = _compat.text_streams[name]
        assert getter.__globals__ is vars(_compat), name
        assert "_get_windows_console_stream" in getter.__code__.co_names, name


def test_interleaved_text_and_byte_writes_share_one_holdback(monkeypatch):
    """Copilot credential_rendering:1352: a secret split between text writes and
    stream.buffer writes is masked, and the output keeps its order: the text and
    binary layers hold back through one buffer."""
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream

    secret = _random_secret()
    _env_precedence(monkeypatch, secret)
    raw = io.BytesIO()
    stream = _MaskingStream(io.TextIOWrapper(raw, encoding="utf-8", write_through=True))
    half = len(secret) // 2

    for _ in range(2):
        stream.write(secret[:half])
        stream.buffer.write(secret[half:].encode())
    stream.drain()

    assert raw.getvalue() == b"[REDACTED][REDACTED]", raw.getvalue()


def test_the_masked_buffer_writes_every_byte_it_does_not_mask(monkeypatch):
    import io

    from apm_cli.utils.credential_rendering import _MaskingStream

    raw = io.BytesIO()
    stream = _MaskingStream(io.TextIOWrapper(raw, encoding="utf-8", write_through=True))
    _env_precedence(monkeypatch, _random_secret())
    payload = b"\xff\xfe bytes \xe2\x82"

    stream.buffer.write(payload)
    stream.buffer.write(b"\xac end\n")
    stream.drain()

    assert raw.getvalue() == payload + b"\xac end\n"
