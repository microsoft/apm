"""Unit tests for apm_cli.utils.console."""

import importlib
import sys
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.unit


class TestStatusSymbols:
    """Tests for STATUS_SYMBOLS dictionary."""

    def test_required_keys_present(self):
        from apm_cli.utils.console import STATUS_SYMBOLS

        required = [
            "success",
            "sparkles",
            "running",
            "gear",
            "info",
            "warning",
            "error",
            "check",
            "cross",
            "list",
            "preview",
            "robot",
            "metrics",
            "default",
        ]
        for key in required:
            assert key in STATUS_SYMBOLS, f"Missing key: {key}"

    def test_all_values_are_strings(self):
        from apm_cli.utils.console import STATUS_SYMBOLS

        for k, v in STATUS_SYMBOLS.items():
            assert isinstance(v, str), f"Symbol for '{k}' is not a string"


class TestGetConsole:
    """Tests for _get_console()."""

    def setup_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def teardown_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def test_returns_console_when_rich_available(self):
        from apm_cli.utils.console import _get_console

        result = _get_console()
        # Rich is installed in test environment, so we expect a Console object.
        assert result is not None

    def test_returns_none_when_console_raises(self):
        from apm_cli.utils.console import _get_console

        with patch("apm_cli.utils.console.Console", side_effect=Exception("fail")):
            result = _get_console()
        assert result is None

    def test_returns_none_when_rich_unavailable(self):
        from apm_cli.utils.console import _get_console

        with patch("apm_cli.utils.console.RICH_AVAILABLE", False):
            result = _get_console()
        assert result is None


