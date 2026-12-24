"""The kept-entry notice for a package's unproven hook candidates (R100, R132r).

Moved out of :mod:`apm_cli.integration.hook_ownership` (file-length guard); that
module still owns every caller.
"""

from __future__ import annotations

from apm_cli.integration.hook_ownership import _commands_suffix, _refusal_note


def _edited_notice(
    kept: list,
    owner: str,
    shown: str,
    *,
    refusing: bool = False,
    owners=None,
    kept_lines: list | None = None,
) -> list[str]:
    """One [!] line per remaining candidate of *owner*, with its next step (R100, R132r).

    Never called theirs (not proven): it says what it matches and what to do;
    its record stays (R134). A twin the R189c owner named is skipped. Exit 0.
    A moved entry of *owners* is named, never refused: when *refusing*, its
    line goes to *kept_lines* for the caller to warn, not to the refusal (#7744).
    """
    from apm_cli.core.remediation import kept_note
    from apm_cli.integration.hook_exact_twin import named_twin
    from apm_cli.integration.hook_moved_entry import moved_line
    from apm_cli.utils.diagnostics import printable_ascii_text

    # One line per distinct rendering, counted by entry identity: masking can make
    # distinct entries print alike, and each must still be removed (#6263 F5).
    shown_as: dict[tuple[str, str], set[int]] = {}
    pairs = (pair for pair in kept if refusing or not named_twin(shown, *pair))
    moved: list[str] = []  # a moved entry is named, never refused (#7744)
    for event, entry in pairs:
        if line := moved_line(event, entry, shown, owners):
            moved.append(line)
            continue
        matcher = entry.get("matcher") if isinstance(entry.get("matcher"), str) else "(no matcher)"
        slot = printable_ascii_text(f"{owner}'s former {event}/{matcher}")
        shown_as.setdefault((slot, _commands_suffix([(event, entry)])), set()).add(id(entry))
    if refusing and kept_lines is not None:
        kept_lines += dict.fromkeys(moved)
    lines = [] if refusing else list(dict.fromkeys(moved))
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
    return lines
