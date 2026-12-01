"""The other scope's lock claims are read once per command and indexed (#5622 perf).

PROMISE: P-LAW-ownership.preserve_unowned -- cleanup never removes a file the
other scope sharing HOME still records, whether it is an exact file claim or
lies below a directory claim; an unreadable other lock keeps every file.
Cost: one lockfile read per command (not per package) and O(path depth) per
stale path (not O(claims)).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration import hook_shared_scope
from apm_cli.utils.console import EMITTED

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-ownership.preserve_unowned")]

_LOCK = """\
version: 1
dependencies:
  - repo_url: acme/shared
    host: github.com
    resolved_commit: abc123
    depth: 1
    deployed_files:
      - .claude/hooks/shared/scripts/run.sh
      - .claude/skills/shared/
"""


@pytest.fixture
def shared_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    apm_home = home / ".apm"
    apm_home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APM_HOME", str(apm_home))
    (apm_home / "apm.lock.yaml").write_text(_LOCK, encoding="utf-8")
    return home


_MANAGED = {
    ".claude/hooks/shared/scripts/run.sh",  # exact file claim: kept
    ".claude/skills/shared/SKILL.md",  # below a directory claim: kept
    ".claude/skills/shared-other/SKILL.md",  # a sibling, not below the claim: dropped
    ".claude/hooks/mine/scripts/run.sh",  # unclaimed: dropped
}


def test_claims_cover_exact_files_and_directory_descendants_only(shared_home: Path) -> None:
    left = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert left == {
        ".claude/skills/shared-other/SKILL.md",
        ".claude/hooks/mine/scripts/run.sh",
    }


def test_many_packages_read_the_other_lock_once(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Counted at the lockfile I/O seam; the claim index itself runs unpatched.
    reads = _counting_reads(monkeypatch)
    with invocation_scope():
        for _ in range(25):
            hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert len(reads) == 1, reads


def _counting_reads(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Count lockfile opens at the reader's I/O boundary (the non-blocking opener)."""
    from apm_cli.utils.path_security import open_regular_file

    reads: list[Path] = []

    def spy(path, *args, **kwargs):
        reads.append(Path(path))
        return open_regular_file(path, *args, **kwargs)

    monkeypatch.setattr("apm_cli.deps.lockfile_regular.open_regular_file", spy)
    return reads


def test_a_linked_apm_home_shares_one_cached_index(
    shared_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The memo is keyed by the resolved lock path: a link to APM_HOME never aliases."""
    link = tmp_path / "apm-home-link"
    link.symlink_to(shared_home / ".apm", target_is_directory=True)
    reads = _counting_reads(monkeypatch)
    with invocation_scope():
        first = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)
        monkeypatch.setenv("APM_HOME", str(link))
        second = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert first == second
    assert len(reads) == 1, reads


def test_a_lock_rewritten_mid_command_is_read_again(
    shared_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rewrite of the other scope's lock during the command invalidates the cached index."""
    reads = _counting_reads(monkeypatch)
    with invocation_scope():
        before = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)
        (shared_home / ".apm" / "apm.lock.yaml").write_text(
            _LOCK + "      - .claude/hooks/mine/scripts/run.sh\n", encoding="utf-8"
        )
        after = hook_shared_scope.drop_other_scope_files(_MANAGED, shared_home, user_scope=False)

    assert ".claude/hooks/mine/scripts/run.sh" in before
    assert ".claude/hooks/mine/scripts/run.sh" not in after
    assert len(reads) == 2, reads


def test_an_unreadable_other_lock_keeps_every_package_file(shared_home: Path) -> None:
    """Fail closed for every package of the run, not only the first (cached verdict)."""
    (shared_home / ".apm" / "apm.lock.yaml").write_text("version: [broken\n", encoding="utf-8")
    packages = [{f".claude/hooks/p{i}/scripts/run.sh", f".claude/skills/p{i}/"} for i in range(3)]

    with invocation_scope():
        left = [
            hook_shared_scope.drop_other_scope_files(files, shared_home, user_scope=False)
            for files in packages
        ]

    assert left == [set(), set(), set()]


def test_an_unreadable_other_lock_keeps_only_files_it_could_own_and_names_them_once(
    shared_home: Path,
) -> None:
    """Fail closed only where the other scope deploys (I7): a project-only root is cleaned,
    a shared root is kept and named in ONE line per command."""
    (shared_home / ".apm" / "apm.lock.yaml").write_text("version: [broken\n", encoding="utf-8")
    shared_file = ".claude/hooks/p/scripts/run.sh"  # user scope deploys below .claude/
    project_only = ".github/hooks/p.json"  # user-scope Copilot deploys below .copilot/

    emitted_from = len(EMITTED)
    with invocation_scope():
        for _ in range(3):
            left = hook_shared_scope.drop_other_scope_files(
                {shared_file, project_only}, shared_home, user_scope=False
            )

    assert left == {project_only}
    printed = " ".join("\n".join(EMITTED[emitted_from:]).split())
    assert printed.count("Kept 1 deployed file(s) the other install scope may still use") == 1
    assert shared_file in printed and "apm install -g" in printed
