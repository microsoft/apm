"""The Git config probe error names Git's first diagnostic line and one remedy (#4390)."""

from __future__ import annotations

import re
import subprocess
import sys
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
    ),
    ids=(
        "scp-like-user-password",
        "scp-like-password-with-at",
        "https-userinfo-with-space",
        "https-password-with-at-and-space",
        "scp-password-with-punctuation",
        "keyed-scp",
    ),
)
def test_diagnostic_redacts_scp_and_spaced_userinfo(text: str, expected: str) -> None:
    assert redact_git_diagnostic(text) == expected


def test_diagnostic_over_redacts_a_trailing_email_rather_than_leak_a_password() -> None:
    """A password with '@' and a space looks like a trailing email; redaction wins."""
    message = redact_git_diagnostic(
        "fatal: https://user:pw@git.example.com:8443 rejected credentials for alice@example.com"
    )

    assert "pw" not in message
    assert message.startswith("fatal: https://***@")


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


# Linearity on one long token is judged by growth, never by an absolute time:
# 10x the token must cost at most 30x (linear is ~10x, quadratic ~100x).
_GROWTH = 10
_LIMIT = 30.0
_FLOOR_NS = 2_000_000  # a base run this long is well above any runner's timer tick
_QUADRATIC_REGEX = re.compile(r"[^@\s]+@")  # backtracks over the whole token per start


def _redact_rescanning_each_prefix(text: str) -> str:
    """Seeded mutant: a Python scan of every prefix for an ``@``, then the owner."""
    for end in range(len(text)):
        for char in text[:end]:
            if char == "@":
                break
    return redact_git_diagnostic(text)


def _redact_with_backtracking(text: str) -> str:
    """Seeded mutant: the owner, then a pass whose regex backtracks quadratically."""
    return _QUADRATIC_REGEX.sub("***@", redact_git_diagnostic(text))


def _traced_lines(redact, text: str) -> int:
    """The Python lines *redact* runs on *text*, every frame traced."""
    lines = [0]

    def trace(frame, event, arg):
        if event == "line":
            lines[0] += 1
        return trace

    previous = sys.gettrace()
    sys.settrace(trace)
    try:
        redact(text)
    finally:
        sys.settrace(previous)
    return lines[0]


def _line_growth(redact, unit: str, count: int = 200) -> float:
    """Traced Python lines at 10x the token over the base (runner-speed free)."""
    redact("fatal: " + unit)  # one-time imports and caches stay out of the count
    base = _traced_lines(redact, "fatal: " + unit * count)
    assert base > 0
    return _traced_lines(redact, "fatal: " + unit * count * _GROWTH) / base


def _best_ns(redact, text: str) -> int:
    best = None
    for _ in range(5):
        started = time.perf_counter_ns()
        redact(text)
        elapsed = time.perf_counter_ns() - started
        best = elapsed if best is None else min(best, elapsed)
    return best


def _time_growth(redact, unit: str, count: int) -> float:
    """Best-of-5 run time at 10x the token over the base, the base above the floor."""
    for _ in range(8):
        base = _best_ns(redact, "fatal: " + unit * count)
        if base >= _FLOOR_NS:
            break
        count *= 2
    assert base >= _FLOOR_NS, (unit, count, base)
    return _best_ns(redact, "fatal: " + unit * count * _GROWTH) / base


@pytest.mark.parametrize("unit", tuple(_LONG_TOKEN_UNITS.values()), ids=tuple(_LONG_TOKEN_UNITS))
def test_diagnostic_redaction_stays_linear_on_one_long_token(unit: str) -> None:
    """The Python passes do not grow with the token, and the engine's work grows linearly."""
    text = "fatal: " + unit * 2000
    assert redact_git_diagnostic(text) == text

    line_growth = _line_growth(redact_git_diagnostic, unit)
    assert line_growth < 2, f"Python-level redaction grew {line_growth:.1f}x for 10x the token"
    time_growth = _time_growth(redact_git_diagnostic, unit, 1000)
    assert time_growth < _LIMIT, f"redaction time grew {time_growth:.1f}x for 10x the token"


def test_the_linearity_guards_fail_their_seeded_quadratic_mutants() -> None:
    """Negative controls: a per-prefix re-scan and a backtracking regex both fail."""
    unit = _LONG_TOKEN_UNITS["single-quotes"]

    assert _line_growth(_redact_rescanning_each_prefix, unit, count=20) > _LIMIT
    assert _time_growth(_redact_with_backtracking, unit, 300) > _LIMIT


@pytest.mark.parametrize(
    "wrapped", ("`{}`", "{{{}}}", "|{}|", "*{}*"), ids=("backticks", "braces", "pipes", "stars")
)
def test_diagnostic_redacts_wrapped_scp_userinfo(wrapped: str) -> None:
    message = redact_git_diagnostic(
        "remote " + wrapped.format("user:hunter2@h.example:o/r") + " failed"
    )

    assert "hunter2" not in message
    assert "***@h.example:o/r" in message
