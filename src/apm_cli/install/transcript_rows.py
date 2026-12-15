"""What each harness received in one install, for the team transcript (S7, #5955).

One row per harness this run deployed to: the team's from apm.yml, then this
developer's personal ones. A row counts the primitives *written* this run
(a record the prior lock or the personal receipt did not hold with the same
bytes), with each primitive's destination folder from ``KNOWN_TARGETS`` (skills first). The
row's owner is the truth the developer can check: a team row is "committed"
only when git tracks every file it covers; a personal row is never committed
(the clone's exclude block hides it). ``InstallLogger`` renders the rows.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from apm_cli.constants import APM_MODULES_DIR
from apm_cli.core.deployment_ledger import LOCAL_STATE_DIR
from apm_cli.deps.lockfile import LOCKFILE_NAME

# Count nouns, in row order; instructions read as rules in every harness folder.
_NOUNS = {
    "skills": ("skill", "skills"),
    "instructions": ("rule", "rules"),
    "agents": ("agent", "agents"),
    "prompts": ("prompt", "prompts"),
    "commands": ("command", "commands"),
    "hooks": ("hook", "hooks"),
}


@dataclass(frozen=True)
class HarnessRow:
    """One harness's line: what was written where, and whose it is."""

    harness: str
    personal: bool
    committed: bool = False
    # A user-scope (-g) run has no team: its rows are the user's own.
    user: bool = False
    # (primitive, count, destination folder) in _NOUNS order, written only.
    written: tuple[tuple[str, int, str], ...] = field(default_factory=tuple)

    @property
    def owner(self) -> str:
        if self.user:
            return "user"
        if self.personal:
            return "yours, not committed"
        return "committed by team" if self.committed else "team"

    def text(self) -> str:
        if not self.written:
            return f"{self.harness}  {self.owner}, up to date"
        counts = ", ".join(
            f"{count} {_NOUNS.get(primitive, (primitive, primitive))[count != 1]}"
            for primitive, count, _ in self.written
        )
        folders = ", ".join(dict.fromkeys(folder for _, _, folder in self.written))
        return f"{self.harness}  {counts} -> {folders}  {self.owner}"


def locked_replay(ctx) -> bool:
    """A plain project install over an existing lock: the team transcript's case."""
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LOCKFILE_NAME

    return (
        not ctx.packages
        and not ctx.dry_run
        and not ctx.update
        and not getattr(ctx, "refresh", False)
        and ctx.scope is not InstallScope.USER
        and (Path(ctx.project_root) / LOCKFILE_NAME).is_file()
    )


def start_install_transcript(ctx, outcome) -> None:
    """Open the install's transcript: hold a locked replay's detail, then the header."""
    logger = ctx.logger
    # A --target run's harnesses are the flag's, not the team's: it keeps its full output.
    if locked_replay(ctx) and not getattr(ctx, "target", None):
        logger.begin_locked_replay()
    logger.resolution_start(
        to_install_count=len(ctx.only_packages or []) if ctx.packages else 0,
        lockfile_count=0,  # Refined later inside _install_apm_dependencies
        update_count=len(outcome.updated_packages) if outcome is not None else 0,
    )


def _folders(harness: str) -> list[tuple[str, str]]:
    from apm_cli.integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS.get(harness)
    if profile is None:
        return []
    rank = {name: index for index, name in enumerate(_NOUNS)}
    return sorted(
        (
            (name, f"{spec.deploy_root or profile.root_dir}/{spec.subdir}".rstrip("/") + "/")
            for name, spec in profile.primitives.items()
        ),
        key=lambda item: rank.get(item[0], len(rank)),
    )


def _count(harness: str, paths: Iterable[str]) -> tuple[tuple[str, int, str], ...]:
    """Primitives among *paths*: skills count by folder, others by file."""
    found: dict[str, set[str]] = {}
    folders = _folders(harness)
    for path in paths:
        for primitive, folder in folders:
            if path.startswith(folder):
                rest = path[len(folder) :]
                unit = rest.split("/", 1)[0] if primitive == "skills" else rest
                found.setdefault(primitive, set()).add(unit)
                break
    return tuple(
        (primitive, len(found[primitive]), folder)
        for primitive, folder in folders
        if found.get(primitive)
    )


def _touches(value: str, touched: frozenset[str]) -> bool:
    """*value* (a file or skill folder) changed: it, a path in it, or the new folder
    holding it is in *touched* (the journal records a new folder, not its files)."""
    value = value.rstrip("/")
    return value in touched or any(_reported(path, (value,)) for path in touched)


