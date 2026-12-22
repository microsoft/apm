"""The replay proof for this clone's personal harness files (#6616 (B)).

Owned by ``install/diff_apply``: reached only from ``_package_records``' decline
point. A personal-overlay full run keys each package record under the team's
targets plus this clone's personal harnesses (``ctx.targets``) while the record
and the lock bind only the team's files. The replay asks under that same key,
keeps the lock as the authority for every team file (the one matcher,
``deploy_store.record_matches``), and proves each receipted personal file live.

cost: one receipt read and one full-bytes hash per personal file, on the hit
path only, once per command.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

_PROVEN = "diff-apply-personal-proven"


def personal_record(
    project_root: Path | None, dep: Any, targets: Any, deploy: Any, team_record: Any = None
) -> dict:
    """The record a replay may use for *dep*, else ``Decline``. With no personal harness,
    the *team_record* keyed under the team's targets when it binds the lock. With one,
    always the record the full run keyed under the team's and this clone's personal
    harnesses, once the revision and every receipted personal file are proven: another
    clone's team-only record never stands in for this clone's personal files (#6616)."""
    from apm_cli.cache.deploy_store import record_matches
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.diff_apply import Decline
    from apm_cli.version import get_version

    team = [str(getattr(target, "name", target)) for target in targets]
    personal = [name for name in _personal_names(project_root) if name not in team]
    hashes = getattr(dep, "deployed_file_hashes", None) or {}
    if not personal:
        if record_matches(team_record, hashes):
            return team_record
        raise Decline("no matching package record")
    record = deploy.package_record(
        dep.repo_url,
        dep.resolved_commit,
        dep.content_hash,
        [*team, *personal],
        get_version(),
        InstallScope.PROJECT,
    )
    if not record_matches(record, hashes):
        raise Decline("no matching package record")
    _prove_revision(project_root, dep)
    _prove_receipt(project_root)
    return record


def native_personal_declines(project_root: Path | None, targets: Any) -> None:
    """A native plugin row has no package record, so nothing proves its skills reached
    this clone's personal harnesses (selected since, or never deployed there): with any
    personal harness selected the replay declines and the full run projects them
    (#6616). cost: the selection is decided once per command."""
    from apm_cli.install.diff_apply import Decline

    team = {str(getattr(target, "name", target)) for target in targets}
    if any(name not in team for name in _personal_names(project_root)):
        raise Decline("native plugin with a personal harness selected")


def _prove_revision(project_root: Path | None, dep: Any) -> None:
    """The record binds only the team's files: the personal files are proven for this
    revision only when this clone's committed run rendered them at it, for the personal
    harnesses selected now (#6616). A clone with no such note declines, so the full run
    renders them. cost: one state read."""
    from apm_cli.install.diff_apply import Decline
    from apm_cli.install.overlay_revisions import package_revision, rendered_revision
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    unique = getattr(dep, "get_unique_key", None)
    key = unique() if callable(unique) else str(dep.repo_url)
    try:
        noted = rendered_revision(project_root, key) if project_root is not None else None
    except OverlayStateUnreadable:
        raise Decline("personal harness record unreadable") from None
    if noted != package_revision(dep, _personal_names(project_root)):
        raise Decline("personal files not rendered at this package revision and selection")


def _personal_names(project_root: Path | None) -> tuple[str, ...]:
    """This clone's personal harnesses now: the selection the replay announces
    (``fast_output._selection``), with no untracked-folder git probe. Asked for every
    package, so it is decided once per command."""
    if project_root is None:
        return ()
    from apm_cli.core.invocation_memo import invocation_memo

    memo = invocation_memo(_NAMES)
    key = os.fspath(project_root)
    if memo is not None and key in memo:
        return memo[key]
    names = _selected_personal(project_root)
    if memo is not None:
        memo[key] = names
    return names


_NAMES = "diff-apply-personal-names"


def _selected_personal(project_root: Path) -> tuple[str, ...]:
    from apm_cli.core.scope import manifest_file
    from apm_cli.install.diff_apply import Decline
    from apm_cli.install.overlay_state import in_git_checkout
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable
    from apm_cli.install.personal_detection import personal_choice
    from apm_cli.install.team_split import manifest_split
    from apm_cli.models.apm_package import APMPackage

    if not in_git_checkout(project_root):
        return ()  # outside git the full run selects no personal harness (targets.md:69-71)
    try:
        choice = personal_choice(project_root, probe_untracked=False)
        if not choice.harnesses:
            return ()  # no personal harness: no team inference (no git) on this path
        from apm_cli.install.harness_overlay import personal_targets

        split = manifest_split(project_root, APMPackage.from_apm_yml(manifest_file(project_root)))
        if split is None:
            return ()
        return tuple(personal_targets(split, choice).harnesses)
    except OverlayStateUnreadable:
        raise Decline("personal harness record unreadable") from None


def _prove_receipt(project_root: Path) -> None:
    """Every receipted personal file sits under one of its harnesses' deploy roots, with
    no link on the way, and holds the receipt's bytes (full hash, no stat shortcut)."""
    from apm_cli.core.invocation_memo import invocation_memo
    from apm_cli.install.diff_apply import Decline
    from apm_cli.install.overlay_state import file_digest, load_receipt
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable

    memo = invocation_memo(_PROVEN)
    key = os.fspath(project_root)
    if memo is not None and key in memo:
        return
    try:
        receipt = load_receipt(project_root)
    except OverlayStateUnreadable:
        raise Decline("personal harness record unreadable") from None
    for rel, entry in receipt.items():
        if not _under_its_roots(project_root, rel, entry.consumers):
            raise Decline(f"personal file outside its harness root ({rel})")
        if file_digest(project_root / rel) != entry.sha256:
            raise Decline(f"personal file changed ({rel})")
    if memo is not None:
        memo[key] = True


def _under_its_roots(project_root: Path, rel: str, harnesses: frozenset[str]) -> bool:
    """Whether *rel* stays inside the project, with no link on the way, under one of
    *harnesses*' integration prefixes (the deploy-path owner's)."""
    from apm_cli.install.overlay_state import contained_file
    from apm_cli.integration.targets import KNOWN_TARGETS, get_integration_prefixes

    parts = rel.split("/") if rel else []
    if not parts or rel.startswith("/") or "\\" in rel or any(p in ("", ".", "..") for p in parts):
        return False
    if not contained_file(project_root, rel):
        return False
    profiles = [KNOWN_TARGETS[name] for name in sorted(harnesses) if name in KNOWN_TARGETS]
    prefixes = get_integration_prefixes(targets=profiles) if profiles else ()
    return any(rel.startswith(prefix) for prefix in prefixes)