class TestRichEcho:
    """Tests for _rich_echo()."""

    def test_basic_message_via_rich(self, capsys):
        from apm_cli.utils.console import _rich_echo

        # Rich is available; no exception expected.
        _rich_echo("hello world")
        # Just ensure no crash; Rich writes to its own stream.

    def test_style_param_used_as_color(self, capsys):
        """style= parameter is a backward-compat alias for color=."""
        from apm_cli.utils.console import _rich_echo

        mock_console = MagicMock()
        with patch("apm_cli.utils.console._get_console", return_value=mock_console):
            _rich_echo("msg", style="cyan")
        mock_console.print.assert_called_once()
        _, kwargs = mock_console.print.call_args
        assert kwargs.get("style") == "cyan"

    def test_symbol_prepended(self, capsys):
        from apm_cli.utils.console import STATUS_SYMBOLS, _rich_echo

        mock_console = MagicMock()
        with patch("apm_cli.utils.console._get_console", return_value=mock_console):
            _rich_echo("test msg", symbol="info")
        args, _ = mock_console.print.call_args
        assert STATUS_SYMBOLS["info"] in args[0]
        assert "test msg" in args[0]

    def test_unknown_symbol_ignored(self):
        from apm_cli.utils.console import _rich_echo

        mock_console = MagicMock()
        with patch("apm_cli.utils.console._get_console", return_value=mock_console):
            _rich_echo("msg", symbol="nonexistent_symbol_xyz")
        args, _ = mock_console.print.call_args
        assert args[0] == "msg"

    def test_bold_flag(self):
        from apm_cli.utils.console import _rich_echo

        mock_console = MagicMock()
        with patch("apm_cli.utils.console._get_console", return_value=mock_console):
            _rich_echo("msg", color="green", bold=True)
        _, kwargs = mock_console.print.call_args
        assert kwargs.get("style") == "bold green"

    def test_colorama_fallback_when_no_console(self, capsys):
        """Falls back to colorama when console is None."""
        from apm_cli.utils.console import _rich_echo

        mock_fore = MagicMock()
        mock_fore.RED = "\033[31m"
        mock_fore.GREEN = "\033[32m"
        mock_fore.YELLOW = "\033[33m"
        mock_fore.BLUE = "\033[34m"
        mock_fore.CYAN = "\033[36m"
        mock_fore.WHITE = "\033[37m"
        mock_fore.MAGENTA = "\033[35m"
        mock_style = MagicMock()
        mock_style.BRIGHT = "\033[1m"
        mock_style.RESET_ALL = "\033[0m"

        with (
            patch("apm_cli.utils.console._get_console", return_value=None),
            patch("apm_cli.utils.console.COLORAMA_AVAILABLE", True),
            patch("apm_cli.utils.console.Fore", mock_fore),
            patch("apm_cli.utils.console.Style", mock_style),
        ):
            _rich_echo("colorama msg", color="red")

        captured = capsys.readouterr()
        assert "colorama msg" in captured.err
        assert "colorama msg" not in captured.out

    def test_colorama_fallback_bold(self, capsys):
        from apm_cli.utils.console import _rich_echo

        mock_fore = MagicMock()
        mock_fore.GREEN = "\033[32m"
        mock_fore.WHITE = "\033[37m"
        mock_style = MagicMock()
        mock_style.BRIGHT = "\033[1m"
        mock_style.RESET_ALL = "\033[0m"

        with (
            patch("apm_cli.utils.console._get_console", return_value=None),
            patch("apm_cli.utils.console.COLORAMA_AVAILABLE", True),
            patch("apm_cli.utils.console.Fore", mock_fore),
            patch("apm_cli.utils.console.Style", mock_style),
        ):
            _rich_echo("bold msg", color="green", bold=True)

        captured = capsys.readouterr()
        assert "bold msg" in captured.out

    def test_colorama_fallback_unknown_color(self, capsys):
        from apm_cli.utils.console import _rich_echo

        mock_fore = MagicMock()
        mock_fore.WHITE = "\033[37m"
        mock_style = MagicMock()
        mock_style.BRIGHT = "\033[1m"
        mock_style.RESET_ALL = "\033[0m"

        with (
            patch("apm_cli.utils.console._get_console", return_value=None),
            patch("apm_cli.utils.console.COLORAMA_AVAILABLE", True),
            patch("apm_cli.utils.console.Fore", mock_fore),
            patch("apm_cli.utils.console.Style", mock_style),
        ):
            _rich_echo("msg", color="unknown_color_xyz")

        captured = capsys.readouterr()
        assert "msg" in captured.out

    def test_plain_fallback_when_no_rich_and_no_colorama(self, capsys):
        from apm_cli.utils.console import _rich_echo

        with (
            patch("apm_cli.utils.console._get_console", return_value=None),
            patch("apm_cli.utils.console.COLORAMA_AVAILABLE", False),
        ):
            _rich_echo("plain msg")

        captured = capsys.readouterr()
        assert "plain msg" in captured.out

    def test_console_print_exception_falls_through_to_colorama(self, capsys):
        from apm_cli.utils.console import _rich_echo

        mock_console = MagicMock()
        mock_console.print.side_effect = Exception("render error")

        mock_fore = MagicMock()
        mock_fore.BLUE = "\033[34m"
        mock_fore.WHITE = "\033[37m"
        mock_style = MagicMock()
        mock_style.BRIGHT = "\033[1m"
        mock_style.RESET_ALL = "\033[0m"

        with (
            patch("apm_cli.utils.console._get_console", return_value=mock_console),
            patch("apm_cli.utils.console.COLORAMA_AVAILABLE", True),
            patch("apm_cli.utils.console.Fore", mock_fore),
            patch("apm_cli.utils.console.Style", mock_style),
        ):
            _rich_echo("fallback msg", color="blue")

        captured = capsys.readouterr()
        assert "fallback msg" in captured.out


class TestRichConvenienceFunctions:
    """Tests for _rich_success/error/warning/info wrappers."""

    @pytest.mark.parametrize(
        "fn_name,expected_color",
        [
            ("_rich_success", "green"),
            ("_rich_error", "red"),
            ("_rich_warning", "yellow"),
            ("_rich_info", "blue"),
        ],
    )
    def test_delegates_to_rich_echo(self, fn_name, expected_color):
        import apm_cli.utils.console as console_mod

        fn = getattr(console_mod, fn_name)
        with patch.object(console_mod, "_rich_echo") as mock_echo:
            fn("test message", symbol="info")
        mock_echo.assert_called_once()
        _, kwargs = mock_echo.call_args
        assert kwargs.get("color") == expected_color
        assert kwargs.get("symbol") == "info"

    def test_rich_success_is_bold(self):
        import apm_cli.utils.console as console_mod

        with patch.object(console_mod, "_rich_echo") as mock_echo:
            console_mod._rich_success("done")
        _, kwargs = mock_echo.call_args
        assert kwargs.get("bold") is True


