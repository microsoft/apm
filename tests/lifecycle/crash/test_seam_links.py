"""The crash law sees symbolic links: kind and target are durable state (#5515 O18)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle.crash import seam
from tests.lifecycle.crash.kill_points import KILL_POINTS
from tests.lifecycle.crash.seam import KILLED, Cell, law_problems, snapshot

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-transaction.failed_command_preserves_state"),
    pytest.mark.skipif(os.name == "nt", reason="POSIX-only: the crash grid is POSIX-only"),
]

_POINT = KILL_POINTS["apm_cli.install.deploy_snapshot:DeployJournal.record"]
_RESTORE = "apm_cli.install.deploy_snapshot:DeployJournal.restore"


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
    # Directories and permission bits are keyed beside the files; compare the files.
    files = sorted(key for key in state if not key.endswith(("@dir", "@mode")))
    assert files == sorted(f"project/{rel}" for rel in _LOOKALIKES)
    assert not [
        key for key in state if key.startswith(("home/.apm/deployment", "home/.apm/install"))
    ]


def test_an_orphan_empty_directory_breaks_the_law_only_when_the_rerun_keeps_it(
    tmp_path: Path,
) -> None:
    """QL ruling (R9): a directory APM created is no user byte, so it may exist at the
    kill; the rerun must still converge, so an orphan the rerun keeps breaks the law."""
    cell = _cell(tmp_path, pre={}, after={}, after_dirs=(".claude/skills/orphan",))
    assert (tmp_path / "after" / ".claude" / "skills" / "orphan").is_dir()
    assert law_problems(cell) == []  # the rerun converged: the orphan is gone
    cell.converged_after_rerun = cell.after
    problems = law_problems(cell)
    assert any(
        p.startswith("one rerun does not converge") and "orphan@dir" in p for p in problems
    ), problems


def test_a_deleted_empty_user_directory_breaks_the_law(tmp_path: Path) -> None:
    cell = _cell(tmp_path, pre={}, after={}, pre_dirs=(".claude/agents",))
    assert not (tmp_path / "after" / ".claude" / "agents").exists()
    problems = law_problems(cell)
    assert any("missing: project/.claude/agents@dir" in p for p in problems), problems
    # A deletion is never the allowed created-directory residue: it is a user byte.
    assert any(p.startswith("the kill changed bytes outside") for p in problems), problems


def test_a_file_behind_six_empty_directories_is_not_the_empty_directory_cell(
    tmp_path: Path,
) -> None:
    """Created directories are exempt at the kill, never a file hidden among them."""
    dirs = tuple(f".claude/d{index}" for index in range(7))
    cell = _cell(tmp_path, pre={}, after={}, after_dirs=dirs)
    (tmp_path / "after" / "zz-unexpected.md").write_text("x\n", encoding="ascii")
    cell.after = snapshot({"project": tmp_path / "after"})
    message = "\n".join(law_problems(cell))
    assert "extra: project/zz-unexpected.md" in message, message
    assert "@dir" not in message, message  # directories alone are not reported
    only_dirs = _cell(tmp_path / "dirs", pre={}, after={}, after_dirs=dirs)
    assert law_problems(only_dirs) == []


def test_a_permission_widening_that_survives_the_rerun_breaks_the_law(tmp_path: Path) -> None:
    cell = _cell(tmp_path, pre={}, after={})
    (tmp_path / "pre" / "a.md").chmod(0o600)
    (tmp_path / "after" / "a.md").chmod(0o600)
    cell.pre = cell.converged = snapshot({"project": tmp_path / "pre"})
    cell.after = snapshot({"project": tmp_path / "after"})
    (tmp_path / "after" / "a.md").chmod(0o644)
    cell.converged_after_rerun = snapshot({"project": tmp_path / "after"})
    assert (tmp_path / "after" / "a.md").stat().st_mode & 0o777 == 0o644
    problems = law_problems(cell)
    assert any("differs: project/a.md@mode" in p for p in problems), problems


def test_a_failed_setup_command_fails_the_cell_before_the_kill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preparatory install must succeed; a broken world never yields a verdict."""
    ran: list[tuple[str, ...]] = []

    def failing_setup(command, world, args, env, *, why=None):
        ran.append(tuple(args))
        return SimpleNamespace(returncode=1 if not ran[1:] else 0, stdout="", stderr="boom")

    monkeypatch.setattr(seam, "_run", failing_setup)
    point = KILL_POINTS["apm_cli.install.manifest_journal:ManifestJournal.seal"]
    with pytest.raises(AssertionError, match=r"setup 'install' exit 1"):
        seam.run_kill_cell(tmp_path, point, "before")
    assert ran == [("install",)]


def test_a_mode_entry_without_its_added_directory_is_not_the_empty_directory_cell(
    tmp_path: Path,
) -> None:
    """Only a directory's own mode rides with it; a stray mode entry is a file change."""
    cell = _cell(tmp_path, pre={}, after={}, after_dirs=(".claude/orphan",))
    cell.after = {**cell.after, "project/stray.md@mode": b"0o644"}
    assert (tmp_path / "after" / ".claude" / "orphan").is_dir()
    message = "\n".join(law_problems(cell))
    assert "extra: project/stray.md@mode" in message, message
    assert "orphan@dir" not in message, message


