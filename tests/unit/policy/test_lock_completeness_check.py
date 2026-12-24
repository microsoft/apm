"""``audit --ci`` refuses a lockfile missing a row ``apm install`` writes (#7381)."""

from __future__ import annotations

import re
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from apm_cli.core.deployment_ledger import DeploymentLedgerCodec
from apm_cli.core.remediation import (
    FROZEN_LOCKFILE_STILL_REPORTED,
    FROZEN_LOCKFILE_WITHHELD,
    bind_remedy_scope,
)
from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.policy.lock_completeness_check import CHECK_NAME, check_lock_records_deployments

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I3")]

_HASH = "sha256:" + "a" * 64
_FOLDER = ".agents/skills/a"
_SKILL = f"{_FOLDER}/SKILL.md"
_NESTED = ".agents/skills/bundle/inner/SKILL.md"


def _lock(rows: list[str], hashed: list[str]) -> LockFile:
    lock = LockFile(lockfile_version="1", generated_at="2025-01-01T00:00:00+00:00")
    lock.add_dependency(
        LockedDependency(
            repo_url="https://github.com/o/r",
            resolved_commit="a" * 40,
            deployed_files=rows,
            deployed_file_hashes=dict.fromkeys(hashed, _HASH),
        )
    )
    return lock


@pytest.mark.parametrize(
    ("rows", "hashed", "implied"),
    [
        ([_FOLDER, _SKILL], [_SKILL], {_FOLDER, _SKILL}),
        ([_SKILL], [_SKILL], {_FOLDER, _SKILL}),
        ([_FOLDER], [_SKILL], {_FOLDER, _SKILL}),
        ([".agents/skills/bundle", _NESTED], [_NESTED], {_NESTED}),
        ([".agents/skills/bundle/", _NESTED], [_NESTED], {_NESTED}),
        ([_NESTED], [_NESTED], {_NESTED, ".agents/skills/bundle/inner"}),
        (
            [".claude/commands/SKILL.md"],
            [".claude/commands/SKILL.md"],
            {".claude/commands/SKILL.md"},
        ),
        ([".claude/agents/SKILL.md"], [".claude/agents/SKILL.md"], {".claude/agents/SKILL.md"}),
        (
            ["cowork://skills/a/SKILL.md"],
            ["cowork://skills/a/SKILL.md"],
            {"cowork://skills/a/SKILL.md", "cowork://skills/a"},
        ),
    ],
    ids=[
        "complete",
        "folder-row-missing",
        "file-row-missing",
        "nested-in-recorded-bundle",
        "nested-in-bundle-row-with-slash",
        "nested-in-unrecorded-bundle",
        "command-named-skill",
        "agent-named-skill",
        "cowork-skill-folder-row-missing",
    ],
)
def test_the_rows_a_lock_implies_are_its_hashes_and_their_skill_folders(
    rows: list[str], hashed: list[str], implied: set[str]
) -> None:
    lock = _lock(rows, hashed)

    assert DeploymentLedgerCodec.implied_deployed_rows(lock) == frozenset(implied)


def test_a_complete_lock_passes(tmp_path: Path) -> None:
    result = check_lock_records_deployments(_lock([_FOLDER, _SKILL], [_SKILL]), tmp_path)

    assert (result.name, result.passed, result.details) == (CHECK_NAME, True, [])


@pytest.mark.parametrize(
    "path",
    [
        f"{folder}/SKILL.md"
        for folder in (
            ".agents/rules",
            ".claude/agents",
            ".claude/commands",
            ".claude/rules",
            ".cursor/agents",
            ".cursor/commands",
            ".gemini/agents",
            ".grok/agents",
            ".grok/commands",
            ".grok/rules",
            ".kiro/agents",
            ".kiro/prompts",
            ".kiro/steering",
            ".opencode/agents",
            ".opencode/commands",
            ".pi/prompts",
            ".windsurf/rules",
            ".windsurf/workflows",
            ".claude/hooks/pk/ref",
            ".claude/hooks/pk/skills/y",
            ".codex/hooks/pk/skills/y",
            ".cursor/hooks/pk/skills/y",
            ".gemini/hooks/pk/skills/y",
            ".github/hooks/scripts/pk/ref",
            ".github/hooks/scripts/pk/skills/y",
            ".kiro/hooks/pk/skills/y",
        )
    ],
)
def test_a_primitive_named_skill_outside_a_skills_root_implies_no_folder(
    tmp_path: Path, path: str
) -> None:
    """A dependency's ``SKILL.prompt.md`` deploys as ``<commands>/SKILL.md``, and a hook
    asset keeps its ``skills/y/SKILL.md`` path; install records only that file and audit
    passes it, as v1.0.0 does."""
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text("command\n", encoding="ascii")

    result = check_lock_records_deployments(_lock([path], [path]), tmp_path)

    assert (result.passed, result.details) == (True, [])


