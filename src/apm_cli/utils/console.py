"""Console utility functions for formatting and output."""

import os
import re
import sys
import threading
from contextlib import contextmanager
from typing import Any

import click

# Rich library imports with fallbacks
try:
    from rich import print as rich_print
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False
    Console = Any
    Panel = Any
    Table = Any
    rich_print = None

# Colorama imports for fallback
try:
    from colorama import Fore, Style, init

    init(autoreset=False)
    COLORAMA_AVAILABLE = True
except ImportError:
    COLORAMA_AVAILABLE = False
    Fore = None
    Style = None


# Status symbols for consistent iconography (ASCII-safe for Windows cp1252)
STATUS_SYMBOLS = {
    "success": "[*]",
    "sparkles": "[*]",
    "running": "[>]",
    "gear": "[*]",
    "info": "[i]",
    "warning": "[!]",
    "error": "[x]",
    "check": "[+]",
    "cross": "[x]",
    "list": "[#]",
    "preview": "[>]",
    "robot": "[>]",
    "metrics": "[#]",
    "default": "[>]",  # Default script marker
    "eyes": "[>]",  # Watch mode
    "folder": "[>]",  # Directory/folder operations
    "cogs": "[*]",  # Compilation/processing
    "plugin": "[>]",  # Plugin-related operations
    "search": "[>]",  # Search operations
    "download": "[>]",  # Download operations
    "update": "[~]",  # Plan diff: dep refreshed to a new ref/commit
    "remove": "[-]",  # Plan diff: dep removed from manifest
    "equal": "[=]",  # Plan diff: dep unchanged (verbose only)
}


# ASCII-only Rich consoles ------------------------------------------------------
_ascii_console_classes: dict[type, type] = {}
_ELLIPSIS_RUN = re.compile(r"([^\s|]{0,2})\u2026")


def ascii_safe(text: str) -> str:
    """Return *text* with every non-ASCII character as a Python escape (#4330).

    User-supplied text such as a project or package path may hold any
    character; output stays printable ASCII, so ``\u00fc`` prints as
    ``\\xfc``. Control characters are left to their callers.
    """
    if text.isascii():
        return text
    return text.encode("ascii", "backslashreplace").decode("ascii")


def _ascii_ellipsis(segment: Any) -> Any:
    """Return *segment* in ASCII: U+2026 runs become dots of the same width.

    Any other non-ASCII character left by a pre-built renderable is escaped.
    """
    text = segment.text
    if text.isascii():
        return segment
    if "\u2026" in text:
        text = _ELLIPSIS_RUN.sub(lambda m: "." * (len(m.group(1)) + 1), text)
    return segment._replace(text=ascii_safe(text))