def harness_rows(
    project_root: Path,
    records: Mapping[str, object],
    prior_records: Mapping[str, object],
    receipt: Mapping[str, object],
    team: Iterable[str],
    personal: Iterable[str],
    touched: frozenset[str] | None = None,
    user: bool = False,
) -> tuple[HarnessRow, ...]:
    """One row per harness in *team* then *personal* order, from this run's records.

    With *touched* (the install's own write journal), a record is written when
    the journal touched it; without one, when its bytes differ from the prior
    lock or the personal receipt.
    """
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.install.harness_overlay import file_digest, tracked_paths

    mine = tuple(dict.fromkeys(personal))
    order = [*(t for t in dict.fromkeys(team) if t not in mine), *mine]
    paths: dict[str, list[str]] = {name: [] for name in order}
    written: dict[str, list[str]] = {name: [] for name in order}
    for key, record in records.items():
        target = canonical_target_token(record.locator.target)
        if target not in paths:
            continue
        value = record.locator.value
        paths[target].append(value)
        if touched is not None:
            fresh = _touches(value, touched)
        elif target in mine:
            entry = receipt.get(value)
            fresh = entry is None or entry.sha256 != file_digest(project_root / value)
        else:
            prior = prior_records.get(key)
            fresh = prior is None or prior.content_hash != record.content_hash
        if fresh:
            written[target].append(value)
    rows = []
    for name in order:
        committed = False
        if name not in mine and paths[name]:
            committed = tracked_paths(project_root, paths[name]) == frozenset(paths[name])
        rows.append(
            HarnessRow(
                name, name in mine, committed, user=user, written=_count(name, written[name])
            )
        )
    return tuple(rows)


def record_rows(ctx, records: Mapping[str, object], prior_ledger) -> None:
    """Hand the install's logger what each harness received; before personal routing."""
    logger = getattr(ctx, "logger", None)
    if logger is None or not hasattr(logger, "record_harness_rows"):
        return
    from apm_cli.install.harness_overlay import load_receipt

    if getattr(getattr(ctx, "target_decision", None), "from_flag", False):
        # Flag-selected harnesses carry no ownership claim (team or yours).
        logger.record_harness_rows((), reported_only=False)
        return
    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    team = [t.name for t in getattr(ctx, "targets", ()) if t.name not in personal]
    touched, removed = _journal(ctx)
    rows = harness_rows(
        ctx.project_root,
        records,
        prior_ledger.records if prior_ledger is not None else {},
        load_receipt(ctx.project_root) if personal else {},
        team,
        personal,
        touched,
        user=_user_scope(ctx),
    )
    values = [r.locator.value.rstrip("/") for r in records.values()]
    unreported = removed or touched is None or any(not _reported(p, values) for p in touched)
    logger.record_harness_rows(rows, reported_only=not unreported)


# APM's own bookkeeping, never a harness output (each name from its owner).
_BOOKKEEPING = (APM_MODULES_DIR, LOCAL_STATE_DIR, ".git", LOCKFILE_NAME)


def _reported(path: str, values: Iterable[str]) -> bool:
    """A changed *path* is a row's output, inside one, or a folder holding one."""
    return any(
        path == value or path.startswith(value + "/") or value.startswith(path + "/")
        for value in values
    )


def _changed(unit) -> bool:
    """The journaled path differs from what it held before the install touched it."""
    import filecmp

    path = Path(unit.path)
    if unit.kind == "absent":
        return os.path.lexists(path)
    if unit.kind == "file" and unit.copy is not None:
        return not (path.is_file() and filecmp.cmp(unit.copy, path, shallow=False))
    if unit.kind == "symlink":
        return not (path.is_symlink() and os.readlink(path) == unit.link)
    return False


def _journal(ctx) -> tuple[frozenset[str] | None, bool]:
    """``(changed project paths, anything removed)`` from the install's deploy journal.

    The journal records every path the install wrote or removed, with its
    prior bytes, before the write (``install/deploy_snapshot.py``); a rewrite
    with the same bytes is no change. ``(None, False)`` without a journal.
    """
    transaction = getattr(ctx, "transaction", None)
    journal = getattr(transaction, "_deploy_journal", None)  # live until commit
    if journal is None:
        return None, False
    root = Path(ctx.project_root).resolve()
    touched: set[str] = set()
    removed = False
    for unit in journal.units:
        try:
            relative = Path(unit.path).resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        if relative.split("/", 1)[0] in _BOOKKEEPING:
            continue
        if unit.kind != "absent" and not os.path.lexists(unit.path):
            removed = True
        elif _changed(unit):
            touched.add(relative)
    return frozenset(touched), removed


def _user_scope(ctx) -> bool:
    from apm_cli.core.scope import InstallScope

    return getattr(ctx, "scope", None) is InstallScope.USER


def locked_harnesses(project_root: Path) -> tuple[int | None, list[tuple[str, bool]]]:
    """``(locked packages, [(harness, personal)])`` of a converged project, for its one line.

    Team harnesses are the lock's deployment targets; personal ones, the
    harnesses this clone's receipt names and the lock does not.
    """
    from apm_cli.core.deployment_ledger import UNATTRIBUTED_TARGET, DeploymentLedgerCodec
    from apm_cli.core.target_detection import canonical_target_token
    from apm_cli.deps.lockfile import LockFile, get_lockfile_path
    from apm_cli.install.harness_overlay import load_receipt

    lock = LockFile.read(get_lockfile_path(project_root))
    if lock is None:
        return None, []
    ledger = DeploymentLedgerCodec.from_lockfile(lock)
    team = dict.fromkeys(
        canonical_target_token(r.locator.target)
        for r in ledger.records.values()
        if r.locator.target != UNATTRIBUTED_TARGET
    )
    mine = dict.fromkeys(
        e.harness for e in load_receipt(project_root).values() if e.harness not in team
    )
    return len(lock.dependencies), [*((t, False) for t in team), *((h, True) for h in mine)]
