"""apm.yml ``targets: []``: the team commits no harness files (OpenAPM req-mf-030)."""

from __future__ import annotations

from apm_cli.core.scope import InstallScope

EMPTY_TEAM_TARGETS = "none, the team commits no harness files"


def locks_graph_only(target_decision, scope: InstallScope, logger) -> bool:
    """Whether a project install of an empty team only locks the dependency graph.

    Every harness is the developer's own, so the install runs like ``apm lock``: it
    resolves and locks the dependencies, writes no harness file, and keeps every
    deployed file and record a prior lockfile holds (req-mf-030 (b), (c)). It says
    so in one line.
    """
    from apm_cli.core.target_detection import declares_empty_team, provenance_line

    if scope is not InstallScope.PROJECT or not declares_empty_team(target_decision):
        return False
    line = provenance_line([EMPTY_TEAM_TARGETS], f"{target_decision.source} targets: []")
    if logger is not None:
        logger.announce_targets(line)
    else:
        from apm_cli.utils.console import _rich_info

        _rich_info(line, symbol="info")
    return True
