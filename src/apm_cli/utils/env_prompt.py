"""Whether APM may ask the user for an environment-variable value (#5822).

One decision, one owner. A prompt needs a terminal on stdin: without one,
``input()`` raises ``EOFError`` and aborts the command. CI runners and the
E2E harness never prompt, even when they attach a terminal. Every MCP
environment prompt (the registry collector and the client adapters) asks
this module instead of reading TTYs or CI markers itself.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import IO

CI_ENV_MARKERS = ("CI", "GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE")
_TRUTHY = ("1", "true", "yes")
# Whether the process stdout was a terminal before an output redirect; the
# outermost pin wins. A module list, not a ContextVar: admission may run in
# worker threads that do not inherit context.
_STDOUT_TTY_PINS: list[bool] = []


def _is_tty(stream: IO[str] | None) -> bool:
    if stream is None:
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def ci_run(environ: Mapping[str, str] | None = None) -> bool:
    """True when any CI marker is set (``CI``, ``JENKINS_URL``, ``BUILDKITE``, ...)."""
    env = os.environ if environ is None else environ
    return any(env.get(marker) for marker in CI_ENV_MARKERS)


def ci_or_e2e_run(environ: Mapping[str, str] | None = None) -> bool:
    """True in a CI run or the E2E harness (a CI marker or ``APM_E2E_TESTS`` is set).

    A run with no terminal is not CI: only CI may fill a credential nobody
    was asked for.
    """
    env = os.environ if environ is None else environ
    return env.get("APM_E2E_TESTS", "").lower() in _TRUTHY or ci_run(env)


def env_prompts_allowed(
    *,
    require_stdout_tty: bool = False,
    environ: Mapping[str, str] | None = None,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
) -> bool:
    """True only when an environment-variable prompt can reach a user.

    ``require_stdout_tty`` keeps the client adapters' existing rule that the
    prompt must also be visible on a terminal. ``APM_NON_INTERACTIVE`` refuses
    every prompt without being CI (it fills no credential nobody was asked for).
    """
    if ci_or_e2e_run(environ):
        return False
    # An explicitly non-interactive run (as every --format json run is) never
    # prompts, whatever its streams are attached to.
    if (os.environ if environ is None else environ).get("APM_NON_INTERACTIVE"):
        return False
    if not _is_tty(sys.stdin if stdin is None else stdin):
        return False
    return not require_stdout_tty or _is_tty(sys.stdout if stdout is None else stdout)


@contextmanager
def pinned_stdout_terminal() -> Iterator[None]:
    """Record whether stdout is a terminal BEFORE the caller redirects it.

    JSON output points stdout at stderr; without the pin a terminal on
    stderr would make a piped run look interactive.
    """
    _STDOUT_TTY_PINS.append(_is_tty(sys.stdout))
    try:
        yield
    finally:
        _STDOUT_TTY_PINS.pop()


def stdout_is_interactive(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the run's own stdout is a terminal and the run is not non-interactive.

    The one verdict deployment admission reads: the output format never
    changes what is executable. ``APM_NON_INTERACTIVE`` always wins.
    """
    if (os.environ if environ is None else environ).get("APM_NON_INTERACTIVE"):
        return False
    if _STDOUT_TTY_PINS:
        return _STDOUT_TTY_PINS[0]
    return _is_tty(sys.stdout)


def trust_prompt_allowed(
    environ: Mapping[str, str] | None = None, stdin: IO[str] | None = None
) -> bool:
    """The one verdict every trust prompt reads: the question must reach a user.

    Both stdin and stdout are terminals (a piped stdout would hide the question
    while the run waits on stdin, OpenAPM req-sc-014), ``APM_NON_INTERACTIVE`` is
    unset and no CI marker is set: a runner that sets only ``JENKINS_URL`` or
    ``BUILDKITE`` has nobody to answer either. The E2E switch stays apart, so the
    harness can drive the question on a pseudo-terminal. Each trust prompt site
    once kept its own copy of this rule and they disagreed (#6825 review).

    cost: one environment read per marker.
    """
    env = os.environ if environ is None else environ
    if ci_run(env):
        return False
    return stdout_is_interactive(env) and _is_tty(sys.stdin if stdin is None else stdin)
