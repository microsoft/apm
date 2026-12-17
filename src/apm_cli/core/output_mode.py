"""Process-wide stdout mode selected before any CLI notification."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

_MACHINE_FORMATS = frozenset({"json", "sarif", "yaml"})


@dataclass(frozen=True)
class OutputMode:
    """Describe whether stdout is reserved for machine-readable output."""

    machine_readable: bool = False


def _option_has_value(
    args: tuple[str, ...],
    long_name: str,
    short_name: str,
    values: frozenset[str],
    takes_value: frozenset[str] = frozenset(),
) -> bool:
    """Return whether a Click option carries one of the requested values."""
    for index, arg in enumerate(args):
        lower = arg.lower()
        if lower in {long_name, short_name}:
            if index + 1 < len(args) and args[index + 1].lower() in values:
                return True
            continue
        for prefix in (f"{long_name}=", f"{short_name}=", short_name):
            if lower.startswith(prefix) and lower[len(prefix) :] in values:
                return True
        if (grouped := _grouped_short_value(args, index, short_name, takes_value)) is not None:
            if grouped.lower() in values:
                return True
    return False


def _grouped_short_value(
    args: tuple[str, ...], index: int, short_name: str, takes_value: frozenset[str]
) -> str | None:
    """The value Click reads for *short_name* inside grouped short options (``-gf json``,
    ``-gfjson``), letter by letter as Click does: a letter in *takes_value* takes the
    rest of the token as its value (``pack -ofjson`` is ``-o fjson``). ``None`` when
    the token does not group *short_name* as an option."""
    arg = args[index]
    if arg.startswith("--") or not arg.startswith("-") or len(arg) < 3:
        return None
    for position in range(2, len(arg)):
        previous = arg[position - 1]
        if previous in takes_value or not previous.isalpha():
            return None
        if arg[position] == short_name[1]:
            if rest := arg[position + 1 :]:
                return rest
            return args[index + 1] if index + 1 < len(args) else None
    return None


def short_value_options(ctx: Any, argv: Sequence[str]) -> frozenset[str]:
    """The short options that take a value on the command path *argv* invokes, read
    from the Click commands' own params, the one owner of each option's arity."""
    import click

    letters: set[str] = set()
    command = ctx.command
    for token in (None, *argv):
        if token is not None:
            if token.startswith("-") or not isinstance(command, click.Group):
                continue
            try:
                found = command.get_command(ctx, token)
            except Exception:  # an unloadable command: Click reports it itself
                found = None
            if found is None:
                continue
            command = found
        for param in command.params:
            if isinstance(param, click.Option) and not param.is_flag and not param.count:
                letters.update(
                    opt[1]
                    for opt in (*param.opts, *param.secondary_opts)
                    if len(opt) == 2 and opt[0] == "-" and opt[1] != "-"
                )
    return frozenset(letters)


def _contains_command(args: tuple[str, ...], command: tuple[str, ...]) -> bool:
    """Return whether command tokens occur contiguously in the raw argv."""
    width = len(command)
    return any(args[index : index + width] == command for index in range(len(args) - width + 1))


def detect_output_mode(
    argv: Sequence[str], *, takes_value: frozenset[str] = frozenset()
) -> OutputMode:
    """Detect machine output from the complete command-line intent.

    *takes_value* names the short options that take a value on the invoked command
    path (:func:`short_value_options`), so grouped short options read as Click reads them.
    """
    args = tuple(argv)
    if "--json" in args:
        return OutputMode(machine_readable=True)
    if _option_has_value(args, "--format", "-f", _MACHINE_FORMATS, takes_value):
        return OutputMode(machine_readable=True)
    if _contains_command(args, ("lock", "export")):
        return OutputMode(machine_readable=True)
    if _contains_command(args, ("policy", "status")) and _option_has_value(
        args,
        "--output",
        "-o",
        frozenset({"json"}),
        takes_value,
    ):
        return OutputMode(machine_readable=True)
    return OutputMode()


def configure_output_mode(mode: OutputMode) -> None:
    """Apply process output routing before any console singleton is created."""
    from apm_cli.utils.console import set_console_stderr

    set_console_stderr(mode.machine_readable)
