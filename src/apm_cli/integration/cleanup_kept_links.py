"""Name a stale deployed path the cleanup path gate kept because a user linked it out."""

from __future__ import annotations

import os
from pathlib import Path


def keep_rejected_path(
    result, diagnostics, stale_path: str, dep_key: str, root: Path, user_scope: bool
) -> None:
    """Record the gate's refusal; a link the user put there is named once (R132r).

    The claim stays (the path is retained for review), so the line is
    truthful for a retained claim: APM did not remove it and the user decides.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.cleanup import REJECTED_UNSAFE_PATH
    from apm_cli.utils.diagnostics import printable_ascii_text

    result.reject(stale_path, REJECTED_UNSAFE_PATH)
    path = Path(root) / stale_path
    if diagnostics is None or not path.is_symlink():
        return
    try:
        target = os.readlink(path)
    except OSError:
        target = "an unreadable target"
    from apm_cli.core.invocation_memo import invocation_memo

    # Cleanup and the lockfile reconcile judge the same path in one run: name it once.
    memo = invocation_memo("kept_links")
    if memo is not None:
        if path.as_posix() in memo:
            return
        memo[path.as_posix()] = True
    shown = f"~/{stale_path}" if user_scope else stale_path
    diagnostics.warn(
        kept_note(
            printable_ascii_text(shown),
            f"it is a link to {printable_ascii_text(str(target))} that APM did not create",
            "Remove the link yourself if it is no longer needed.",
        ),
        package=dep_key,
    )
