"""Lightweight installed entrypoint for standalone version reporting."""

import sys


def _early_interrupt(signum: int, frame: object) -> None:
    """Ctrl+C before the CLI routes it (#7274): recorded by core/termination, or, before
    that module loads, marked on the package for it to adopt; then raised."""
    termination = sys.modules.get("apm_cli.core.termination")
    if termination is not None:
        termination.interrupt_early(signum, frame)
        return
    sys.modules["apm_cli"]._sigterm_before_owner = True
    raise KeyboardInterrupt


def _quiet_dropped_interrupt(unraisable: object) -> None:
    """A ``KeyboardInterrupt`` Python could not raise prints nothing: it is recorded (#7235)."""
    if not isinstance(getattr(unraisable, "exc_value", None), KeyboardInterrupt):
        sys.__unraisablehook__(unraisable)


def _route_interrupt_early() -> None:
    """Before any other import (the builtin ``_signal`` only): only over Python's own handler,
    so an ignored SIGINT stays ignored. One ``getsignal`` and one ``sigaction``."""
    import _signal

    if _signal.getsignal(_signal.SIGINT) is _signal.default_int_handler:
        _signal.signal(_signal.SIGINT, _early_interrupt)
        sys.unraisablehook = _quiet_dropped_interrupt


def main() -> None:
    """Run the CLI; an interrupt anywhere ends as click's own does (#7235)."""
    try:
        # First: a Ctrl+C Python drops inside an import-lock callback is recorded, and
        # raised below if nothing raised it earlier (#7274).
        _route_interrupt_early()
        from apm_cli.core.termination import raise_deferred_termination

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
