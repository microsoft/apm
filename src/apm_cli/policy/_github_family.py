"""GitHub-family host check for org policy discovery (split from discovery.py)."""

from __future__ import annotations

from ..utils.github_host import predicate_github_host


def _is_github_host(host: str) -> bool:
    """Return True if *host* is a known GitHub-family hostname."""
    if host == "github.com":
        return True
    if host.endswith(".ghe.com"):
        return True
    gh_host = predicate_github_host()
    if gh_host and host.lower() == gh_host:  # noqa: SIM103
        return True
    return False
