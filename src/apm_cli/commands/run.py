"""APM run and preview commands."""

import shlex
import sys
from pathlib import Path

import click

from ..core.command_logger import CommandLogger
from ..utils.console import STATUS_SYMBOLS, _rich_panel
from ._helpers import (
    HIGHLIGHT,
    RESET,
    _get_console,
    _get_default_script,
    _list_available_scripts,
    _rich_blank_line,
)

# `apm run --list` (#5756): the scripts output `apm list` printed up to 0.39,
# byte-for-byte. It only reads apm.yml; it never runs a script.
_DEFAULT_SCRIPT = "start"
_EXAMPLE_LINES = (
    "scripts:",
    '  start: "codex run main.prompt.md"',
    '  fast: "llm prompt main.prompt.md -m github/gpt-4o-mini"',
)


def _show_no_scripts(logger: CommandLogger) -> None:
    logger.warning("No scripts found.")
    try:
        _rich_panel(
            "\n".join(_EXAMPLE_LINES) + " ",
            title=f"{STATUS_SYMBOLS['info']} Add scripts to your apm.yml file",
            style="blue",
        )
    except (ImportError, NameError):
        logger.progress("Add scripts to your apm.yml file:")
        for line in _EXAMPLE_LINES:
            click.echo(line)


def _marker(name: str, default_script: str | None) -> str:
    return STATUS_SYMBOLS["default"] if name == default_script else "  "


def _shown(command: str) -> str:
    """A script command as APM prints it: its outline, every value masked (#5990)."""
    from apm_cli.hook_contract import display_hook_command

    return display_hook_command(str(command))


def _listed(command: str) -> str:
    """A script command as a scripts listing prints it: its text, credentials redacted (#6100)."""
    from apm_cli.hook_contract import display_script_command

    return display_script_command(str(command))


def _print_table(console, scripts: dict[str, str], default_script: str | None) -> None:
    from apm_cli.utils.console import new_table

    table = new_table(title=" Available Scripts", show_header=True, header_style="bold cyan")
    table.add_column("", style="cyan", width=3)
    table.add_column("Script", style="bold white", min_width=12)
    table.add_column("Command", style="white")
    for name, command in scripts.items():
        table.add_row(_marker(name, default_script), name, _listed(command))
    console.print(table)
    if default_script:
        info, default = STATUS_SYMBOLS["info"], STATUS_SYMBOLS["default"]
        note = f"{info} {default} = default script (runs when no script name specified)"
        console.print(f"\n[muted]{note}[/muted]")


def _echo_plain(logger: CommandLogger, scripts: dict[str, str], default_script: str | None):
    logger.progress("Available scripts:")
    for name, command in scripts.items():
        click.echo(
            f"  {_marker(name, default_script)} {HIGHLIGHT}{name}{RESET}: {_listed(command)}"
        )
    if default_script:
        click.echo(f"\n{STATUS_SYMBOLS['info']} {STATUS_SYMBOLS['default']} = default script")


def _show_scripts(logger: CommandLogger) -> None:
    """Print the scripts in the cwd's ``apm.yml``; exit 1 only on a read error."""
    try:
        scripts = _list_available_scripts()
        if not scripts:
            _show_no_scripts(logger)
            return
        default_script = _DEFAULT_SCRIPT if _DEFAULT_SCRIPT in scripts else None
        console = _get_console()
        if console:
            try:
                _print_table(console, scripts, default_script)
                return
            except Exception:
                pass
        _echo_plain(logger, scripts, default_script)
    except Exception as e:
        logger.error(f"Error listing scripts: {e}")
        sys.exit(1)


@click.command(help="Run a script with parameters (experimental)")
@click.argument("script_name", required=False)
@click.option("--param", "-p", multiple=True, help="Parameter in format name=value")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@click.option(
    "--list",
    "list_scripts",
    is_flag=True,
    help="List the scripts in apm.yml and exit (runs nothing)",
)
@click.pass_context
def run(ctx, script_name, param, verbose, list_scripts):
    """Run a script from apm.yml (uses 'start' script if no name specified)."""
    if list_scripts:
        _list_scripts(script_name, param)
        return
    logger = CommandLogger("run", verbose=verbose)
    try:
        # If no script name specified, use 'start' script
        if not script_name:
            script_name = _get_default_script()
            if not script_name:
                logger.error("No script specified and no 'start' script defined in apm.yml")
                logger.progress("Available scripts:")
                scripts = _list_available_scripts()

                console = _get_console()
                if console:
                    try:
                        from apm_cli.utils.console import new_table

                        # Show available scripts in a table
                        table = new_table(show_header=False, box=None, padding=(0, 1))
                        table.add_column("Icon", style="cyan")
                        table.add_column("Script", style="highlight")
                        table.add_column("Command", style="white")

                        for name, command in scripts.items():
                            table.add_row("  ", name, _listed(command))

                        console.print(table)
                    except Exception:
                        for name, command in scripts.items():
                            click.echo(f"  - {HIGHLIGHT}{name}{RESET}: {_listed(command)}")
                else:
                    for name, command in scripts.items():
                        click.echo(f"  - {HIGHLIGHT}{name}{RESET}: {_listed(command)}")
                sys.exit(1)

        # Parse parameters
        params = {}
        for p in param:
            if "=" in p:
                param_name, value = p.split("=", 1)
                params[param_name] = value
                logger.verbose_detail(f"  - {param_name}")  # never its value (#5990)

        # Import and use script runner
        try:
            from ..core.script_runner import ScriptRunner

            script_runner = ScriptRunner()
            success = script_runner.run_script(script_name, params)

            if not success:
                logger.error("Script execution failed")
                sys.exit(1)
            # The runner already printed the timed success line (#3994).

        except ImportError as ie:
            logger.warning("Script runner not available yet")
            logger.verbose_detail(f"Import error: {ie}")
            logger.verbose_detail(f"Would run script: {script_name} with params {params}")
        except Exception as ee:
            logger.error(f"Script execution error: {ee}")
            sys.exit(1)

    except Exception as e:
        logger.error(f"Error running script: {e}")
        sys.exit(1)