@pytest.mark.parametrize(
    ("rows", "missing"),
    [([_SKILL], _FOLDER), ([_FOLDER], _SKILL)],
    ids=["folder-row", "file-row"],
)
def test_a_lock_missing_a_row_fails_with_the_frozen_remedy(
    tmp_path: Path, rows: list[str], missing: str
) -> None:
    (tmp_path / _SKILL).parent.mkdir(parents=True)
    (tmp_path / _SKILL).write_text("skill\n", encoding="ascii")

    result = check_lock_records_deployments(_lock(rows, [_SKILL]), tmp_path)

    assert (result.name, result.passed) == (CHECK_NAME, False)
    assert result.details == [
        f"{missing} is deployed by apm install but not recorded in apm.lock.yaml"
    ]
    assert result.next_step == (
        f"{FROZEN_LOCKFILE_WITHHELD.sentence()} {FROZEN_LOCKFILE_STILL_REPORTED}"
    )
    assert "apm install --no-frozen" in result.next_step


def test_the_user_installation_remedy_names_only_g_installs(tmp_path: Path) -> None:
    """``apm audit --ci`` run in ~/.apm binds user scope: every install its remedy names
    carries -g."""
    (tmp_path / _SKILL).parent.mkdir(parents=True)
    (tmp_path / _SKILL).write_text("skill\n", encoding="ascii")
    seen: dict[str, str] = {}

    @click.command()
    def run() -> None:
        bind_remedy_scope(user_scope=True)
        seen["next"] = str(
            check_lock_records_deployments(_lock([_SKILL], [_SKILL]), tmp_path).next_step
        )

    assert CliRunner().invoke(run, []).exit_code == 0
    installs = re.findall(r"'(apm install[^']*)'", seen["next"])
    assert installs and all(c.split()[2:3] == ["-g"] for c in installs), seen["next"]


@pytest.mark.parametrize(
    "folder",
    [
        ".claude/skills/a",
        "agent-data/workflows/a",
        ".github/skills/a",
        ".cursor/skills/a",
        ".codex/skills/a",
        ".opencode/skills/a",
    ],
)
def test_a_missing_folder_row_is_reported_under_every_skill_root(
    tmp_path: Path, folder: str
) -> None:
    """Converged, per-client and ``--legacy-skill-paths`` roots: ``--frozen`` refuses each."""
    skill = f"{folder}/SKILL.md"
    (tmp_path / skill).parent.mkdir(parents=True)
    (tmp_path / skill).write_text("skill\n", encoding="ascii")

    result = check_lock_records_deployments(_lock([skill], [skill]), tmp_path)

    assert result.details == [
        f"{folder} is deployed by apm install but not recorded in apm.lock.yaml"
    ]


@pytest.mark.parametrize(
    "own", ["notes.md", "sub/notes.md"], ids=["file-beside-skill", "file-in-subfolder"]
)
def test_a_missing_folder_row_is_not_reported_when_the_folder_holds_your_own_file(
    tmp_path: Path, own: str
) -> None:
    for rel in (_SKILL, f"{_FOLDER}/{own}"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="ascii")

    result = check_lock_records_deployments(_lock([_SKILL], [_SKILL]), tmp_path)

    assert (result.passed, result.details) == (True, [])


