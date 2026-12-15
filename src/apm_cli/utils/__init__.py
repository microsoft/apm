"""Utility modules for APM CLI."""

from apm_cli._lazy_exports import lazy_dir, lazy_exports

from .paths import portable_relpath
from .sealed_probe import loaded_sealed_files  # loaded with the package: no import on use

# Console and diagnostics load on first use: importing any utils submodule (the
# no-op replay reads git_env through apm_cli.version) must not load rich and click.
_EXPORTS = {
    "STATUS_SYMBOLS": "console",
    "_create_files_table": "console",
    "_get_console": "console",
    "_rich_echo": "console",
    "_rich_error": "console",
    "_rich_info": "console",
    "_rich_panel": "console",
    "_rich_success": "console",
    "_rich_warning": "console",
    "CATEGORY_COLLISION": "diagnostics",
    "CATEGORY_ERROR": "diagnostics",
    "CATEGORY_OVERWRITE": "diagnostics",
    "CATEGORY_WARNING": "diagnostics",
    "Diagnostic": "diagnostics",
    "DiagnosticCollector": "diagnostics",
}

__getattr__ = lazy_exports(__name__, _EXPORTS)
__dir__ = lazy_dir(__name__, _EXPORTS)

__all__ = [
    "CATEGORY_COLLISION",
    "CATEGORY_ERROR",
    "CATEGORY_OVERWRITE",
    "CATEGORY_WARNING",
    "STATUS_SYMBOLS",
    "Diagnostic",
    "DiagnosticCollector",
    "_create_files_table",
    "_get_console",
    "_rich_echo",
    "_rich_error",
    "_rich_info",
    "_rich_panel",
    "_rich_success",
    "_rich_warning",
    "loaded_sealed_files",
    "portable_relpath",
]
