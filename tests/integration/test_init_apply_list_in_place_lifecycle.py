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

from tests.utils.apm_launcher import apm_command, startup_env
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
    # Negative control (#6950 link fold): a plain folder pin keeps its in-place evidence.
    evidence = [location["evidence"] for location in review["locations"]]
    assert [e["content"] for e in evidence] == ["not-checked"], evidence
    assert not any("symlink" in (e.get("reason") or "") for e in evidence), evidence
    assert unrecorded["source"]["layer"] == "unrecorded", unrecorded
    assert unrecorded["state"] == "found" and unrecorded["source"].get("package") is None


def test_a_nested_skill_apply_recorded_in_place_is_listed_as_managed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot on #6950 (inventory:229): discovery offers a nested skill folder the
    native readers never emit; once applied, apm list still shows it as its package's."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("copilot",))
    consumer.manifest_path.unlink()
    root = consumer.root
    nested = root / ".claude" / "skills" / "team" / "review"
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text(_skill("review"), encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    env = isolated.subprocess_env()
    applied = runner.run(("init", "--discover", "--apply", "--yes"), cwd=root, env=env)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "./.claude/skills/team/review" in (root / "apm.yml").read_text(encoding="utf-8")

    listed = runner.run(("list", "-f", "json"), cwd=root, env=env)

    assert listed.returncode == 0, listed.stdout + listed.stderr
    items = [
        item
        for item in json.loads(listed.stdout)["items"]
        if item["kind"] == "skill" and item["name"] == "review"
    ]
    assert len(items) == 1, items
    assert items[0]["source"]["layer"] == "apm-project", items
    assert items[0]["source"]["package"] == "./.claude/skills/team/review", items
    assert [loc["status"] for loc in items[0]["locations"]] == ["edits not tracked"], items


def test_a_transitive_local_path_never_claims_the_projects_own_skill(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot on #6950 (apm_layers:907): a transitive row's local_path is relative to
    the package that declared it, so './.claude/skills/review' declared by
    ./packages/parent never makes the project's own .claude/skills/review its copy."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("copilot",))
    root = consumer.root
    parent = root / "packages" / "parent"
    (parent / ".claude" / "skills" / "review").mkdir(parents=True)
    (parent / ".claude" / "skills" / "review" / "SKILL.md").write_text(
        _skill("review"), encoding="ascii"
    )
    (parent / "apm.yml").write_text(
        "name: parent\nversion: 1.0.0\n"
        "dependencies:\n  apm:\n    - path: ./.claude/skills/review\n",
        encoding="ascii",
    )
    (root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/parent\n",
        encoding="ascii",
    )
    own = root / ".claude" / "skills" / "review"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text(_skill("review"), encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    env = isolated.subprocess_env()
    installed = runner.run(("install",), cwd=root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert "resolved_by" in (root / "apm.lock.yaml").read_text(encoding="utf-8")

    listed = runner.run(("list", "-f", "json"), cwd=root, env=env)

    assert listed.returncode == 0, listed.stdout + listed.stderr
    ours = [
        item
        for item in json.loads(listed.stdout)["items"]
        if item["kind"] == "skill" and any(loc["path"] == str(own) for loc in item["locations"])
    ]
    assert len(ours) == 1, ours
    assert ours[0]["source"]["layer"] == "unrecorded", ours
    assert ours[0]["source"].get("package") is None, ours


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged directory symlink")
def test_a_pin_behind_a_swapped_in_link_is_never_followed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot on #6950 (apm_layers:923, security): after apply, the pinned skill's parent
    folder is swapped for a link to a folder outside the project. apm list never follows
    it: the recorded location is reported unverifiable, never a verified external copy."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("copilot",))
    consumer.manifest_path.unlink()
    root = consumer.root
    team = root / ".claude" / "skills" / "team"
    (team / "review").mkdir(parents=True)
    (team / "review" / "SKILL.md").write_text(_skill("review"), encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    env = isolated.subprocess_env()
    applied = runner.run(("init", "--discover", "--apply", "--yes"), cwd=root, env=env)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    outside = isolated.work_root / "outside" / "team"
    (outside / "review").mkdir(parents=True)
    (outside / "review" / "SKILL.md").write_text(_skill("review"), encoding="ascii")
    (team / "review" / "SKILL.md").unlink()
    (team / "review").rmdir()
    team.rmdir()
    team.symlink_to(outside, target_is_directory=True)

    listed = runner.run(("list", "-f", "json"), cwd=root, env=env)

    assert listed.returncode == 0, listed.stdout + listed.stderr
    review = [
        location
        for item in json.loads(listed.stdout)["items"]
        if item["kind"] == "skill" and item["name"] == "review"
        for location in item["locations"]
    ]
    assert review, listed.stdout
    assert {location["evidence"]["content"] for location in review} == {"unverifiable"}, review
    assert all("symlink" in (location["evidence"].get("reason") or "") for location in review)


_OPEN_PROBE = """
import atexit, os, sys
opened = set()
def hook(event, args):
    if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
        opened.add(os.path.realpath(os.fsdecode(args[0])))
sys.addaudithook(hook)
@atexit.register
def report_opens():
    os.write(2, ("\\nOPENS=" + repr(sorted(opened)) + "\\n").encode())
"""


@pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged directory symlink")
@pytest.mark.parametrize("linked", [True, False], ids=["linked-parent", "plain-control"])
def test_a_pin_behind_a_linked_parent_is_never_compared_with_a_same_name_copy(
    tmp_path: Path, linked: bool
) -> None:
    """Copilot on #6950 (inventory:250, security): with another ``review`` copy present,
    a pin whose parent folder became a link to a folder outside the project is never
    walked or hashed: apm list opens no file outside the project (counted at the open()
    boundary) and reports the pin unverifiable. [plain-control]: a plain pinned copy is
    still compared (its SKILL.md is read)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("copilot",))
    consumer.manifest_path.unlink()
    root = consumer.root
    team = root / ".claude" / "skills" / "team"
    (team / "review").mkdir(parents=True)
    (team / "review" / "SKILL.md").write_text(_skill("review"), encoding="ascii")
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner(apm_command(instrumented=True))
    applied = runner.run(("init", "--discover", "--apply", "--yes"), cwd=root, env=env)
    assert applied.returncode == 0, applied.stdout + applied.stderr
    # A same-name copy claude reads, same size, so a comparison reaches the hashes.
    (root / ".claude" / "skills" / "review").mkdir(parents=True)
    (root / ".claude" / "skills" / "review" / "SKILL.md").write_text(
        _skill("review"), encoding="ascii"
    )
    outside = isolated.work_root / "outside" / "team"
    if linked:
        (outside / "review").mkdir(parents=True)
        (outside / "review" / "SKILL.md").write_text(_skill("review"), encoding="ascii")
        (team / "review" / "SKILL.md").unlink()
        (team / "review").rmdir()
        team.rmdir()
        team.symlink_to(outside, target_is_directory=True)
    probed = startup_env(env, _OPEN_PROBE, tmp_path / "probe")

    listed = runner.run(("list", "-f", "json"), cwd=root, env=probed)

    assert listed.returncode == 0, listed.stdout + listed.stderr
    reports = [ln for ln in listed.stderr.splitlines() if ln.startswith("OPENS=")]
    assert len(reports) == 1, listed.stderr
    opened = reports[0].removeprefix("OPENS=")
    pinned = [
        location
        for item in json.loads(listed.stdout)["items"]
        if item["kind"] == "skill" and item["name"] == "review"
        for location in item["locations"]
        if location["path"].endswith(os.path.join("team", "review"))
    ]
    assert len(pinned) == 1, listed.stdout
    if linked:
        assert os.path.realpath(outside) not in opened, opened
        assert pinned[0]["evidence"]["content"] == "unverifiable", pinned
        assert "symlink" in (pinned[0]["evidence"].get("reason") or ""), pinned
    else:
        assert os.path.realpath(team / "review" / "SKILL.md") in opened, opened
        assert pinned[0]["evidence"]["content"] == "not-checked", pinned
