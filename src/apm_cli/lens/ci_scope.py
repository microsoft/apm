"""The CI predicate that narrows `apm list` scope (stdlib only).

One definition of "this process runs in CI" (report 2.2); other callers may
adopt it later.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

__all__ = ["CI_ENV_VARS", "is_ci"]

# The generic flag; any value other than empty, 0 or false means CI.
_CI_FLAG = "CI"

# Provider markers APM already recognizes; any nonempty value means CI.
_CI_PROVIDER_MARKERS: tuple[str, ...] = (
    "APPVEYOR",
    "BITBUCKET_BUILD_NUMBER",
    "BUILDKITE",
    "BUILD_ID",
    "CIRCLECI",
    "CODEBUILD_BUILD_ID",
    "DRONE",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "JENKINS_URL",
    "TEAMCITY_VERSION",
    "TF_BUILD",
    "TRAVIS",
)

# Every variable ``is_ci`` reads, for callers (and tests) that must clear them all.
CI_ENV_VARS: tuple[str, ...] = (_CI_FLAG, *_CI_PROVIDER_MARKERS)

_FALSE_WORDS = frozenset({"", "0", "false"})


def is_ci(environ: Mapping[str, str] | None = None) -> bool:
    """Return True when the generic ``CI`` flag or any provider marker is set.

    A false generic ``CI`` value never cancels a provider marker:
    ``GITHUB_ACTIONS=true`` with ``CI=false`` is still CI.
    """
    env = os.environ if environ is None else environ
    flag, *markers = CI_ENV_VARS  # one source for what is read and what tests clear
    if env.get(flag, "").strip().lower() not in _FALSE_WORDS:
        return True
    return any(env.get(marker, "").strip() for marker in markers)
