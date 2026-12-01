"""Lock-write backstop: no row without its commit after an indeterminate failure (#5552)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from apm_cli.install.context import InstallContext


def refuse_throttle_unresolved_rows(ctx: InstallContext) -> None:
    """Refuse a lock row without ``resolved_commit`` for an unresolved repository.

    #5552: a commits-API throttle, 5xx, unreadable answer or unreachable
    GitHub API is indeterminate, so a dependency of a repository whose commit resolution
    failed that way must not be locked without its commit, whichever path
    produced the row.

    Raises:
        RuntimeError: A row would be written without its commit.
    """
    downloader = ctx.downloader
    unresolved = downloader.unresolved_commit_repositories() if downloader else {}
    if not isinstance(unresolved, Mapping) or not unresolved:
        return
    from apm_cli.deps.git_reference_resolver import throttle_repository_key

    for installed in ctx.installed_packages:
        dep_ref = getattr(installed, "dep_ref", None)
        if dep_ref is None or getattr(installed, "resolved_commit", None):
            continue
        remedy = unresolved.get(throttle_repository_key(dep_ref))
        if remedy:
            raise RuntimeError(
                f"{dep_ref} has no resolved commit: {remedy}. "
                "APM does not lock a dependency without its commit."
            )
