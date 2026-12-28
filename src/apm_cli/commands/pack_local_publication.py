"""``apm pack`` output for local plugin publication (#2432).

An explicit ``--marketplace`` makes pack write the native plugin files into each
local marketplace entry folder; with ``--check-clean`` it only reports which of
them drifted. This module derives the run mode from the command line and shows
what the run did. The decisions live in ``marketplace/local_publication.py``.
"""

from __future__ import annotations

import click

from ..core.build_orchestrator import BuildResult, OutputKind
from ..marketplace.local_publication import (
    CHECK,
    DIFFERS_MESSAGE,
    DRIFT_CODE,
    DRY_RUN,
    PUBLISH,
    LocalPublicationPlan,
)


def local_publication_mode(
    ctx, marketplace_formats: tuple[str, ...] | None, check_clean: bool, dry_run: bool
) -> str | None:
    """The mode an explicit ``--marketplace`` selects, or ``None`` when pack publishes nothing.

    Only a value given on the command line counts, and ``--marketplace none`` never publishes.
    """
    source = ctx.get_parameter_source("marketplace_filter")
    if source is not click.core.ParameterSource.COMMANDLINE or marketplace_formats == ():
        return None
    if check_clean:
        return CHECK
    return DRY_RUN if dry_run else PUBLISH


def _plan(result: BuildResult) -> LocalPublicationPlan | None:
    return next(
        (
            sub.payload
            for sub in result.producer_results
            if sub.kind is OutputKind.LOCAL_PUBLICATION
        ),
        None,
    )


def local_drift_gate(result: BuildResult) -> tuple[bool, list[dict[str, str]]]:
    """Whether a ``--check-clean`` run found drifted local plugin files, and one error per file.

    Drift is an existing file that differs from what pack generates; a missing file is not.
    """
    plan = _plan(result)
    if plan is None or plan.mode != CHECK:
        return False, []
    errors = [
        {"code": DRIFT_CODE, "message": f"{path}: {DIFFERS_MESSAGE}"} for path in plan.drifted()
    ]
    return bool(errors), errors


def render_local_publication(logger, result: BuildResult) -> None:
    """Show which local plugin files a run created, would create, or found drifted."""
    plan = _plan(result)
    if plan is None:
        return
    for warning in plan.warnings:
        logger.warning(warning)
    rows = plan.rows()
    if plan.mode == CHECK:
        drifted = plan.drifted()
        if drifted:
            logger.error(f"Local plugin files drifted [{', '.join(drifted)}]")
            logger.info(
                "Pack never overwrites a file: move a drifted file aside or delete it, "
                "then run pack again."
            )
        elif rows:
            logger.success("Local plugin files match regenerated output")
        for row in rows:
            if row["status"] == "missing":
                logger.info(f"    {row['path']}  [missing on disk; would be created]")
    elif plan.mode == DRY_RUN:
        for row in rows:
            if row["status"] == "would_create":
                logger.dry_run_notice(f"Would create {row['path']}")
    else:
        created = [row["path"] for row in rows if row["status"] == "created"]
        if created:
            logger.success(f"Created {len(created)} local plugin file(s)")
            for path in created:
                logger.info(f"    {path}")