def _piped_windows_width(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Keep the full width when a Windows console writes to a pipe or file (#4409).

    Rich treats any stream without VT support as a legacy Windows console and
    renders one column narrower, which only prevents an auto-wrap on an
    interactive old conhost. Rich keeps its own detection for a terminal.
    """
    if os.name != "nt" or "legacy_windows" in kwargs:
        return kwargs
    stream = kwargs.get("file") or (sys.stderr if kwargs.get("stderr") else sys.stdout)
    isatty = getattr(stream, "isatty", None)
    try:
        interactive = bool(isatty and isatty())
    except (OSError, ValueError):
        interactive = False
    return kwargs if interactive else {**kwargs, "legacy_windows": False}


def _ascii_console(base: Any, **kwargs: Any) -> Any:
    """Build *base* so boxes, rules, and trees render in printable ASCII.

    Rich picks ASCII box characters when the console encoding is not UTF.
    Reporting ``ascii`` keeps tables and panels within the encoding rule on
    every terminal. A non-class *base* (a test double) is called as is.
    """
    if not isinstance(base, type):
        return base(**kwargs)
    kwargs = _piped_windows_width(kwargs)
    cls = _ascii_console_classes.get(base)
    if cls is None:

        class _AsciiConsole(base):  # type: ignore[misc, valid-type]
            @property
            def encoding(self) -> str:
                return "ascii"

            def render_str(self, text: str, **kwargs: Any) -> Any:
                # Escape before layout so table columns size the escaped text.
                return super().render_str(ascii_safe(text), **kwargs)

            def _render_buffer(self, buffer: Any) -> str:
                # Rich truncates with U+2026 whatever the encoding (#3994); swap
                # it and up to two preceding cells for dots so columns stay aligned.
                # Rewrite segment text, before styles become ANSI escapes.
                return super()._render_buffer(_ascii_ellipsis(segment) for segment in buffer)

        cls = _ascii_console_classes.setdefault(base, _AsciiConsole)
    return cls(**kwargs)


def new_console(**kwargs: Any) -> Any:
    """Return a new Rich console that renders boxes and rules in ASCII.

    The one constructor for Rich consoles in APM; ``kwargs`` pass through to
    ``rich.console.Console``.
    """
    from rich import console as rich_console

    return _ascii_console(rich_console.Console, **kwargs)


_UNSET: Any = object()


def new_table(*args: Any, box: Any = _UNSET, **kwargs: Any) -> Any:
    """Return a new Rich table drawn with the ASCII box (#4089).

    The one constructor for Rich tables in APM; ``args``/``kwargs`` pass
    through to ``rich.table.Table``. ``box`` may only be ``None`` (no box) or
    an ASCII box, so a table stays ASCII on any console that renders it.
    """
    from rich import box as rich_box
    from rich.table import Table as RichTable

    if box is _UNSET:
        box = rich_box.ASCII
    elif box is not None and not box.ascii:
        raise ValueError("new_table() draws ASCII boxes only; pass box=None or an ASCII box")
    return RichTable(*args, box=box, **kwargs)


# Thread-safe console singleton ------------------------------------------------
_console_instance: Any | None = None
_console_lock = threading.Lock()
_console_stderr: bool = False
_stderr_console_instance: Any | None = None


def _get_stderr_console() -> Any | None:
    """Get a Rich console bound to stderr, even when normal output goes to stdout.

    For diagnostics that must never mix with command output (for example a
    deprecation warning ahead of ``--format json``).
    """
    global _stderr_console_instance
    if _console_stderr:
        return _get_console()
    if _stderr_console_instance is not None or not RICH_AVAILABLE:
        return _stderr_console_instance
    with _console_lock:
        if _stderr_console_instance is None:
            try:  # noqa: SIM105
                _stderr_console_instance = _ascii_console(Console, stderr=True)
            except Exception:
                pass
    return _stderr_console_instance


def _get_console() -> Any | None:
    """Get Rich console instance if available (singleton, thread-safe)."""
    global _console_instance
    if _console_instance is not None:
        return _console_instance
    if not RICH_AVAILABLE:
        return None
    with _console_lock:
        if _console_instance is not None:
            return _console_instance
        try:  # noqa: SIM105
            _console_instance = _ascii_console(Console, stderr=_console_stderr)
        except Exception:
            pass
    return _console_instance


def set_console_stderr(enabled: bool = True) -> None:
    """Route all console output to stderr.

    Call BEFORE any output is emitted (e.g. at CLI entry under --json).
    Resets the console singleton so the next _get_console() call picks
    up the new stream.
    """
    global _console_stderr, _console_instance
    with _console_lock:
        _console_stderr = enabled
        _console_instance = None


def _reset_console() -> None:
    """Reset the console singleton. For testing only."""
    global _console_instance, _console_stderr, _stderr_console_instance
    with _console_lock:
        _console_instance = None
        _stderr_console_instance = None
        _console_stderr = False


def _mask_resolved(text: Any) -> Any:
    """*text* through the output sink owner: resolved credential values masked (#6768)."""
    from apm_cli.utils.credential_rendering import mask_resolved_values

    return mask_resolved_values(text)


def emit_intentional_stdout(text: str) -> None:
    """Write *text* and a newline (LF) to the process's current stdout (fd 1).

    The one writer of output a command prints on purpose for a caller to
    consume, such as ``apm auth --export``'s ``export`` line. It writes to fd 1
    itself, never through a stream that holds a console handle from earlier:
    on Windows, Click's console writer keeps the standard output handle it
    found at import, and once fd 1 has been re-pointed (``os.dup2``) and
    restored that handle is closed, so a native console reports "Windows
    error 6" (#6775). The newline is LF on every platform: the output is for a
    program such as ``eval "$(...)"``, and a POSIX shell's command substitution
    strips only LF, so a CR would end up inside the value.
    """
    sys.stdout.flush()
    data = (text + "\n").encode("utf-8")
    while data:
        data = data[os.write(1, data) :]


def write_aborted() -> None:
    """End an interrupt the way click ends one: a newline, then "Aborted!" (#7235).

    Plain bytes on stderr, for an interrupt that arrives before click runs.
    """
    sys.stderr.write("\nAborted!\n")
    sys.stderr.flush()


# A heuristic: tools other than apm count only where a hint puts a command, so prose
# about git still wraps. A hint that prints a new tool needs its name in this list.
_COMMAND = re.compile(
    r"(?<!\.)\bapm |(?:^ +|: +|['\"`(])"
    r"(?:az|chmod|claude|codex|export|gh|git|mkdir|mv|npm|npx|pip|printf|python3?|rm|ssh-add|sudo|uv|"
    r"Remove-Item) ",
    re.MULTILINE,
)


def _rich_echo(
    message: str,
    color: str = "white",
    style: str = None,  # noqa: RUF013
    bold: bool = False,
    symbol: str = None,  # noqa: RUF013
    *,
    soft_wrap: bool = False,
    err: bool = False,
):
    """Echo message with Rich formatting or colorama fallback.

    ``err=True`` writes to stderr regardless of the configured output stream.
    Error lines (red, or the ``error`` symbol) always go to stderr.
    """
    # Handle backward compatibility - if style is provided, use it as color
    if style is not None:
        color = style

    # A hard-wrapped URL or command no longer opens or runs when copied (#3994, #7519).
    # Checked before the symbol is added: an indent marks a command only at the line start.
    soft_wrap = soft_wrap or "://" in message or bool(_COMMAND.search(message))
    if symbol and symbol in STATUS_SYMBOLS:
        symbol_char = STATUS_SYMBOLS[symbol]
        message = f"{symbol_char} {message}"
    message = _mask_resolved(message)

    err = err or color == "red" or symbol == "error"
    console = _get_stderr_console() if err else _get_console()
    if console:
        # Piped or captured output is never hard-wrapped: a wrapped command or
        # path no longer copies, greps or parses as one line.
        soft_wrap = soft_wrap or not console.is_terminal
        try:
            style_str = color
            if bold:
                style_str = f"bold {color}"
            console.print(
                message,
                style=style_str,
                highlight=False,
                markup=False,
                soft_wrap=soft_wrap,
            )
            return
        except Exception:
            pass

    # Colorama fallback
    if COLORAMA_AVAILABLE and Fore:
        color_map = {
            "red": Fore.RED,
            "green": Fore.GREEN,
            "yellow": Fore.YELLOW,
            "blue": Fore.BLUE,
            "cyan": Fore.CYAN,
            "white": Fore.WHITE,
            "magenta": Fore.MAGENTA,
            "muted": Fore.WHITE,  # Add muted mapping
            "info": Fore.BLUE,
        }
        color_code = color_map.get(color, Fore.WHITE)
        style_code = Style.BRIGHT if bold else ""
        click.echo(
            f"{color_code}{style_code}{ascii_safe(message)}{Style.RESET_ALL}",
            err=err or _console_stderr,
        )
    else:
        click.echo(ascii_safe(message), err=err or _console_stderr)


def _rich_success(message: str, symbol: str = None):  # noqa: RUF013
    """Display success message with green color and bold styling."""
    _rich_echo(message, color="green", symbol=symbol, bold=True)


# Every warning and error message this process printed, unwrapped (one per call):
# the verified-state record judges these, never terminal-wrapped lines (W3d A2).
EMITTED: list[str] = []


def _rich_error(
    message: str,
    symbol: str = None,  # noqa: RUF013
    *,
    err: bool = True,
    soft_wrap: bool = False,
):
    """Display an error message in red on stderr."""
    EMITTED.append(message)
    _rich_echo(message, color="red", symbol=symbol, err=err, soft_wrap=soft_wrap)


def _rich_warning(
    message: str,
    symbol: str = None,  # noqa: RUF013
    *,
    err: bool = False,
    soft_wrap: bool = False,
):
    """Display warning message with yellow color (``err=True`` writes to stderr).

    Continuation lines carry remediation commands; they are never hard-wrapped,
    so a command and its argument stay on one copy-pasteable line.
    """
    EMITTED.append(message)
    head, sep, rest = message.partition("\n")
    _rich_echo(head, color="yellow", symbol=symbol, err=err, soft_wrap=soft_wrap)
    if sep:
        _rich_echo(rest, color="yellow", soft_wrap=True, err=err)


def _rich_info(
    message: str,
    symbol: str = None,  # noqa: RUF013
    *,
    soft_wrap: bool = False,
):
    """Display info message with blue color."""
    _rich_echo(message, color="blue", symbol=symbol, soft_wrap=soft_wrap)


def _rich_panel(content: str, title: str = None, style: str = "cyan"):  # noqa: RUF013
    """Display content in a Rich panel with fallback."""
    content = _mask_resolved(content)
    console = _get_console()
    if console and Panel:
        try:
            panel = Panel(content, title=title, border_style=style)
            console.print(panel)
            return
        except Exception:
            pass

    # Fallback to simple text display
    if title:
        click.echo(f"\n--- {title} ---")
    click.echo(content)
    if title:
        click.echo("-" * (len(title) + 8))


def _create_files_table(files_data: list, title: str = "Files") -> Any | None:
    """Create a Rich table for file display."""
    if not RICH_AVAILABLE or not Table:
        return None

    try:
        table = new_table(title=title, show_header=True, header_style="bold cyan")
        table.add_column("File", style="bold white")
        table.add_column("Description", style="white")

        for file_info in files_data:
            if isinstance(file_info, dict):
                table.add_row(file_info.get("name", ""), file_info.get("description", ""))
            elif isinstance(file_info, (list, tuple)) and len(file_info) >= 2:
                table.add_row(str(file_info[0]), str(file_info[1]))
            else:
                table.add_row(str(file_info), "")

        return table
    except Exception:
        return None


@contextmanager
def show_download_spinner(repo_name: str):
    """Show spinner during download operations.

    Usage:
        with show_download_spinner("microsoft/apm-sample-package"):
            # Long-running download here
            pass
    """
    console = _get_console()
    if console and RICH_AVAILABLE:
        try:
            with console.status(f"[cyan]Downloading {repo_name}...", spinner="dots") as status:
                yield status
        except Exception:
            # Fallback if Rich fails
            click.echo(f"Downloading {repo_name}...")
            yield None
    else:
        # Fallback for non-Rich environments
        click.echo(f"Downloading {repo_name}...")
        yield None
