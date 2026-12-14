"""Run ``apm update --format json``: the same update flow, observed and reported.

Scope discovery mirrors the text path, except that JSON mode refuses what
text mode forwards: with no project ``apm.yml`` (or with ``--check``) text
mode hands over to ``apm self-update``; JSON mode reports a refusal and never
updates the CLI binary.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

from ..core.json_envelope import emit, reserved_stdout
from ._update_report import (
    MANIFEST_NOT_FOUND,
    PROJECT_SCOPE_REQUIRED,
    SELF_UPDATE_REFUSED,
    UpdateObserver,
    build_update_report,
    lock_rows,
    observe,
    refusal_report,
    release,
)


def _refuse(code: str, message: str) -> None:
    emit(refusal_report(code, message))
    sys.exit(1)


def _resolve_scope(global_: bool, check_only: bool):
    """``(scope, project_root)``, or a refusal document and exit 1."""
    from apm_cli.core.scope import InstallScope, get_manifest_path

    from ._helpers import discover_project_manifest

    if global_:
        manifest_path = get_manifest_path(InstallScope.USER)
        if not manifest_path.is_file():
            _refuse(MANIFEST_NOT_FOUND, "No apm.yml found in the APM user home.")
        return InstallScope.USER, manifest_path.parent
    if check_only:
        _refuse(
            SELF_UPDATE_REFUSED,
            "--check forwards to 'apm self-update --check', which JSON output does not do. "
            "Use 'apm update --dry-run --format json' to preview dependency changes.",
        )
    manifest_path, _refused = discover_project_manifest()
    if manifest_path is None:
        _refuse(
            PROJECT_SCOPE_REQUIRED,
            "No project apm.yml found. JSON output updates dependencies only and never "
            "forwards to 'apm self-update'; run it inside a project or pass --global.",
        )
    return InstallScope.PROJECT, manifest_path.parent


def _read_lock_rows(project_root: Path) -> dict | None:
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path

    try:
        return lock_rows(LockFile.read(get_lockfile_path(project_root)))
    except Exception:
        return None


def run_update_json(
    *,
    run: Callable[..., None],
    packages: tuple[str, ...],
    assume_yes: bool,
    dry_run: bool,
    verbose: bool,
    global_: bool,
    force: bool,
    parallel_downloads: int,
    check_only: bool,
    target,
    legacy_skill_paths: bool,
    trust_transitive_mcp: bool,
) -> None:
    """Run the update flow once and emit its JSON report; exit as text mode would."""
    scope, project_root = _resolve_scope(global_, check_only)
    observer = UpdateObserver(lock_before=_read_lock_rows(project_root) or {})
    token = observe(observer)
    exit_code = 0
    try:
        with reserved_stdout():
            try:
                run(
                    assume_yes=assume_yes,
                    dry_run=dry_run,
                    verbose=verbose,
                    project_root=project_root,
                    target=target,
                    scope=scope,
                    packages=packages,
                    force=force,
                    parallel_downloads=parallel_downloads,
                    legacy_skill_paths=legacy_skill_paths,
                    trust_transitive_mcp=trust_transitive_mcp,
                )
            except SystemExit as exc:
                exit_code = exc.code if isinstance(exc.code, int) else 1
    finally:
        release(token)
    doc, exit_code = build_update_report(
        observer,
        scope="user" if global_ else "project",
        selected=packages,
        dry_run=dry_run,
        assume_yes=assume_yes,
        exit_code=exit_code,
        lock_after=_read_lock_rows(project_root),
    )
    emit(doc)
    if exit_code:
        sys.exit(exit_code)
