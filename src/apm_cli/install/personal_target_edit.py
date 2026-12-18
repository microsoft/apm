"""Removing a harness from this clone's personal set (``apm targets remove --local``).

Moved verbatim from :mod:`apm_cli.install.harness_overlay`, which re-exports it, so
the overlay owner stays within its size budget once the removal also retires the
harness's personal instruction section (#6761). The helpers stay the overlay's own,
read from it at call time.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from apm_cli.install.overlay_state import (
    RetireResult,
    _without_consumers,
    load_receipt,
    retire_personal,
    save_receipt,
)


def remove_personal_target(
    project_root: Path, names: Iterable[str], excluded: list | None = None
) -> tuple[list[str], list[str], RetireResult]:
    """Drop *names* from this clone's harnesses and retire only their files."""
    from apm_cli.install.harness_overlay import (
        _current_personal,
        _personal_names,
        save_choice,
    )
    from apm_cli.install.overlay_choice import read_saved_choice
    from apm_cli.install.overlay_hints import _read_hinted, _write_hinted

    current = _current_personal(project_root, excluded)  # a default only decides what stays
    removed = _personal_names(names, saved=read_saved_choice(project_root) or ())
    unchanged = [name for name in removed if name not in current]
    updated = sorted(name for name in current if name not in removed)
    save_choice(project_root, updated)
    # A harness the developer removed is never suggested again on this clone.
    _write_hinted(project_root, _read_hinted(project_root) | set(removed))
    # A shared file (e.g. .agents/skills) stays while another harness still uses it.
    receipt = {
        path: _without_consumers(entry, set(removed))
        for path, entry in load_receipt(project_root).items()
    }
    keep = [path for path, entry in receipt.items() if entry is not None]
    retired = retire_personal(project_root, keep)
    left = load_receipt(project_root)
    save_receipt(project_root, {path: receipt[path] or left[path] for path in left})
    from apm_cli.compilation.personal_instructions import retire_personal_instructions

    section = retire_personal_instructions(project_root, removed)
    # Every field of both retirements: a file kept for any reason is named, and the
    # instruction cleanup counts as a removal (#6761 review).
    return updated, unchanged, _merged(retired, section)


def _merged(retired: RetireResult, section: RetireResult) -> RetireResult:
    """Both retirements in one result, every field of each kept.

    Derived from the dataclass fields, so a new kept reason (``kept_denied``,
    FU-6865a) is never dropped on its way to the command's output.
    """
    from dataclasses import fields

    values = {}
    for field in fields(RetireResult):
        first, second = getattr(retired, field.name), getattr(section, field.name)
        values[field.name] = first + second if isinstance(first, tuple) else first or second
    return RetireResult(**values)
