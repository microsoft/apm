"""Install command and pipeline context finalization."""

from __future__ import annotations

import os
import sys
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .context import InstallContext


def close_install_contexts(
    root_redirect: AbstractContextManager[Any],
    transaction: AbstractContextManager[Any] | None,
    created_root: Any = None,
    result: Any = None,
) -> None:
    """Restore the working directory and always close the transaction.

    A failed install then discards the ``--root`` directories it created
    and left empty (*created_root*, a
    :class:`~apm_cli.install.root_redirect.CreatedRoot`) (#4957).
    """
    failed = sys.exc_info()[0] is not None or getattr(result, "exit_code", 0) != 0
    try:
        root_redirect.__exit__(None, None, None)
    finally:
        if transaction is not None:
            transaction.__exit__(*sys.exc_info())
        if failed and created_root is not None:
            created_root.discard()


def owes_elapsed_line(summary_rendered: bool, logger: Any) -> bool:
    """Whether an install exit path still owes the elapsed-time line.

    An install whose every ``--target`` is a disabled experimental target
    prints only its enable hints (#6328); a local bundle install refused for
    its flags prints only the refusal (#7538).
    """
    from .errors import LocalBundleFlagRefusal, NoEnabledTargetRequested

    if summary_rendered or logger is None:
        return False
    return not isinstance(sys.exc_info()[1], (NoEnabledTargetRequested, LocalBundleFlagRefusal))


def restore_apm_verbose(previous: str | None) -> None:
    """Put ``APM_VERBOSE`` back to *previous* (unset when ``None``) on install exit."""
    if previous is None:
        os.environ.pop("APM_VERBOSE", None)
    else:
        os.environ["APM_VERBOSE"] = previous


def close_pipeline_attempt(ctx: InstallContext) -> None:
    """Run ``run_install_pipeline``'s exit teardown on every exit.

    Native Copilot plugin registration is deactivated and the TUI closes
    before a failed attempt names the native target files it left (#3525).
    """
    from .failure_residue import report_failed_install_residue
    from .phases import copilot_plugins

    copilot_plugins.deactivate(ctx)
    ctx.tui.__exit__()
    report_failed_install_residue(ctx)
