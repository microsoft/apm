"""Lightweight installed entrypoint for standalone version reporting."""

import sys


def main() -> None:
    """Run the CLI; an interrupt anywhere ends as click's own does (#7235)."""
    try:
        # First, before the heavy imports: a Ctrl+C Python drops inside an import-lock
        # callback is recorded, and raised below if nothing raised it earlier (#7274).
        from apm_cli.core.termination import raise_deferred_termination, route_interrupt_early

        route_interrupt_early()
        try:
            _main()
        except SystemExit:
            raise_deferred_termination()  # a clean exit becomes the interrupt
            raise
        raise_deferred_termination()
    except KeyboardInterrupt:
        # Before click takes over (imports, the record replay) nothing prints
        # "Aborted!"; end exactly as click does: a newline, "Aborted!", exit 1.
        from apm_cli.utils.console import write_aborted

        write_aborted()
        sys.exit(1)


def _main() -> None:
    """Report a standalone version without importing Git-dependent commands."""
    import gc

    # PROCESS-WIDE: a short-lived CLI that allocates many small acyclic objects
    # pays hundreds of young-generation collections; raise the gen-0 threshold.
    gc.set_threshold(100_000, 50, 50)
    from apm_cli.version import get_version

    # Startup work, as when the package computed it at import, but now under the
    # interrupt handler above (#7235).
    get_version()
    if sys.argv[1:] == ["--version"]:
        import click

        from apm_cli.version_output import print_version

        command = click.Command(
            "apm",
            params=[
                click.Option(
                    ["--version"],
                    is_flag=True,
                    callback=print_version,
                    expose_value=False,
                    is_eager=True,
                )
            ],
        )
        command.main(args=sys.argv[1:])
        return

    from apm_cli.install import local_repass_record, verdict_record

    argv = sys.argv[1:]
    local_repass_record.clear_user_staging(argv)
    if verdict_record.replay(argv) or local_repass_record.replay(argv):
        return
    with verdict_record.recording(argv), local_repass_record.recording(argv):
        # Imported inside the record: TLS startup reads its settings at import, so
        # the entry state precedes it and the reads are logged.
        from apm_cli.cli import main as cli_main

        cli_main()


if __name__ == "__main__":
    main()
