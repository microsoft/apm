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
    from apm_cli.utils.env_prompt import trust_prompt_allowed

    return trust_prompt_allowed()


def not_yet_asked(ctx: Any) -> list[Any]:
    """Blocked executables whose package was not already asked at its gate.

    InstallContext always carries ``trust_asked``; getattr only spares test doubles.
    """
    asked = getattr(ctx, "trust_asked", ())
    return [d for d in ctx.blocked_executables if d.package_name not in asked]


_GATE_RECORDS = ("package_exec_status", "package_exec_allowed_types", "package_denied_exec_types")
_ABSENT = object()


def _probe_gate(ctx: Any, package_name: str, package_info: Any, allow_executables: Any) -> list:
    """Return what the gate would park for *package_name*, recording nothing on *ctx*.

    The real verdict judges the package again after the question, so the probe
    undoes its pending declarations and the lock decisions it noted: a provisional
    ``exec_allowed_types`` must not survive a "yes" into a deployed row (#6825 review).
    cost: three dict reads and writes per asked package; no I/O beyond the gate's scan.
    """
    from .exec_gate import check_executable_approval

    records = [getattr(ctx, name, None) for name in _GATE_RECORDS]
    prior = [_ABSENT if r is None else r.get(package_name, _ABSENT) for r in records]
    blocked = ctx.blocked_executables
    before = len(blocked)
    check_executable_approval(package_name, package_info, allow_executables, ctx=ctx)
    pending = blocked[before:]
    del blocked[before:]
    for record, value in zip(records, prior, strict=True):
        if record is None:
            continue
        if value is _ABSENT:
            record.pop(package_name, None)
        else:
            record[package_name] = value
    return pending


def record_user_trust(
    allow: dict, deny: dict, *, ctx: Any = None, baseline: dict | None = None
) -> bool:
    """Stage personal consent until the install commits, else save it now; True if staged.

    Both trust prompts (at the gate and after the loop) record through here, so
    the commit saves the one final map and never an older staged one (#6825 review).
    The install transaction on *ctx* holds it too, past a post-install memo reset.
    *baseline* is the personal allow map the question was seeded from, read before it
    was asked (#6940 review).
    """
    from apm_cli.security.executables import (
        save_user_executables,
        stage_user_executables,
        staged_consent_baseline,
    )

    if stage_user_executables(allow, deny, baseline):
        transaction = getattr(ctx, "transaction", None)
        if transaction is not None:
            from apm_cli.core.scope import is_user_scope

            user_scope = is_user_scope(getattr(ctx, "scope", None))
            transaction.stage_consent(allow, deny, staged_consent_baseline(), user_scope)
        return True
    save_user_executables(allow, deny)
    return False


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
    pending = _probe_gate(ctx, package_name, package_info, allow_executables)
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

        # Asked only with the gate on: the prompt names every hook the plugin carries.
        root = Path(package_info.install_path)
        pending = [native_declaration(d, root, skill_hooks=True) for d in pending]

    from apm_cli.security.executables import load_user_executables, prompt_executable_approval

    policy = getattr(getattr(ctx, "policy_fetch", None), "policy", None)
    recommend = tuple(getattr(getattr(policy, "executables", None), "recommend", None) or ())
    allow_exec, deny_exec = load_user_executables()
    updated = prompt_executable_approval(pending, allow_executables=allow_exec, recommend=recommend)
    if not updated or updated == allow_exec:
        return allow_executables
    # Saved only once the install commits: a later refusal leaves no approval (#6825).
    record_user_trust(updated, deny_exec, ctx=ctx, baseline=allow_exec)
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


def _refused_approval(key: str, denied: Any, user_scope: bool) -> str:
    """Why a staged approval was not saved: the deny it hit, with its existing remedy."""
    if not denied:
        return (
            f"Your approval of {key} was not saved: its saved consent changed since the "
            "question (a revoke or another approval wins). The next interactive install "
            "asks again."
        )
    from apm_cli.security.trust import approve_command

    types = ", ".join(sorted(t for t, v in denied.items() if v)) if isinstance(denied, dict) else ""
    remedy = approve_command(key, user_scope=user_scope, user_store=True)
    return (
        f"Your approval of {key} was not saved: your personal deny ({types or 'all'}), "
        f"saved since the question, wins. To approve it, run '{remedy}'."
    )


def persist_staged_trust(staged: tuple | None = None) -> None:
    """Save the personal consent a "yes" staged this command (*staged*, else the one this
    command's memo holds); the install commit runs it once its lockfile write lands.

    Only this command's changes are saved, onto the consent read at the commit: a deny
    or revoke saved since the question survives (#6940 review).
    """
    from apm_cli.security.executables import (
        merge_staged_consent,
        save_user_executables,
        staged_consent_baseline,
        staged_user_executables,
    )

    if staged is None and staged_user_executables() is not None:
        staged = (*staged_user_executables(), staged_consent_baseline())
    if staged is not None:
        from apm_cli import config
        from apm_cli.utils.console import _rich_info, _rich_warning

        allow, deny, refused = staged[0], staged[1], {}
        if len(staged) > 2 and staged[2] is not None:
            allow, deny, refused = merge_staged_consent(staged[0], staged[2])
        user_scope = len(staged) > 3 and bool(staged[3])
        for key, denied in refused.items():
            _rich_warning(_refused_approval(key, denied, user_scope), symbol="warning")
        try:
            save_user_executables(allow, deny)
        except OSError as exc:  # the install stands; the approval is not saved (#6825)
            _rich_warning(
                f"Your approval was not saved to {config.CONFIG_FILE} ({exc}); "
                "the install succeeded. The next interactive install asks again.",
                symbol="warning",
            )
            return
        _rich_info(f"Updated {config.CONFIG_FILE}.", symbol="info")
