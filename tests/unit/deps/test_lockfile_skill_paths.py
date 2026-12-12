"""The lock records each skill's subpath and replay reads exactly that set (#5990).

``skill_paths`` maps a deployed skill name to the package-relative folder that
holds its ``SKILL.md``. It is written only when the selected set differs from
the legacy two-place lookup, so every lock an earlier APM can install stays
byte-identical. The lock is untrusted input: a key must be the promoted name of
its value's last segment (K1), a value must be a plain relative path (K3), and
replay accepts a folder only when every segment is a real directory (K2).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile, LockfileFormatError
from apm_cli.deps.lockfile_fields import (
    ADDITIVE,
    DEPENDENCY,
    registered_fields,
    unknown_lockfile_fields,
)
from apm_cli.integration.skill_discovery import (
    SkillReplayError,
    check_recorded_skill_paths,
    package_skills,
    replay_skills,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise(
        "P-COMPAT-field-registry",
        "P-COMPAT-skill-paths-bind-name",
        "P-COMPAT-skill-paths-only-when-needed",
        "P-COMPAT-skill-paths-replay-real-folders",
    ),
]

_COMMIT = "a" * 40


def _lock_text(skill_paths: str) -> str:
    return (
        "lockfile_version: '1'\n"
        "dependencies:\n"
        "- repo_url: owner/repo\n"
        f"  resolved_commit: {_COMMIT}\n"
        "  package_type: skill_bundle\n"
        f"{skill_paths}"
    )


def test_absent_field_is_never_written() -> None:
    dep = LockedDependency(repo_url="owner/repo", resolved_commit=_COMMIT)
    assert "skill_paths" not in dep.to_dict()


def test_field_round_trips_sorted() -> None:
    dep = LockedDependency(
        repo_url="owner/repo",
        resolved_commit=_COMMIT,
        skill_paths={"regex": "ark/regex/skills/regex", "arktype": "ark/type/skills/arktype"},
    )
    emitted = dep.to_dict()["skill_paths"]
    assert list(emitted) == ["arktype", "regex"]
    assert LockedDependency.from_dict(dep.to_dict()).skill_paths == emitted


def test_field_is_registered_additive_so_audit_ci_knows_it(tmp_path: Path) -> None:
    assert registered_fields(DEPENDENCY)["skill_paths"] == ADDITIVE
    path = tmp_path / "apm.lock.yaml"
    path.write_text(_lock_text("  skill_paths:\n    arktype: ark/type/skills/arktype\n"))
    lock = LockFile.read(path)
    assert unknown_lockfile_fields(lock) == []
    assert lock.dependencies["owner/repo"].skill_paths == {"arktype": "ark/type/skills/arktype"}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("safe", "skills/other"),  # K1: name smuggled onto another skill's folder
        ("other", "skills/Other Skill"),  # K1: key is not the promoted name of the leaf
    ],
)
def test_a_key_must_be_the_promoted_name_of_its_folder(tmp_path: Path, key, value) -> None:
    path = tmp_path / "apm.lock.yaml"
    path.write_text(_lock_text(f"  skill_paths:\n    {key}: '{value}'\n"))
    with pytest.raises(LockfileFormatError, match=r"skill_paths") as raised:
        LockFile.read(path)
    assert "owner/repo" in str(raised.value)
    assert key in str(raised.value)


def test_a_normalized_leaf_binds_to_its_promoted_name() -> None:
    assert check_recorded_skill_paths({"other-skill": "skills/Other Skill"}) == {
        "other-skill": "skills/Other Skill"
    }


@pytest.mark.parametrize(
    "value",
    [
        "",
        "/abs/x",
        "../x",
        "skills/../x",
        "./skills/x",
        "skills/./x",
        "skills/x/",
        "skills//x",
        "skills\\x",
        "C:/skills/x",
        "skills/x:stream",
        "skills/\x00x",
        "skills/\nx",
        "skills/CON",
        "skills/nul.txt",
        "skills/caf\u00e9",
    ],
)
def test_a_value_outside_the_path_grammar_is_invalid_lock_state(value: str) -> None:
    leaf = value.rstrip("/").rsplit("/", 1)[-1] or "x"
    with pytest.raises(SkillReplayError):
        check_recorded_skill_paths({leaf: value})


@pytest.mark.parametrize("value", [["skills/x"], "skills/x", 3, None])
def test_a_mapping_of_strings_is_required(value) -> None:
    with pytest.raises(SkillReplayError):
        check_recorded_skill_paths(value)


def _skill(root: Path, rel: str) -> Path:
    folder = root / rel
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: x\ndescription: d\n---\n", encoding="ascii")
    return folder


def test_replay_returns_exactly_the_recorded_folders(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    _skill(root, "ark/type/skills/arktype")
    _skill(root, ".agents/skills/added-later")
    replayed = replay_skills(root, {"arktype": "ark/type/skills/arktype"})
    assert replayed.subpaths() == {"arktype": "ark/type/skills/arktype"}


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_replay_refuses_a_link_at_an_intermediate_segment(tmp_path: Path) -> None:
    """K2: a leaf-only check accepts ``ark -> elsewhere`` (mutant RED)."""
    root = tmp_path / "pkg"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere"
    _skill(elsewhere, "skills/alpha")
    (root / "ark").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(SkillReplayError, match=r"alpha"):
        replay_skills(root, {"alpha": "ark/skills/alpha"})


@pytest.mark.skipif(os.name == "nt", reason="':' is not a valid Windows file name character")
def test_replay_applies_the_lock_grammar_before_any_lstat(tmp_path: Path) -> None:
    """One validator: a value the lock reader refuses is refused by replay too (K3)."""
    root = tmp_path / "pkg"
    _skill(root, "skills/x:stream")
    with pytest.raises(SkillReplayError):
        replay_skills(root, {"x-stream": "skills/x:stream"})


class _Info:
    def __init__(self, locked=None) -> None:
        self.locked_skill_paths = locked


def test_a_lock_row_without_the_field_replays_the_legacy_set(tmp_path: Path) -> None:
    """K4: a package an earlier APM locked never gains skills from the wider walk."""
    root = tmp_path / "pkg"
    _skill(root, "skills/alpha")
    _skill(root, ".agents/skills/extra")
    assert package_skills(root, _Info(locked={})).subpaths() == {"alpha": "skills/alpha"}


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_the_legacy_replay_refuses_a_linked_skill_folder(tmp_path: Path) -> None:
    """The legacy branch checks links like replay does (mutant: skip the check -> RED)."""
    root = tmp_path / "pkg"
    (root / "skills").mkdir(parents=True)
    _skill(tmp_path / "outside", "x")
    (root / "skills" / "x").symlink_to(tmp_path / "outside" / "x", target_is_directory=True)
    with pytest.raises(SkillReplayError, match=r"skills/x"):
        package_skills(root, _Info(locked={}))


def test_a_recorded_set_is_replayed_not_rediscovered(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    _skill(root, "ark/type/skills/arktype")
    _skill(root, ".agents/skills/added-later")
    recorded = {"arktype": "ark/type/skills/arktype"}
    assert package_skills(root, _Info(locked=recorded)).subpaths() == recorded


@pytest.mark.parametrize(
    ("deployed", "subset", "problem"),
    [
        ([".claude/skills/arktype/SKILL.md", ".claude/skills/regex/SKILL.md"], [], None),
        # A projection or a shadowing project skill leaves a recorded skill undeployed.
        ([".claude/skills/arktype/SKILL.md"], [], None),
        ([".claude/skills/arktype/SKILL.md"], ["arktype"], None),
        # A skills folder inside a skill's own content is not a deployed skill.
        ([".claude/skills/arktype/examples/skills/python/SKILL.md"], [], None),
        ([".claude/skills/arktype/SKILL.md", ".claude/skills/smuggled/"], [], "smuggled not in"),
        ([".agents/skills/smuggled/SKILL.md"], [], "smuggled not in"),
    ],
)
def test_audit_ci_binds_recorded_skills_to_deployed_ones(deployed, subset, problem) -> None:
    """K5: the recorded set and the deployed skill folders agree."""
    from apm_cli.policy.ci_checks import _skill_paths_mismatch

    dep = LockedDependency(
        repo_url="owner/repo",
        resolved_commit=_COMMIT,
        deployed_files=deployed,
        skill_subset=subset,
        skill_paths={"arktype": "ark/type/skills/arktype", "regex": "ark/regex/skills/regex"},
    )
    found = _skill_paths_mismatch(dep)
    assert (found is None) if problem is None else (problem in found)


def test_a_locked_root_has_skills_without_a_walk(tmp_path: Path) -> None:
    """finds_skills answers a registered root from its record: a walk would find nothing here."""
    from apm_cli.integration.skill_discovery import finds_skills, lock_package_roots

    recorded, legacy, empty = tmp_path / "recorded", tmp_path / "legacy", tmp_path / "empty"
    for root in (recorded, empty):
        root.mkdir()
    _skill(legacy, "skills/alpha")
    try:
        lock_package_roots({recorded: {"x": "deep/x"}, legacy: {}, empty: {}}, strict=True)
        assert finds_skills(recorded) is True
        assert finds_skills(legacy) is True
        assert finds_skills(empty) is False
    finally:
        lock_package_roots({}, strict=True)
    assert finds_skills(recorded) is False


def test_replay_refuses_a_recorded_folder_without_skill_md(tmp_path: Path) -> None:
    (tmp_path / "ark" / "regex" / "skills" / "regex").mkdir(parents=True)
    with pytest.raises(SkillReplayError, match=r"has no SKILL\.md"):
        replay_skills(tmp_path, {"regex": "ark/regex/skills/regex"})
