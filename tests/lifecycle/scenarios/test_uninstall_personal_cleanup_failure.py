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
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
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


def test_an_unexpected_cleanup_error_never_rolls_back_the_committed_uninstall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # I7 boundary (QL, FU-6853b): whatever escapes the post-commit personal cleanup,
    # even an error no deletion path converts, is named and fails the command, while
    # apm.yml and apm.lock.yaml keep the committed uninstall (no rollback). A guard:
    # without a re-anchor nothing rolled back before the fix either; the red-first is
    # test_a_personal_cleanup_failure_never_rolls_a_committed_reanchor_back.
    bob = _team_with_two_packages(tmp_path)
    first = bob.apm("install")
    team = bob.project / ".claude" / "skills" / "review" / "SKILL.md"
    assert first.returncode == 0 and team.is_file(), _args(first)
    for name, value in bob.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(bob.project)
    replace = os.replace

    def failing_receipt_save(source, destination, *args, **kwargs):
        if str(destination).endswith("harness-overlay.json"):
            raise RuntimeError("injected failure saving the personal receipt")
        return replace(source, destination, *args, **kwargs)

    with patch("os.replace", side_effect=failing_receipt_save):
        result = CliRunner().invoke(cli, ["uninstall", "./packages/review"])

    output = result.output
    lock = (bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    manifest = (bob.project / "apm.yml").read_text(encoding="utf-8")
    assert result.exit_code != 0, output
    assert "packages/review" not in manifest and "packages/notes" in manifest, output
    assert "packages/review" not in lock and "packages/notes" in lock, output
    assert not team.exists(), output
    assert "injected failure saving the personal receipt" in output, output


def _package(dev, folder: str, name: str, deps: tuple[str, ...] = ()) -> None:
    manifest = f"name: {name}\nversion: 1.0.0\n"
    if deps:
        manifest += "dependencies:\n  apm:\n" + "".join(f"    - {dep}\n" for dep in deps)
    dev.write(f"{folder}/apm.yml", manifest)
    dev.write(f"{folder}/.apm/skills/{name}-skill/SKILL.md", _skill(f"{name}-skill"))


def test_a_personal_cleanup_failure_never_rolls_a_committed_reanchor_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # FU-6853b red-first (QL): uninstall re-anchors e under d, which still declares it.
    # Once the lock is committed, reading the personal receipt fails (an error no
    # deletion path converts); the uninstall stays committed (no restore of apm.yml or
    # the lock), exits 1 and names the failure once.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    _package(ana, "vendor/e", "e")
    _package(ana, "vendor/d", "d", ("../e",))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        "    - ./vendor/e\n    - ./vendor/d\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0, _args(first)
    for name, value in bob.env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(bob.project)
    replace, open_ = os.replace, os.open
    committed: list = []

    def noting_commit(source, destination, *args, **kwargs):
        result = replace(source, destination, *args, **kwargs)
        if str(destination).endswith("apm.lock.yaml"):
            committed.append(destination)
        return result

    def failing_receipt_read(path, *args, **kwargs):
        if committed and str(path).endswith("harness-overlay.json"):
            raise RuntimeError("injected failure reading the personal receipt")
        return open_(path, *args, **kwargs)

    with (
        patch("os.replace", side_effect=noting_commit),
        patch("os.open", side_effect=failing_receipt_read),
    ):
        result = CliRunner().invoke(cli, ["uninstall", "./vendor/e"])

    output = result.output
    manifest = (bob.project / "apm.yml").read_text(encoding="utf-8")
    lock = (bob.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert committed, output
    assert result.exit_code == 1, output
    assert "./vendor/e" not in manifest and "./vendor/d" in manifest, output
    assert "_local/e" in lock, output
    assert "were restored" not in output, output
    assert output.count("injected failure reading the personal receipt") == 1, output
