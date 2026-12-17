"""Lifecycle oracle: deployed bytes are the locked commit's bytes (#6797, QL class guard).

For every git dependency row of ``apm.lock.yaml`` served by the world, each deployed
skill file must equal the same path at the row's ``resolved_commit`` in the served
repository. A mismatch names the dependency, the file and both hashes. Rows the world
does not serve, files without a package path, and local packages are skipped (they
carry no commit). A file whose bytes no longer match the lock's own
``deployed_file_hashes`` record is a user edit APM preserves by design, not APM's
deploy, so it is skipped too; a stale release APM itself deployed still matches its own
record and is caught. This ties the deployed tree to the commit the lock records, which no
other oracle does: the resolver can pick D while a stale copy of C is deployed.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from apm_cli.deps.lockfile import LockFile
from apm_cli.utils.content_hash import compute_file_hash

_SKILLS = ".agents/skills/"
# Files the oracle compared in this process: a cell asserts it ran (never skipped).
CHECKED = [0]


def commit_mismatches(world) -> list[str]:
    """Every deployed skill file whose bytes differ from its locked commit's."""
    lock = LockFile.read(world.project / "apm.lock.yaml")
    if lock is None:
        return []
    problems: list[str] = []
    for row in lock.get_package_dependencies():
        commit = row.resolved_commit
        try:
            origin = world.services.served_repository(row.repo_url)
        except (KeyError, AttributeError):
            continue
        if not commit:
            continue
        for deployed in row.deployed_files or ():
            if not deployed.startswith(_SKILLS) or not (world.project / deployed).is_file():
                continue
            recorded = (row.deployed_file_hashes or {}).get(deployed)
            if recorded and recorded != compute_file_hash(world.project / deployed):
                continue
            source = "skills/" + deployed[len(_SKILLS) :]
            expected = _blob(origin, commit, source)
            if expected is None:
                continue
            CHECKED[0] += 1
            actual = hashlib.sha256((world.project / deployed).read_bytes()).hexdigest()
            if actual != expected:
                problems.append(
                    f"{row.repo_url} {deployed}: deployed sha256:{actual[:12]} is not the "
                    f"locked commit {commit[:12]}'s sha256:{expected[:12]}"
                )
    return problems


def assert_deployed_bytes_are_the_locked_commits(world) -> None:
    problems = commit_mismatches(world)
    assert not problems, "deployed bytes differ from apm.lock.yaml's commits:\n" + "\n".join(
        problems
    )


def _blob(origin: Path, commit: str, path: str) -> str | None:
    done = subprocess.run(
        ("git", "--git-dir", str(origin), "show", f"{commit}:{path}"),
        capture_output=True,
        check=False,
    )
    return hashlib.sha256(done.stdout).hexdigest() if done.returncode == 0 else None
