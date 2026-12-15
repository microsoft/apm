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

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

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
    # (primitive, count, destination folder) in _NOUNS order, written only.
    written: tuple[tuple[str, int, str], ...] = field(default_factory=tuple)

    @property
    def owner(self) -> str:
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
    if locked_replay(ctx):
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


def harness_rows(
    project_root: Path,
    records: Mapping[str, object],
    prior_records: Mapping[str, object],
    receipt: Mapping[str, object],
    team: Iterable[str],
    personal: Iterable[str],
) -> tuple[HarnessRow, ...]:
    """One row per harness in *team* then *personal* order, from this run's records."""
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
        if target in mine:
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
        rows.append(HarnessRow(name, name in mine, committed, _count(name, written[name])))
    return tuple(rows)


def record_rows(ctx, records: Mapping[str, object], prior_ledger) -> None:
    """Hand the install's logger what each harness received; before personal routing."""
    logger = getattr(ctx, "logger", None)
    if logger is None or not hasattr(logger, "record_harness_rows"):
        return
    from apm_cli.install.harness_overlay import load_receipt

    personal = tuple(getattr(ctx, "personal_targets", ()) or ())
    team = [t.name for t in getattr(ctx, "targets", ()) if t.name not in personal]
    logger.record_harness_rows(
        harness_rows(
            ctx.project_root,
            records,
            prior_ledger.records if prior_ledger is not None else {},
            load_receipt(ctx.project_root) if personal else {},
            team,
            personal,
        )
    )
