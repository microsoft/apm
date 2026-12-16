"""``apm profile``: personal skill selections for one checkout (pilot, #5757)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import click

from ..install.locking import serialized_lifecycle, serialized_lifecycle_unless
from ..utils.console import _rich_echo, _rich_error, _rich_info, _rich_success, _rich_warning
from ..utils.diagnostics import printable_ascii_text

_NOT_A_CHECKOUT = (
    "This folder is not inside a Git checkout. Personal skills are applied to one "
    "checkout and only to destinations Git already ignores."
)


def _fail(message: str) -> None:
    _rich_error(message, symbol="error")
    sys.exit(1)


def _absolute_source(source: str) -> str:
    """A local path is saved absolute, so the saved selection names no project."""
    from ..models.dependency.reference import DependencyReference

    if DependencyReference.is_local_path(source):
        return os.path.abspath(os.path.expanduser(source))
    return source


def _refuse_record_problem(checkout, record) -> None:
    """Fail closed on a record that cannot be trusted; it is kept as it is."""
    from ..personal.store import ProfileError

    if record.problem == "linked":
        raise ProfileError(
            f"A link sits on the personal record path {checkout.record_path}; "
            "nothing was changed in this or any other checkout."
        )
    if record.problem == "unreadable":
        raise ProfileError(
            f"The personal record {checkout.record_path} cannot be read; "
            "nothing was changed and the record was kept."
        )


def _render_policy_findings(logger) -> None:
    """Warn-mode policy findings, rendered as install renders them (apply and dry run)."""
    if logger.diagnostics.has_diagnostics:
        logger.render_summary()


def _checkout():
    from ..personal.store import ProfileError, find_checkout

    try:
        checkout = find_checkout(Path.cwd())
    except ProfileError as exc:
        _fail(str(exc))
    if checkout is None:
        _fail(_NOT_A_CHECKOUT)
    return checkout


@click.group(
    short_help="Personal skill selections for one checkout (pilot)",
    help=(
        "Personal skill selections for one checkout. Save a private set of "
        "skill packages, preview and apply it to this checkout, reset it. "
        "Never changes apm.yml, apm.lock.yaml or ignore rules."
    ),
)
def profile() -> None:
    """Personal skill selections for one checkout."""


@profile.command("save", help="Save (or replace) a personal selection; changes no project.")
@click.argument("name")
@click.argument("sources", nargs=-1, required=True)
def save_cmd(name: str, sources: tuple[str, ...]) -> None:
    from ..personal.store import ProfileError, save_profile

    try:
        path = save_profile(name, tuple(_absolute_source(s) for s in sources))
    except ProfileError as exc:
        _fail(str(exc))
    _rich_success(f"Saved profile '{name}' ({len(sources)} package(s)) to {path}", symbol="check")
    _rich_info(f"Preview it in a checkout with: apm profile apply {name} --dry-run", symbol="info")


@profile.command("delete", help="Delete a saved selection; copies already applied stay.")
@click.argument("name")
def delete_cmd(name: str) -> None:
    from ..personal.store import ProfileError, delete_profile

    try:
        deleted = delete_profile(name)
    except ProfileError as exc:
        _fail(str(exc))
    if not deleted:
        _rich_info(f"No saved profile '{name}'.", symbol="info")
        return
    _rich_success(f"Deleted saved profile '{name}'.", symbol="check")
    _rich_info(f"Applied copies stay until: apm profile reset {name}", symbol="info")


@profile.command(
    "apply",
    help=(
        "Apply a saved selection's skills to this checkout. Needs a current team "
        "install; writes only to skill folders Git ignores. --dry-run previews."
    ),
)
@click.argument("name")
@click.option("--dry-run", is_flag=True, help="Show what would be written; write nothing.")
@click.option("--verbose", "-v", is_flag=True, help="Show detailed output.")
@serialized_lifecycle_unless("dry_run")
def apply_cmd(name: str, dry_run: bool, verbose: bool) -> None:
    from ..core.command_logger import InstallLogger
    from ..core.remediation import kept_note
    from ..personal.apply import apply_plan
    from ..personal.plan import plan_apply
    from ..personal.store import ProfileError, display_source, load_profile, read_record

    checkout = _checkout()
    try:
        saved = load_profile(name)
        record = read_record(checkout)
        _refuse_record_problem(checkout, record)
        logger = InstallLogger(verbose=verbose, dry_run=dry_run, command="profile apply")
        plan = plan_apply(checkout, saved, record, logger)
    except ProfileError as exc:
        _fail(str(exc))
    try:
        for note in plan.notes:
            _rich_info(note, symbol="info")
        if dry_run:
            _rich_info(f"Dry run: applying profile '{name}' would write:", symbol="info")
            for skill in plan.skills:
                for rel_dir in skill.dirs:
                    source = display_source(skill.source)  # render-only masking
                    _rich_echo(
                        printable_ascii_text(f"  {rel_dir}  (skill {skill.name} from {source})")
                    )
            _rich_info("Nothing was written.", symbol="info")
            _render_policy_findings(logger)
            return
        folders, kept = apply_plan(plan, record)
    except ProfileError as exc:
        _fail(str(exc))
    finally:
        plan.cleanup()
    for rel_dir in folders:
        _rich_echo(f"  {printable_ascii_text(rel_dir)}")
    for path, reason in kept:
        _rich_warning(kept_note(path, reason), symbol="warning")
    _rich_success(
        f"Applied profile '{name}': {len(plan.skills)} skill(s) to this checkout only.",
        symbol="check",
    )
    _rich_info(f"Undo with: apm profile reset {name}", symbol="info")
    _render_policy_findings(logger)


@profile.command(
    "reset",
    help=(
        "Remove this checkout's unchanged personal copies (all profiles, or NAME). "
        "Works offline and after the saved selection is deleted; keeps edits."
    ),
)
@click.argument("name", required=False)
@serialized_lifecycle
def reset_cmd(name: str | None) -> None:
    from ..core.remediation import kept_note
    from ..personal.apply import reset_profiles
    from ..personal.store import ProfileError, read_record, validate_profile_name

    checkout = _checkout()
    record = read_record(checkout)
    try:
        _refuse_record_problem(checkout, record)
    except ProfileError as exc:
        _fail(str(exc))
    try:
        if name is not None:
            validate_profile_name(name)
    except ProfileError as exc:
        _fail(str(exc))
    names = [name] if name is not None else sorted(record.profiles)
    names = [n for n in names if n in record.profiles]
    if not names:
        label = f"profile '{name}'" if name else "any profile"
        _rich_info(f"Nothing to reset: {label} is not applied in this checkout.", symbol="info")
        return
    try:
        result = reset_profiles(checkout, record, names)
    except ProfileError as exc:
        _fail(str(exc))
    for path in sorted(result.removed):  # a mutating command names its writes
        _rich_echo(f"  {printable_ascii_text(path)}")  # package-controlled: never forges a line
    for path, reason in result.kept:
        _rich_warning(kept_note(path, reason), symbol="warning")
    if result.incomplete:
        _fail(
            f"Reset {', '.join(result.profiles)} is incomplete: removed {len(result.removed)} "
            f"file(s); {len(result.incomplete)} could not be read or removed and stay recorded. "
            "Fix them, then run the reset again."
        )
    _rich_success(
        f"Reset {', '.join(result.profiles)}: removed {len(result.removed)} file(s), "
        f"kept {len(result.kept)}.",
        symbol="check",
    )
