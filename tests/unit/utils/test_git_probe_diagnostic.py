"""The Git config probe error names Git's first diagnostic line and one remedy (#4390)."""

from __future__ import annotations

import subprocess
import time

import pytest

from apm_cli.utils.git_env import (
    GitUrlRewriteProbeError,
    git_subprocess_error_text,
    redact_git_diagnostic,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-git-child-repository-isolation", "P-LAW-auth.credentials_isolated"),
]

_LIST = "'git config --show-origin --list'"


@pytest.mark.parametrize(
    ("stderr", "remedy"),
    [
        (
            b"fatal: bad config line 3 in file /home/dev/.gitconfig\n",
            f"fix line 3 of '/home/dev/.gitconfig', then check with {_LIST} and retry",
        ),
        (
            b"fatal: bad config variable 'core.x' in file '/etc/gitconfig' at line 7\n",
            f"fix line 7 of '/etc/gitconfig', then check with {_LIST} and retry",
        ),
        (
            b"warning: unable to access '/home/dev/.gitconfig': Is a directory\n"
            b"fatal: error processing config file(s)\n",
            f"fix or remove the config file '/home/dev/.gitconfig', then check with {_LIST} "
            "and retry",
        ),
        (
            b"fatal: '$GIT_DIR' too big\n",
            "the project path is too long for Git; move the project to a shorter path "
            "or run 'git config --global core.longpaths true', then retry",
        ),
        (
            b"error: bogus format in GIT_CONFIG_PARAMETERS\n",
            f"check Git configuration with {_LIST} and retry",
        ),
    ],
)
def test_probe_failure_names_reported_config_and_one_remedy(stderr: bytes, remedy: str) -> None:
    first_line = stderr.decode().splitlines()[0].split(": ", 1)[1]

    message = str(GitUrlRewriteProbeError("Git config probe failed", stderr=stderr))

    assert message == (
        f"Unable to verify Git URL rewrite safety (Git config probe failed: {first_line}); {remedy}"
    )


def test_probe_detail_masks_config_values_and_stays_bounded_ascii() -> None:
    stderr = (
        "fatal: bad numeric config value 'hunter2-secret' for 'http.postbuffer' "
        "in file /home/d\u00e9v/.gitconfig: invalid unit " + "x" * 400
    )

    message = str(GitUrlRewriteProbeError("Git config probe failed", stderr=stderr.encode()))

    assert "hunter2" not in message
    assert "config value '***'" in message
    assert message.isascii()
    assert "x" * 200 not in message
    assert "...); check Git configuration with" in message


def test_probe_detail_masks_a_config_value_that_contains_apostrophes() -> None:
    stderr = b"fatal: bad boolean config value 'prefix'private-suffix' for 'core.bare'\n"

    message = str(GitUrlRewriteProbeError("Git config probe failed", stderr=stderr))

    assert "private-suffix" not in message
    assert "config value '***' for 'core.bare'" in message


def test_probe_remedy_never_names_a_truncated_config_path() -> None:
    path = "/home/dev/" + "nested/" * 40 + ".gitconfig"
    stderr = f"fatal: bad config line 3 in file {path}\n".encode()

    message = str(GitUrlRewriteProbeError("Git config probe failed", stderr=stderr))

    assert message.endswith(f"...); check Git configuration with {_LIST} and retry")
    assert "fix line" not in message


@pytest.mark.parametrize(
    "category", ("Git config probe could not start", "Git config probe timed out")
)
def test_probe_categories_without_stderr_keep_wording_and_add_remedy(category: str) -> None:
    message = str(GitUrlRewriteProbeError(category))

    assert message.startswith(
        f"Unable to verify Git URL rewrite safety ({category}); "
        f"check Git configuration and retry; locate each config file with {_LIST}; "
    )
    assert "remove the unsafe rule" not in message