class TestRichPanel:
    """Tests for _rich_panel()."""

    def test_rich_path(self):
        from apm_cli.utils.console import _rich_panel

        mock_console = MagicMock()
        with patch("apm_cli.utils.console._get_console", return_value=mock_console):
            _rich_panel("content", title="Title", style="cyan")
        mock_console.print.assert_called_once()

    def test_fallback_with_title(self, capsys):
        from apm_cli.utils.console import _rich_panel

        with patch("apm_cli.utils.console._get_console", return_value=None):
            _rich_panel("some content", title="My Title")

        captured = capsys.readouterr()
        assert "My Title" in captured.out
        assert "some content" in captured.out

    def test_fallback_without_title(self, capsys):
        from apm_cli.utils.console import _rich_panel

        with patch("apm_cli.utils.console._get_console", return_value=None):
            _rich_panel("content only")

        captured = capsys.readouterr()
        assert "content only" in captured.out

    def test_panel_render_exception_falls_to_fallback(self, capsys):
        from apm_cli.utils.console import _rich_panel

        mock_console = MagicMock()
        mock_console.print.side_effect = Exception("panel crash")
        with patch("apm_cli.utils.console._get_console", return_value=mock_console):
            _rich_panel("panel content", title="Oops")

        captured = capsys.readouterr()
        assert "panel content" in captured.out


class TestCreateFilesTable:
    """Tests for _create_files_table()."""

    def test_returns_none_when_rich_unavailable(self):
        from apm_cli.utils.console import _create_files_table

        with patch("apm_cli.utils.console.RICH_AVAILABLE", False):
            result = _create_files_table([{"name": "f.md", "description": "A file"}])
        assert result is None

    def test_dict_items(self):
        from rich.table import Table

        from apm_cli.utils.console import _create_files_table

        result = _create_files_table(
            [{"name": "readme.md", "description": "Main readme"}],
            title="Test Files",
        )
        assert isinstance(result, Table)
        assert result.title == "Test Files"
        assert [col.header for col in result.columns] == ["File", "Description"]
        assert list(result.columns[0].cells) == ["readme.md"]
        assert list(result.columns[1].cells) == ["Main readme"]

    def test_list_tuple_items(self):
        from rich.table import Table

        from apm_cli.utils.console import _create_files_table

        result = _create_files_table([["script.py", "A script"], ("config.yaml", "Config")])
        assert isinstance(result, Table)
        assert result.title == "Files"
        assert [col.header for col in result.columns] == ["File", "Description"]
        assert list(result.columns[0].cells) == ["script.py", "config.yaml"]
        assert list(result.columns[1].cells) == ["A script", "Config"]

    def test_plain_string_items(self):
        from rich.table import Table

        from apm_cli.utils.console import _create_files_table

        result = _create_files_table(["just_a_filename.txt"])
        assert isinstance(result, Table)
        assert [col.header for col in result.columns] == ["File", "Description"]
        assert list(result.columns[0].cells) == ["just_a_filename.txt"]
        assert list(result.columns[1].cells) == [""]

    def test_returns_none_on_exception(self):
        from apm_cli.utils.console import _create_files_table

        with patch("rich.table.Table", side_effect=Exception("boom")):
            result = _create_files_table([{"name": "x", "description": "y"}])
        assert result is None

    def test_empty_list(self):
        from rich.table import Table

        from apm_cli.utils.console import _create_files_table

        result = _create_files_table([])
        assert isinstance(result, Table)
        assert result.title == "Files"
        assert [col.header for col in result.columns] == ["File", "Description"]
        assert result.row_count == 0


class TestShowDownloadSpinner:
    """Tests for show_download_spinner context manager."""

    def test_rich_path_yields_status(self):
        from apm_cli.utils.console import show_download_spinner

        mock_status = MagicMock()
        mock_console = MagicMock()
        mock_console.status.return_value.__enter__ = MagicMock(return_value=mock_status)
        mock_console.status.return_value.__exit__ = MagicMock(return_value=False)

        with (
            patch("apm_cli.utils.console._get_console", return_value=mock_console),
            patch("apm_cli.utils.console.RICH_AVAILABLE", True),
        ):
            with show_download_spinner("owner/repo") as s:
                assert s == mock_status

    def test_no_rich_fallback_yields_none(self, capsys):
        from apm_cli.utils.console import show_download_spinner

        with patch("apm_cli.utils.console._get_console", return_value=None):
            with show_download_spinner("owner/repo") as s:
                assert s is None

        captured = capsys.readouterr()
        assert "owner/repo" in captured.out

    def test_rich_exception_fallback_yields_none(self, capsys):
        from apm_cli.utils.console import show_download_spinner

        mock_console = MagicMock()
        mock_console.status.side_effect = Exception("spinner error")

        with (
            patch("apm_cli.utils.console._get_console", return_value=mock_console),
            patch("apm_cli.utils.console.RICH_AVAILABLE", True),
        ):
            with show_download_spinner("owner/repo") as s:
                assert s is None

        captured = capsys.readouterr()
        assert "owner/repo" in captured.out