_VERDICT_CACHE = (".apm/verdict.key", ".apm/verdicts/0a1b2c.json")
_HOME_STATE = (
    ".apm/verdicts/0a1b2c.json.tmp",
    ".apm/verdicts/old/0a1b2c.json",
    ".apm/verdict.key.bak",
    ".apm/verdicts.json",
    ".apm/config.json",
    ".apm/verdict.key@dir",
    ".apm/verdicts/x.json@mode",
)


def test_only_the_verified_state_cache_is_left_out_of_home(tmp_path: Path) -> None:
    """QL ruling (DeployJournal.discard cells): the verdict key and the *.json records
    directly in its folder are a cache; every other HOME write, a stray file in that
    folder included, is still durable state the law compares."""
    home = tmp_path / "home"
    for rel in _VERDICT_CACHE + _HOME_STATE:
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("{}\n", encoding="ascii")

    state = snapshot({"home": home})

    assert [rel for rel in _HOME_STATE if f"home/{rel}" not in state] == []
    left_out = [f"home/{rel}{suffix}" for rel in _VERDICT_CACHE for suffix in ("", "@mode")]
    left_out += ["home/.apm/verdicts@dir", "home/.apm/verdicts@mode"]
    assert [key for key in left_out if key in state] == []
    assert "home/.apm/verdicts/old@dir" in state


def _next_install_cell(
    tmp: Path, mine: str, control: str, code: int = 0, *, warned: str = ""
) -> Cell:
    """A converged cell whose next install printed *mine* (and *warned* on stderr), the
    control's *control*."""
    state = _state(tmp / "state", {})
    done = SimpleNamespace(returncode=0, stdout="", stderr="")
    own, other = str(tmp / "killed"), str(tmp / "control")
    return Cell(
        point=_POINT,
        side="before",
        pre=state,
        killed=SimpleNamespace(returncode=KILLED[0], stdout="", stderr=""),
        after=state,
        reached=True,
        rerun=done,
        converged_after_rerun=state,
        control=done,
        converged=state,
        roots=(own, other),
        next_install=SimpleNamespace(
            returncode=code, stdout=mine.format(root=own), stderr=warned.format(root=own)
        ),
        next_state=state,
        control_next=SimpleNamespace(returncode=0, stdout=control.format(root=other), stderr=""),
        control_next_state=state,
    )


def test_the_next_install_must_match_the_controls(tmp_path: Path) -> None:
    """The cache oracle: the excluded cache may change no outcome. The same output
    (its root and timing aside) keeps the law; another line or exit code breaks it."""
    same = "[i] {root}/project is up to date in 0.4s.\n"
    alike = _next_install_cell(tmp_path / "a", same, same.replace("0.4", "1.2"))
    assert alike.next_install.stdout != alike.control_next.stdout  # root and timing differ
    assert law_problems(alike) == []

    other = _next_install_cell(tmp_path / "b", "[+] Installed 1\n", same)
    assert other.next_install.stdout == "[+] Installed 1\n"
    problems = law_problems(other)
    assert any("stdout differs from the control's" in p for p in problems), problems
    warned = _next_install_cell(tmp_path / "w", same, same, warned="[!] {root}/x was kept\n")
    assert warned.next_install.stdout == warned.control_next.stdout.replace("control", "killed")
    assert warned.next_install.stderr != warned.control_next.stderr == ""
    problems = law_problems(warned)
    assert problems and all("stderr differs from the control's" in p for p in problems), problems
    failed = _next_install_cell(tmp_path / "c", same, same, code=1)
    assert failed.next_install.returncode == 1
    problems = law_problems(failed)
    assert any("the next install exits 1, the control's 0" in p for p in problems), problems


def test_a_user_file_changed_at_the_kill_breaks_the_law(tmp_path: Path) -> None:
    """QL mutation (R9): at any kill instant no user-owned byte changes, even when the
    rerun converges and the converged state never touches that file."""
    cell = _cell(tmp_path, pre={}, after={})
    (tmp_path / "after" / "a.md").write_text("edited by the killed command\n", encoding="ascii")
    cell.after = snapshot({"project": tmp_path / "after"})
    problems = law_problems(cell)
    assert problems == [
        "the kill changed bytes outside the command's write set (1 entries): "
        "['differs: project/a.md']"
    ]


def test_an_apm_file_missing_at_the_kill_keeps_the_law_when_the_rerun_converges(
    tmp_path: Path,
) -> None:
    """QL ruling (R9): APM-owned deployed files missing at the kill are allowed when
    the rerun converges; a non-converging rerun stays red (mutation)."""
    pre = _state(tmp_path / "pre", {})
    converged = _state(tmp_path / "converged", {}, (".claude/skills/s",))
    (tmp_path / "converged" / ".claude/skills/s/SKILL.md").write_text("s\n", encoding="ascii")
    converged = snapshot({"project": tmp_path / "converged"})
    cell = _cell(tmp_path / "w", pre={}, after={})
    cell.pre, cell.after, cell.converged = pre, pre, converged
    cell.converged_after_rerun = converged
    cell.roots = (str(tmp_path / "pre"), str(tmp_path / "converged"))
    assert law_problems(cell) == []
    cell.converged_after_rerun = pre  # the rerun never deploys it
    problems = law_problems(cell)
    assert any(p.startswith("one rerun does not converge") for p in problems), problems