def test_an_authenticated_failure_never_quotes_the_askpass_line() -> None:
    """QL (c): "Last error:" never names APM's no-answer askpass temp path."""
    stderr = (
        b"error: unable to read askpass response from '/tmp/apm-askpass-x1y2/no-answer'\n"
        b"fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
    )
    exc = subprocess.CalledProcessError(128, ["git", "fetch"], stderr=stderr)
    text = git_subprocess_error_text(exc)
    assert "askpass" not in text
    assert "/tmp/" not in text
    assert text == (
        "fatal: could not read Username for 'https://github.com': terminal prompts disabled"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        (
            "fatal: could not read from user:hunter2@example.com:owner/repo.git",
            "fatal: could not read from ***@example.com:owner/repo.git",
        ),
        (
            "fatal: could not read from user:p@ss@host.example:o/r.git",
            "fatal: could not read from ***@host.example:o/r.git",
        ),
        (
            "fatal: unable to access 'https://user:s3cr3t w0rd@example.com/owner/repo.git/': 401",
            "fatal: unable to access 'https://***@example.com/owner/repo.git/': 401",
        ),
        (
            "fatal: https://user:s3cr3t@more w0rd@example.com/o/r failed",
            "fatal: https://***@example.com/o/r failed",
        ),
        (
            "fatal: user:abc!def:ghi@host.example:o/r.git",
            "fatal: ***@host.example:o/r.git",
        ),
        (
            "fatal: remote.url=user:hunter2!@h.example:o/r",
            "fatal: remote.url=***@h.example:o/r",
        ),
        (
            "fatal: https://user:pw@git.example.com:8443 rejected credentials for alice@example.com",
            "fatal: https://***@git.example.com:8443 rejected credentials for alice@example.com",
        ),
        (
            "fatal: https://user:s3cr3t w0rd@example.com rejected, ask bob@example.org",
            "fatal: https://***@example.com rejected, ask bob@example.org",
        ),
        (
            "fatal: https://user:s3cr3t@more.w0rd x@example.com/o/r failed",
            "fatal: https://***@example.com/o/r failed",
        ),
        (
            "fatal: https://user:s3cr3t@more w0rd@example.com failed",
            "fatal: https://***@example.com failed",
        ),
        (
            "fatal: https://user.name:1234 5678@example.com failed",
            "fatal: https://***@example.com failed",
        ),
    ),
    ids=(
        "scp-like-user-password",
        "scp-like-password-with-at",
        "https-userinfo-with-space",
        "https-password-with-at-and-space",
        "scp-password-with-punctuation",
        "keyed-scp",
        "trailing-email",
        "spaced-password-trailing-email",
        "path-after-last-at",
        "bare-word",
        "port-like-password",
    ),
)
def test_diagnostic_redacts_scp_and_spaced_userinfo(text: str, expected: str) -> None:
    assert redact_git_diagnostic(text) == expected


def test_known_residual_password_with_at_host_and_space_before_an_email() -> None:
    """Best effort: RFC 3986 userinfo cannot hold a raw '@' or space, so this
    unencoded password reads as host 'ss.word' plus a trailing email."""
    message = redact_git_diagnostic("fatal: https://u:pa@ss.word x@h.example failed")

    assert message == "fatal: https://***@ss.word x@h.example failed"


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ("fatal: git@github.com:owner/repo.git not found", None),
        ("contact alice@example.com:8080 or bob@example.com", None),
        (
            "fatal: https://user:pw@example.com:8443/owner/repo.git denied",
            "fatal: https://***@example.com:8443/owner/repo.git denied",
        ),
    ),
    ids=("scp-like-without-password", "plain-emails", "https-with-port"),
)
def test_diagnostic_keeps_remotes_without_secrets_readable(text: str, expected: str | None) -> None:
    assert redact_git_diagnostic(text) == (expected or text)


_LONG_TOKEN_UNITS = {
    "dots": ".a:",
    "commas": "a:,",
    "assignments": "a:=",
    "single-quotes": "'a:",
    "double-quotes": '"a:',
    "open-angles": "<a:",
    "close-angles": ">a:",
    "backticks": "`a:",
    "braces": "{a:",
    "pipes": "|a:",
    "stars": "*a:",
    "no-at": "u:p!",
    "keyed-punctuation": "k=u:a!b:",
}


@pytest.mark.parametrize("unit", tuple(_LONG_TOKEN_UNITS.values()), ids=tuple(_LONG_TOKEN_UNITS))
def test_diagnostic_redaction_stays_linear_on_one_long_token(unit: str) -> None:
    text = "fatal: " + unit * 70000

    started = time.monotonic()
    message = redact_git_diagnostic(text)

    assert time.monotonic() - started < 0.5
    assert message == text


@pytest.mark.parametrize(
    "unit",
    ("https://u:p@h.x a@b.c ", "https://u:p@h.x a@", "https://u:p@h:1 a@b/ ", "a@b.c "),
    ids=("trailing-emails", "dangling-at", "path-after-at", "emails-only"),
)
def test_diagnostic_redaction_stays_linear_on_repeated_urls_and_emails(unit: str) -> None:
    text = "fatal: https://u:p@h.x " + unit * (210_000 // len(unit))

    started = time.monotonic()
    redact_git_diagnostic(text)

    assert time.monotonic() - started < 0.5


@pytest.mark.parametrize(
    "wrapped", ("`{}`", "{{{}}}", "|{}|", "*{}*"), ids=("backticks", "braces", "pipes", "stars")
)
def test_diagnostic_redacts_wrapped_scp_userinfo(wrapped: str) -> None:
    message = redact_git_diagnostic(
        "remote " + wrapped.format("user:hunter2@h.example:o/r") + " failed"
    )

    assert "hunter2" not in message
    assert "***@h.example:o/r" in message