# ---------------------------------------------------------------------------
# ImportError fallback branches (lines 18-23 and 31-34) reached by
# re-importing the module with the target library blocked in sys.modules.
# ---------------------------------------------------------------------------


def _reimport_console_without(blocked_modules: list[str]):
    """Re-import apm_cli.utils.console with ``blocked_modules`` blocked.

    Returns the freshly imported module, then restores everything in
    sys.modules so other tests are unaffected.
    """
    # Save and remove existing entries we will touch.
    saved: dict[str, object] = {}
    for key in list(sys.modules.keys()):
        if key == "apm_cli.utils.console" or any(
            key == m or key.startswith(m + ".") for m in blocked_modules
        ):
            saved[key] = sys.modules.pop(key)

    # Block the target imports by storing None (Python import machinery
    # raises ImportError when sys.modules[name] is None).
    for mod_name in blocked_modules:
        sys.modules[mod_name] = None  # type: ignore[assignment]

    try:
        import apm_cli.utils.console as fresh

        importlib.reload(fresh)  # ensure module-level code re-runs
        return fresh
    finally:
        # Remove freshly loaded/reloaded entries.
        for key in list(sys.modules.keys()):
            if key == "apm_cli.utils.console" or any(
                key == m or key.startswith(m + ".") for m in blocked_modules
            ):
                del sys.modules[key]
        # Restore originals.
        sys.modules.update(saved)
        # Importing a submodule also binds it on its parent package, so
        # ``from apm_cli.utils import console`` would keep returning the
        # discarded copy while ``sys.modules`` holds the original.
        for key, module in saved.items():
            parent, _, child = key.rpartition(".")
            if parent in sys.modules and sys.modules[parent] is not None:
                setattr(sys.modules[parent], child, module)


class TestImportFallbacks:
    """Cover the except-ImportError branches at module level (lines 18-23, 31-34)."""

    def test_reimport_leaves_package_attribute_on_the_original_module(self):
        """A later ``from apm_cli.utils import console`` must reach the live module.

        Otherwise a monkeypatch through the package attribute misses callers that
        import from ``sys.modules``, which made order-dependent failures elsewhere.
        """
        import apm_cli.utils

        original = sys.modules["apm_cli.utils.console"]
        _reimport_console_without(["rich"])
        assert sys.modules["apm_cli.utils.console"] is original
        assert apm_cli.utils.console is original

    def test_rich_unavailable_sets_constants(self):
        """Lines 18-23: RICH_AVAILABLE=False and sentinel Any assignments."""
        fresh = _reimport_console_without(["rich"])
        assert fresh.RICH_AVAILABLE is False
        assert fresh.Console is Any
        assert fresh.Panel is Any
        assert fresh.Table is Any
        assert fresh.rich_print is None

    def test_colorama_unavailable_sets_constants(self):
        """Lines 31-34: COLORAMA_AVAILABLE=False and Fore/Style set to None."""
        fresh = _reimport_console_without(["colorama"])
        assert fresh.COLORAMA_AVAILABLE is False
        assert fresh.Fore is None
        assert fresh.Style is None


class TestGetConsoleDoubleCheckLock:
    """Line 80: inner guard of the double-checked locking pattern."""

    def setup_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def teardown_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def test_inner_guard_returns_pre_set_instance(self):
        """Hit line 80 by setting _console_instance inside the lock's __enter__.

        The outer None-check sees None, we enter the lock, the mock __enter__
        sets _console_instance to a sentinel, then the inner guard returns it
        immediately without constructing a new Console.
        """
        import apm_cli.utils.console as mod

        sentinel = MagicMock(name="pre_set_console")
        real_lock = mod._console_lock

        class _FakeLock:
            def __enter__(self_inner):
                # Simulate another thread having set _console_instance.
                mod._console_instance = sentinel
                real_lock.acquire()
                return self_inner

            def __exit__(self_inner, *args: object) -> None:
                real_lock.release()

        with patch.object(mod, "_console_lock", _FakeLock()):
            result = mod._get_console()

        assert result is sentinel


