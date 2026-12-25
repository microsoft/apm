"""The kept-entry notice for a package's unproven hook candidates (R100, R132r).

Moved out of :mod:`apm_cli.integration.hook_ownership` (file-length guard), with
:func:`edited_entry_notice`, the entry point its callers use.
"""

from __future__ import annotations

from apm_cli.integration.hook_ownership import (
    _commands_suffix,
    _refusal_note,
    _target_view,
    _user_entry_notice,
    kept_unproven_entries,
    named_once,
)


def _edited_notice(
    kept: list,
    owner: str,
    shown: str,
    *,
    refusing: bool = False,
    owners=None,
    kept_lines: list | None = None,
    sidecar: dict | None = None,
) -> list[str]:
    """One [!] line per remaining candidate of *owner*, with its next step (R100, R132r).

    Never called theirs (not proven): it says what it matches and what to do;
    its record stays (R134). A twin the R189c owner named is skipped. Exit 0.
    A moved entry of *owners* is named, never refused: when *refusing*, its
    line goes to *kept_lines* for the caller to warn, not to the refusal (#7744).
    With *sidecar*, a copy equal to a kept record of *owners* is never called edited.
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_exact_twin import named_twin
    from apm_cli.integration.hook_moved_entry import moved_lines
    from apm_cli.utils.diagnostics import printable_ascii_text

    # One line per distinct rendering, counted by entry identity: masking can make
    # distinct entries print alike, and each must still be removed (#6263 F5).
    shown_as: dict[tuple[str, str], set[int]] = {}
    former = [] if refusing or sidecar is None else _kept_copies(kept, sidecar, owners or set())
    kept = [(e, x) for e, x in kept if not any(x is y for _e, y in former)]
    pairs = (pair for pair in kept if refusing or not named_twin(shown, *pair))
    moved, rest = moved_lines(pairs, shown, owners)  # named, never refused (#7744)
    for event, entry in rest:
        matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
        slot = printable_ascii_text(f"{owner}'s former {event}/{matcher}")
        shown_as.setdefault((slot, _commands_suffix([(event, entry)])), set()).add(id(entry))
    if refusing and kept_lines is not None:
        kept_lines += moved
    lines = [] if refusing else moved
    for (slot, commands), entries in shown_as.items():
        count = len(entries)
        subject = (
            f"a hook entry in {shown} that matches {slot} entry"
            if count == 1
            else f"{count} hook entries in {shown} that match {slot} entry"
        ) + commands
        lines.append(
            _refusal_note(subject, "APM cannot prove it wrote it")
            if refusing
            else kept_note(
                subject,
                "it differs from what APM deployed, so APM did not remove it"
                if count == 1
                else "they differ from what APM deployed, so APM did not remove them",
                "Remove it yourself if it is no longer wanted, or restore the deployed "
                "entry so the next install retires it."
                if count == 1
                else "Remove them yourself if they are no longer wanted, or restore the "
                "deployed entries so the next install retires them.",
            )
        )
    return lines + (_user_entry_notice(former, owner, shown) if former else [])


def edited_entry_notice(
    project_root,
    target,
    markers: set[str],
    owner: str,
    *,
    refusing=False,
    kept_lines=None,
    moved_only=False,
) -> list[str]:
    """The notices for *owner*'s unproven candidates left in *target*'s merged config (R94, R100).

    Empty when the config is linked at project scope, has no readable
    sidecar, or holds no candidate of *markers*. *moved_only* names only the
    moved entries, for a caller whose other lines name the rest.
    """
    view = _target_view(project_root, target)
    if view is None:
        return []
    _sidecar_path, sidecar, hooks, shown = view
    from apm_cli.integration.hook_moved_entry import is_moved

    kept = kept_unproven_entries(hooks, sidecar, markers)
    kept = [
        (e, entry)
        for e, entry in kept
        if (not moved_only or is_moved(entry, markers))
        and not named_once(project_root / shown, e, entry)
    ]
    return _edited_notice(
        kept,
        owner,
        shown,
        refusing=refusing,
        owners=markers,
        kept_lines=kept_lines,
        sidecar=sidecar,
    )


def _kept_copies(kept: list, sidecar: dict, markers: set[str]) -> list:
    """The *kept* entries equal to a kept record of *markers* in their slot: no edit, no proof."""
    from apm_cli.integration.hook_moved_entry import _key, is_kept

    return [
        (event, entry)
        for event, entry in kept
        if any(
            is_kept(record) and record.get("_apm_source") in markers and _key(record) == _key(entry)
            for record in sidecar.get(event) or ()
            if isinstance(record, dict)
        )
    ]
