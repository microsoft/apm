"""Regression tests for clone failure diagnostics."""

from __future__ import annotations

import subprocess
from unittest.mock import MagicMock

import pytest

from apm_cli.deps.bare_cache import build_clone_failure_message
from apm_cli.deps.transport_selection import (
    REWRITE_FALLBACK_HINT,
    TransportAttempt,
    TransportPlan,
)
from apm_cli.models.apm_package import DependencyReference

pytestmark = pytest.mark.unit


def _clone_failure_message(
    *,
    stderr: bytes,
    attempt_scheme: str,
    command_scheme: str | None = None,
    fallback_hint: str | None = None,
    effective_url: str | None = None,
    is_generic: bool = False,
    is_ado: bool = False,
    dep_host: str = "github.com",
    configured_github_host: str = "github.com",
    strict: bool = True,
    https_context: str = "",
) -> str:
    """Build a clone failure message for an SSH diagnostic scenario."""
    command_scheme = command_scheme or attempt_scheme
    plan = TransportPlan(
        attempts=[
            TransportAttempt(
                scheme=attempt_scheme,
                use_token=attempt_scheme == "https",
                label=attempt_scheme.upper(),
                effective_url=effective_url,
            )
        ],
        strict=strict,
        fallback_hint=fallback_hint,
    )
    auth_resolver = MagicMock()
    auth_resolver.build_error_context.return_value = https_context
    last_error = subprocess.CalledProcessError(
        128,
        ["git", "clone", f"{command_scheme}://github.com/owner/repo"],
        stderr=stderr,
    )

    return build_clone_failure_message(
        repo_url_base="owner/repo",
        plan=plan,
        dep_ref=DependencyReference(
            repo_url="owner/repo",
            host=dep_host,
            explicit_scheme=attempt_scheme,
        ),
        dep_host=dep_host,
        is_ado=is_ado,
        is_generic=is_generic,
        has_ado_token=False,
        has_token=False,
        auth_resolver=auth_resolver,
        configured_github_host=configured_github_host,
        default_host_fn=lambda: "github.com",
        last_error=last_error,
        last_attempt_scheme=attempt_scheme,
    )


@pytest.mark.parametrize(
    ("dep_host", "is_generic", "is_ado", "configured_github_host"),
    (
        ("git.example.test", True, False, ""),
        ("github.com", False, False, "github.com"),
        ("github.enterprise.test", False, False, "github.enterprise.test"),
        ("dev.azure.com", False, True, ""),
    ),
    ids=("generic", "github", "ghes", "ado"),
)
def test_clone_failure_message_explains_local_mirror_failure(
    dep_host: str,
    is_generic: bool,
    is_ado: bool,
    configured_github_host: str,
) -> None:
    """A failed file rewrite points to mirror configuration, not host auth."""
    message = _clone_failure_message(
        stderr=b"fatal: repository not found\n",
        attempt_scheme="https",
        effective_url="file:///fixture/mirror.git",
        is_generic=is_generic,
        is_ado=is_ado,
        dep_host=dep_host,
        configured_github_host=configured_github_host,
    )

    assert "configured local Git mirror failed" in message
    assert "path exists and is readable" in message
    assert "git config --show-origin --get-regexp" in message
    assert "configure SSH keys" not in message
    assert "credential helper" not in message


def test_clone_failure_message_preserves_rewrite_inspection_command() -> None:
    message = _clone_failure_message(
        stderr=b"fatal: connection refused\n",
        attempt_scheme="ssh",
        fallback_hint=REWRITE_FALLBACK_HINT,
    )

    assert "git config --show-origin --get-regexp" in message


def test_clone_failure_message_explains_passphrase_protected_ssh_key() -> None:
    """SSH passphrase failures must tell users how to unblock non-interactive clones."""
    message = _clone_failure_message(
        stderr=(
            b"Enter passphrase for key '/Users/alice/.ssh/id_ed25519':\n"
            b"Permission denied (publickey).\n"
        ),
        attempt_scheme="ssh",
    )

    assert "SSH key authentication failed" in message
    assert "ssh-add <key-file>" in message
    assert "Verify that the key is available to SSH" in message
    assert "dedicated deploy key" in message
    assert "token-backed HTTPS" in message
    assert "does not open an interactive passphrase prompt" in message


