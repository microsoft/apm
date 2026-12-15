"""Gather :func:`~apm_cli.core.team_inference.infer_team_set`'s inputs from git.

The team set is what the team already shares in git, so both inputs come from
git, never from the working tree: the deployment records of the COMMITTED
``apm.lock.yaml`` (``HEAD``) and the harness root markers git tracks. Git
access routes through ``install/overlay_state``; the once-per-clone notice is a
``notices`` state file of ``personal/store.py``, the one owner of ``<git-dir>/apm/``.
"""

from __future__ import annotations

from pathlib import Path

from apm_cli.core.deployment_state import DeploymentRecord
from apm_cli.core.team_inference import InferredTeam

_NOTICE_KEY = "team-inferred"


def gather_team_inputs(
    project_root: Path,
) -> tuple[dict[str, DeploymentRecord] | None, frozenset[str] | None]:
    """Return ``(lock_records, tracked_root_markers)`` for *project_root*.

    ``(None, None)`` outside git. ``lock_records`` is ``None`` when ``HEAD``
    holds no readable ``apm.lock.yaml`` (uncommitted, unborn ``HEAD``, or a
    lock this APM cannot parse); the regular lock gate still judges the
    working-tree lock, so callers keep today's behaviour.
    """
    from apm_cli.core.target_detection import SIGNAL_WHITELIST
    from apm_cli.install.overlay_state import git_dir, tracked_paths

    if git_dir(project_root) is None:
        return None, None
    markers = tracked_paths(project_root, (path for _target, _kind, path in SIGNAL_WHITELIST))
    return _committed_lock_records(project_root), markers


def _committed_lock_records(project_root: Path) -> dict[str, DeploymentRecord] | None:
    """The deployment records of the lock ``HEAD`` holds, or ``None``."""
    from apm_cli.deps.lockfile import LOCKFILE_NAME, LockFile
    from apm_cli.deps.lockfile_support import LockfileRefusal
    from apm_cli.install.overlay_state import git_run

    done = git_run(project_root, "show", f"HEAD:./{LOCKFILE_NAME}")
    if done is None or done.returncode != 0:
        return None
    try:
        lock = LockFile.from_yaml(done.stdout.decode("utf-8"))
    except (ValueError, LockfileRefusal):
        return None
    ledger = lock.deployment_ledger
    return dict(ledger.records) if ledger is not None else {}


def inferred_team_notice(project_root: Path, inferred: InferredTeam | None) -> str | None:
    """Claim this clone's one ``[i]`` line about the inferred team; ``None`` once claimed.

    The claim is a key in the clone's ``notices`` state file, kept by the single
    per-clone state owner (``personal/store.py``), never a project file, so the
    line shows once per clone and touches nothing shared. Outside git, or when
    the claim cannot be written, the line is withheld: silence over repeating it.
    """
    if inferred is None or not _claim_notice(project_root, _NOTICE_KEY):
        return None
    names = ", ".join(sorted(inferred.team)) or "none"
    return (
        f"Team harnesses inferred from {inferred.source}: {names}. Other detected harnesses "
        "stay personal and out of apm.lock.yaml; declare the team with apm targets add."
    )


def _claim_notice(project_root: Path, key: str) -> bool:
    """Record *key* in this clone's notices; ``False`` when already there or unwritable."""
    import json

    from apm_cli.personal.store import ProfileError, checkout_state_file, find_checkout
    from apm_cli.utils.atomic_io import atomic_write_text

    checkout = find_checkout(project_root)
    if checkout is None:
        return False
    try:
        path = checkout_state_file(checkout, "notices", create=True)
        try:
            notices = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            notices = {}
        if not isinstance(notices, dict) or key in notices:
            return False
        notices[key] = True
        atomic_write_text(path, json.dumps(notices, indent=2, sort_keys=True) + "\n")
    except (OSError, ValueError, ProfileError):
        return False
    return True