class TestSetConsoleStderr:
    """Tests for set_console_stderr (also resets singleton)."""

    def setup_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def teardown_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def test_set_stderr_true_clears_singleton(self):
        import apm_cli.utils.console as mod

        # Force singleton creation.
        mod._get_console()
        assert mod._console_instance is not None

        mod.set_console_stderr(True)
        assert mod._console_instance is None
        assert mod._console_stderr is True

    def test_set_stderr_false_restores_default(self):
        import apm_cli.utils.console as mod

        mod.set_console_stderr(True)
        mod.set_console_stderr(False)
        assert mod._console_stderr is False
        assert mod._console_instance is None


class TestRichErrorNarrowWidthWrapping:
    """Regression coverage for microsoft/apm#3129's Lifecycle Smoke flake.

    ``_rich_error`` renders through a real Rich ``Console`` which
    word-wraps to the detected terminal width. Under a narrow / non-TTY
    width (as in CI runners), a long diagnostic can have a literal
    multi-word substring like "Claude import" split across a wrapped
    line. Callers that assert on that literal substring must normalize
    whitespace first; this test locks in that the wrap genuinely
    happens at narrow widths and that whitespace-normalization recovers
    the full semantic phrase regardless of where the wrap lands.
    """

    def setup_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def teardown_method(self):
        from apm_cli.utils.console import _reset_console

        _reset_console()

    def test_long_diagnostic_wraps_but_normalizes_back(self):
        import io

        from rich.console import Console

        from apm_cli.utils.console import _rich_error

        # Mirrors the actual HookContractError message raised by
        # hook_native_formats.py for a Cursor/Claude import-coexistence
        # conflict (#3129); this is the real text whose wrap broke the
        # test's substring assertion.
        message = (
            "Cannot install hooks for cursor-native: Cursor native hooks "
            "overlap Claude import and may run twice. Select one hook "
            "target per dependency; existing Claude hooks can use "
            "Cursor's third-party import instead. No import setting was "
            "changed. Use supported Cursor-native hooks or a single "
            "Claude-import route, then reinstall."
        )
        buffer = io.StringIO()
        narrow_console = Console(file=buffer, width=20, force_terminal=True, color_system=None)
        with patch(
            "apm_cli.utils.console._get_stderr_console",
            return_value=narrow_console,
        ):
            _rich_error(message, symbol="error")

        rendered = buffer.getvalue()
        # The narrow width must actually force a wrap for this
        # regression test to mean anything -- otherwise it would pass
        # even if the wrap-robustness fix were reverted.
        assert "\n" in rendered.strip()
        # The raw literal substring may be split across the wrap point;
        # whitespace-normalizing (collapsing all runs of whitespace,
        # including embedded newlines, to single spaces) must always
        # recover the full semantic phrase.
        normalized = " ".join(rendered.split())
        assert "Claude import" in normalized
        assert "No import setting was changed" in normalized


def test_warning_never_wraps_remediation_command(monkeypatch, capsys):
    """A command hint on a continuation line stays copy-pasteable (#3994)."""
    from apm_cli.utils.console import _reset_console, _rich_warning

    monkeypatch.setenv("COLUMNS", "40")
    _reset_console()
    command = "apm approve github.com/acme/a-long-package-name/sub/path"
    try:
        _rich_warning(f"Parked MCP server 'x' needs approval\n    Approve: {command}")
        out = capsys.readouterr().out
    finally:
        _reset_console()
    assert f"    Approve: {command}\n" in out


def test_info_never_splits_a_url(monkeypatch, capsys):
    """A docs URL is printed as one copyable token at 80 columns (#3994)."""
    from apm_cli.utils.console import _reset_console, _rich_info

    monkeypatch.setenv("COLUMNS", "80")
    _reset_console()
    url = "https://microsoft.github.io/apm/consumer/installing-from-marketplaces/#install-patterns"
    try:
        _rich_info(f"See: {url}", symbol="info")
        out = capsys.readouterr().out
    finally:
        _reset_console()
    assert url in out


