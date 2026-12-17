"""A failed personal cleanup never rolls back a committed uninstall (FU-6853b).

PROMISE: P-LAW-transaction.committed_command_finishes -- once uninstall commits
its survivor lock, a later failure retiring a personal-harness copy is named and
kept for a retry; apm.yml, the lock and the team files stay as committed.
CELL: OP=uninstall SRC=local PRIM=skill SCOPE=project PERSONAL=cursor
FAULT=personal-folder-read-only
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.lifecycle.team_world import TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-transaction.committed_command_finishes"),
]


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name.title()}\n---\n{name.title()} the change.\n"


def _args(result) -> tuple:
    return (*result.command[-2:], result.returncode, result.stdout[-4000:], result.stderr[-4000:])


def _team_with_two_packages(tmp_path: Path):
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    for name in ("review", "notes"):
        ana.write(f"packages/{name}/SKILL.md", _skill(name))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        "    - path: ./packages/review\n    - path: ./packages/notes\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    return world.dev("bob", harness="cursor")


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="a read-only folder stands in for an undeletable personal copy (root ignores it)",
)
def test_a_failed_personal_cleanup_keeps_the_committed_uninstall(tmp_path: Path) -> None:
    bob = _team_with_two_packages(tmp_path)
    first = bob.apm("install")
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    personal = bob.project / next(p for p in state["receipt"]["files"] if "/review/" in p)
    team = bob.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert first.returncode == 0 and personal.is_file() and team.is_file(), _args(first)
    personal.parent.chmod(0o555)  # the personal copy cannot be deleted
    try:
        result = bob.apm("uninstall", "./packages/review")
    finally:
        personal.parent.chmod(0o755)

    args = (_args(first), _args(result))
    lock = (bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    manifest = (bob.project / "apm.yml").read_text(encoding="utf-8")
    assert result.returncode == 0, args
    assert "packages/review" not in manifest and "packages/notes" in manifest, args
    assert "packages/review" not in lock and "packages/notes" in lock, args
    assert not team.exists(), args
    assert personal.read_text(encoding="utf-8") == _skill("review"), args
    folder = personal.parent.relative_to(bob.project).as_posix()
    named = [ln for ln in (result.stdout + result.stderr).splitlines() if folder in ln]
    assert named and "Traceback" not in result.stderr, args


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="a read-only folder stands in for an undeletable personal copy (root ignores it)",
)
def test_the_printed_retry_retires_the_last_packages_personal_files(tmp_path: Path) -> None:
    # Copilot on #6913: uninstalling the LAST package leaves a dependency-free project.
    # Its personal cleanup is denied, and the printed remedy (make it writable, then run
    # the install again) must retire the personal copy: a dependency-free install still
    # has that work to do.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _skill("review"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        "    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    personal = bob.project / next(p for p in state["receipt"]["files"] if "/review/" in p)
    assert first.returncode == 0 and personal.is_file(), _args(first)
    personal.parent.chmod(0o555)
    try:
        uninstalled = bob.apm("uninstall", "./packages/review")
    finally:
        personal.parent.chmod(0o755)
    output = uninstalled.stdout + uninstalled.stderr
    assert personal.is_file() and "then run the install again" in output, _args(uninstalled)

    retried = bob.apm("install")

    args = (_args(uninstalled), _args(retried))
    assert retried.returncode == 0, args
    assert not personal.exists(), args


def test_an_unreadable_personal_record_never_aborts_a_dependency_free_install(
    tmp_path: Path,
) -> None:
    # Copilot on #6913: once the last package is gone, a dependency-free install probes
    # the personal receipt for retirement work. An unreadable harness-overlay.json is
    # named once and keeps its bytes; the install still completes.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _skill("review"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        "    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    assert bob.apm("install").returncode == 0
    uninstalled = bob.apm("uninstall", "./packages/review")
    assert uninstalled.returncode == 0, _args(uninstalled)
    record = bob.project / ".git" / "apm" / "harness-overlay.json"
    record.write_bytes(b"{not json")

    installed = bob.apm("install")

    output = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, _args(installed)
    assert output.count("Ignoring this clone's personal harness record") == 1, output
    assert record.read_bytes() == b"{not json", output
