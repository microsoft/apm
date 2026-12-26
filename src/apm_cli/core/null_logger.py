"""Console-fallback logger for MCPIntegrator contexts.

Provides a partial ``CommandLogger`` interface backed by ``_rich_*``
console helpers.  This is NOT a silent null object -- every implemented
method produces visible terminal output.

Use this instead of ``logger=None`` checks inside ``MCPIntegrator``
and ``LSPIntegrator`` methods.  It is NOT a drop-in replacement for the full
``CommandLogger`` or ``InstallLogger`` interfaces used in CLI command
functions.
"""

from apm_cli.utils.console import (
    _rich_echo,
    _rich_error,
    _rich_info,
    _rich_success,
    _rich_warning,
)


class NullCommandLogger:
    """Partial ``CommandLogger`` facade for ``MCPIntegrator`` contexts.

    Implements only the subset of ``CommandLogger`` needed by
    the integrators: ``start``, ``progress``, ``info``, ``success``,
    ``warning``, ``error``, ``verbose_detail``, ``tree_item``, ``blank_line``, and
    ``package_inline_warning``.

    **Not implemented** (will raise ``AttributeError`` if called):
    ``dry_run_notice()``, ``should_execute()``, ``auth_step()``,
    ``auth_resolved()``, ``validation_start()``, ``validation_fail()``,
    ``render_summary()``, and all ``InstallLogger``-specific methods.

    .. note::

        This is NOT a silent null object.  Every implemented method
        delegates to ``_rich_*`` console helpers and therefore produces
        **visible terminal output**.

    The ``verbose`` attribute is always ``False`` so
    ``verbose_detail()`` calls are silently discarded (matching the
    behaviour of the ``if logger:`` branches that guard verbose output).
    """

    verbose = False

    def __init__(self, targets_owner: object | None = None) -> None:
        # A command logger here owns the once-per-command Targets line.
        self._targets_owner = targets_owner
        self._warned_once: set[str] = set()

    def start(self, message: str, symbol: str = "running"):
        _rich_info(message, symbol=symbol)

    def progress(self, message: str, symbol: str = "info"):
        _rich_info(message, symbol=symbol)

    def announce_targets(self, line: str) -> None:
        if self._targets_owner is not None:
            self._targets_owner.announce_targets(line)
            return
        _rich_info(line, symbol="info")

    def announce_saved_personal(self, line: str) -> None:
        if self._targets_owner is not None:
            self._targets_owner.announce_saved_personal(line)
            return
        _rich_info(line, symbol="info")

    def info(self, message: str, symbol: str = "info", *, soft_wrap: bool = False):
        # Only soft-wrapped calls pass the flag; the default call shape stays unchanged.
        if soft_wrap:
            _rich_info(message, symbol=symbol, soft_wrap=True)
            return
        _rich_info(message, symbol=symbol)

    def mcp_lookup_heartbeat(self, count: int, registry: str | None = None):
        """Mirror of ``CommandLogger.mcp_lookup_heartbeat`` (F4, #1116).

        Provided so ``MCPIntegrator`` can call this unconditionally
        without isinstance / hasattr checks when its fallback logger is
        the null facade.
        """
        if count <= 0:
            return
        noun = "server" if count == 1 else "servers"
        where = f"registry {registry}" if registry else "registry"
        _rich_info(f"Looking up {count} MCP {noun} in {where}...", symbol="running")

    def success(self, message: str, symbol: str = "sparkles"):
        _rich_success(message, symbol=symbol)

    def warning(self, message: str, symbol: str = "warning", *, soft_wrap: bool = False):
        # Only soft-wrapped calls pass the flag; the default call shape stays unchanged.
        if soft_wrap:
            _rich_warning(message, symbol=symbol, soft_wrap=True)
            return
        _rich_warning(message, symbol=symbol)

    def warning_once(self, message: str, symbol: str = "warning") -> None:
        if message in self._warned_once:
            return
        self._warned_once.add(message)
        _rich_warning(message, symbol=symbol)

    def error(self, message: str, symbol: str = "error", *, soft_wrap: bool = False):
        # Only soft-wrapped calls pass the flag; the default call shape stays unchanged.
        if soft_wrap:
            _rich_error(message, symbol=symbol, soft_wrap=True)
            return
        _rich_error(message, symbol=symbol)

    def refusal(self, message: str) -> None:
        _rich_error(message, symbol="error", err=True)

    def error_detail(self, message: str, *, err: bool = True):
        """Mirror of ``CommandLogger.error_detail``: detail follows its lead."""
        _rich_echo(message, err=err)

    def error_tip(self, message: str):
        """Mirror of ``CommandLogger.error_tip``: a tip moves with its error."""
        _rich_echo(message, color="blue", symbol="info", err=True)

    def verbose_detail(self, message: str):
        """Discard verbose details (no CLI context to show them)."""
        pass

    def tree_item(self, message: str):
        _rich_echo(message, color="green")

    def blank_line(self):
        _rich_echo("")

    def package_inline_warning(self, message: str):
        """Discard inline warnings (verbose is always False)."""
        pass
