"""APM dependency management commands.

The Click commands resolve lazily (PEP 562): importing a helper such as
``commands.deps._utils`` must not import ``commands.deps.cli``, which imports
``commands._helpers`` back. Read-only verbs (``apm list``) stay off this path.
"""

from __future__ import annotations

import importlib
from typing import Any

from ._utils import (
    _count_package_files,
    _count_primitives,
    _count_workflows,
    _get_detailed_context_counts,
    _get_detailed_package_info,
    _get_package_display_info,
    _is_nested_under_package,
)
from .why import why

_LAZY_COMMANDS: dict[str, str] = {
    "deps": "cli",
    "list_packages": "cli",
    "tree": "cli",
    "clean": "cli",
    "update": "cli",
    "info": "cli",
}

__all__ = [  # noqa: RUF022
    # CLI commands
    "deps",
    "list_packages",
    "tree",
    "clean",
    "update",
    "info",
    "why",
    # Utility functions (used by tests)
    "_is_nested_under_package",
    "_count_primitives",
    "_count_package_files",
    "_count_workflows",
    "_get_detailed_context_counts",
    "_get_package_display_info",
    "_get_detailed_package_info",
]


def __getattr__(name: str) -> Any:
    if name not in _LAZY_COMMANDS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f"{__name__}.{_LAZY_COMMANDS[name]}"), name)
    globals()[name] = value
    return value