def test_a_local_bundle_lock_records_files_only_and_implies_no_folder(tmp_path: Path) -> None:
    """A local bundle install (and ``apm unpack``) records each file of a skill, never
    its folder, since v0.30.0; only a dependency's hashed ``SKILL.md`` implies one."""
    lock = LockFile(lockfile_version="1", generated_at="2025-01-01T00:00:00+00:00")
    lock.local_deployed_files = [_SKILL]
    lock.local_deployed_file_hashes = {_SKILL: _HASH}
    (tmp_path / _SKILL).parent.mkdir(parents=True)
    (tmp_path / _SKILL).write_text("skill\n", encoding="ascii")

    result = check_lock_records_deployments(lock, tmp_path)

    assert DeploymentLedgerCodec.implied_deployed_rows(lock) == frozenset({_SKILL})
    assert (result.passed, result.details) == (True, [])


_OWN = ".github/instructions/own.instructions.md"


@pytest.mark.parametrize(
    ("local", "dep_rows", "dep_hashed", "reported"),
    [
        ({_SKILL}, None, [], []),
        ({_OWN}, None, [], []),
        (set(), [_FOLDER], [_SKILL], [_SKILL]),
        (set(), [_SKILL], [_SKILL], [_FOLDER]),
        ({_OWN}, [], [_OWN], [_OWN]),
    ],
    ids=[
        "local-bundle-file-row-missing",
        "own-apm-file-row-missing",
        "dependency-file-row-missing",
        "dependency-skill-folder-row-missing",
        "hashed-by-a-dependency-and-the-project",
    ],
)
def test_only_a_row_a_dependency_hashes_is_judged(
    tmp_path: Path,
    local: set[str],
    dep_rows: list[str] | None,
    dep_hashed: list[str],
    reported: list[str],
) -> None:
    """Own ``.apm`` and local bundle rows share ``local_deployed_files``; neither is
    judged, as on v1.0.0, where ``--frozen`` accepts a bundle lock missing a row (#7684).
    A dependency's missing row (#7381) is reported, also when the project hashes it."""
    if dep_rows is None:
        lock = LockFile(lockfile_version="1", generated_at="2025-01-01T00:00:00+00:00")
    else:
        lock = _lock(dep_rows, dep_hashed)
    lock.local_deployed_file_hashes = dict.fromkeys(local, _HASH)
    for rel in (*local, *dep_hashed):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x\n", encoding="ascii")

    result = check_lock_records_deployments(lock, tmp_path)

    assert result.details == [
        f"{path} is deployed by apm install but not recorded in apm.lock.yaml" for path in reported
    ]
    assert result.passed is (not reported)


@pytest.mark.parametrize(
    ("extra", "passed"),
    [("empty/", True), ("__pycache__/x.pyc", False)],
    ids=["empty-folder-is-yours", "pycache-is-not"],
)
def test_a_missing_folder_row_follows_installs_own_skill_comparison(
    tmp_path: Path, extra: str, passed: bool
) -> None:
    """Install keeps a skill folder as yours when ``filecmp.dircmp`` sees an extra
    entry (an empty folder counts, ``__pycache__`` does not); audit decides the same."""
    (tmp_path / _SKILL).parent.mkdir(parents=True)
    (tmp_path / _SKILL).write_text("skill\n", encoding="ascii")
    if extra.endswith("/"):
        (tmp_path / _FOLDER / extra).mkdir()
    else:
        (tmp_path / _FOLDER / extra).parent.mkdir()
        (tmp_path / _FOLDER / extra).write_bytes(b"x")

    result = check_lock_records_deployments(_lock([_SKILL], [_SKILL]), tmp_path)

    assert result.passed is passed, result.details


@pytest.mark.parametrize("escape", ["../outside", "ABSOLUTE"], ids=["parent", "absolute"])
def test_a_hash_key_outside_the_project_is_never_walked_and_its_file_row_is_checked(
    tmp_path: Path, escape: str
) -> None:
    """A tampered key outside every skill root implies no folder; its hashed file row is
    still required, and an absolute key returns a result, not a traceback."""
    root = tmp_path / "project"
    outside = tmp_path / "outside"
    (outside / "own.md").parent.mkdir(parents=True)
    (outside / "own.md").write_text("x\n", encoding="ascii")
    root.mkdir()
    skill = f"{outside.as_posix() if escape == 'ABSOLUTE' else escape}/SKILL.md"

    recorded = check_lock_records_deployments(_lock([skill], [skill]), root)
    unrecorded = check_lock_records_deployments(_lock([], [skill]), root)

    assert (recorded.passed, recorded.details) == (True, [])
    assert unrecorded.details == [
        f"{skill} is deployed by apm install but not recorded in apm.lock.yaml"
    ]


