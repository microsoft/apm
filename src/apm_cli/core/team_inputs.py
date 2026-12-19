"""Gather :func:`~apm_cli.core.team_inference.infer_team_set`'s inputs from git.

The team set is what the team already shares in git: the deployment records of
the COMMITTED ``apm.lock.yaml`` (``HEAD``; the working-tree lock only while none
is committed) and the harness root markers git tracks. Git
access routes through ``install/overlay_state``; the once-per-clone notice is a
``notices`` state file of ``personal/store.py``, the one owner of ``<git-dir>/apm/``.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only: a replay's notice check loads neither (#7116)
    from apm_cli.core.deployment_state import DeploymentRecord
    from apm_cli.core.team_inference import InferredTeam

_NOTICE_KEY = "team-inferred"
_UNCOMMITTED_KEY = "team-uncommitted-folder"


def gather_team_inputs(
    project_root: Path,
) -> tuple[dict[str, DeploymentRecord] | None, frozenset[str] | None]:
    """Return ``(lock_records, tracked_root_markers)`` for *project_root*.

    ``(None, None)`` outside git. ``lock_records`` are the committed lock's records
    when ``HEAD`` holds one, else the working-tree lock's (the lock APM wrote stands
    in until one is committed, so a gitignored lock's rows stay the team's), else
    ``{}`` (INT on #6616, 7778116911 T13).

    Raises :class:`TeamInputsUnknown` when the inputs exist but cannot be read: a
    checkout (a ``.git`` is there) where git cannot run or report what it tracks,
    or a committed lock this APM cannot parse. The team is then unknown, never
    guessed from what could be read (QL on #6616).
    """
    from apm_cli.core.target_detection import SIGNAL_WHITELIST
    from apm_cli.install.overlay_state import TrackingUnknownError, git_dir, tracked_paths
    from apm_cli.utils.paths import nearest_git_entry

    if nearest_git_entry(Path(project_root).resolve()) is None:
        return None, None  # outside git: decided without spawning git
    if git_dir(project_root) is None:
        raise TeamInputsUnknown("git could not run in this checkout")
    try:
        markers = tracked_paths(project_root, (path for _target, _kind, path in SIGNAL_WHITELIST))
    except TrackingUnknownError as unknown:
        raise TeamInputsUnknown(f"git could not report what it tracks ({unknown})") from unknown
    return _lock_records(project_root), markers


class TeamInputsUnknown(Exception):
    """The team's inputs exist but cannot be read: the team set is unknown (#5955)."""


def audit_team_decision(project_root: Path, decision, recorded, *, user_scope: bool):
    """The team set audit judges, read as install reads it (#6968).

    A declared ``targets: []`` audits only what the lock still records (the
    rows a hand edit preserved), never a detected harness root. An undeclared,
    unrecorded project audits the team install infers from what git shares;
    outside git, or when that team is unknown, audit's discovery is unchanged.
    """
    from apm_cli.core.target_detection import EffectiveTargetDecision

    if decision.value == []:
        return EffectiveTargetDecision(list(recorded), "deployment ledger")
    if user_scope or decision.value is not None:
        return decision
    from apm_cli.core.team_inference import infer_team_set

    try:
        inferred = infer_team_set(*gather_team_inputs(project_root))
    except TeamInputsUnknown:
        return decision
    if inferred is None:
        return decision
    return EffectiveTargetDecision(sorted(inferred.team), inferred.source)


def _lock_records(project_root: Path) -> dict[str, DeploymentRecord]:
    """The records of the lock ``HEAD`` holds, else of the working-tree lock, else ``{}``.

    ``HEAD`` always wins: uncommitted edits to a committed lock never widen the
    team, and an unreadable committed lock never falls through to the working tree.
    """
    from apm_cli.deps.lockfile import LOCKFILE_NAME
    from apm_cli.install.overlay_state import git_run

    done = git_run(project_root, "show", f"HEAD:./{LOCKFILE_NAME}")
    if done is None:
        raise TeamInputsUnknown("git could not read the committed apm.lock.yaml")
    if done.returncode == 0:
        return _parsed_records(done.stdout, "the committed apm.lock.yaml cannot be read")
    if not _absent_at_head(project_root, LOCKFILE_NAME):
        # HEAD names a lock git cannot show (a corrupt or denied object): unknown,
        # never the working tree's lock in its place (#6616 :72).
        raise TeamInputsUnknown("the committed apm.lock.yaml cannot be read")
    from apm_cli.deps.lockfile_regular import LockfileNotRegularError, read_lockfile_bytes

    try:  # no lock in HEAD (none committed, or an unborn HEAD)
        data = read_lockfile_bytes(Path(project_root) / LOCKFILE_NAME)
    except FileNotFoundError:
        return {}
    except (OSError, LockfileNotRegularError) as error:
        raise TeamInputsUnknown("apm.lock.yaml cannot be read") from error
    return _parsed_records(data, "apm.lock.yaml cannot be read")


def _absent_at_head(project_root: Path, name: str) -> bool:
    """Whether ``HEAD`` provably holds no *name*: an unborn ``HEAD``, or its tree lists
    no such path. Anything git cannot answer is not proof."""
    from apm_cli.install.overlay_state import git_run

    head = git_run(project_root, "rev-parse", "--verify", "-q", "HEAD")
    if head is None:
        return False
    if head.returncode != 0:
        return True  # unborn HEAD: nothing is committed yet
    listed = git_run(project_root, "ls-tree", "HEAD", "--", name)
    return listed is not None and listed.returncode == 0 and not listed.stdout.strip()


def _parsed_records(data: bytes, unreadable: str) -> dict[str, DeploymentRecord]:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.deps.lockfile_regular import decode_lockfile_bytes
    from apm_cli.deps.lockfile_support import LockfileRefusal

    try:
        lock = LockFile.from_yaml(decode_lockfile_bytes(data))
    # A row that parses as YAML but not as a lock raises KeyError or TypeError, as
    # LockFile._read_document maps; UnicodeDecodeError is a ValueError (#6616).
    except (ValueError, KeyError, TypeError, LockfileRefusal) as error:
        raise TeamInputsUnknown(unreadable) from error
    ledger = lock.deployment_ledger
    return dict(ledger.records) if ledger is not None else {}


def inferred_team_notice(
    project_root: Path, inferred: InferredTeam | None, *, defer=None
) -> str | None:
    """Claim this clone's one ``[i]`` line about the inferred team; ``None`` once claimed.

    The claim is a key in the clone's ``notices`` state file, kept by the single
    per-clone state owner (``personal/store.py``), never a project file, so the
    line shows once per clone and touches nothing shared. Outside git, or when
    the claim cannot be written, the line is withheld: silence over repeating it.
    """
    key = _project_key(project_root, _NOTICE_KEY)
    if inferred is None or not _claim_notice(project_root, key, sorted(inferred.team), defer=defer):
        return None
    from apm_cli.core.remediation import TEAM_TARGETS_DECLARE

    names = ", ".join(sorted(inferred.team)) or "none"
    return (
        f"Team harnesses inferred from {inferred.source}: {names}. Other detected harnesses "
        f"stay personal and out of apm.lock.yaml; to declare the team, {TEAM_TARGETS_DECLARE.clause()}."
    )


def no_lock_anywhere(project_root: Path) -> bool:
    """Whether neither the clone nor ``HEAD`` holds an ``apm.lock.yaml``: a new project.

    cost: one stat; one ``git cat-file`` only when the clone has no lock.
    """
    from apm_cli.deps.lockfile import LOCKFILE_NAME
    from apm_cli.install.overlay_state import git_run

    root = Path(project_root)
    if (root / LOCKFILE_NAME).exists():
        return False
    from apm_cli.integration.write_seam import is_previewing

    if is_previewing():
        return True  # a preview spawns no git: the clone's own lock decides
    committed = git_run(root, "cat-file", "-e", f"HEAD:./{LOCKFILE_NAME}")
    return committed is not None and committed.returncode != 0


def uncommitted_harness_hint(
    project_root: Path, inferred: InferredTeam | None, *, defer=None
) -> str | None:
    """Claim this clone's one ``[i]`` line naming an uncommitted harness folder.

    Only a project with no lock anywhere (a new project; never an upgrade, T13): a
    harness folder git does not track stays the developer's, so the line says how to
    share it. ``None`` otherwise, or once claimed.
    """
    from apm_cli.core.target_detection import SIGNAL_WHITELIST

    root = Path(project_root)
    if inferred is None or not no_lock_anywhere(root):
        return None
    names = sorted(
        {
            target
            for target, _kind, path in SIGNAL_WHITELIST
            if target not in inferred.team and (root / path.rstrip("/")).exists()
        }
    )
    if not names or not _claim_notice(root, _project_key(root, _UNCOMMITTED_KEY), defer=defer):
        return None
    from apm_cli.core.remediation import TEAM_HARNESS_SHARE

    share = TEAM_HARNESS_SHARE.bind(harnesses=" ".join(names))
    one = len(names) == 1
    return (
        f"{', '.join(names)} {'stays' if one else 'stay'} yours: "
        f"{'its folder is' if one else 'their folders are'} not committed and this project "
        f"has no apm.lock.yaml yet. To share {'it' if one else 'them'} with the team, "
        f"{share.clause()}."
    )


def team_notice_pending(project_root: Path) -> bool:
    """Whether this clone's team-set ``[i]`` is not claimed yet, so a replay (which
    prints no notice) must decline once (#6616). cost: one state-file read."""
    import json

    from apm_cli.personal.store import ProfileError, checkout_state_file, find_checkout

    try:  # a refused checkout (a linked .git) withholds the line, never the install
        checkout = find_checkout(project_root)
        if checkout is None:
            return False
        notices = json.loads(_read_notices(checkout_state_file(checkout, "notices")))
    except FileNotFoundError:
        return True
    except (OSError, ValueError, ProfileError):
        return False
    return not (isinstance(notices, dict) and _project_key(project_root, _NOTICE_KEY) in notices)


def _read_notices(path: Path) -> str:
    """The notices file's text; a FIFO, device or link is refused at once (an OSError
    the callers already handle), never blocked on (#6616)."""
    from apm_cli.utils.path_security import read_regular_file

    return read_regular_file(path).decode("utf-8")


def _project_key(project_root: Path, key: str) -> str:
    """*key* for this project within its checkout: a monorepo's projects share the
    clone's notices, so each claims its own lines; the checkout's root project keeps
    the bare key its earlier claims used (#6616). cost: the cached ``.git`` walk."""
    from apm_cli.utils.paths import nearest_git_entry, portable_relpath
    from apm_cli.utils.realpath import resolve_path

    project = resolve_path(Path(project_root))
    top = nearest_git_entry(project)
    relative = "." if top is None else portable_relpath(project, top)
    return key if relative == "." else f"{key}@{relative}"


def _claim_notice(project_root: Path, key: str, value: object = True, *, defer=None) -> bool:
    """Record *key* = *value* in this clone's notices; ``False`` when it already holds that
    value or the file is unwritable (a changed team set is named once more, INT #6616).

    With *defer* (an install), only the check runs now: the claim, and the state folder
    it may create, persist through *defer* once the install commits, so a refused
    install writes nothing and names the line again next run (Law C, #6980)."""
    import json

    from apm_cli.personal.store import ProfileError, checkout_state_file, find_checkout
    from apm_cli.utils.atomic_io import atomic_write_text

    try:  # a refused checkout (a linked .git) withholds the line, never the install
        checkout = find_checkout(project_root)
        if checkout is None:
            return False
        path = checkout_state_file(checkout, "notices", create=defer is None)
        try:
            notices = json.loads(_read_notices(path))
        except FileNotFoundError:
            notices = {}
        if not isinstance(notices, dict) or notices.get(key) == value:
            return False
        if defer is not None:
            defer(lambda: _claim_notice(project_root, key, value))
            return True
        notices[key] = value
        atomic_write_text(path, json.dumps(notices, indent=2, sort_keys=True) + "\n")
    except (OSError, ValueError, ProfileError):
        return False
    return True
