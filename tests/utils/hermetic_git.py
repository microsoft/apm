"""Fixture git that never reads the host's git config.

A test that builds repositories with plain ``git`` inherits the box: global
and system config, and config a host injects through ``GIT_CONFIG_COUNT`` /
``GIT_CONFIG_KEY_<n>`` / ``GIT_CONFIG_VALUE_<n>`` or ``GIT_CONFIG_PARAMETERS``
(commit signing, for one). A private ``GIT_CONFIG_GLOBAL`` does not override
injected config, so it is dropped as well. ``QUIET_GIT`` also keeps git from
starting a detached auto-maintenance that writes ``.git`` while a test copies
or snapshots it (#6961, #7001).
"""

from __future__ import annotations

import os
from collections.abc import Mapping

QUIET_GIT = (
    "-c",
    "maintenance.auto=false",
    "-c",
    "gc.auto=0",
    "-c",
    "commit.gpgsign=false",
    "-c",
    "tag.gpgsign=false",
)

_INJECTED_NAMES = frozenset({"GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS"})
_INJECTED_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


def hermetic_git_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """*base* (default ``os.environ``) without any host git config."""
    env = {
        name: value
        for name, value in (os.environ if base is None else base).items()
        if name not in _INJECTED_NAMES and not name.startswith(_INJECTED_PREFIXES)
    }
    env["GIT_CONFIG_GLOBAL"] = os.devnull
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    return env
