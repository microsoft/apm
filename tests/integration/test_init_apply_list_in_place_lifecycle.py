"""apm list shows a skill a consented apply recorded in place as managed (#6550).

PROMISE: P-LAW-list.reflects_lifecycle_state -- every APM copy apm list shows has the
status its lock row gives, and an untracked copy is never claimed or changed.
PROMISE: P-LAW-ownership.consented_apply_records_offered_in_place -- a consented
apply records only what its preview offered, in place, and apm list shows a recorded
skill as its package's and an unrecorded one as not managed.
CELL: OP=list SRC=local PRIM=skill SCOPE=project LOCK=init-pin
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.artifact_snapshot import ArtifactSnapshotSet, assert_snapshot_set_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise(
        "P-LAW-list.reflects_lifecycle_state",
        "P-LAW-ownership.consented_apply_records_offered_in_place",
    ),
]

_REFERENCE = "./.claude/skills/review"


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name.title()} notes\n---\n# {name.title()}\n"


def test_apm_list_shows_a_skill_apply_recorded_in_place_as_managed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """After a consented apply, apm list shows the skill it recorded in place as its
    package's (managed in place; edits not tracked until an install records the files),
    and a skill no lock row records as not managed. Listing writes nothing."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("copilot",))
    consumer.manifest_path.unlink()  # a brownfield project: skills, no APM manifest yet
    root = consumer.root
    (root / ".claude" / "skills" / "review").mkdir(parents=True)
    (root / ".claude" / "skills" / "review" / "SKILL.md").write_text(
        _skill("review"), encoding="ascii"
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    env = isolated.subprocess_env()
    applied = runner.run(("init", "--discover", "--apply", "--yes"), cwd=root, env=env)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    (root / ".claude" / "skills" / "draft").mkdir()
    (root / ".claude" / "skills" / "draft" / "SKILL.md").write_text(
        _skill("draft"), encoding="ascii"
    )

    def artifacts() -> ArtifactSnapshotSet:
        return ArtifactSnapshotSet.capture({"project": root, "home": isolated.home})

    before = artifacts()
    listed = runner.run(("list", "-f", "json"), cwd=root, env=env)

    assert listed.returncode == 0, listed.stdout + listed.stderr
    assert_snapshot_set_unchanged(before, artifacts())
    items = {
        item["name"]: item
        for item in json.loads(listed.stdout)["items"]
        if item["kind"] == "skill" and item["scope"] == "project"
    }
    review, unrecorded = items["review"], items["draft"]
    assert review["source"]["layer"] == "apm-project", review
    assert review["source"]["package"] == _REFERENCE, review
    assert [location["status"] for location in review["locations"]] == ["edits not tracked"]
    assert unrecorded["source"]["layer"] == "unrecorded", unrecorded
    assert unrecorded["state"] == "found" and unrecorded["source"].get("package") is None
