"""No resolved credential value is ever printed: every resolution point registers
the value with one registry, and the redaction owner masks it (#6768).

The mutation cell resolves a random secret that matches NO credential shape, so
only the registry can keep it out of output. Each resolution point is driven
through its real code with only the outside world (env, subprocess) stubbed.
"""

from __future__ import annotations

import base64
import secrets
from types import SimpleNamespace
from urllib.parse import quote

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics"),
]


@pytest.fixture(autouse=True)
def _fresh_registry():
    try:
        from apm_cli.utils import secret_registry
    except ImportError:  # the red run, before the owner exists
        yield
        return
    secret_registry.clear_registered_secrets()
    yield
    secret_registry.clear_registered_secrets()


def _random_secret() -> str:
    """A value no credential pattern recognises; '+', '/' and '=' change when URL-encoded."""
    return f"q{secrets.token_hex(5)}+{secrets.token_hex(4)}/z{secrets.token_hex(3)}="


def _redact(text: str) -> str:
    from apm_cli.utils.credential_rendering import redact_secrets

    return redact_secrets(text)


def _sentence(value: str) -> str:
    return f"fetch failed: remote said 'bad credential {value}' (exit 128)"


def _env_precedence(monkeypatch, secret: str) -> None:
    from apm_cli.core.token_manager import GitHubTokenManager

    GitHubTokenManager().get_token_for_purpose("modules", env={"GITHUB_APM_PAT": secret})


def _git_credential_fill(monkeypatch, secret: str) -> None:
    from apm_cli.core import token_manager

    def fake_run(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout=f"username=alice\npassword={secret}\n")

    monkeypatch.setattr(token_manager.subprocess, "run", fake_run)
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


_RESOLUTION_POINTS = {
    "token_manager env precedence": _env_precedence,
    "git credential fill": _git_credential_fill,
    "gh auth token": _gh_auth_token,
    "AuthResolver per-org env": _resolver_per_org_env,
    "AuthResolver ADO_APM_PAT": _resolver_ado_pat,
    "Azure CLI bearer": _azure_cli_bearer,
    "catalog credential": _catalog_credential,
    "registry proxy token": _registry_proxy,
    "package registry token": _package_registry_token,
    "URL userinfo": _url_userinfo,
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


def test_a_value_shorter_than_eight_characters_is_never_masked(monkeypatch):
    _env_precedence(monkeypatch, "q1+2/3=")
    text = "the q1+2/3= step and q1+2/3=x stay as written"
    assert _redact(text) == text


def test_a_run_without_credentials_renders_every_byte(monkeypatch):
    text = "[x] Could not reach https://example.com/acme/repo (exit 128)\n"
    assert _redact(text) == text
    from apm_cli.utils import secret_registry

    assert secret_registry.registered_secret_count() == 0
