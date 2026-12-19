"""apm pack --archive replaces the directory bundle an earlier pack wrote (#6555).

PROMISE: P-LAW-ownership.preserve_unowned -- `--archive` produces "a `.zip`
archive instead of a directory" (docs/src/content/docs/reference/cli/pack.md),
so switching one --output directory from a directory bundle to an archive
leaves the archive and no stale directory of that package and version, while
a file pack did not write there survives byte for byte.

CELL: OP=pack FORMAT=agent-plugin|claude MODE=directory->archive
OUTPUT=shared-with-a-user-file. The Claude plugin path already retired its
directory before #6556 and is the negative control.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle import driver
from tests.utils.artifact_snapshot import ArtifactSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]

_NAME = "agent-pack-1.2.3"
_USER_FILE = "notes.txt"
_USER_BYTES = b"written by the release job, not by apm pack\n"


def _package(project: Path) -> None:
    (project / "apm.yml").write_text(
        "name: agent-pack\nversion: 1.2.3\ndescription: Agent pack.\n"
        "license: MIT\ndependencies: {}\n",
        encoding="utf-8",
    )
    skill = project / ".apm/skills/review/SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text("---\nname: review\ndescription: Review.\n---\nReview.\n", encoding="utf-8")


def _pack(world, *flags: str) -> None:
    result = driver.run(world, ["apm", "pack", *flags, "--output", "./build"])
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "format_flags",
    [("--format", "agent-plugin"), ("--format", "claude")],
    ids=["agent-plugin", "claude-plugin-control"],
)
def test_an_archive_pack_replaces_the_directory_bundle_and_keeps_a_user_file(
    lifecycle_world, format_flags: tuple[str, ...]
) -> None:
    project = lifecycle_world.project
    _package(project)
    build = project / "build"

    _pack(lifecycle_world, *format_flags)
    assert (build / _NAME).is_dir()
    (build / _USER_FILE).write_bytes(_USER_BYTES)
    before = ArtifactSnapshot.capture(build)

    _pack(lifecycle_world, *format_flags, "--archive")

    after = ArtifactSnapshot.capture(build)
    top = {path for path in after.paths if "/" not in path}
    # Decisive: the archive replaced the directory; the user's file is untouched.
    assert top == {f"{_NAME}.zip", _USER_FILE}
    assert (build / _USER_FILE).read_bytes() == _USER_BYTES
    assert not (build / _NAME).exists()
    # Nothing else in --output changed: only the bundle went and the archive came.
    changed = before.paths ^ after.paths
    assert all(path == f"{_NAME}.zip" or path.startswith(_NAME) for path in changed), changed


@pytest.mark.parametrize(
    ("in_place", "native_sources"),
    [(False, False), (True, False), (True, True)],
    ids=["separate", "in-place", "native-in-place"],
)
def test_directory_pack_preserves_source_and_unrelated_files(
    lifecycle_world, in_place: bool, native_sources: bool
) -> None:
    project = lifecycle_world.project
    _package(project)
    if native_sources:
        (project / ".apm/skills").rename(project / "skills")
        (project / ".apm").rmdir()
    output = project if in_place else project / "build"
    output.mkdir(exist_ok=True)
    (output / _USER_FILE).write_bytes(_USER_BYTES)
    manifest = (project / "apm.yml").read_bytes()
    locked = driver.run(lifecycle_world, ["apm", "lock"])
    assert locked.returncode == 0, locked.stdout + locked.stderr
    args = ["apm", "pack", "--format", "directory", "--output", str(output)]
    before = ArtifactSnapshot.capture(project)
    preview = driver.run(lifecycle_world, [*args, "--dry-run"])
    assert preview.returncode == 0, preview.stdout + preview.stderr
    assert ArtifactSnapshot.capture(project) == before

    result = driver.run(lifecycle_world, args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (output / "plugin.json").is_file()
    assert (output / "skills/review/SKILL.md").is_file()
    assert not (output / _NAME).exists()
    assert (output / _USER_FILE).read_bytes() == _USER_BYTES
    assert (project / "apm.yml").read_bytes() == manifest
    skill = project / ("skills" if native_sources else ".apm/skills") / "review/SKILL.md"
    skill.write_text("---\nname: review\ndescription: Review.\n---\nUpdated.\n", encoding="utf-8")
    repeated = driver.run(lifecycle_world, args)
    assert repeated.returncode == 0, repeated.stdout + repeated.stderr
    assert (output / "skills/review/SKILL.md").read_bytes() == skill.read_bytes()
    assert (output / _USER_FILE).read_bytes() == _USER_BYTES
    consumer = project.parent / "consumer"
    consumer.mkdir()
    (consumer / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies: {}\n",
        encoding="utf-8",
    )
    installed = driver.run(
        SimpleNamespace(project=consumer, env=lifecycle_world.env),
        ["apm", "install", str(output)],
    )
    # Shared directories contain extra files: existing integrity admission stays strict.
    assert installed.returncode == 1, installed.stdout + installed.stderr
    assert not (consumer / ".claude/skills").exists()


@pytest.mark.parametrize("force", [False, True])
def test_directory_pack_collision_leaves_project_unchanged(lifecycle_world, force: bool) -> None:
    project = lifecycle_world.project
    _package(project)
    output = project / "build"
    output.mkdir()
    (output / "plugin.json").write_text("unrelated content\n", encoding="utf-8")
    before = ArtifactSnapshot.capture(project)
    args = ["apm", "pack", "--format", "directory", "--output", str(output)]
    result = driver.run(lifecycle_world, [*args, *(["--force"] if force else [])])
    assert result.returncode == 1, result.stdout + result.stderr
    assert ArtifactSnapshot.capture(project) == before


@pytest.mark.parametrize("hooks", [False, True], ids=["plain", "hooks"])
def test_directory_claude_target_has_one_manifest_publisher(lifecycle_world, hooks: bool) -> None:
    import hashlib
    import json

    from apm_cli.utils.yaml_io import load_yaml

    project = lifecycle_world.project
    _package(project)
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text() + "targets: [claude]\n", encoding="utf-8")
    if hooks:
        hook = project / ".apm/hooks/hooks.json"
        hook.parent.mkdir(parents=True)
        hook.write_text(json.dumps({"preCommit": ["echo local"]}), encoding="utf-8")
    else:
        authored = project / ".claude-plugin/plugin.json"
        authored.parent.mkdir()
        authored.write_text('{"name": "authored"}\n', encoding="utf-8")
    result = driver.run(
        lifecycle_world, ["apm", "pack", "--format", "directory", "--output", ".", "--force"]
    )
    assert result.returncode == 0, result.stdout + result.stderr
    if not hooks:
        assert authored.read_text() == '{"name": "authored"}\n'
    recorded = load_yaml(project / "apm.lock.yaml")["pack"]["bundle_files"]
    for relative, digest in recorded.items():
        assert hashlib.sha256((project / relative).read_bytes()).hexdigest() == digest


def test_directory_pack_keeps_installed_local_state(lifecycle_world) -> None:
    from apm_cli.utils.yaml_io import load_yaml

    project = lifecycle_world.project
    _package(project)
    manifest = project / "apm.yml"
    manifest.write_text(manifest.read_text() + "targets: [claude]\n", encoding="utf-8")
    installed = driver.run(lifecycle_world, ["apm", "install"])
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock = project / "apm.lock.yaml"
    before = load_yaml(lock)
    assert before.get("deployments") or before.get("local_deployed_files")
    packed = driver.run(lifecycle_world, ["apm", "pack", "--format", "directory", "--output", "."])
    assert packed.returncode == 0, packed.stdout + packed.stderr
    after = load_yaml(lock)
    assert after.pop("pack")["bundle_files"]
    assert after == before
    reinstalled = driver.run(lifecycle_world, ["apm", "install"])
    assert reinstalled.returncode == 0, reinstalled.stdout + reinstalled.stderr
    assert any(project.glob(".claude/skills/*/SKILL.md"))