def test_clone_failure_message_explains_explicit_ssh_publickey_failure() -> None:
    """Explicit SSH publickey denials should get the same non-interactive guidance."""
    message = _clone_failure_message(
        stderr=b"Permission denied (publickey).\n",
        attempt_scheme="ssh",
    )

    assert "SSH key authentication failed" in message
    assert "ssh-add <key-file>" in message
    assert "token-backed HTTPS" in message


def test_clone_failure_message_explains_batchmode_no_auth_methods() -> None:
    """BatchMode=yes 'no supported authentication methods remain' should surface ssh-add hint.

    When APM sets -o BatchMode=yes and the user's SSH key is passphrase-protected
    but no ssh-agent has the decrypted key cached, OpenSSH skips the encrypted key
    and may emit this message before failing with 'Permission denied (publickey)'.
    """
    message = _clone_failure_message(
        stderr=b"no supported authentication methods remain\nfatal: Could not read from remote repository.\n",
        attempt_scheme="ssh",
    )

    assert "SSH key authentication failed" in message
    assert "ssh-add <key-file>" in message
    assert "token-backed HTTPS" in message


def test_clone_failure_message_explains_batchmode_no_more_auth_methods() -> None:
    """Alternative OpenSSH BatchMode=yes output variant triggers ssh-add hint."""
    message = _clone_failure_message(
        stderr=b"no more authentication methods to try\nPermission denied.\n",
        attempt_scheme="ssh",
    )

    assert "SSH key authentication failed" in message
    assert "ssh-add <key-file>" in message


def test_clone_failure_message_redacts_key_path_and_keeps_ssh_cause() -> None:
    """SSH failures keep an actionable cause without exposing a key path."""
    message = _clone_failure_message(
        stderr=(
            b"Enter passphrase for key '/Users/alice/.ssh/id_secret':\n"
            b"Permission denied (publickey).\n"
        ),
        attempt_scheme="ssh",
    )

    assert "SSH key authentication failed" in message
    assert "/Users/alice/.ssh/id_secret" not in message
    assert "Permission denied (publickey)" in message


def test_clone_failure_message_omits_ssh_diagnostic_for_https_token_failure() -> None:
    """HTTPS credential failures must retain their existing auth diagnostic."""
    message = _clone_failure_message(
        stderr=b"remote: HTTP Basic: Access denied\nfatal: Authentication failed\n",
        attempt_scheme="https",
    )

    assert "SSH key authentication failed" not in message
    assert "ssh-add <key-file>" not in message


def test_clone_failure_message_omits_ssh_diagnostic_for_https_passphrase_text() -> None:
    """Passphrase-like server text must not override the actual HTTPS transport."""
    message = _clone_failure_message(
        stderr=b"remote: Enter passphrase for key enrollment\nfatal: Authentication failed\n",
        attempt_scheme="https",
    )

    assert "SSH key authentication failed" not in message
    assert "ssh-add <key-file>" not in message


def test_clone_failure_message_omits_ssh_diagnostic_for_host_key_failure() -> None:
    """Host-key verification has different remediation from key authentication."""
    message = _clone_failure_message(
        stderr=b"Host key verification failed.\nfatal: Could not read from remote repository.\n",
        attempt_scheme="ssh",
    )

    assert "SSH key authentication failed" not in message
    assert "ssh-add <key-file>" not in message
    assert "Host key verification failed." in message


def test_clone_failure_message_omits_ssh_diagnostic_for_network_failure() -> None:
    """SSH network failures must not be presented as key authentication failures."""
    message = _clone_failure_message(
        stderr=b"ssh: Could not resolve hostname example.invalid: Name or service not known\n",
        attempt_scheme="ssh",
    )

    assert "SSH key authentication failed" not in message
    assert "ssh-add <key-file>" not in message
    assert "Could not resolve hostname" in message


