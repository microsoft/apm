"""Lifecycle oracle: deployed bytes are the locked commit's bytes (#6797, QL class guard).

For every git dependency row of ``apm.lock.yaml`` served by the world, each deployed
skill file must equal the same path at the row's ``resolved_commit`` in the served
repository. A mismatch names the dependency, the file and both hashes. Rows the world
does not serve, files without a package path, and local packages are skipped (they
carry no commit). Each file is read from the commit in every known source layout
(``skills/``, ``.apm/skills/``); a file the commit lacks while its skill exists there
is a stale deploy and is reported. A path a scenario's user step edited (``Scenario.user_bytes``, the
engine's own record of user input) is skipped only while it holds exactly the user's
bytes, which APM preserves by design; no other evidence narrows the check, so an APM
mis-deploy is caught whether or not the lock records its hash. This ties the deployed tree to the commit the lock records, which no
other oracle does: the resolver can pick D while a stale copy of C is deployed.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

from apm_cli.deps.lockfile import LockFile

# A harness's skill root at the deploy root (.agents/skills, .claude/skills, ...):
# every harness deploys a skill at <root>/skills/<name>/ (#6936 Copilot _kit.py:859).
_SKILL_ROOT = re.compile(r"\A\.[^/]+/skills/")
# Source layouts a deployed skill is read from: the standard root, then the .apm one.
_LAYOUTS = ("skills/", ".apm/skills/")
# Files the oracle compared in this process: a cell asserts it ran (never skipped).
CHECKED = [0]


def _scope_roots(world, scope: str) -> tuple[Path, Path]:
    """(the lock file, the folder deployed paths are relative to) of *scope* (#6928):
    a user-scope install locks under the APM home and deploys under the home."""
    if scope == "user":
        return world.apm_home / "apm.lock.yaml", world.home
    return world.project / "apm.lock.yaml", world.project


def commit_mismatches(
    world, user_edited: Mapping[Path, str] | None = None, *, scope: str = "project"
) -> list[str]:
    """Every deployed skill file whose bytes differ from its locked commit's. A path in
    *user_edited* (absolute path -> sha256 of the bytes a user step wrote) is skipped
    only while it still holds those bytes."""
    return _compare(world, user_edited, scope)[0]


def _compare(world, user_edited, scope: str) -> tuple[list[str], int, int]:
    """(problems, files judged (compared, or holding a user step's bytes), deployed skill
    files the lock records on disk)."""
    user_edited = user_edited or {}
    lock_path, root = _scope_roots(world, scope)
    lock = LockFile.read(lock_path)
    if lock is None:
        return [], 0, 0
    problems: list[str] = []
    compared = deployed_count = 0
    for row in lock.get_package_dependencies():
        commit = row.resolved_commit
        try:
            origin = world.services.served_repository(row.repo_url)
        except (KeyError, AttributeError):
            continue
        if not commit:
            continue
        for deployed in row.deployed_files or ():
            found = _SKILL_ROOT.match(deployed)
            if found is None or not (root / deployed).is_file():
                continue
            deployed_count += 1
            path = root / deployed
            if user_edited.get(path) == hashlib.sha256(path.read_bytes()).hexdigest():
                compared += 1  # judged: it holds exactly the bytes the user step wrote
                continue
            rest = deployed[found.end() :]
            expected = next(
                (b for b in (_blob(origin, commit, root + rest) for root in _LAYOUTS) if b),
                None,
            )
            if expected is None:
                skill = rest.split("/", 1)[0]
                if any(_has(origin, commit, root + skill) for root in _LAYOUTS):
                    # The skill exists at the commit but this file does not: stale bytes
                    # a deploy left behind (Copilot commit_oracle:54).
                    CHECKED[0] += 1
                    compared += 1
                    problems.append(
                        f"{row.repo_url} {deployed}: deployed, but absent from the locked "
                        f"commit {commit[:12]}"
                    )
                continue  # a skill in no known source layout: unverifiable here
            CHECKED[0] += 1
            compared += 1
            actual = hashlib.sha256(path.read_bytes()).hexdigest()
            if actual != expected:
                problems.append(
                    f"{row.repo_url} {deployed}: deployed sha256:{actual[:12]} is not the "
                    f"locked commit {commit[:12]}'s sha256:{expected[:12]}"
                )
    return problems, compared, deployed_count


def assert_deployed_bytes_are_the_locked_commits(
    world, user_edited: Mapping[Path, str] | None = None, *, scope: str = "project"
) -> None:
    problems, compared, deployed = _compare(world, user_edited, scope)
    assert not problems, "deployed bytes differ from apm.lock.yaml's commits:\n" + "\n".join(
        problems
    )
    # Never a silent pass (#6928): deployed skills the world serves were compared.
    served = sum(1 for _ in _served_rows(world, scope))
    assert not (served and deployed) or compared, (
        f"the commit oracle compared no file of {deployed} deployed in {scope} scope"
    )


def _served_rows(world, scope: str):
    """The lock's git rows whose repository the world serves, with a commit."""
    lock = LockFile.read(_scope_roots(world, scope)[0])
    for row in lock.get_package_dependencies() if lock is not None else ():
        try:
            world.services.served_repository(row.repo_url)
        except (KeyError, AttributeError):
            continue
        if row.resolved_commit:
            yield row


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
