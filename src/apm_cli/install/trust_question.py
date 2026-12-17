"""Ask the executable trust question where the gate decides, before deploying (#6802).

An interactive ``apm install`` asks ``Trust <package>?`` at the moment the trust
gate would park a package's executables, before any of that package is
written. A "yes" is saved to the personal config and the package is judged
again against the refreshed approval map, so the approved hook deploys in the
same run, pinned to the definition the question listed. A "no" leaves the gate
verdict as it was: the executables stay parked. Non-interactive runs never
ask here; the post-loop gate reports them as before. A ``--frozen`` replay never
asks: it cannot record a new decision.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from apm_cli.core.invocation_memo import invocation_active


def asks_trust(ctx: Any) -> bool:
    """Whether this run may ask the trust question: an interactive terminal, and never
    a ``--frozen`` replay, which cannot record a new decision (it would refuse the
    replay and leave the saved approval behind, #6825 review). The frozen disposition
    comes from its one reader, ``InstallService.frozen_disposition``."""
    from .service import InstallService

    if InstallService.frozen_disposition(ctx).replay:
        return False
    if os.environ.get("APM_NON_INTERACTIVE") or os.environ.get("CI"):
        return False
    return hasattr(sys.stdin, "isatty") and sys.stdin.isatty()


def not_yet_asked(ctx: Any) -> list[Any]:
    """Blocked executables whose package was not already asked at its gate.

    InstallContext always carries ``trust_asked``; getattr only spares test doubles.
    """
    asked = getattr(ctx, "trust_asked", ())
    return [d for d in ctx.blocked_executables if d.package_name not in asked]


def ask_trust_before_deploying(
    ctx: Any,
    package_name: str,
    package_info: Any,
    allow_executables: Any,
    *,
    read_only: bool,
    native: bool = False,
    native_verdict: Any = None,
) -> Any:
    """Return the approval map to judge *package_name* by, asking first when it would park.

    *native* is the native Claude route, which the gate's split verdict cannot
    see: the question then lists and records the whole-plugin pin it admits by.
    """
    asked = getattr(ctx, "trust_asked", None)
    if (
        asked is None
        or read_only
        or getattr(ctx, "dry_run", False)
        or package_name in asked
        or not asks_trust(ctx)
        or not invocation_active()  # a "yes" that cannot wait for the commit (#6825 review)
    ):
        return allow_executables
    from .exec_gate import check_executable_approval

    blocked = ctx.blocked_executables
    before = len(blocked)
    check_executable_approval(package_name, package_info, allow_executables, ctx=ctx)
    pending = blocked[before:]
    del blocked[before:]  # the real verdict below records the package again
    if not pending:
        return allow_executables
    # An approved whole plugin whose pin still matches is not asked again (#6825); the
    # plan's own verdict (*native_verdict*, computed once and reused) decides it.
    verdict = native_verdict(allow_executables) if native and native_verdict else None
    if verdict is not None and verdict.allowed:
        return allow_executables
    asked.add(package_name)
    if native:
        from pathlib import Path

        from apm_cli.security.trust import native_declaration

        pending = [native_declaration(d, Path(package_info.install_path)) for d in pending]

    from apm_cli.security.executables import (
        load_user_executables,
        prompt_executable_approval,
        stage_user_executables,
    )

    policy = getattr(getattr(ctx, "policy_fetch", None), "policy", None)
    recommend = tuple(getattr(getattr(policy, "executables", None), "recommend", None) or ())
    allow_exec, deny_exec = load_user_executables()
    updated = prompt_executable_approval(pending, allow_executables=allow_exec, recommend=recommend)
    if not updated or updated == allow_exec:
        return allow_executables
    # Saved only once the install commits: a later refusal leaves no approval (#6825).
    stage_user_executables(updated, deny_exec)
    transaction = getattr(ctx, "transaction", None)
    if transaction is not None:  # held past a post-install memo reset (#6825 review)
        transaction.stage_consent(updated, deny_exec)
    if ctx.logger:
        from apm_cli import config

        # A staged grant is not saved yet: say so, never "Updated" (#6825 review).
        ctx.logger.info(
            f"Approval staged; it is saved to {config.CONFIG_FILE} once this install commits.",
            symbol="info",
        )
    from .template import effective_allow_map

    # The approval is part of the trust context now: rebuild it, then judge again.
    ctx.exec_trust_ctx = None
    ctx.exec_allow_map = None
    return effective_allow_map(ctx)


def persist_staged_trust(staged: tuple[dict, dict] | None = None) -> None:
    """Save the personal consent a "yes" staged this command (*staged*, else the one this
    command's memo holds); the install commit runs it once its lockfile write lands."""
    from apm_cli.security.executables import save_user_executables, staged_user_executables

    staged = staged or staged_user_executables()
    if staged is not None:
        from apm_cli import config
        from apm_cli.utils.console import _rich_info

        try:
            save_user_executables(*staged)
        except OSError as exc:  # the install stands; the approval is not saved (#6825)
            from apm_cli.utils.console import _rich_warning

            _rich_warning(
                f"Your approval was not saved to {config.CONFIG_FILE} ({exc}); "
                "the install succeeded. Re-approve with: apm approve --pending",
                symbol="warning",
            )
            return
        _rich_info(f"Updated {config.CONFIG_FILE}.", symbol="info")