def _list_scripts(script_name, param):
    """Print the scripts in apm.yml as 0.39 ``apm list`` did; run nothing."""
    if script_name or param:
        raise click.UsageError("--list takes no SCRIPT_NAME or --param")
    _show_scripts(CommandLogger("run"))


@click.command(help="Preview a script's compiled prompt files")
@click.argument("script_name", required=False)
@click.option("--param", "-p", multiple=True, help="Parameter in format name=value")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output")
@click.pass_context
def preview(ctx, script_name, param, verbose):
    """Preview compiled prompt files for a script."""
    logger = CommandLogger("preview", verbose=verbose)
    try:
        # If no script name specified, use 'start' script
        if not script_name:
            script_name = _get_default_script()
            if not script_name:
                logger.error("No script specified and no 'start' script defined in apm.yml")
                sys.exit(1)

        logger.start(f"Previewing script: {script_name}")

        # Parse parameters
        params = {}
        for p in param:
            if "=" in p:
                param_name, value = p.split("=", 1)
                params[param_name] = value
                logger.verbose_detail(f"  - {param_name}")  # never its value (#5990)

        # Import and use script runner for preview
        try:
            from ..core.script_runner import ScriptRunner

            script_runner = ScriptRunner()

            # Get the script command
            scripts = script_runner.list_scripts()
            if script_name not in scripts:
                logger.error(f"Script '{script_name}' not found")
                sys.exit(1)

            command = scripts[script_name]

            try:
                # Show original and compiled commands in panels
                _rich_panel(_shown(command), title=" Original command", style="blue")

                # Auto-compile prompts to show what would be executed.
                # preview only needs the command and compiled prompt file list.
                compiled_command, compiled_prompt_files, _ = script_runner._auto_compile_prompts(
                    command, params
                )

                if compiled_prompt_files:
                    _rich_panel(_shown(compiled_command), title="> Compiled command", style="green")
                else:
                    _rich_panel(
                        _shown(compiled_command),
                        title="> Command (no prompt compilation)",
                        style="yellow",
                    )
                    logger.warning(
                        "No .prompt.md files found in command. APM only compiles files ending with '.prompt.md'"
                    )

                # Show compiled files if any .prompt.md files were processed
                if compiled_prompt_files:
                    file_list = []
                    for prompt_file in compiled_prompt_files:
                        output_name = Path(prompt_file).stem.replace(".prompt", "") + ".txt"
                        compiled_path = Path(".apm/compiled") / output_name
                        file_list.append(str(compiled_path))

                    files_content = "\n".join([f" {file}" for file in file_list])
                    _rich_panel(files_content, title=" Compiled prompt files", style="cyan")
                else:
                    _rich_panel(
                        "No .prompt.md files were compiled.\n\n"
                        + "APM only compiles files ending with '.prompt.md' extension.\n"
                        + "Other files are executed as-is by the runtime.",
                        title="[i]  Compilation Info",
                        style="cyan",
                    )

            except (ImportError, NameError):
                # Fallback display
                logger.progress("Original command:")
                click.echo(f"  {_shown(command)}")

                compiled_command, compiled_prompt_files, _ = script_runner._auto_compile_prompts(
                    command, params
                )

                if compiled_prompt_files:
                    logger.progress("Compiled command:")
                    click.echo(f"  {_shown(compiled_command)}")

                    logger.progress("Compiled prompt files:")
                    for prompt_file in compiled_prompt_files:
                        output_name = Path(prompt_file).stem.replace(".prompt", "") + ".txt"
                        compiled_path = Path(".apm/compiled") / output_name
                        click.echo(f"  - {compiled_path}")
                else:
                    logger.warning("Command (no prompt compilation):")
                    click.echo(f"  {_shown(compiled_command)}")
                    logger.progress("APM only compiles files ending with '.prompt.md' extension.")

            _rich_blank_line()
            # Repeat the params, or 'apm run' leaves ${input:...} unresolved (#3994).
            # Never their values (#5990): a placeholder the user replaces, so the
            # printed command stays runnable.
            shown_params = [f"{name}=<value>" for name in params]
            run_cmd = shlex.join(
                ["apm", "run", script_name, *(f for p in shown_params for f in ("--param", p))]
            )
            replace = " (replace each <value> with yours)" if params else ""
            logger.success(f"Preview complete! Execute with: {run_cmd}{replace}")

        except ImportError:
            logger.warning("Script runner not available yet")

    except Exception as e:
        logger.error(f"Error previewing script: {e}")
        sys.exit(1)