@pytest.fixture
def narrow_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Rich treats captured output as a terminal too narrow for the commands below."""
    monkeypatch.setenv("TTY_COMPATIBLE", "1")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "40")


@pytest.mark.usefixtures("narrow_terminal")
@pytest.mark.parametrize("helper", ["_rich_error", "_rich_warning", "_rich_info"])
@pytest.mark.parametrize("program", ["apm approve", "rm -r"])
def test_narrow_terminal_never_splits_a_printed_command(
    capsys: pytest.CaptureFixture[str], helper: str, program: str
) -> None:
    """A command with a long path stays on one line, so its copy runs (#7519)."""
    import apm_cli.utils.console as mod

    command = f"{program} /home/dev/projects/acme-platform/packages/review-hooks"
    getattr(mod, helper)(f"Not deployed yet: run '{command}' first.")
    assert command in "".join(capsys.readouterr())


@pytest.mark.usefixtures("narrow_terminal")
def test_narrow_terminal_never_splits_an_indented_command(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from apm_cli.utils.console import _rich_info

    command = "git add -- /home/dev/projects/acme-platform/packages/marketplace.json"
    _rich_info(f"      {command}", symbol="info")
    assert command in capsys.readouterr().out


@pytest.mark.usefixtures("narrow_terminal")
def test_narrow_terminal_still_wraps_text_that_only_names_a_tool(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from apm_cli.utils.console import _rich_info

    message = "The .apm folder is tracked, so git shows each file that APM writes there."
    _rich_info(message)
    out = capsys.readouterr().out
    assert "\n" in out.strip()
    assert " ".join(out.split()) == message


def test_truncated_cells_use_ascii_ellipsis(capsys):
    """Rich's U+2026 ellipsis never reaches output; '...' does (#3994)."""
    from rich.table import Table

    from apm_cli.utils.console import new_console

    console = new_console(width=30, force_terminal=False)
    table = Table()
    table.add_column("Name", overflow="ellipsis", no_wrap=True, max_width=12)
    table.add_row("a-very-long-package-name-that-will-truncate")
    console.print(table)
    out = capsys.readouterr().out
    assert "\u2026" not in out
    assert "..." in out


def test_ascii_ellipsis_keeps_ansi_styles_intact():
    """In a color terminal the dots never land inside an SGR escape (#3994)."""
    import io
    import re

    from rich.table import Table
    from rich.text import Text

    from apm_cli.utils.console import new_console

    buf = io.StringIO()
    console = new_console(file=buf, width=40, force_terminal=True, color_system="standard")
    table = Table()
    table.add_column("Name", overflow="ellipsis", no_wrap=True, max_width=10)
    table.add_row(Text("abcdefgh", style="green") + Text("ijklmnop", style="blue"))
    console.print(table)
    out = buf.getvalue()
    assert "\u2026" not in out
    assert ".." in out
    assert not re.search(r"\x1b\[[0-9;]*\.", out)
    assert "\x1b[32mabcdefgh\x1b[0m" in out


class _Stream:
    """A writable stream that reports whether it is a terminal."""

    def __init__(self, tty: bool) -> None:
        self.tty = tty

    def isatty(self) -> bool:
        return self.tty

    def write(self, _text: str) -> int:
        return 0

    def flush(self) -> None:
        pass


def test_windows_console_width_full_when_piped_rich_detection_when_interactive(monkeypatch):
    """Piped Windows output keeps COLUMNS; a legacy terminal keeps Rich's detection (#4409)."""
    import types

    from rich import console as rich_console

    import apm_cli.utils.console as console_mod

    monkeypatch.setattr(console_mod, "os", types.SimpleNamespace(name="nt"), raising=False)
    monkeypatch.setattr(rich_console, "detect_legacy_windows", lambda: True)
    monkeypatch.setenv("COLUMNS", "400")
    piped = console_mod.new_console(file=_Stream(False))
    interactive = console_mod.new_console(file=_Stream(True))
    rich_auto = rich_console.Console(file=_Stream(True))
    assert piped.width == 400
    assert interactive.legacy_windows is True
    assert interactive.width == rich_auto.width < 400


def test_new_table_draws_ascii_on_a_utf_console():
    """new_table() owns the box, so even a plain UTF Rich console renders ASCII (#4089)."""
    import io

    from rich.console import Console

    from apm_cli.utils.console import new_table

    buf = io.StringIO()
    table = new_table(title="Files")
    table.add_column("File")
    table.add_row("apm.yml")
    Console(file=buf, width=40, force_terminal=False).print(table)
    out = buf.getvalue()
    assert out.isascii(), out
    assert "+" in out


def test_new_table_rejects_a_unicode_box():
    from rich import box

    from apm_cli.utils.console import new_table

    assert new_table(box=None).box is None
    with pytest.raises(ValueError, match="ASCII boxes only"):
        new_table(box=box.ROUNDED)
