"""CLI commands for cache management (apm cache info|clean|prune)."""

from __future__ import annotations

import click

from apm_cli.utils import interactive


@click.group(help="Manage the local package cache")
def cache() -> None:
    """Cache management commands."""


@cache.command(help="Show cache location and size statistics")
def info() -> None:
    """Display cache statistics: location, size, entry counts."""
    from ..cache.paths import get_cache_root
    from ..utils.console import _rich_echo, _rich_info

    try:
        root = get_cache_root()
    except (ValueError, OSError) as exc:
        from ..utils.console import _rich_error

        _rich_error(f"Cannot resolve cache root: {exc}", symbol="error")
        raise SystemExit(1) from exc

    _rich_info(f"Cache root: {root}", symbol="info")

    # Git cache stats
    from ..cache.git_cache import GitCache

    git_cache = GitCache(root)
    git_stats = git_cache.get_cache_stats()

    # HTTP cache stats
    from ..cache.http_cache import HttpCache

    http_cache = HttpCache(root)
    http_stats = http_cache.get_stats()

    from ..cache.deploy_store import DeployStore

    deploy_stats = DeployStore(root).get_stats()

    from ..cache.oci_blob_store import OciBlobStore

    oci_stats = OciBlobStore(root).get_stats()

    total_bytes = (
        git_stats["total_size_bytes"]
        + http_stats["total_size_bytes"]
        + deploy_stats["total_size_bytes"]
        + oci_stats["total_size_bytes"]
    )

    click.echo()
    _rich_echo(f"  Git repositories (db):    {git_stats['db_count']}", symbol="list")
    _rich_echo(f"  Git checkouts:            {git_stats['checkout_count']}", symbol="list")
    _rich_echo(f"  HTTP cache entries:       {http_stats['entry_count']}", symbol="list")
    _rich_echo(f"  Deployed file entries:    {deploy_stats['entry_count']}", symbol="list")
    _rich_echo(f"  OCI blob entries:         {oci_stats['entry_count']}", symbol="list")
    click.echo()
    _rich_echo(f"  Total size:               {_format_size(total_bytes)}", symbol="list")
    _rich_echo(
        f"    Git:                    {_format_size(git_stats['total_size_bytes'])}", symbol="list"
    )
    _rich_echo(
        f"    HTTP:                   {_format_size(http_stats['total_size_bytes'])}", symbol="list"
    )
    _rich_echo(
        f"    Deployed files:         {_format_size(deploy_stats['total_size_bytes'])}",
        symbol="list",
    )
    _rich_echo(
        f"    OCI blobs:              {_format_size(oci_stats['total_size_bytes'])}", symbol="list"
    )


@cache.command(help="Remove all cached content")
@click.option("--force", "-f", is_flag=True, help="Skip confirmation prompt")
@click.option("--yes", "-y", is_flag=True, help="Skip confirmation prompt")
def clean(force: bool, yes: bool) -> None:
    """Remove all cache content (git repos, checkouts, HTTP responses, deployed and OCI bytes)."""
    from ..cache.paths import get_cache_root
    from ..core.command_logger import CommandLogger

    logger = CommandLogger("cache clean")
    try:
        root = get_cache_root()
    except (ValueError, OSError) as exc:
        logger.error(f"Cannot resolve cache root: {exc}")
        raise SystemExit(1) from exc

    if not force and not yes:
        confirmed = interactive.confirm(f"Remove all cache content in {root}?", default=False)
        if not confirmed:
            logger.progress("Aborted.")
            return

    logger.start("Cleaning cache...", symbol="gear")

    from ..cache.deploy_store import DeployStore
    from ..cache.git_cache import GitCache
    from ..cache.http_cache import HttpCache
    from ..cache.oci_blob_store import OciBlobStore

    failures: list[str] = []
    for cache_type in (GitCache, HttpCache, DeployStore, OciBlobStore):
        try:
            failures.extend(cache_type(root).clean_all())
        except OSError as exc:
            failures.append(f"{cache_type.__name__}: {exc}")
    if failures:
        logger.error("Cache cleanup incomplete; some cached content could not be removed.")
        for failure in failures:
            logger.error(failure)
        logger.error(
            "Close processes using the cache, check permissions, then retry apm cache clean."
        )
        raise SystemExit(1)

    logger.success("Cache cleaned.", symbol="check")


@cache.command(help="Remove Git checkout SHA groups older than N days")
@click.option(
    "--days",
    type=click.IntRange(min=0),
    default=30,
    show_default=True,
    help="Remove SHA groups not accessed within this many days",
)
def prune(days: int) -> None:
    """Remove stale cache entries based on last access time.

    Note: pruning uses mtime as the access indicator. Entries currently
    referenced by project lockfiles are NOT exempt -- freshness is
    determined solely by filesystem timestamps.
    """
    from ..cache.git_cache import CachePruneError, GitCache
    from ..cache.paths import get_cache_root
    from ..core.command_logger import CommandLogger

    logger = CommandLogger("cache prune")

    try:
        root = get_cache_root()
    except (ValueError, OSError) as exc:
        logger.error(f"Cannot resolve cache root: {exc}")
        raise SystemExit(1) from exc

    logger.start(f"Pruning SHA groups older than {days} days...", symbol="gear")

    git_cache = GitCache(root)
    try:
        pruned = git_cache.prune(max_age_days=days)
    except CachePruneError as exc:
        logger.error(str(exc))
        for path, error in exc.failures:
            logger.error(f"Could not prune {path}: {error}")
        logger.error("Check permissions or close programs using the cache, then retry.")
        raise SystemExit(1) from exc

    logger.success(f"Pruned {pruned} SHA group(s).", symbol="check")


def _format_size(size_bytes: int) -> str:
    """Format byte count as human-readable string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.1f} GB"
