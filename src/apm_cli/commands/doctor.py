"""``apm doctor`` top-level command.

Thin Click wrapper around :func:`apm_cli.commands.marketplace.doctor.run_doctor`.
Thin Click wrapper around the marketplace doctor module where the existing
implementation lives. Future PRs may add additional domains (lockfile,
cache, runtime, config) by extending ``run_doctor``.
"""

from __future__ import annotations

import sys

import click


@click.command(
    help=(
        "Run environment diagnostics (git, network, auth, marketplace "
        "config). Reports a pass/fail table and exits non-zero "
        "if a critical check fails."
    ),
    short_help="Run environment diagnostics",
)
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@click.option(
    "--format",
    "-f",
    "output_format",
    type=click.Choice(["text", "json"], case_sensitive=False),
    default="text",
    show_default=True,
    help="Output format; json writes one versioned document to stdout.",
)
def doctor(verbose, output_format="text"):
    """Top-level diagnostic entry point."""
    if output_format.lower() == "json":
        _doctor_json(verbose)
        return

    from .marketplace.doctor import run_doctor

    exit_code = run_doctor(verbose, logger_name="doctor")
    if exit_code != 0:
        sys.exit(exit_code)


def _doctor_json(verbose: bool) -> None:
    """Emit one ``doctor`` JSON document and keep text-mode exit codes."""
    from ..core.json_envelope import (
        emit,
        error_entry,
        report,
        reserved_stdout,
        source_free_message,
    )
    from .marketplace.doctor import build_doctor_report, collect_doctor_checks

    with reserved_stdout():
        try:
            checks, exit_code = collect_doctor_checks(verbose, logger_name="doctor")
            doc = build_doctor_report(checks, exit_code=exit_code)
        except Exception as exc:
            doc = report(
                "doctor",
                ok=False,
                errors=[
                    error_entry("doctor-failed", source_free_message("apm doctor failed", exc))
                ],
                schema_version=1,
            )
            exit_code = 1

    emit(doc)
    if exit_code != 0:
        sys.exit(exit_code)
