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
from collections.abc import Mapping
from typing import IO

CI_ENV_MARKERS = ("CI", "GITHUB_ACTIONS", "TRAVIS", "JENKINS_URL", "BUILDKITE")
_TRUTHY = ("1", "true", "yes")


def _is_tty(stream: IO[str] | None) -> bool:
    if stream is None:
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def env_prompts_allowed(
    *,
    require_stdout_tty: bool = False,
    environ: Mapping[str, str] | None = None,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
) -> bool:
    """True only when an environment-variable prompt can reach a user.

    ``require_stdout_tty`` keeps the client adapters' existing rule that the
    prompt must also be visible on a terminal.
    """
    env = os.environ if environ is None else environ
    if env.get("APM_E2E_TESTS", "").lower() in _TRUTHY:
        return False
    if any(env.get(marker) for marker in CI_ENV_MARKERS):
        return False
    if not _is_tty(sys.stdin if stdin is None else stdin):
        return False
    return not require_stdout_tty or _is_tty(sys.stdout if stdout is None else stdout)
