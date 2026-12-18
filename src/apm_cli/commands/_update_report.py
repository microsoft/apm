"""The ``apm update --format json`` report (schema version 1).

The update flow keeps sole ownership of planning and applying. JSON mode
only observes it: the plan the flow's own callback receives, its run state,
and the lockfile it wrote. Observed outcomes come from re-reading the
lockfile after the run, never from rendered text.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from ..core.json_envelope import (
    dependency_key_field,
    error_entry,
    local_path_field,
    report,
    safe_text,
)

COMMAND = "update"

APPLIED = "applied"
NOT_APPLIED = "not-applied"
UNKNOWN = "unknown"

# Handled refusals JSON mode reports by code.
CONSENT_REQUIRED = "consent-required"
PROJECT_SCOPE_REQUIRED = "project-scope-required"
SELF_UPDATE_REFUSED = "self-update-forward-refused"
MANIFEST_NOT_FOUND = "manifest-not-found"
UPDATE_FAILED = "update-failed"


@dataclass
class UpdateObserver:
    """What one JSON-mode ``apm update`` run exposes to its report."""

    state: Any = None
    revision_pin_updates: tuple = ()
    refusal: tuple[str, str] | None = None
    lock_before: dict = field(default_factory=dict)


_OBSERVER: ContextVar[UpdateObserver | None] = ContextVar("apm_update_observer", default=None)


def active_observer() -> UpdateObserver | None:
    """The JSON-mode observer for this run, or None in text mode."""
    return _OBSERVER.get()


def observe(observer: UpdateObserver):
    """Bind *observer* for the duration of one run; returns the reset token."""
    return _OBSERVER.set(observer)


def release(token) -> None:
    _OBSERVER.reset(token)


def lock_rows(lockfile) -> dict | None:
    """``{lock key: (ref, commit, content hash)}`` per package row, or None when unreadable.

    The content hash is what moves for a local dependency, which has no commit.
    """
    if lockfile is None:
        return None
    # Raw refs: two refs that display alike (``key=********``) must still compare
    # apart. Only the emitted fields are masked (see ``_pin``).
    return {
        dep.get_unique_key(): (dep.resolved_ref or "", dep.resolved_commit, dep.content_hash)
        for dep in lockfile.get_package_dependencies()
    }


def _pin(ref: str | None, commit: str | None) -> dict:
    from ..utils.credential_rendering import display_ref

    shown = display_ref(ref)
    return {
        "ref": safe_text(shown) if shown else None,
        "commit": safe_text(commit) if commit else None,
    }


def _target(
    ref: str | None, commit: str | None, content_hash: str | None, old_ref: str | None = None
) -> tuple:
    """The planned ``(ref, commit, content hash)``; None marks a field not planned.

    A ref the plan removes is planned as absent (``""``, as ``lock_rows`` records
    it), so a same-commit ref removal still compares against the written row.
    """
    planned_ref = ref or ("" if old_ref else None)
    return (planned_ref, commit or None, content_hash or None)


def _observed(action: str, key: str, target: tuple, before: dict, after) -> str:
    """Compare the lockfile after the run with the plan; never assume success.

    *target* holds the planned ``(ref, commit, content hash)``; None fields are
    not planned and not compared (an absent ref, ``""``, is compared).
    """
    if after is None:
        return UNKNOWN
    if action == "remove":
        if key not in after:
            return APPLIED
        return NOT_APPLIED if after.get(key) == before.get(key) else UNKNOWN
    row = after.get(key)
    planned = [(index, value) for index, value in enumerate(target) if value is not None]

    def matches(snapshot) -> bool:
        return snapshot is not None and all(snapshot[index] == value for index, value in planned)

    if planned and matches(before.get(key)):
        # The planned fields did not move (for example a source-only
        # replacement), so the lockfile cannot tell whether it applied.
        return UNKNOWN
    if planned and matches(row):
        return APPLIED
    if row == before.get(key):
        return NOT_APPLIED
    return UNKNOWN


def _package(name: str) -> str | None:
    """A package name, key or local path; an absolute path is replaced whole."""
    if name.startswith("local:"):
        return dependency_key_field(name)
    return local_path_field(name)


def _change_entry(entry, before: dict, after, *, observe_outcome: bool) -> dict:
    return {
        "package": _package(entry.display_name or entry.dep_key),
        "lock_key": dependency_key_field(entry.dep_key),
        "action": entry.action,
        "from": _pin(entry.old_resolved_ref, entry.old_resolved_commit),
        "to": _pin(entry.new_resolved_ref, entry.new_resolved_commit),
        "observed": (
            _observed(
                entry.action,
                entry.dep_key,
                _target(
                    entry.new_resolved_ref,
                    entry.new_resolved_commit,
                    entry.new_content_hash,
                    entry.old_resolved_ref,
                ),
                before,
                after,
            )
            if observe_outcome
            else None
        ),
    }


def _pin_entry(update, before: dict, after, *, observe_outcome: bool) -> dict:
    return {
        "package": _package(update.display_name or update.dep_key),
        "lock_key": dependency_key_field(update.dep_key),
        "action": "revision-pin",
        "from": _pin(None, update.old_sha),
        "to": {"ref": safe_text(update.tag), "commit": safe_text(update.new_sha)},
        "observed": (
            _observed("update", update.dep_key, (None, update.new_sha, None), before, after)
            if observe_outcome
            else None
        ),
    }


def _outcome(*, exit_code: int, dry_run: bool, state, changes: list[dict]) -> str:
    if exit_code:
        return "failed"
    if dry_run:
        return "preview"
    if state is None or state.plan is None:
        return "no-plan"
    if state.proceeded and changes:
        return "applied"
    if not changes:
        return "no-changes"
    return "declined"


def build_update_report(
    observer: UpdateObserver,
    *,
    scope: str,
    selected: tuple[str, ...],
    dry_run: bool,
    assume_yes: bool,
    exit_code: int,
    lock_after: dict | None,
) -> tuple[dict, int]:
    """Return the JSON document; *exit_code* is the text-mode exit, unchanged."""
    state = observer.state
    plan = getattr(state, "plan", None)
    before = observer.lock_before
    attempted = bool(state is not None and state.proceeded and not dry_run)
    pinned = {update.dep_key for update in observer.revision_pin_updates}
    changes = [
        _pin_entry(update, before, lock_after, observe_outcome=attempted)
        for update in observer.revision_pin_updates
    ]
    unchanged = 0
    if plan is not None:
        for entry in plan.entries:
            if not entry.has_changes:
                unchanged += 1
            elif entry.dep_key not in pinned:
                changes.append(_change_entry(entry, before, lock_after, observe_outcome=attempted))
    counts = {status: 0 for status in (APPLIED, NOT_APPLIED, UNKNOWN)}
    for change in changes:
        if change["observed"] is not None:
            counts[change["observed"]] += 1
    data = {
        "scope": scope,
        "selected": [_package(name) for name in selected],
        "dry_run": dry_run,
        "assume_yes": assume_yes,
        "outcome": _outcome(exit_code=exit_code, dry_run=dry_run, state=state, changes=changes),
        "plan": {"available": plan is not None, "changes": changes, "unchanged": unchanged},
        "observed": {**counts, "attempted": attempted},
        # Only a successful run that had missing or stale copies to restore (#6441).
        "cache_restored": bool(
            not exit_code and state is not None and state.cache_restore_required and state.proceeded
        ),
    }
    errors = []
    if exit_code:
        code, message = observer.refusal or (
            UPDATE_FAILED,
            "apm update failed; diagnostics were written to stderr.",
        )
        errors.append(error_entry(code, message))
    doc = report(COMMAND, ok=not exit_code, data=data, errors=errors)
    return doc, exit_code


def refusal_report(code: str, message: str) -> dict:
    """A handled refusal before any dependency work started."""
    return report(COMMAND, ok=False, errors=[error_entry(code, message)])
