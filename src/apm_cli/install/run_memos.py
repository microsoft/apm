"""The one reset of every process-scoped memo an install run starts from (#1533, #5838)."""

from __future__ import annotations


def reset_run_memos() -> None:
    """Start an install run from disk: no counter, discovery or read from an earlier run."""
    from ..deps.lockfile_read_memo import clear_lockfile_read_memo
    from ..deps.registry.config_loader import clear_yaml_registries_memo
    from ..primitives.discovery import clear_discovery_cache
    from ..utils import perf_stats

    perf_stats.reset()
    clear_discovery_cache()
    clear_lockfile_read_memo()
    clear_yaml_registries_memo()
