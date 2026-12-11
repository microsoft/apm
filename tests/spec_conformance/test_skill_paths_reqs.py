"""The lock records each skill's folder and replay reads exactly that set.

req-lk-025. Proposed amendment 0.1.83 (issue #5990, PR #6007). The oracles
drive the lockfile reader and the skill discovery owner directly: the field
is omitted for the legacy set, a key not bound to its folder is invalid lock
state, and a recorded folder reached through a link is refused.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile, LockfileFormatError
from apm_cli.integration.skill_discovery import (
    SkillReplayError,
    discover_skills,
    replay_skills,
    skill_paths_to_record,
)
from tests.spec_conformance._helpers import assert_spec_contains

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise(
        "P-COMPAT-skill-paths-bind-name",
        "P-COMPAT-skill-paths-only-when-needed",
        "P-COMPAT-skill-paths-replay-real-folders",
    ),
]


def _skill(root: Path, rel: str) -> None:
    folder = root / rel
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {folder.name}\ndescription: d\n---\n", encoding="ascii"
    )


@pytest.mark.req("req-lk-025")
def test_spec_states_the_recorded_set_is_replayed() -> None:
    assert_spec_contains("**[req-lk-025]** A conforming **consumer** implementation that finds a")
    assert_spec_contains("the consumer MUST deploy exactly the recorded folders without searching")


@pytest.mark.req("req-lk-025")
def test_the_field_is_written_only_outside_the_legacy_lookup(tmp_path: Path) -> None:
    legacy, nested = tmp_path / "legacy", tmp_path / "nested"
    _skill(legacy, "skills/alpha")
    _skill(nested, "ark/type/skills/arktype")
    assert skill_paths_to_record(legacy, discover_skills(legacy)) == {}
    assert skill_paths_to_record(nested, discover_skills(nested)) == {
        "arktype": "ark/type/skills/arktype"
    }


@pytest.mark.req("req-lk-025")
def test_a_key_not_bound_to_its_folder_is_invalid_lock_state(tmp_path: Path) -> None:
    path = tmp_path / "apm.lock.yaml"
    path.write_text(
        "lockfile_version: '1'\ndependencies:\n- repo_url: owner/repo\n"
        f"  resolved_commit: {'a' * 40}\n  skill_paths:\n    alpha: skills/beta\n",
        encoding="ascii",
    )
    with pytest.raises(LockfileFormatError, match=r"owner/repo.*'alpha'.*'skills/beta'"):
        LockFile.read(path)


@pytest.mark.req("req-lk-025")
@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_recorded_folder_behind_a_link_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "pkg"
    root.mkdir()
    _skill(tmp_path / "elsewhere", "skills/alpha")
    (root / "ark").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(SkillReplayError, match=r"ark/skills/alpha"):
        replay_skills(root, {"alpha": "ark/skills/alpha"})
