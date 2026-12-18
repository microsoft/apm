"""Per-test isolation of the ``apm_cli`` loggers' state.

A test that disables a module logger, or changes its level, must not change what
a later test on the same worker records: a disabled ``hook_integrator`` logger
made the fail-closed reconcile cells miss their DEBUG record on one Windows
shard and pass on every other.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Iterator


def _apm_loggers() -> dict[str, logging.Logger]:
    return {
        name: logger
        for name, logger in list(logging.root.manager.loggerDict.items())
        if isinstance(logger, logging.Logger) and (name == "apm_cli" or name.startswith("apm_cli."))
    }


@contextlib.contextmanager
def apm_logger_state_restored() -> Iterator[None]:
    """Restore every ``apm_cli`` logger's ``disabled`` flag and level on exit.

    A logger first created during the block (or one that was only a
    ``PlaceHolder``, such as ``apm_cli`` before the CLI sets its level) is left
    enabled at ``NOTSET``: no ``apm_cli`` module sets a level at import.
    """
    before = {name: (logger.disabled, logger.level) for name, logger in _apm_loggers().items()}
    try:
        yield
    finally:
        for name, logger in _apm_loggers().items():
            disabled, level = before.get(name, (False, logging.NOTSET))
            logger.disabled = disabled
            if logger.level != level:
                logger.setLevel(level)
