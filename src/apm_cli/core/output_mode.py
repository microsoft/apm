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
    consumed = _consumed(args, takes_value)
    for index, arg in enumerate(args):
        if index in consumed:  # another option's separated value, never an option
            continue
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


def value_options(ctx: Any, argv: Sequence[str]) -> frozenset[str]:
    """The options that take a value on the command path *argv* invokes: short letters
    (``o``) and long names (``--output``), read from the Click commands' own params, the
    one owner of each option's arity."""
    import click

    names: set[str] = set()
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
                for opt in (*param.opts, *param.secondary_opts):
                    if opt.startswith("--"):
                        names.add(opt)
                    elif len(opt) == 2 and opt[0] == "-":
                        names.add(opt[1])
    return frozenset(names)


def _consumed(args: tuple[str, ...], takes_value: frozenset[str]) -> frozenset[int]:
    """The indices of the tokens value-taking options read as their separated value
    (``-o X``, ``-go X``, ``--output X``), as Click parses them."""
    taken: set[int] = set()
    index = 0
    while index < len(args) and args[index] != "--":
        if _reads_next(args[index], takes_value):
            taken.add(index + 1)
            index += 1
        index += 1
    return frozenset(taken)


def _reads_next(arg: str, takes_value: frozenset[str]) -> bool:
    """Whether option token *arg* takes the next token as its value."""
    if arg.startswith("--"):
        return "=" not in arg and arg in takes_value
    if not arg.startswith("-") or len(arg) < 2:
        return False
    for position in range(1, len(arg)):
        if arg[position] in takes_value:
            return position == len(arg) - 1
        if not arg[position].isalpha():
            return False
    return False


def _contains_command(args: tuple[str, ...], command: tuple[str, ...]) -> bool:
    """Return whether command tokens occur contiguously in the raw argv."""
    width = len(command)
    return any(args[index : index + width] == command for index in range(len(args) - width + 1))


def detect_output_mode(
    argv: Sequence[str], *, takes_value: frozenset[str] = frozenset()
) -> OutputMode:
    """Detect machine output from the complete command-line intent.

    *takes_value* names the options that take a value on the invoked command path
    (:func:`value_options`), so grouped short options and separated values read as
    Click reads them.
    """
    args = tuple(argv)
    consumed = _consumed(args, takes_value)
    if any(arg == "--json" for index, arg in enumerate(args) if index not in consumed):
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
