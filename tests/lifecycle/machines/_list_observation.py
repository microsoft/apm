"""``apm list`` as an observation after every machine transition (#5754; INV-L1..L6).

PROMISE: P-LAW-list.read_only -- apm list changes nothing and exits 0 whatever
the item states (source: tests/lifecycle/harness_contract.py HC-LIST block;
test plan section 2).

``observe_list`` runs ``apm list -f json`` through the driver (``-g`` at user
scope) and checks, with parsed ``list_oracle`` views only (rule S137):

- INV-L1: the APM locations equal the paths the lock rows record, and each is
  ``ok`` / ``modified`` / ``missing`` as the model says (INV-L2);
- INV-L3: planted foreign items are never claimed and never change;
- INV-L5: list exits 0 and the durable tree is byte-identical before and after;
- INV-L6: the document validates and ``summary.items`` counts logical items.

INV-L4 (the footer equals the reader record's projection) joins once the
reader record is on main. ``orphaned`` is not produced in 0.40 (deferred).
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from apm_cli.deps.lockfile import LockFile
from tests.lifecycle import driver, list_oracle
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshotSet


@dataclass(frozen=True)
class ListWorld:
    """What one observation needs from a machine, read at the moment of the step."""

    cwd: Path
    env: Mapping[str, str]
    entry_point: Sequence[str]
    scope: str
    deploy_root: Path
    lock_path: Path
    roots: Mapping[str, Path]
    # A file the model tracks -> its state; the recorded location holding it takes it.
    expected_states: Mapping[Path, str]
    # Planted foreign files -> their bytes at plant time.
    planted: Mapping[Path, bytes]


class _At:
    def __init__(self, cwd: Path, env: Mapping[str, str]) -> None:
        self.project, self.env, self.user_cwd = cwd, dict(env), None


def _tree(snapshot: ArtifactSnapshotSet) -> tuple:
    return tuple(
        (root_id, entry.relative_path, entry.fingerprint)
        for root_id, snap in snapshot.snapshots
        for entry in snap.entries
    )


def recorded_paths(lock_path: Path, deploy_root: Path) -> dict[str, str]:
    """Every path the lock rows record -> its absolute real path."""
    lock = LockFile.read(lock_path)
    if lock is None:
        return {}
    out: dict[str, str] = {}
    # The project's own (local) package deploys too; list shows those as APM items.
    recorded = [rel for row in lock.get_package_dependencies() for rel in row.deployed_files or []]
    recorded += list(getattr(lock, "local_deployed_files", None) or [])
    for value in recorded:
        rel = value.rstrip("/")
        path = Path(rel) if Path(rel).is_absolute() else deploy_root / rel
        out[rel] = os.path.realpath(path)
    return out


def _locations(world: ListWorld) -> list[str]:
    """Recorded locations as list shows them: a folder once, not its members."""
    paths = set(recorded_paths(world.lock_path, world.deploy_root).values())
    return sorted(p for p in paths if not any(p.startswith(f"{o}/") for o in paths))


def every_step() -> bool:
    """Nightly and train-head runs observe after every step; PR runs at the final step."""
    return driver.selected_driver() == "binary" or os.environ.get(EVERY_STEP_ENV) == "1"


EVERY_STEP_ENV = "APM_LIST_OBSERVE_EVERY_STEP"
PLANTED_SKILL = "list-planted-skill"


def _shared_user_skills_root() -> str:
    """The user skills root the most harnesses document reading (reader-record data)."""
    from collections import Counter

    from apm_cli.lens.readers.records import READERS

    readers = Counter(
        source.path_template
        for record in READERS.values()
        for source in record.sources
        if source.kind == "skills"
        and source.scope == "user"
        and source.path_template.startswith("~/")
    )
    return min(readers, key=lambda template: (-readers[template], template))


def plant(home: Path) -> dict[Path, bytes]:
    """One hand-placed user skill in a shared documented reader root no APM item uses."""
    root = home / _shared_user_skills_root().removeprefix("~/")
    path = root / PLANTED_SKILL / "SKILL.md"
    data = f"---\nname: {PLANTED_SKILL}\ndescription: planted by hand\n---\n\nhand\n".encode()
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return {path: data}


def observe_list(world: ListWorld) -> CommandResult:
    before = ArtifactSnapshotSet.capture(dict(world.roots))
    args = ("list", "-f", "json", *(("-g",) if world.scope == "user" else ()))
    result = driver.run(_At(world.cwd, world.env), args, entry_point=world.entry_point)
    after = ArtifactSnapshotSet.capture(dict(world.roots))

    assert result.returncode == 0, f"INV-L5: list exited {result.returncode}\n{result.stderr}"
    assert _tree(after) == _tree(before), "INV-L5: apm list changed the durable tree"

    doc = list_oracle.document(result)
    summary = doc["summary"]
    assert summary["items"] == len(doc["items"]), "INV-L6: summary.items != logical items"
    assert summary["items"] == (
        sum(summary["apm"].values()) + summary["not_apm"] + summary["not_checked"]
    ), "INV-L6: summary clauses do not add up"

    expected = {path: "ok" for path in _locations(world)}
    for file, state in world.expected_states.items():
        real = os.path.realpath(file)
        for path in expected:
            if real == path or real.startswith(f"{path}/"):
                expected[path] = state
    observed = list_oracle.json_view(result, "@apm_paths")
    assert observed == expected, f"INV-L1/L2: list {observed!r} != model {expected!r}"

    claimed = {os.path.realpath(path) for path in world.planted}
    assert not claimed & set(observed), f"INV-L3: a planted item is claimed: {claimed}"
    changed = sorted(
        str(path)
        for path, data in world.planted.items()
        if not path.is_file() or path.read_bytes() != data
    )
    assert changed == [], f"INV-L3: a planted item changed: {changed}"
    return result
