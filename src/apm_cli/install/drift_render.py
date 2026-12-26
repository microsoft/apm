"""Output renderers for install-replay drift findings."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import click

from apm_cli.core.command_logger import CommandLogger
from apm_cli.core.remediation import (
    RESTORE_EDITED,
    RESYNC_AFTER_UNMANAGED_CONFLICT,
    RESYNC_DEPLOYED,
    RESYNC_UNRECORDED,
    Remediation,
    either_sentence,
)
from apm_cli.deps.file_provenance import LOCAL_BUNDLE_OWNER
from apm_cli.install.local_edits import (
    edited_bundle_sentence,
    edited_file_remediations,
    exportable_edit_paths,
    install_keeps_edit,
    is_local_edit,
    is_merged_hook_config,
    local_edit_hint,
    merged_entry_remediation,
    unedited_modified_paths,
)
from apm_cli.utils.console import STATUS_SYMBOLS
from apm_cli.utils.diagnostics import printable_ascii_text

if TYPE_CHECKING:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.drift import DriftFinding

_INLINE_DIFF_BYTE_CAP = 100 * 1024  # 100 KB


class CheckLogger(CommandLogger):
    """CheckLogger emits drift phase markers to stderr.

    ``CommandLogger._rich_*`` writes to stdout (intended for human
    install output).  Audit/drift output must stay on stderr so that
    machine-parseable JSON/SARIF on stdout is never polluted.
    """

    def __init__(self, verbose: bool = False) -> None:
        super().__init__("audit-drift", verbose=verbose)

    def _emit(self, symbol_key: str, msg: str) -> None:
        click.echo(f"{STATUS_SYMBOLS[symbol_key]} {msg}", err=True)

    def replay_start(self) -> None:
        self._emit("running", "Replaying install (cache-only)...")

    def scratch_root(self, path: Path) -> None:
        """Verbose-only: announce the scratch tmpdir to stderr.

        Stays on stderr so JSON/SARIF stdout payloads remain
        machine-parseable. Self-gates on ``self.verbose`` so the
        normal-mode user never sees it.
        """
        if not self.verbose:
            return
        click.echo(
            f"{STATUS_SYMBOLS['info']} drift scratch root: {path}",
            err=True,
        )

    def diff_start(self) -> None:
        self._emit("running", "Diffing scratch vs working tree...")

    def replay_complete(self, n: int) -> None:
        self._emit("check", f"Replayed {n} package(s)")

    def clean(self) -> None:
        self._emit("check", "No drift detected")

    def findings(self, n: int) -> None:
        # A progress marker only: the drift report's header is the one summary (#6552).
        self._emit("info", f"Diff complete: {n} file(s) differ")


# Why a shared hook config drifts after a deny or a revoked approval (RA-028).
RETIRED_HOOK_ENTRIES_CAUSE = "APM-owned hook entries retired by an executables decision"
# A kept hook entry no locked or declared dependency accounts for (#6260).
KEPT_UNACCOUNTED_CAUSE = "a hook entry no locked or declared dependency accounts for"


def lost_record_note(finding: DriftFinding) -> str:
    """Why a missing or unreadable hook ownership record fails audit, else ``""`` (#7233)."""
    if not finding.lost_record:
        return ""
    state = "missing" if finding.kind == "unintegrated" else "unreadable"
    return f" (record {state}: APM cannot verify its hook entries in {finding.lost_record})"


def _inline_diff_for(scratch_path: Path, project_path: Path) -> str:
    """Build an inline diff hint, capped to keep findings compact."""
    try:
        scratch_size = scratch_path.stat().st_size
        project_size = project_path.stat().st_size
    except OSError:
        return ""
    if scratch_size > _INLINE_DIFF_BYTE_CAP or project_size > _INLINE_DIFF_BYTE_CAP:
        return "(file too large for inline diff; use 'git diff --no-index' to compare)"
    return ""


def _user_scope(project_root: Path | None) -> bool:
    """Whether *project_root* is the user metadata workspace (its remedies name ``-g``)."""
    from apm_cli.core.scope import is_user_workspace

    return project_root is not None and is_user_workspace(project_root)


def render_drift_text(
    findings: list[DriftFinding],
    verbose: bool = False,
    *,
    lockfile: LockFile | None = None,
    project_root: Path | None = None,
    advisory: bool = False,
) -> str:
    """Render drift findings as grouped terminal text.

    *lockfile* lets the export-patch hint skip local-path packages; with
    *project_root* it also tells local edits from rendering changes.
    *advisory* marks drift that does not fail the run, so the header is a
    warning rather than an error.
    """
    if not findings:
        return f"{STATUS_SYMBOLS['check']} No drift detected"

    status = (
        "error"
        if not advisory
        and any(
            finding.kind in {"modified", "unrecorded", "unmanaged-conflict"} for finding in findings
        )
        else "warning"
    )
    lines = [f"{STATUS_SYMBOLS[status]} Drift detected: {len(findings)} file(s)", ""]
    by_kind: dict[str, list[DriftFinding]] = {}
    for finding in findings:
        by_kind.setdefault(finding.kind, []).append(finding)

    for kind in ("unmanaged-conflict", "modified", "unintegrated", "orphaned", "unrecorded"):
        items = by_kind.get(kind, [])
        if not items:
            continue
        lines.append(f"  {kind} ({len(items)}):")
        for item in items:
            suffix = f"  [{item.package}]" if item.package else ""
            suffix += lost_record_note(item)
            if item.kept_unaccounted:
                suffix += f" ({KEPT_UNACCOUNTED_CAUSE})"
            elif item.owned_entries_only:
                suffix += f" ({RETIRED_HOOK_ENTRIES_CAUSE})"
            # A file name may hold a newline or non-ASCII: one escaped line each (#5279).
            lines.append(printable_ascii_text(f"    - {item.path}{suffix}"))
            if verbose and item.inline_diff:
                lines.append(printable_ascii_text(f"      {item.inline_diff}"))
        lines.append("")

    unedited = unedited_modified_paths(findings, lockfile, project_root)
    exportable = exportable_edit_paths(findings, lockfile, unedited=unedited)
    exportable = [path for path in exportable if not is_merged_hook_config(path)]  # R191
    user_scope = _user_scope(project_root)
    if exportable and not user_scope:  # export-patch reads the project lock
        overwritten = sum(1 for path in exportable if not install_keeps_edit(path))
        hint = local_edit_hint(len(exportable), overwritten=overwritten)
        lines.append(f"  {STATUS_SYMBOLS['info']} {hint}")

    # Install refuses a record it cannot read (#7843), so that file goes first (#7233).
    unreadable = [item for item in by_kind.get("modified", []) if item.lost_record]
    for item in unreadable:
        remedy = RESTORE_EDITED.bind(subject=item.path).for_scope(user_scope=user_scope)
        lines.append(printable_ascii_text(f"  {STATUS_SYMBOLS['info']} {remedy.sentence()}"))

    if by_kind.get("unmanaged-conflict"):
        lines.append(
            f"  {STATUS_SYMBOLS['info']} Rename the conflicting local file or skill (APM "
            "does not own it), or choose a valid skill/target selection, before "
            "reinstalling. Ordinary 'apm install' skips or refuses unmanaged "
            "conflicts; it cannot repair these files."
        )
        if any(finding.kind != "unmanaged-conflict" for finding in findings):
            lines.append(f"  {STATUS_SYMBOLS['info']} {RESYNC_AFTER_UNMANAGED_CONFLICT.sentence()}")
    elif by_kind.get("unrecorded"):
        lines.append(f"  {STATUS_SYMBOLS['info']} {RESYNC_UNRECORDED.sentence()}")
    else:
        # A file whose bytes still match the lock is an edit too unless a retired
        # renderer proves it (mark_stale re-kinds those): its hash may have been edited
        # with it, so it gets the restore remedy, never a rendering change (RA-020).
        edited = [finding for finding in findings if is_local_edit(finding)]
        # A merged hook config gets the entry-level remedy, never a file move (R191).
        from apm_cli.core.scope import get_workspace_deploy_root

        deploy_root = get_workspace_deploy_root(project_root) if project_root else Path(".")
        for finding in (item for item in edited if is_merged_hook_config(item.path)):
            remedy = merged_entry_remediation(finding.path, "edited", deploy_root, user_scope)
            lines.append(f"  {STATUS_SYMBOLS['info']} {remedy}")
        files = [finding for finding in edited if not is_merged_hook_config(finding.path)]
        # Never destructive (RA-044): see install/local_edits.py.
        for bundle in sorted({finding.package == LOCAL_BUNDLE_OWNER for finding in files}):
            if bundle:
                lines.append(f"  {STATUS_SYMBOLS['info']} {edited_bundle_sentence()}")
                continue
            choices = edited_file_remediations(exportable=bool(exportable), user_scope=user_scope)
            lines.append(f"  {STATUS_SYMBOLS['info']} {either_sentence(*choices)}")
        manual = _kept_hook_remedies(findings, deploy_root, user_scope)
        for remedy in dict.fromkeys(line for remedies in manual.values() for line in remedies):
            lines.append(f"  {STATUS_SYMBOLS['info']} {remedy}")
        if len(edited) + len(manual) + len(unreadable) < len(findings):
            remedy = _resync_remedy(findings, user_scope)
            lines.append(f"  {STATUS_SYMBOLS['info']} {remedy.sentence()}")
    return "\n".join(lines).rstrip() + "\n"


def _kept_hook_remedies(
    findings: list[DriftFinding], deploy_root: Path, user_scope: bool
) -> dict[str, list[str]]:
    """Manual remedies for hook entries install keeps, by finding path (#6260)."""
    if user_scope:
        return {}
    from apm_cli.install.unlocked_hook_entries import manual_remedies

    found = {}
    for finding in findings:
        if finding.kind == "modified" and finding.owned_entries_only:
            remedies = manual_remedies(deploy_root, finding.path)
            if remedies:
                found[finding.path] = remedies
    return found


def _resync_remedy(findings: list[DriftFinding], user_scope: bool) -> Remediation:
    """Deployed ``.git`` metadata gets the ``--frozen`` refusal's remedy (#6016)."""
    from apm_cli.security.gate import vcs_metadata_root

    if any(vcs_metadata_root(finding.path.replace("\\", "/")) for finding in findings):
        from apm_cli.install.frozen_retirement import vcs_metadata_remedy

        return vcs_metadata_remedy(user_scope=user_scope)
    return RESYNC_DEPLOYED


def render_drift_json(findings: list[DriftFinding]) -> dict:
    """Render drift findings in the machine-readable JSON shape."""
    return {
        "drift": [
            {
                "path": finding.path,
                "kind": finding.kind,
                "package": finding.package,
                "inline_diff": finding.inline_diff,
            }
            for finding in findings
        ]
    }


def render_drift_sarif(findings: list[DriftFinding]) -> list[dict]:
    """Render the SARIF results array using ``apm/drift/<kind>`` rule IDs."""
    return [
        {
            "ruleId": f"apm/drift/{finding.kind}",
            "level": (
                "error"
                if finding.kind in {"modified", "unrecorded", "unmanaged-conflict"}
                else "warning"
            ),
            "message": {
                "text": f"drift ({finding.kind}): {finding.path}{lost_record_note(finding)}"
            },
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {"uri": finding.path},
                    }
                }
            ],
            "properties": {"package": finding.package},
        }
        for finding in findings
    ]


def render_drift(
    findings: list[DriftFinding],
    fmt: str = "text",
    verbose: bool = False,
) -> str:
    """Render findings through the requested output format."""
    if fmt == "json":
        return json.dumps(render_drift_json(findings), indent=2)
    if fmt == "sarif":
        return json.dumps({"results": render_drift_sarif(findings)}, indent=2)
    return render_drift_text(findings, verbose=verbose)
