"""A logged GitLab token is masked in full, by every text redactor (one owner).

GitLab documents a prefix per token type
(https://docs.gitlab.com/security/tokens/#token-prefixes), and a routable token
is ``<prefix><base64url payload>.<version>.<payload length><crc32>``
(https://handbook.gitlab.com/handbook/engineering/architecture/design-documents/cells/routable_tokens/),
so ``.`` and ``-`` are part of the token. The sentence around it keeps every byte.
"""

from __future__ import annotations

import pytest

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-user-facing-output-diagnostics"),
]

_PREFIXES = (
    "glpat-",
    "gloas-",
    "gldt-",
    "glrt-",
    "glrtr-",
    "glcbt-",
    "gljsrt-",
    "glptt-",
    "glft-",
    "glimt-",
    "glagent-",
    "glwt-",
    "glsoat-",
    "glffct-",
)
_PAYLOAD = "EL25dAKXDUtqLnIQHEpkG86MQM"
_ROUTABLE_TAIL = ".01.0r1ajj2i3"


def _plugin_manifest(text: str) -> str:
    from apm_cli.core.plugin_manifest import _redact_secret_values

    return _redact_secret_values(text)[0]


def _git_diagnostic(text: str) -> str:
    from apm_cli.utils.git_env import redact_git_diagnostic

    return redact_git_diagnostic(text)


def _credential_rendering(text: str) -> str:
    from apm_cli.utils.credential_rendering import redact_secrets

    return redact_secrets(text)


_REDACTORS = {
    "plugin-manifest": (_plugin_manifest, "***REDACTED***"),
    "git-diagnostic": (_git_diagnostic, "***"),
    "credential-rendering": (_credential_rendering, "[REDACTED]"),
}


def _masked(redactor: str, token: str) -> tuple[str, str]:
    redact, mask = _REDACTORS[redactor]
    before, after = "clone of acme/kit failed with ", ". Run it again later."
    return redact(f"{before}{token}{after}"), f"{before}{mask}{after}"


@pytest.mark.parametrize("redactor", sorted(_REDACTORS))
def test_a_dotted_gitlab_token_is_masked_in_full(redactor: str) -> None:
    token = f"glpat-{_PAYLOAD}{_ROUTABLE_TAIL}"

    shown, expected = _masked(redactor, token)

    assert shown == expected
    assert _PAYLOAD not in shown and "0r1ajj2i3" not in shown


@pytest.mark.parametrize("redactor", sorted(_REDACTORS))
def test_a_plain_gitlab_token_is_masked_and_the_sentence_keeps_its_bytes(redactor: str) -> None:
    shown, expected = _masked(redactor, f"glpat-{_PAYLOAD}-x_y")

    assert shown == expected


@pytest.mark.parametrize("redactor", sorted(_REDACTORS))
@pytest.mark.parametrize("prefix", _PREFIXES)
def test_every_documented_gitlab_token_prefix_is_masked_in_full(prefix: str, redactor: str) -> None:
    shown, expected = _masked(redactor, f"{prefix}{_PAYLOAD}{_ROUTABLE_TAIL}")

    assert shown == expected


def test_one_owner_names_every_documented_gitlab_token_prefix() -> None:
    from apm_cli.utils.credential_rendering import GITLAB_TOKEN_PREFIXES

    assert GITLAB_TOKEN_PREFIXES == _PREFIXES


_DOTTED = f"glpat-{_PAYLOAD}{_ROUTABLE_TAIL}"


def _safe_text(text: str) -> str:
    from apm_cli.core.json_envelope import safe_text

    return safe_text(text) or ""


def _diagnostic_detail(text: str) -> str:
    from apm_cli.core.auth_outcome import sanitize_diagnostic_detail

    return sanitize_diagnostic_detail(text)


def _debug_log(text: str) -> str:
    import logging

    from apm_cli.core.auth_outcome import SecretRedactionFilter

    record = logging.LogRecord("apm_cli", logging.DEBUG, __file__, 1, text, (), None)
    SecretRedactionFilter().filter(record)
    return record.getMessage()


def _hook_command(text: str) -> str:
    from apm_cli.hook_contract import display_hook_command

    return display_hook_command(text)


def _manifest_failure(text: str) -> str:
    from apm_cli.commands.view import _manifest_failure

    return _manifest_failure(ValueError(text))


_SURFACES = {
    "json-error-document": _safe_text,
    "auth-diagnostic-detail": _diagnostic_detail,
    "debug-log-record": _debug_log,
    "hook-command-display": _hook_command,
    "view-manifest-failure": _manifest_failure,
}


@pytest.mark.parametrize("surface", sorted(_SURFACES))
def test_each_output_that_renders_through_the_owner_masks_the_whole_token(surface: str) -> None:
    shown = _SURFACES[surface](f"git clone failed: remote said {_DOTTED} is not valid")

    assert "glpat-" not in shown and _PAYLOAD not in shown and "0r1ajj2i3" not in shown, shown
