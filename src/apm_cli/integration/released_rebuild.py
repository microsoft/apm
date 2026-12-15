"""Rebuild an unreadable released-source record fail-closed (#6553, #6571).

The record (:mod:`apm_cli.core.released_sources`) keeps local sources a kept
folder released from every render. When it cannot be read, every render is
refused until it is rebuilt here: every file under every deployment root --
this scope's roots now and every root the record was written under -- that no
receipt proves is recorded released. Nothing is deleted.
"""

from __future__ import annotations

from pathlib import Path

from apm_cli.integration.cleanup import DeploymentEvidence


def deployment_roots(
    project_root: Path, *, user_scope: bool, skip_unavailable: bool = False
) -> list[Path] | None:
    """Every deployment root at this scope, from the target table (``KNOWN_TARGETS``):
    each target's root (its resolved user root under ``-g``), every primitive's shared
    deploy root and the legacy skill roots; ``None`` when a root cannot be resolved,
    a dynamic user root that resolves to nothing included unless *skip_unavailable*
    (the caller also walks every root the record was written under, #6553)."""
    import contextlib

    from apm_cli.integration.skill_layout import legacy_skill_roots
    from apm_cli.integration.targets import KNOWN_TARGETS, resolve_user_root

    roots = {project_root / legacy for legacy, _ in legacy_skill_roots(user_scope=user_scope)}
    try:
        for name, profile in KNOWN_TARGETS.items():
            if not user_scope:
                roots.add(project_root / profile.root_dir)
            elif profile.user_root_resolver is not None:
                resolved = profile.user_root_resolver()
                if resolved is None:  # unavailable now; files it held may still be there
                    if skip_unavailable:  # the caller walks the roots it was written under
                        continue
                    return None
                roots.add(Path(resolved))
            else:
                with contextlib.suppress(KeyError):  # no user root: nothing deploys there
                    roots.add(resolve_user_root(name))
            for mapping in profile.primitives.values():
                if mapping.deploy_root:  # a shared root such as .agents/
                    roots.add(project_root / mapping.deploy_root)
    except Exception:  # an unresolvable root: the enumeration is incomplete
        return None
    return sorted(roots)


_EVIDENCE = object()  # report through the evidence's own diagnostics


def rebuild_released_record(
    project_root: Path, evidence: DeploymentEvidence, *, user_scope: bool, report=_EVIDENCE
) -> bool:
    """Rebuild an unreadable released-source record fail-closed; nothing is deleted (#6553).

    Every file under every deployment root that no receipt proves is recorded released,
    so no render can prove it APM's; a link is recorded itself (the record resolves it,
    covering everything behind it). This over-protection is the one allowed exception to
    recording only released sources: such files are kept, never render-cleaned. When a
    root cannot be resolved or walked, nothing is written: the record stays unreadable
    and every render stays refused; a recorded root that is missing is named with the way
    out (*report*: a diagnostics collector, ``None`` to print). Returns whether the record
    was rewritten.
    """
    import os

    from apm_cli.core.released_sources import (
        recorded_roots,
        rewrite_released,
        roots_listed,
        warn_unreadable,
    )

    earlier = recorded_roots(project_root, user_scope=user_scope)
    if earlier is None:  # the roots it was written under cannot be read
        return False
    # A dynamic root that resolves to nothing now is covered only by a readable roots list
    # (every root a release happened under is on it); without one it fails closed.
    listed = roots_listed(project_root, user_scope=user_scope)
    roots = deployment_roots(project_root, user_scope=user_scope, skip_unavailable=listed)
    if roots is None:  # a root it cannot name: the record stays unreadable
        return False
    # The roots it was written under too: a source released under an earlier root (another
    # CLAUDE_CONFIG_DIR) stays recorded. One of them missing now (an unmounted volume)
    # may return with its releases: write nothing, the record stays unreadable.
    listed_roots = {Path(root) for root in earlier}
    missing = sorted(root for root in listed_roots if not root.exists())
    if missing:
        diagnostics = evidence._diagnostics if report is _EVIDENCE else report
        warn_unreadable(project_root, user_scope, diagnostics, missing_root=missing[0])
        return False
    roots = sorted({*roots, *listed_roots})
    held: list[Path] = []
    failed: list[OSError] = []
    for root in roots:
        if not root.exists():
            continue
        for folder, dirs, files in os.walk(root, onerror=failed.append):
            for name in (*dirs, *files):
                path = Path(folder) / name
                if path.is_symlink():
                    held.append(path)
                elif name in files:
                    try:
                        proven = evidence._receipt_match(path) is True
                    except OSError:
                        proven = False
                    if not proven:
                        held.append(path)
    if failed or not rewrite_released(project_root, held, user_scope=user_scope):
        return False
    evidence._released = False  # read the rebuilt record on the next render verdict
    return True


def rebuild_released_record_from_receipts(project_root: Path, *, user_scope: bool) -> bool:
    """:func:`rebuild_released_record` from this installation's receipts alone; whether
    the record was rewritten (a caller with no evidence at hand, #6553)."""
    from apm_cli.utils.diagnostics import DiagnosticCollector

    try:
        evidence = DeploymentEvidence.collect(
            project_root,
            user_scope=user_scope,
            lockfile=None,
            lockfile_root=project_root,
            diagnostics=DiagnosticCollector(verbose=False),
            kept=(),
        )
        # Its collector is never rendered: a missing root is printed, not swallowed.
        return rebuild_released_record(project_root, evidence, user_scope=user_scope, report=None)
    except (OSError, ValueError):
        return False
