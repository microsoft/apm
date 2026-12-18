"""Lifecycle oracle: deployed bytes are the locked commit's bytes (#6797, QL class guard).

For every git dependency row of ``apm.lock.yaml`` served by the world, each deployed
skill file must equal the same path at the row's ``resolved_commit`` in the served
repository. A mismatch names the dependency, the file and both hashes. Rows the world
does not serve, files without a package path, and local packages are skipped (they
carry no commit). Each file is read from the commit in every known source layout
(``skills/``, ``.apm/skills/``); a file the commit lacks while the package has a known
layout there (a skills root at the commit, so a whole removed skill counts too) is a
stale deploy and is reported; a package in no known layout is unverifiable here. A path a scenario's user step edited (``Scenario.user_bytes``, the
engine's own record of user input) is skipped only while it holds exactly the user's
bytes, which APM preserves by design; no other evidence narrows the check, so an APM
mis-deploy is caught whether or not the lock records its hash. This ties the deployed tree to the commit the lock records, which no
other oracle does: the resolver can pick D while a stale copy of C is deployed.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Mapping
from pathlib import Path

from apm_cli.deps.lockfile import LockFile

_SKILLS = ".agents/skills/"
# Source layouts a deployed skill is read from: the standard root, then the .apm one.
_LAYOUTS = ("skills/", ".apm/skills/")
# Files the oracle compared in this process: a cell asserts it ran (never skipped).
CHECKED = [0]


def commit_mismatches(
    world,
    user_edited: Mapping[Path, str] | None = None,
    *,
    manifest_root: Path | None = None,
    deploy_root: Path | None = None,
) -> list[str]:
    """Every deployed skill file whose bytes differ from its locked commit's. A path in
    *user_edited* (absolute path -> sha256 of the bytes a user step wrote) is skipped
    only while it still holds those bytes. The lock is read at *manifest_root* and the
    files at *deploy_root* (a scenario's own roots; both default to the project).
    Without a lock file a skill only a user wrote passes, while one a deployment
    receipt records for these roots fails: APM deployed it and no lock speaks for it.
    A lock file that cannot be read fails closed."""
    user_edited = user_edited or {}
    manifest_root = world.project if manifest_root is None else manifest_root
    deploy_root = manifest_root if deploy_root is None else deploy_root
    lock_path = manifest_root / "apm.lock.yaml"
    if not lock_path.is_file():
        return [
            f"{deployed}: skills deployed by APM but no lock in {manifest_root}"
            for deployed in _receipt_recorded_skills(
                world, (manifest_root, deploy_root), user_edited
            )
        ]
    try:
        lock = LockFile.read(lock_path)
    except Exception as exc:  # an unreadable lock never passes as "nothing to check"
        return [f"{lock_path}: cannot be read ({type(exc).__name__})"]
    if lock is None:
        return [f"{lock_path}: cannot be read"]
    problems: list[str] = []
    for row in lock.get_package_dependencies():
        commit = row.resolved_commit
        try:
            origin = world.services.served_repository(row.repo_url)
        except (KeyError, AttributeError):
            continue
        if not commit:
            continue
        # A virtual package's files live below its locked path (Copilot commit_oracle:65).
        virtual = (row.virtual_path or "").strip("/")
        for deployed in row.deployed_files or ():
            if not deployed.startswith(_SKILLS) or not (deploy_root / deployed).is_file():
                continue
            path = deploy_root / deployed
            if user_edited.get(path) == hashlib.sha256(path.read_bytes()).hexdigest():
                continue
            rest = deployed[len(_SKILLS) :]
            roots = _source_roots(virtual, rest.split("/", 1)[0])
            expected = next(
                (b for b in (_blob(origin, commit, r + rest) for r in roots) if b), None
            )
            if expected is None:
                # The package keeps a known layout at the commit but not this file (or its
                # whole skill): stale bytes a deploy left behind (Copilot commit_oracle:54,
                # :70). The layout is judged per package, never per skill.
                if any(_has(origin, commit, r.rstrip("/")) for r in roots):
                    CHECKED[0] += 1
                    problems.append(
                        f"{row.repo_url} {deployed}: deployed, but absent from the locked "
                        f"commit {commit[:12]}"
                    )
                continue  # a package in no known source layout: unverifiable here
            CHECKED[0] += 1
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != expected:
                problems.append(
                    f"{row.repo_url} {deployed}: deployed sha256:{actual[:12]} is not the "
                    f"locked commit {commit[:12]}'s sha256:{expected[:12]}"
                )
    return problems


def assert_deployed_bytes_are_the_locked_commits(
    world, user_edited: Mapping[Path, str] | None = None, **roots: Path
) -> None:
    problems = commit_mismatches(world, user_edited, **roots)
    assert not problems, "deployed bytes differ from apm.lock.yaml's commits:\n" + "\n".join(
        problems
    )


def _receipt_recorded_skills(
    world, roots: tuple[Path, Path], user_edited: Mapping[Path, str]
) -> list[str]:
    """Skill files a deployment receipt for *roots* records that still hold APM's
    bytes (not a user step's), under the deploy root."""
    receipts = Path(getattr(world, "apm_home", world.project)) / "deployment-receipts"
    wanted = {root.resolve() for root in roots}
    deploy_root = roots[1]
    found: set[str] = set()
    for receipt in sorted(receipts.glob("*.json")) if receipts.is_dir() else ():
        try:
            data = json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        root = data.get("root") if isinstance(data, dict) else None
        if not isinstance(root, str) or Path(root).resolve() not in wanted:
            continue
        for row in data.get("records") or ():
            value = row.get("value") if isinstance(row, dict) else None
            if not isinstance(value, str) or not value.startswith(_SKILLS):
                continue
            path = deploy_root / value
            if (
                path.is_file()
                and user_edited.get(path) != hashlib.sha256(path.read_bytes()).hexdigest()
            ):
                found.add(value)
    return sorted(found)


def _source_roots(virtual: str, skill: str) -> list[str]:
    """Where a deployed ``<skill>/...`` file is read at the commit: below each known
    layout, under a virtual package's locked path; a virtual path that is the skill
    folder itself (``skills/<skill>``) holds the skill's files directly."""
    if not virtual:
        return list(_LAYOUTS)
    roots = [f"{virtual}/{root}" for root in _LAYOUTS]
    if virtual.rsplit("/", 1)[-1] == skill:
        roots.append(virtual[: -len(skill)])
    return roots


def _has(origin: Path, commit: str, path: str) -> bool:
    done = subprocess.run(
        ("git", "--git-dir", str(origin), "cat-file", "-e", f"{commit}:{path}"),
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


def _blob(origin: Path, commit: str, path: str) -> str | None:
    done = subprocess.run(
        ("git", "--git-dir", str(origin), "show", f"{commit}:{path}"),
        capture_output=True,
        check=False,
    )
    return hashlib.sha256(done.stdout).hexdigest() if done.returncode == 0 else None
