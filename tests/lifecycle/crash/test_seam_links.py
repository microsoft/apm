"""The crash law sees symbolic links: kind and target are durable state (#5515 O18)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle.crash.kill_points import KILL_POINTS
from tests.lifecycle.crash.seam import KILLED, Cell, law_problems, snapshot

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the crash grid is POSIX-only"),
]

_POINT = KILL_POINTS["apm_cli.install.deploy_snapshot:DeployJournal.record"]


def _state(root: Path, links: dict[str, str], dirs: tuple[str, ...] = ()) -> dict[str, bytes]:
    root.mkdir(parents=True)
    (root / "a.md").write_text("a\n", encoding="ascii")
    (root / "c.md").write_text("c\n", encoding="ascii")
    for name, target in links.items():
        (root / name).symlink_to(target)
    for name in dirs:
        (root / name).mkdir(parents=True)
    return snapshot({"project": root})


def _cell(
    tmp: Path,
    *,
    pre: dict[str, str],
    after: dict[str, str],
    pre_dirs: tuple[str, ...] = (),
    after_dirs: tuple[str, ...] = (),
) -> Cell:
    """A killed run whose converged state equals its pre-state; only *after* varies."""
    before = _state(tmp / "pre", pre, pre_dirs)
    killed = _state(tmp / "after", after, after_dirs)
    done = SimpleNamespace(returncode=0, stdout="", stderr="")
    return Cell(
        point=_POINT,
        side="before",
        pre=before,
        killed=SimpleNamespace(returncode=KILLED[0], stdout="", stderr=""),
        after=killed,
        reached=True,
        rerun=done,
        converged_after_rerun=before,
        control=done,
        converged=before,
        roots=(str(tmp), str(tmp)),
    )


def test_a_link_added_by_the_crash_breaks_the_law(tmp_path: Path) -> None:
    cell = _cell(tmp_path, pre={}, after={"b.md": "missing.md"})
    assert not (tmp_path / "after" / "b.md").exists()  # dangling: no file to read
    problems = law_problems(cell)
    assert any("extra: project/b.md@symlink" in problem for problem in problems), problems


def test_a_link_repointed_by_the_crash_breaks_the_law(tmp_path: Path) -> None:
    cell = _cell(tmp_path, pre={"b.md": "a.md"}, after={"b.md": "c.md"})
    assert (tmp_path / "after" / "b.md").read_text(encoding="ascii") == "c\n"
    problems = law_problems(cell)
    assert any("differs: project/b.md@symlink" in problem for problem in problems), problems


def test_an_unchanged_link_keeps_the_law(tmp_path: Path) -> None:
    cell = _cell(tmp_path, pre={"b.md": "a.md"}, after={"b.md": "a.md"})
    assert (tmp_path / "after" / "b.md").is_symlink()
    assert law_problems(cell) == []


_LOOKALIKES = (
    ".github/instructions/install-snapshots.instructions.md",
    ".claude/rules/deployment-receipts.md",
    ".claude/skills/verdict/SKILL.md",
    ".claude/skills/cache/SKILL.md",
    ".claude/skills/logs/SKILL.md",
    ".agents/skills/apm_modules/SKILL.md",
    "notes.apm-lifecycle.lock.md",
)


def test_a_deployed_file_named_like_a_record_is_still_compared(tmp_path: Path) -> None:
    project, home = tmp_path / "project", tmp_path / "home"
    for rel in _LOOKALIKES:
        (project / rel).parent.mkdir(parents=True, exist_ok=True)
        (project / rel).write_text("x\n", encoding="ascii")
    for rel in (".apm/deployment-receipts/r.json", ".apm/install-snapshots/j/journal.jsonl"):
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("{}\n", encoding="ascii")
    state = snapshot({"project": project, "home": home})
    files = sorted(key for key in state if not key.endswith("@dir"))
    assert files == sorted(f"project/{rel}" for rel in _LOOKALIKES)
    assert not [
        key for key in state if key.startswith(("home/.apm/deployment", "home/.apm/install"))
    ]


def test_an_orphan_empty_directory_left_by_the_crash_breaks_the_law(tmp_path: Path) -> None:
    cell = _cell(tmp_path, pre={}, after={}, after_dirs=(".claude/skills/orphan",))
    assert (tmp_path / "after" / ".claude" / "skills" / "orphan").is_dir()
    problems = law_problems(cell)
    assert any("extra: project/.claude/skills/orphan@dir" in p for p in problems), problems


def test_a_deleted_empty_user_directory_breaks_the_law(tmp_path: Path) -> None:
    cell = _cell(tmp_path, pre={}, after={}, pre_dirs=(".claude/agents",))
    assert not (tmp_path / "after" / ".claude" / "agents").exists()
    problems = law_problems(cell)
    assert any("missing: project/.claude/agents@dir" in p for p in problems), problems