_HTTPS_CREDENTIAL_STEPS = "\n    To fix:\n      1. Sign in again:                     az login"
_PUBLICKEY = b"git@ssh.dev.azure.com: Permission denied (publickey).\n"


@pytest.mark.parametrize(
    ("dep_host", "is_ado", "is_generic"),
    [("dev.azure.com", True, False), ("github.com", False, False), ("gitlab.com", False, True)],
    ids=["ado", "github", "gitlab"],
)
def test_strict_ssh_key_failure_prints_only_the_ssh_remedy(
    dep_host: str, is_ado: bool, is_generic: bool
) -> None:
    """A strict SSH plan sends no HTTPS request, so on every host its key failure
    names the SSH remedy on its own line and no HTTPS credential step (#7448)."""
    message = _clone_failure_message(
        stderr=_PUBLICKEY,
        attempt_scheme="ssh",
        is_ado=is_ado,
        is_generic=is_generic,
        dep_host=dep_host,
        configured_github_host="",
        https_context=_HTTPS_CREDENTIAL_STEPS,
    )

    assert "\n    SSH key authentication failed" in message
    assert "ssh-add <key-file>" in message
    assert "az login" not in message
    assert "To fix:" not in message
    assert "credential helper" not in message


@pytest.mark.parametrize(
    ("dep_host", "is_ado"),
    [("dev.azure.com", True), ("github.com", False)],
    ids=["ado", "github"],
)
def test_ssh_key_failure_with_protocol_fallback_keeps_mains_message(
    dep_host: str, is_ado: bool
) -> None:
    """With protocol fallback the plan also tried HTTPS: the message keeps main's
    bytes, the host's credential context, then the SSH remedy after a space."""
    message = _clone_failure_message(
        stderr=_PUBLICKEY,
        attempt_scheme="ssh",
        is_ado=is_ado,
        dep_host=dep_host,
        configured_github_host="",
        strict=False,
        https_context=_HTTPS_CREDENTIAL_STEPS,
    )

    assert _HTTPS_CREDENTIAL_STEPS + " SSH key authentication failed" in message
    assert "\n    SSH key authentication failed" not in message


_METHOD_LISTS = (
    "publickey,password",
    "password,publickey",
    "keyboard-interactive,publickey,password",
)


@pytest.mark.parametrize("methods", _METHOD_LISTS)
def test_strict_ssh_key_failure_with_a_method_list_prints_only_the_ssh_remedy(
    methods: str,
) -> None:
    """OpenSSH lists every refused method, in the server's order: publickey anywhere
    in the list is still a key failure (#7448)."""
    message = _clone_failure_message(
        stderr=f"git@github.com: Permission denied ({methods}).\n".encode(),
        attempt_scheme="ssh",
        configured_github_host="",
        https_context=_HTTPS_CREDENTIAL_STEPS,
    )

    assert "\n    SSH key authentication failed" in message
    assert "az login" not in message


@pytest.mark.parametrize("methods", _METHOD_LISTS)
def test_method_list_refusal_with_protocol_fallback_keeps_mains_message(methods: str) -> None:
    """Control: with protocol fallback a method-list refusal is not read as a key failure."""
    message = _clone_failure_message(
        stderr=f"git@github.com: Permission denied ({methods}).\n".encode(),
        attempt_scheme="ssh",
        configured_github_host="",
        strict=False,
        https_context=_HTTPS_CREDENTIAL_STEPS,
    )

    assert "SSH key authentication failed" not in message


@pytest.mark.parametrize(
    "methods", ["password", "keyboard-interactive,password", "hostbased,publickeyless"]
)
def test_strict_method_list_without_publickey_is_not_a_key_failure(methods: str) -> None:
    """Control: a refusal that never offered publickey gets no ssh-add remedy."""
    message = _clone_failure_message(
        stderr=f"git@github.com: Permission denied ({methods}).\n".encode(),
        attempt_scheme="ssh",
        configured_github_host="",
        https_context=_HTTPS_CREDENTIAL_STEPS,
    )

    assert "ssh-add <key-file>" not in message