def test_a_skill_root_key_climbing_out_is_reported_never_walked(tmp_path: Path) -> None:
    """A ``..`` key under a skill root still implies its folder, which is not walked."""
    root = tmp_path / "project"
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "own.md").write_text("x\n", encoding="ascii")
    root.mkdir()
    folder = ".claude/skills/../../../outside"
    skill = f"{folder}/SKILL.md"

    result = check_lock_records_deployments(_lock([skill], [skill]), root)

    assert result.details == [
        f"{folder} is deployed by apm install but not recorded in apm.lock.yaml"
    ]


def test_a_recorded_folder_row_with_a_trailing_slash_counts_as_the_folder(
    tmp_path: Path,
) -> None:
    """A legacy ``deployed_skills`` migration writes ``X/``; v1.0.0's audit passes it."""
    (tmp_path / _SKILL).parent.mkdir(parents=True)
    (tmp_path / _SKILL).write_text("skill\n", encoding="ascii")

    result = check_lock_records_deployments(_lock([f"{_FOLDER}/", _SKILL], [_SKILL]), tmp_path)

    assert (result.passed, result.details) == (True, [])


def test_a_nested_skill_inside_a_bundle_row_with_a_trailing_slash_is_held(
    tmp_path: Path,
) -> None:
    """``X/`` holds a nested ``X/inner/SKILL.md`` exactly as ``X`` does."""
    (tmp_path / _NESTED).parent.mkdir(parents=True)
    (tmp_path / _NESTED).write_text("skill\n", encoding="ascii")

    result = check_lock_records_deployments(
        _lock([".agents/skills/bundle/", _NESTED], [_NESTED]), tmp_path
    )

    assert (result.passed, result.details) == (True, [])


def test_a_symlinked_skill_folder_is_reported_never_walked(tmp_path: Path) -> None:
    """A skill root that is a link is not followed to decide it is yours."""
    real = tmp_path / ".agents/skills/real"
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text("skill\n", encoding="ascii")
    (real / "own.md").write_text("x\n", encoding="ascii")
    (tmp_path / _FOLDER).symlink_to(real, target_is_directory=True)

    result = check_lock_records_deployments(_lock([_SKILL], [_SKILL]), tmp_path)

    assert result.details == [
        f"{_FOLDER} is deployed by apm install but not recorded in apm.lock.yaml"
    ]


@pytest.mark.parametrize(
    ("rows", "shown"), [([_FOLDER, _SKILL], False), ([_SKILL], True)], ids=["passes", "fails"]
)
def test_audit_shows_the_check_only_when_it_fails(
    tmp_path: Path, rows: list[str], shown: bool
) -> None:
    """A passing audit keeps v1.0.0's table: the row appears only on a failure."""
    from apm_cli.policy.ci_checks import run_baseline_checks
    from apm_cli.utils.content_hash import compute_file_hash

    (tmp_path / "apm.yml").write_text(
        "name: p\nversion: '1.0.0'\ndependencies:\n  apm:\n    - o/r#v1.0.0\n", encoding="ascii"
    )
    (tmp_path / _SKILL).parent.mkdir(parents=True)
    (tmp_path / _SKILL).write_text("skill\n", encoding="ascii")
    lock = LockFile(lockfile_version="1", generated_at="2025-01-01T00:00:00+00:00")
    lock.add_dependency(
        LockedDependency(
            repo_url="o/r",
            resolved_ref="v1.0.0",
            resolved_commit="a" * 40,
            deployed_files=rows,
            deployed_file_hashes={_SKILL: compute_file_hash(tmp_path / _SKILL)},
        )
    )
    lock.write(tmp_path / "apm.lock.yaml")

    names = [c.name for c in run_baseline_checks(tmp_path, fail_fast=False).checks]

    assert (CHECK_NAME in names) is shown, names
