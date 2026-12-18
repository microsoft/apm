"""apm compile writes a personal harness's instructions to its own local file (#6672).

The team decides which harnesses it compiles for (apm.yml ``targets:``). A developer
whose harness the team does not declare gets the team's instructions only where
that harness reads personal, uncommitted, project-local instructions. For 1.0 that
is Claude Code's ``CLAUDE.local.md``, in an APM-managed section, kept out of git by
APM's ``.git/info/exclude`` block. Every other personal harness gets one ``[i]``
line and no file. Team files and ``apm.lock.yaml`` never change.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.install.overlay_state import exclude_pattern
from tests.lifecycle.team_world import Dev, TeamWorld
from tests.utils.apm_launcher import apm_command

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_RULE = "Always write the failing test first."
_INSTRUCTION = f'---\napplyTo: "**"\ndescription: Team rule\n---\n{_RULE}\n'
_LOCAL = "CLAUDE.local.md"
_NO_FILE = "has no personal instruction file"
_BLOCK_START = "# >>> APM-managed personal harness files"
_BLOCK_END = "# <<< APM-managed personal harness files"


def _team(world: TeamWorld, *, targets: str = "cursor", claude_md: bool = True) -> Dev:
    """Ana sets up a project whose team compiles for *targets*, and pushes it."""
    ana = world.dev("ana", harness=targets)
    ana.write(".gitignore", "apm_modules/\n")
    ana.write(".apm/instructions/team.instructions.md", _INSTRUCTION)
    ana.write("apm.yml", f"name: team\nversion: 1.0.0\ntargets: [{targets}]\n")
    if claude_md:
        ana.write("CLAUDE.md", "# Team\n")
    setup = ana.apm("compile")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _tracked(dev: Dev) -> dict[str, str]:
    """Every file git tracks in *dev*'s checkout, with its sha256."""
    tracked = set(dev.git("ls-files").stdout.split())
    return {path: digest for path, digest in dev.snapshot().items() if path in tracked}


def _exclude_block(dev: Dev) -> list[str]:
    exclude = dev.project / ".git" / "info" / "exclude"
    text = exclude.read_bytes().decode("utf-8", "surrogateescape") if exclude.is_file() else ""
    lines = text.splitlines()
    # Each worktree's block is keyed: "<start marker>: <worktree path>".
    starts = [i for i, line in enumerate(lines) if line.startswith(_BLOCK_START)]
    if not starts:
        return []
    end = next(i for i in range(starts[0], len(lines)) if lines[i].startswith(_BLOCK_END))
    return lines[starts[0] + 1 : end]


def _args(dev: Dev, result) -> tuple:
    return (dev.name, result.returncode, result.stdout[-3000:], result.stderr[-3000:])


def test_a_personal_claude_gets_the_teams_instructions_in_claude_local_md(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    tracked = _tracked(bob)
    lock = world.lock_bytes(bob)

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    local = bob.project / _LOCAL
    assert local.is_file(), args
    assert _RULE in local.read_text(encoding="utf-8"), args
    assert _tracked(bob) == tracked, args
    assert world.lock_bytes(bob) == lock, args
    assert exclude_pattern(_LOCAL) in _exclude_block(bob), args
    assert bob.status() == [], (bob.status(), args)
    bob.git("add", "-A")
    assert bob.git("diff", "--cached", "--name-only").stdout.strip() == "", args


def test_your_own_lines_survive_and_removal_takes_only_apms_section(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    local = bob.project / _LOCAL
    assert local.is_file(), _args(bob, first)
    local.write_text(local.read_text(encoding="utf-8") + "\nmy own line\n", encoding="utf-8")

    again = bob.apm("compile")
    removed = bob.apm("targets", "remove", "claude", "--local")

    args = (_args(bob, again), _args(bob, removed))
    assert again.returncode == 0 and removed.returncode == 0, args
    text = local.read_text(encoding="utf-8") if local.is_file() else ""
    assert "my own line" in text, args
    assert _RULE not in text, args


def test_removing_a_harness_whose_only_file_is_the_instruction_reports_it(
    tmp_path: Path,
) -> None:
    # #6761 review (harness_overlay.py:511): the instruction cleanup is part of the
    # retirement result, so removing a harness whose only personal file is APM's
    # created CLAUDE.local.md says it removed that file.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    local = bob.project / _LOCAL
    assert local.is_file(), _args(bob, first)

    removed = bob.apm("targets", "remove", "claude", "--local")

    args = _args(bob, removed)
    assert removed.returncode == 0, args
    assert not local.exists(), args
    assert "Removed 1 file(s) APM wrote for you" in " ".join(removed.stdout.split()), args


def test_an_edited_apm_section_is_kept_and_named_on_removal(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    local = bob.project / _LOCAL
    assert local.is_file(), _args(bob, first)
    edited = local.read_text(encoding="utf-8").replace(_RULE, f"{_RULE} (my tweak)")
    local.write_text(edited, encoding="utf-8")

    removed = bob.apm("targets", "remove", "claude", "--local")

    args = _args(bob, removed)
    assert removed.returncode == 0, args
    assert local.read_text(encoding="utf-8") == edited, args
    assert _LOCAL in removed.stdout + removed.stderr, args


def test_your_own_claude_local_md_without_apms_markers_is_never_overwritten(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    mine = bob.write(_LOCAL, "# My notes\nkeep me\n")
    before = mine.read_bytes()

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert mine.read_bytes() == before, args
    assert _LOCAL in result.stdout + result.stderr, args


def test_a_personal_harness_without_a_local_file_gets_one_line_and_no_file(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _team(world, targets="claude")
    bob = world.dev("bob", harness="cursor")
    before = bob.snapshot()

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    lines = [line for line in result.stdout.splitlines() if _NO_FILE in line]
    assert len(lines) == 1 and lines[0].startswith("[i]") and "cursor" in lines[0], args
    assert bob.snapshot() == before, args


@pytest.mark.parametrize("claude_md", ["absent", "untracked"])
def test_claude_local_md_is_withheld_where_it_would_silence_agents_md(
    tmp_path: Path, claude_md: str
) -> None:
    # Claude Code stops reading AGENTS.md once a CLAUDE.local.md exists, unless the
    # repository tracks a CLAUDE.md: writing it would hide the team's instructions.
    world = TeamWorld(tmp_path)
    ana = _team(world, claude_md=False)
    if not (ana.project / "AGENTS.md").is_file():
        ana.write("AGENTS.md", "# Team agents\n")
        ana.commit_push("agents")
    bob = world.dev("bob", harness="claude")
    if claude_md == "untracked":
        bob.write("CLAUDE.md", "# untracked\n")
    before = bob.snapshot()

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert bob.snapshot() == before, args
    lines = [line for line in result.stdout.splitlines() if _LOCAL in line]
    assert len(lines) == 1 and lines[0].startswith("[i]") and "AGENTS.md" in lines[0], args


def test_a_tracked_claude_local_md_is_withheld_and_byte_identical(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write(_LOCAL, "# committed by the team\n")
    ana.commit_push("tracked local")
    bob = world.dev("bob", harness="claude")
    before = (bob.project / _LOCAL).read_bytes()

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / _LOCAL).read_bytes() == before, args
    assert _RULE not in (bob.project / _LOCAL).read_text(encoding="utf-8"), args
    assert _LOCAL in result.stdout + result.stderr, args


def test_audit_and_ci_never_depend_on_the_personal_file(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    plain_before = bob.apm("audit")
    ci_before = bob.apm("audit", "--ci")

    compiled = bob.apm("compile")
    plain_after = bob.apm("audit")
    ci_after = bob.apm("audit", "--ci")
    ci = world.ci()
    ci_compile = ci.apm("compile")

    args = (_args(bob, compiled), _args(ci, ci_compile))
    assert (bob.project / _LOCAL).is_file(), args
    assert (plain_after.returncode, plain_after.stdout) == (
        plain_before.returncode,
        plain_before.stdout,
    ), args
    assert (ci_after.returncode, ci_after.stdout) == (ci_before.returncode, ci_before.stdout)
    assert ci_compile.returncode == 0, args
    assert not (ci.project / _LOCAL).exists(), args
    assert _NO_FILE not in ci_compile.stdout, args


def test_an_unreadable_claude_local_md_is_kept_byte_identical_and_named(tmp_path: Path) -> None:
    # Not UTF-8: APM cannot tell its markers apart, so it never writes over the file.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    mine = bob.project / _LOCAL
    mine.write_bytes(b"# notes \xff\xfe not utf-8\n")
    before = mine.read_bytes()

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert mine.read_bytes() == before, args
    assert _LOCAL in result.stdout + result.stderr, args


def test_compile_with_root_writes_no_personal_file_into_the_checkout(tmp_path: Path) -> None:
    # --root sends outputs to DIR; the personal file belongs to the clone, so neither
    # the checkout nor DIR gets one, and one [i] line says so.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    out = tmp_path / "out"
    out.mkdir()
    before = bob.snapshot()

    result = bob.apm("compile", "--root", str(out))

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args
    assert not (out / _LOCAL).exists(), args
    assert _exclude_block(bob) == [], args
    assert {k: v for k, v in bob.snapshot().items() if k != _LOCAL} == before, args
    assert [line for line in result.stdout.splitlines() if _LOCAL in line], args


def test_a_personal_file_the_team_now_tracks_is_never_edited_on_removal(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    local = bob.project / _LOCAL
    assert local.is_file(), _args(bob, first)
    bob.git("add", "-f", _LOCAL)  # the team takes it over
    before = local.read_bytes()

    removed = bob.apm("targets", "remove", "claude", "--local")

    args = _args(bob, removed)
    assert removed.returncode == 0, args
    assert local.read_bytes() == before, args


def test_compile_exclude_patterns_keep_instructions_out_of_the_personal_file(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write(
        ".apm/instructions/secret.instructions.md", _INSTRUCTION.replace(_RULE, "SECRET RULE")
    )
    manifest = (ana.project / "apm.yml").read_text(encoding="utf-8")
    ana.write("apm.yml", manifest + "compilation:\n  exclude:\n    - .apm/instructions/secret*\n")
    ana.commit_push("exclude")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    text = (bob.project / _LOCAL).read_text(encoding="utf-8")
    assert _RULE in text and "SECRET RULE" not in text, args


def test_promoting_claude_to_the_team_takes_out_the_personal_section(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    assert (bob.project / _LOCAL).is_file(), _args(bob, first)

    added = bob.apm("targets", "add", "claude")

    args = _args(bob, added)
    assert added.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args
    assert exclude_pattern(_LOCAL) not in _exclude_block(bob), args


@pytest.mark.parametrize("claude_md", ["tracked", "absent"])
def test_a_personal_target_flag_writes_only_its_personal_file(
    tmp_path: Path, claude_md: str
) -> None:
    # team [cursor]: `apm compile --target claude` is deployed for you only, so the
    # team file CLAUDE.md stays as it was and only CLAUDE.local.md is written.
    world = TeamWorld(tmp_path)
    _team(world, claude_md=claude_md == "tracked")
    bob = world.dev("bob", harness="cursor")
    claude = bob.project / "CLAUDE.md"
    before = claude.read_bytes() if claude.exists() else None
    tracked = _tracked(bob)

    result = bob.apm("compile", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (claude.read_bytes() if claude.exists() else None) == before, args
    assert _tracked(bob) == tracked, args
    if claude_md == "tracked":
        assert _RULE in (bob.project / _LOCAL).read_text(encoding="utf-8"), args


# How long the held-lock run must stay blocked. Long enough that a phase which
# skips the lock has certainly written (process start plus one compile); do not
# shorten it, or a slow runner turns the red signal into a flake.
_BLOCKED_FOR_SECONDS = 8

_PERSONAL_PHASE = """
import inspect
from pathlib import Path
from apm_cli.commands.compile import cli

phase = cli._compile_personal_instructions
accepted = inspect.signature(phase).parameters
kwargs = {k: v for k, v in {"redirected": False, "local_only": False}.items() if k in accepted}
phase(None, False, Path.cwd(), **kwargs)
"""


def _run_personal_phase(dev: Dev, *, timeout: float) -> subprocess.CompletedProcess:
    """The compile command's personal phase alone, as its own process (the seam a
    concurrent install or targets command races)."""
    return subprocess.run(
        [sys.executable, "-c", _PERSONAL_PHASE],
        cwd=dev.project,
        env=dict(dev.env),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def test_the_personal_phase_waits_for_the_lifecycle_lock_and_writes_nothing(
    tmp_path: Path,
) -> None:
    # Another APM command holds the lifecycle lock: the personal phase must not read
    # or write overlay state, CLAUDE.local.md or the exclude block until it is free.
    from filelock import FileLock

    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    lock = FileLock(str(Path(bob.env["APM_HOME"]) / ".apm-lifecycle.lock"))
    before = bob.snapshot()
    exclude_file = bob.project / ".git" / "info" / "exclude"
    exclude = exclude_file.read_bytes() if exclude_file.exists() else None

    with lock.acquire(timeout=5):
        with pytest.raises(subprocess.TimeoutExpired):
            _run_personal_phase(bob, timeout=_BLOCKED_FOR_SECONDS)
        assert bob.snapshot() == before
        assert (exclude_file.read_bytes() if exclude_file.exists() else None) == exclude
        assert not (bob.project / ".git" / "apm" / "harness-overlay.json").exists()

    done = _run_personal_phase(bob, timeout=120)
    assert done.returncode == 0, (done.stdout[-2000:], done.stderr[-2000:])
    assert _RULE in (bob.project / _LOCAL).read_text(encoding="utf-8")


def test_a_target_made_personal_while_compile_waits_never_reaches_the_team_file(
    tmp_path: Path,
) -> None:
    # The team compiles for claude. While `apm compile --target claude` waits for the
    # lifecycle lock, the holder (a concurrent `apm targets remove claude`) drops
    # claude from apm.yml. The split must be taken under the same lock as the writes,
    # so the run deploys claude for you only: no team file changes.
    from filelock import FileLock

    world = TeamWorld(tmp_path)
    _team(world, targets="claude")
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    new_rule = "Name every lock a compile takes."
    bob.write(".apm/instructions/lock.instructions.md", _INSTRUCTION.replace(_RULE, new_rule))
    # apm.yml is the holder's own edit and CLAUDE.local.md the personal output; every
    # other project file, tracked or new, must stay as it was.
    personal = {"apm.yml", _LOCAL}
    before = {path: d for path, d in bob.snapshot().items() if path not in personal}
    lock = FileLock(str(Path(bob.env["APM_HOME"]) / ".apm-lifecycle.lock"))

    with lock.acquire(timeout=5):
        run = subprocess.Popen(
            [*apm_command(env=bob.env), "compile", "--target", "claude"],
            cwd=bob.project,
            env=dict(bob.env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        with contextlib.suppress(subprocess.TimeoutExpired):
            run.wait(timeout=_BLOCKED_FOR_SECONDS)
        assert run.poll() is None, run.communicate()
        bob.write("apm.yml", "name: team\nversion: 1.0.0\ntargets: [cursor]\n")
    stdout, stderr = run.communicate(timeout=120)

    args = (run.returncode, stdout[-3000:], stderr[-3000:])
    assert run.returncode == 0, args
    assert {path: d for path, d in bob.snapshot().items() if path not in personal} == before, args
    assert new_rule in (bob.project / _LOCAL).read_text(encoding="utf-8"), args


def test_an_uncontended_team_target_compile_still_writes_the_team_file(tmp_path: Path) -> None:
    # Control for the cell above: with no concurrent change, a team target is compiled
    # into the team's files as before, under the one lock.
    world = TeamWorld(tmp_path)
    _team(world, targets="claude")
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    new_rule = "Name every lock a compile takes."
    bob.write(".apm/instructions/lock.instructions.md", _INSTRUCTION.replace(_RULE, new_rule))
    tracked = _tracked(bob)

    result = bob.apm("compile", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode == 0, args
    changed = [path for path, digest in _tracked(bob).items() if tracked.get(path) != digest]
    assert changed, args
    assert any(new_rule in (bob.project / p).read_text(encoding="utf-8") for p in changed), args
    assert "Another APM operation is running" not in result.stdout + result.stderr, args
    assert not (bob.project / _LOCAL).exists(), args


def test_two_projects_in_one_worktree_keep_their_own_personal_files(tmp_path: Path) -> None:
    # a/ (the team project at the root) and sub/ (a second project) both compile for
    # a personal Claude: each keeps its record and its exact exclude line.
    from tests.lifecycle.driver import driver_command, driver_env

    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write("sub/.apm/instructions/sub.instructions.md", _INSTRUCTION.replace(_RULE, "SUB RULE"))
    ana.write("sub/CLAUDE.md", "# Sub\n")
    ana.write("sub/apm.yml", "name: sub\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.commit_push("second project")
    bob = world.dev("bob", harness="claude")

    root = bob.apm("compile")
    sub = subprocess.run(
        [*driver_command("engine"), "compile"],
        cwd=bob.project / "sub",
        env=driver_env(bob.env, "engine"),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    again = bob.apm("compile")

    args = (_args(bob, root), sub.returncode, sub.stdout[-2000:], _args(bob, again))
    assert root.returncode == 0 and sub.returncode == 0 and again.returncode == 0, args
    assert _RULE in (bob.project / _LOCAL).read_text(encoding="utf-8"), args
    assert "SUB RULE" in (bob.project / "sub" / _LOCAL).read_text(encoding="utf-8"), args
    block = _exclude_block(bob)
    assert exclude_pattern(_LOCAL) in block, (block, args)
    assert exclude_pattern(f"sub/{_LOCAL}") in block, (block, args)
    assert not [line for line in bob.status() if _LOCAL in line], (bob.status(), args)


def test_an_unreadable_personal_file_stays_excluded_and_named_on_removal(
    tmp_path: Path,
) -> None:
    # Edited into non-UTF-8 after the compile: removal cannot find APM's section, so
    # the file, its record and its exclude line all stay, and the file is named.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    local = bob.project / _LOCAL
    local.write_bytes(local.read_bytes() + b"my notes \xff\xfe\n")
    before = local.read_bytes()

    removed = bob.apm("targets", "remove", "claude", "--local")

    args = _args(bob, removed)
    assert removed.returncode == 0, args
    assert local.read_bytes() == before, args
    assert exclude_pattern(_LOCAL) in _exclude_block(bob), args
    assert _LOCAL in removed.stdout + removed.stderr, args


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_the_personal_file_is_never_written_before_git_excludes_it(tmp_path: Path) -> None:
    # An exclude file APM refuses to update (a link, FN7M0): the personal file is not
    # written, so there is never a moment where git add -A would stage it. The compile
    # still succeeds and names the file; the linked file keeps its bytes.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    exclude = bob.project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    elsewhere = tmp_path / "elsewhere-exclude"
    elsewhere.write_bytes(b"# mine\n")
    if exclude.exists():
        exclude.unlink()
    exclude.symlink_to(elsewhere)
    tracked = _tracked(bob)

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args
    assert elsewhere.read_bytes() == b"# mine\n", args
    assert exclude.is_symlink(), args
    assert _tracked(bob) == tracked, args
    assert _LOCAL in result.stdout + result.stderr, args


def test_foreign_bytes_in_the_exclude_file_are_kept_and_the_personal_file_excluded(
    tmp_path: Path,
) -> None:
    # Non-UTF-8 lines in the exclude file are someone else's: they keep every byte, and
    # APM's block is still added, so the personal file is written and stays out of git.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    exclude = bob.project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_bytes(b"# mine \xff\xfe\n")

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert (bob.project / _LOCAL).is_file(), args
    assert exclude.read_bytes().startswith(b"# mine \xff\xfe\n"), args
    assert exclude_pattern(_LOCAL) in _exclude_block(bob), args
    assert not [line for line in bob.status() if _LOCAL in line], (bob.status(), args)


def test_watch_mode_refuses_a_personal_target(tmp_path: Path) -> None:
    # team [cursor]: --watch --target claude would compile the team file CLAUDE.md and
    # never refresh CLAUDE.local.md, so it is refused before anything is written.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="cursor")
    before = bob.snapshot()

    try:
        result = subprocess.run(
            [*apm_command(env=bob.env), "compile", "--watch", "--target", "claude"],
            cwd=bob.project,
            env=dict(bob.env),
            capture_output=True,
            text=True,
            timeout=_BLOCKED_FOR_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("compile --watch --target claude started watching a personal target")

    args = (result.returncode, result.stdout[-3000:], result.stderr[-3000:])
    assert result.returncode != 0, args
    assert "--watch" in result.stdout + result.stderr, args
    assert bob.snapshot() == before, args


@pytest.mark.skipif(sys.platform == "win32", reason="bash lifecycle command")
def test_a_personal_only_target_runs_the_pre_compile_scripts(tmp_path: Path) -> None:
    # The scripts that generate instructions run before the personal render too.
    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write("gen/generated.md", '---\napplyTo: "**"\n---\nGenerated rule.\n')
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [cursor]\n"
        "lifecycle:\n  pre-compile:\n    - type: command\n"
        '      bash: "cp gen/generated.md .apm/instructions/generated.instructions.md"\n',
    )
    ana.write(".gitignore", "apm_modules/\n.apm/instructions/generated.instructions.md\n")
    ana.commit_push("generated instructions")
    bob = world.dev("bob", harness="cursor")
    trusted = bob.apm("lifecycle", "trust")
    assert trusted.returncode == 0, _args(bob, trusted)

    result = bob.apm("compile", "--target", "claude")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert "Generated rule." in (bob.project / _LOCAL).read_text(encoding="utf-8"), args


def test_a_context_link_in_the_personal_file_resolves_from_the_project(tmp_path: Path) -> None:
    # The instruction links ../context/rules.context.md from its own folder; in the
    # root-level CLAUDE.local.md that path would point outside the project.
    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write(".apm/context/rules.context.md", "---\ndescription: Rules\n---\nShared rules.\n")
    ana.write(
        ".apm/instructions/team.instructions.md",
        _INSTRUCTION + "See [rules](../context/rules.context.md).\n",
    )
    ana.commit_push("linked context")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    text = (bob.project / _LOCAL).read_text(encoding="utf-8")
    assert "(../context/rules.context.md)" not in text, (text, args)


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX git shim on PATH")
def test_no_personal_file_is_written_when_git_cannot_name_its_exclude_file(
    tmp_path: Path,
) -> None:
    # git rev-parse --git-common-dir fails: APM cannot keep the file out of git, so
    # it writes nothing and says why, rather than a stageable "kept out of git" file.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    _fail_git(bob, tmp_path, "--git-common-dir")
    tracked = _tracked(bob)

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args
    assert _tracked(bob) == tracked, args
    assert _LOCAL in result.stdout + result.stderr, args


def test_removal_keeps_the_exclusion_while_your_notes_remain(tmp_path: Path) -> None:
    # Your own lines outside APM's section stay in CLAUDE.local.md after removal, so
    # the file stays out of git: git add -A never stages your private notes.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    local = bob.project / _LOCAL
    local.write_text(local.read_text(encoding="utf-8") + "my private notes\n", encoding="utf-8")

    removed = bob.apm("targets", "remove", "claude", "--local")

    args = _args(bob, removed)
    assert removed.returncode == 0, args
    assert local.read_text(encoding="utf-8") == "my private notes\n", args
    assert exclude_pattern(_LOCAL) in _exclude_block(bob), args
    assert _LOCAL not in bob.git("status", "--porcelain", "--untracked-files=all").stdout, args


def test_the_manifest_resolve_links_setting_is_honoured(tmp_path: Path) -> None:
    # compilation.resolve_links: false in apm.yml leaves links as written, in the
    # personal file exactly as in the team compile.
    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write(".apm/context/rules.context.md", "---\ndescription: Rules\n---\nShared rules.\n")
    ana.write(
        ".apm/instructions/team.instructions.md",
        _INSTRUCTION + "See [rules](../context/rules.context.md).\n",
    )
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [cursor]\ncompilation:\n  resolve_links: false\n",
    )
    ana.commit_push("links left as written")
    bob = world.dev("bob", harness="claude")

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    text = (bob.project / _LOCAL).read_text(encoding="utf-8")
    assert "[rules](../context/rules.context.md)" in text, (text, args)


def test_a_compile_with_no_instructions_left_takes_out_the_stale_section(
    tmp_path: Path,
) -> None:
    # Every instruction is gone: the old section must not stay active.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    assert (bob.project / _LOCAL).is_file(), _args(bob, first)
    (bob.project / ".apm" / "instructions" / "team.instructions.md").unlink()

    result = bob.apm("compile", "--clean")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args


def _fail_git(dev: Dev, tmp_path: Path, word: str) -> None:
    """Put a git first on *dev*'s PATH that exits 128 for any call naming *word*."""
    import shutil

    shim = tmp_path / "git-shim"
    shim.mkdir()
    real = shutil.which("git", path=dev.env.get("PATH"))
    assert real is not None
    (shim / "git").write_text(
        "#!/bin/sh\n"
        f'for arg in "$@"; do [ "$arg" = {word} ] && exit 128; done\n'
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    (shim / "git").chmod(0o755)
    dev.env["PATH"] = f"{shim}{os.pathsep}{dev.env.get('PATH', '')}"


def test_a_gitignore_that_un_ignores_the_file_stops_the_write(tmp_path: Path) -> None:
    # The team's .gitignore says !CLAUDE.local.md, which beats .git/info/exclude: the
    # file would be stageable, so it is not written and one line says why.
    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write(".gitignore", "apm_modules/\n!CLAUDE.local.md\n")
    ana.commit_push("un-ignore CLAUDE.local.md")
    bob = world.dev("bob", harness="claude")
    tracked = _tracked(bob)

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args
    assert _tracked(bob) == tracked, args
    assert _LOCAL in result.stdout + result.stderr, args


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX git shim on PATH")
def test_no_personal_file_is_written_when_git_cannot_say_what_it_tracks(
    tmp_path: Path,
) -> None:
    # git ls-files fails: APM cannot tell a tracked file from a personal one, so it
    # writes no personal file and says why (never read as "nothing tracked").
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    _fail_git(bob, tmp_path, "ls-files")

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args
    assert "git could not report which files it tracks" in result.stdout + result.stderr, args


def test_an_edited_section_kept_when_no_instruction_is_left_is_named(tmp_path: Path) -> None:
    # The last instruction is gone, but you edited APM's section: it is kept and named.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    first = bob.apm("compile")
    assert first.returncode == 0, _args(bob, first)
    local = bob.project / _LOCAL
    edited = local.read_text(encoding="utf-8").replace(_RULE, f"{_RULE} (my tweak)")
    local.write_text(edited, encoding="utf-8")
    (bob.project / ".apm" / "instructions" / "team.instructions.md").unlink()

    result = bob.apm("compile", "--clean")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert local.read_text(encoding="utf-8") == edited, args
    assert _LOCAL in result.stdout + result.stderr, args


@pytest.mark.parametrize("constitution", ["with", "without"])
def test_the_personal_file_carries_the_constitution_as_the_team_compile_does(
    tmp_path: Path, constitution: str
) -> None:
    # The team compile injects .specify/memory/constitution.md by default and not with
    # --no-constitution; the personal file follows the same switch.
    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write(".specify/memory/constitution.md", "# Constitution\nNever skip the review.\n")
    ana.commit_push("a constitution")
    bob = world.dev("bob", harness="claude")
    flag = () if constitution == "with" else ("--no-constitution",)

    result = bob.apm("compile", *flag)

    args = _args(bob, result)
    assert result.returncode == 0, args
    text = (bob.project / _LOCAL).read_text(encoding="utf-8")
    assert _RULE in text, (text, args)
    assert ("Never skip the review." in text) == (constitution == "with"), (text, args)


def test_a_moved_project_keeps_only_its_new_path_out_of_git(tmp_path: Path) -> None:
    # sub/ compiles a personal CLAUDE.local.md, then the project folder moves to moved/:
    # the next compile there excludes moved/CLAUDE.local.md and drops the stale sub/ line.
    from tests.lifecycle.driver import driver_command, driver_env

    world = TeamWorld(tmp_path)
    ana = _team(world)
    ana.write("sub/.apm/instructions/sub.instructions.md", _INSTRUCTION.replace(_RULE, "SUB RULE"))
    ana.write("sub/CLAUDE.md", "# Sub\n")
    ana.write("sub/apm.yml", "name: sub\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.commit_push("second project")
    bob = world.dev("bob", harness="claude")

    def compile_in(folder: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*driver_command("engine"), "compile"],
            cwd=bob.project / folder,
            env=driver_env(bob.env, "engine"),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    first = compile_in("sub")
    assert first.returncode == 0, first.stdout[-2000:]
    assert (bob.project / "sub" / _LOCAL).is_file(), first.stdout[-2000:]
    bob.git("mv", "sub", "moved")  # the project's tracked files move with it

    again = compile_in("moved")

    args = (again.returncode, again.stdout[-2000:], again.stderr[-2000:])
    assert again.returncode == 0, args
    block = _exclude_block(bob)
    assert exclude_pattern(f"moved/{_LOCAL}") in block, (block, args)
    assert exclude_pattern(f"sub/{_LOCAL}") not in block, (block, args)
    assert not [line for line in bob.status() if _LOCAL in line], (bob.status(), args)
    # Every row this PR writes is bound to its project (the worktree-path fallback is
    # for rows recorded before that rule only).
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    rows = state["instructions"]["files"]
    assert set(rows) == {f"moved/{_LOCAL}"}, rows
    assert all(isinstance(row.get("root"), list) and row["root"] for row in rows.values()), rows


def test_two_projects_that_swap_folders_each_keep_their_record_and_exclusion(
    tmp_path: Path,
) -> None:
    # #6761 review (personal_instructions.py:440): projects a/ and b/ each compile a
    # personal CLAUDE.local.md, then swap folders. Compiling in a/ (now project b) never
    # takes project a's record: both files stay out of git, each row keeps its project.
    from tests.lifecycle.driver import driver_command, driver_env

    world = TeamWorld(tmp_path)
    ana = _team(world)
    for folder in ("a", "b"):
        rule = _INSTRUCTION.replace(_RULE, f"{folder.upper()} RULE")
        ana.write(f"{folder}/.apm/instructions/{folder}.instructions.md", rule)
        ana.write(f"{folder}/CLAUDE.md", f"# {folder}\n")
        ana.write(f"{folder}/apm.yml", f"name: {folder}\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.commit_push("two projects")
    bob = world.dev("bob", harness="claude")

    def compile_in(folder: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*driver_command("engine"), "compile"],
            cwd=bob.project / folder,
            env=driver_env(bob.env, "engine"),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    def rows() -> dict:
        path = bob.project / ".git" / "apm" / "harness-overlay.json"
        return json.loads(path.read_text("utf-8"))["instructions"]["files"]

    for folder in ("a", "b"):
        first = compile_in(folder)
        assert first.returncode == 0, first.stdout[-2000:]
    identity = {key: row["root"] for key, row in rows().items()}
    bob.git("mv", "a", "swap")
    bob.git("mv", "b", "a")
    bob.git("mv", "swap", "b")

    in_a = compile_in("a")  # project b, now at a/

    args = (in_a.returncode, in_a.stdout[-2000:], in_a.stderr[-2000:])
    assert in_a.returncode == 0, args
    block = _exclude_block(bob)
    for folder in ("a", "b"):
        assert exclude_pattern(f"{folder}/{_LOCAL}") in block, (folder, block, args)
    assert not [line for line in bob.status() if _LOCAL in line], (bob.status(), args)
    assert "B RULE" in (bob.project / "a" / _LOCAL).read_text(encoding="utf-8"), args
    assert "A RULE" in (bob.project / "b" / _LOCAL).read_text(encoding="utf-8"), args
    swapped = {key: row["root"] for key, row in rows().items()}
    assert swapped == {
        f"a/{_LOCAL}": identity[f"b/{_LOCAL}"],
        f"b/{_LOCAL}": identity[f"a/{_LOCAL}"],
    }, (swapped, identity)

    in_b = compile_in("b")  # project a, now at b/

    assert in_b.returncode == 0, in_b.stdout[-2000:]
    assert {key: row["root"] for key, row in rows().items()} == swapped
    assert not [line for line in bob.status() if _LOCAL in line], bob.status()


def test_three_projects_rotated_then_one_retired_keep_every_personal_file_out_of_git(
    tmp_path: Path,
) -> None:
    # #6761 review (personal_instructions.py:485): P (a/), Q (b/) and R (c/) rotate to
    # b/, c/ and a/; R then removes its personal Claude at a/. R's row leaves c/, where
    # Q now lives, so Q's row moves there; that empties b/, where P now lives, so P's
    # row follows too. Every handoff chains, and no personal file becomes stageable.
    from tests.lifecycle.driver import driver_command, driver_env

    world = TeamWorld(tmp_path)
    ana = _team(world)
    for folder in ("a", "b", "c"):
        rule = _INSTRUCTION.replace(_RULE, f"{folder.upper()} RULE")
        ana.write(f"{folder}/.apm/instructions/{folder}.instructions.md", rule)
        ana.write(f"{folder}/CLAUDE.md", f"# {folder}\n")
        ana.write(f"{folder}/apm.yml", f"name: {folder}\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.commit_push("three projects")
    bob = world.dev("bob", harness="claude")

    def run_in(folder: str, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*driver_command("engine"), *argv],
            cwd=bob.project / folder,
            env=driver_env(bob.env, "engine"),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    def rows() -> dict:
        path = bob.project / ".git" / "apm" / "harness-overlay.json"
        return json.loads(path.read_text("utf-8"))["instructions"]["files"]

    for folder in ("a", "b", "c"):
        first = run_in(folder, "compile")
        assert first.returncode == 0, first.stdout[-2000:]
    recorded = rows()
    bob.git("mv", "a", "parked")
    bob.git("mv", "c", "a")
    bob.git("mv", "b", "c")
    bob.git("mv", "parked", "b")

    retired = run_in("a", "targets", "remove", "claude", "--local")  # project R

    args = (retired.returncode, (retired.stdout + retired.stderr)[-3000:])
    assert retired.returncode == 0, args
    block = _exclude_block(bob)
    for folder in ("b", "c"):
        assert exclude_pattern(f"{folder}/{_LOCAL}") in block, (folder, block, args)
    assert not [line for line in bob.status() if _LOCAL in line], (bob.status(), args)
    assert rows()[f"b/{_LOCAL}"]["root"] == recorded[f"a/{_LOCAL}"]["root"], (rows(), args)
    assert rows()[f"c/{_LOCAL}"]["root"] == recorded[f"b/{_LOCAL}"]["root"], (rows(), args)
    assert f"a/{_LOCAL}" not in rows(), (rows(), args)
    assert not (bob.project / "a" / _LOCAL).exists(), args


@pytest.mark.parametrize("then", ["compile", "retire"])
def test_a_project_moved_onto_another_projects_path_never_takes_its_record(
    tmp_path: Path, then: str
) -> None:
    # #6761 review (QL): b/ moves to c/ and a/ moves into b/ (no swap). Compiling in b/
    # (project a) finds project b's row at b/, but b no longer lives at a/: b's row is
    # kept untouched and the collision named, never re-keyed onto the wrong project.
    from tests.lifecycle.driver import driver_command, driver_env

    world = TeamWorld(tmp_path)
    ana = _team(world)
    for folder in ("a", "b"):
        rule = _INSTRUCTION.replace(_RULE, f"{folder.upper()} RULE")
        ana.write(f"{folder}/.apm/instructions/{folder}.instructions.md", rule)
        ana.write(f"{folder}/CLAUDE.md", f"# {folder}\n")
        ana.write(f"{folder}/apm.yml", f"name: {folder}\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.commit_push("two projects")
    bob = world.dev("bob", harness="claude")

    def compile_in(folder: str, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [*driver_command("engine"), *(argv or ("compile",))],
            cwd=bob.project / folder,
            env=driver_env(bob.env, "engine"),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

    def rows() -> dict:
        path = bob.project / ".git" / "apm" / "harness-overlay.json"
        return json.loads(path.read_text("utf-8"))["instructions"]["files"]

    for folder in ("a", "b"):
        first = compile_in(folder)
        assert first.returncode == 0, first.stdout[-2000:]
    recorded = rows()
    bob.git("mv", "b", "c")
    bob.git("mv", "a", "b")

    moved = compile_in("b")  # project a, now at b/

    output = moved.stdout + moved.stderr
    args = (moved.returncode, output[-3000:])
    assert moved.returncode == 0, args
    assert rows()[f"b/{_LOCAL}"] == recorded[f"b/{_LOCAL}"], (rows(), args)
    assert rows()[f"a/{_LOCAL}"]["root"] == recorded[f"a/{_LOCAL}"]["root"], (rows(), args)
    assert f"record for b/{_LOCAL} was kept" in " ".join(output.split()), args
    assert exclude_pattern(f"b/{_LOCAL}") in _exclude_block(bob), args

    # #6761 review (personal_instructions.py:454, :479): project b compiles at c/ next,
    # or removes its personal Claude there, which deletes its only row. Either way its
    # row leaves b/, where project a now lives, so a's row follows a onto b/: a's
    # personal file stays out of git and each row stays on its own project.
    argv = ("compile",) if then == "compile" else ("targets", "remove", "claude", "--local")
    in_c = compile_in("c", *argv)

    args = (in_c.returncode, (in_c.stdout + in_c.stderr)[-3000:])
    assert in_c.returncode == 0, args
    block = _exclude_block(bob)
    assert exclude_pattern(f"b/{_LOCAL}") in block, (block, args)
    assert not [line for line in bob.status() if _LOCAL in line], (bob.status(), args)
    assert rows()[f"b/{_LOCAL}"]["root"] == recorded[f"a/{_LOCAL}"]["root"], (rows(), args)
    if then == "compile":
        assert exclude_pattern(f"c/{_LOCAL}") in block, (block, args)
        assert rows()[f"c/{_LOCAL}"]["root"] == recorded[f"b/{_LOCAL}"]["root"], (rows(), args)
    else:
        assert not (bob.project / "c" / _LOCAL).exists(), args
        assert f"c/{_LOCAL}" not in rows(), (rows(), args)


def test_a_lock_claim_in_another_spelling_keeps_compile_off_the_teams_file(
    tmp_path: Path,
) -> None:
    # The lock claims ./CLAUDE.local.md (another spelling of the same path) and the
    # team's file is absent: the claim makes it the team's, so compile writes no
    # personal file there, adds no exclude line for it and names the path.
    world = TeamWorld(tmp_path)
    _team(world)
    bob = world.dev("bob", harness="claude")
    bob.write(
        "apm.lock.yaml",
        "lockfile_version: '1'\ngenerated_at: '2025-01-01T00:00:00Z'\ndependencies:\n"
        "  - repo_url: owner/repo\n    resolved_ref: v1.0.0\n    deployed_files:\n"
        f"      - ./{_LOCAL}\n",
    )

    result = bob.apm("compile")

    args = _args(bob, result)
    assert result.returncode == 0, args
    assert not (bob.project / _LOCAL).exists(), args
    assert exclude_pattern(_LOCAL) not in _exclude_block(bob), args
    assert _LOCAL in result.stdout + result.stderr, args


class _In:
    """*dev* working in the project folder *folder* of its checkout."""

    def __init__(self, dev: Dev, folder: str) -> None:
        self._dev = dev
        self.project = dev.project / folder

    def __getattr__(self, name: str):
        return getattr(self._dev, name)


def _subproject_bob(world: TeamWorld) -> Dev:
    """The team project lives in sub/; bob's personal Claude compiles it there."""
    from tests.lifecycle import driver

    ana = world.dev("ana", harness="cursor")
    ana.write("sub/.gitignore", "apm_modules/\n")
    ana.write("sub/.apm/instructions/team.instructions.md", _INSTRUCTION)
    ana.write("sub/apm.yml", "name: team\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("sub/CLAUDE.md", "# Team\n")
    setup = driver.run(_In(ana, "sub"), ("compile",))
    assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup in sub/")
    bob = world.dev("bob", harness="claude")
    bob.env.pop("CI", None)  # a personal compile runs off CI only: never a vacuous pass
    first = driver.run(_In(bob, "sub"), ("compile",))
    assert first.returncode == 0, _args(bob, first)
    assert (bob.project / "sub" / _LOCAL).is_file(), _args(bob, first)
    return bob


def _move(bob: Dev) -> None:
    """bob moves the team project sub/ to moved/ with git; his personal file moves too."""
    bob.git("mv", "sub", "moved")
    bob.git("commit", "--quiet", "-m", "move the project")
    assert (bob.project / "moved" / _LOCAL).is_file()


def _recorded(bob: Dev) -> set[str]:
    """The worktree paths of the personal instruction record, as stored."""
    state = json.loads((bob.project / ".git" / "apm" / "harness-overlay.json").read_text("utf-8"))
    return set(state.get("instructions", {}).get("files", {}))


def _staged_personal(dev: Dev) -> list[str]:
    """What ``git add -A`` would stage of a personal instruction file (dry run)."""
    staged = dev.git("add", "-A", "--dry-run").stdout.splitlines()
    return [line for line in staged if _LOCAL in line]


def test_a_moved_subproject_keeps_its_personal_file_out_of_git(tmp_path: Path) -> None:
    """Privacy (#6672 record, rehomed like receipt rows): bob moves the team project
    sub/ to moved/ with git. The next install, and compile, exclude moved/CLAUDE.local.md
    and drop the stale /sub/ line; git add -A stages nothing personal. Before any apm
    command runs, git still holds the old line: the next install or compile fixes it."""
    from tests.lifecycle import driver

    world = TeamWorld(tmp_path)
    bob = _subproject_bob(world)
    _move(bob)

    for command in ("install", "compile"):
        result = driver.run(_In(bob, "moved"), (command,))

        args = _args(bob, result)
        assert result.returncode == 0, args
        block = _exclude_block(bob)
        assert exclude_pattern(f"moved/{_LOCAL}") in block, (command, block, args)
        assert exclude_pattern(f"sub/{_LOCAL}") not in block, (command, block, args)
        ignored = bob.git("check-ignore", "-q", f"moved/{_LOCAL}", check=False)
        assert ignored.returncode == 0, (command, block, args)
        assert _staged_personal(bob) == [], (command, bob.status(), args)


def test_an_unmoved_subproject_keeps_its_exclude_byte_for_byte(tmp_path: Path) -> None:
    """Control: without a move, the personal file keeps its one exact line, and a second
    install leaves the exclude file byte for byte."""
    from tests.lifecycle import driver

    world = TeamWorld(tmp_path)
    bob = _subproject_bob(world)
    exclude = bob.project / ".git" / "info" / "exclude"
    first = driver.run(_In(bob, "sub"), ("install",))
    before = exclude.read_bytes()

    result = driver.run(_In(bob, "sub"), ("install",))

    args = (_args(bob, first), _args(bob, result))
    assert first.returncode == 0 and result.returncode == 0, args
    assert exclude.read_bytes() == before, args
    personal = [line for line in _exclude_block(bob) if _LOCAL in line]
    assert personal == [exclude_pattern(f"sub/{_LOCAL}")], (personal, args)
    assert bob.git("check-ignore", "-q", f"sub/{_LOCAL}", check=False).returncode == 0, args
    assert _staged_personal(bob) == [], (bob.status(), args)


def test_a_refused_install_in_a_moved_subproject_only_re_covers_its_personal_file(
    tmp_path: Path, lifecycle_world
) -> None:
    """Law C with QL's carve-out (#7040): after the move the personal file is already
    exposed, so a policy-refused install there may re-cover it inside APM's own exclude
    block, and writes nothing else: the user's exclude lines stay byte for byte and the
    record is re-keyed only once an install commits (the next one that succeeds)."""
    import yaml

    from tests.lifecycle import driver

    world = TeamWorld(tmp_path, base=lifecycle_world)
    bob = _subproject_bob(world)
    _move(bob)
    tree = world.root / "policy-src"
    tree.mkdir()
    policy = {"name": "p", "version": "1.0", "enforcement": "block"}
    policy["unmanaged_files"] = {"action": "deny"}
    (tree / "apm-policy.yml").write_text(yaml.safe_dump(policy), encoding="utf-8")
    world.base.services.publish("policy-moved/.github", tree, tag=None)
    bob.git("remote", "set-url", "origin", "https://github.com/policy-moved/consumer.git")
    hand = bob.project / "moved" / ".github" / "instructions" / "hand.instructions.md"
    hand.parent.mkdir(parents=True)
    hand.write_text('---\napplyTo: "**"\n---\n\nWritten by hand.\n', encoding="utf-8")

    exclude = bob.project / ".git" / "info" / "exclude"
    mine = "# my own line\n/mine.txt\n"
    exclude.write_bytes(exclude.read_bytes() + mine.encode("utf-8"))

    refused = driver.run(_In(bob, "moved"), ("install",))

    args = _args(bob, refused)
    assert refused.returncode == 1, args
    assert exclude_pattern(f"moved/{_LOCAL}") in _exclude_block(bob), args
    assert exclude.read_bytes().decode("utf-8").endswith(mine), args
    assert "hand.instructions.md" in refused.stdout + refused.stderr, args
    assert _recorded(bob) == {f"sub/{_LOCAL}"}, args
    hand.unlink()
    again = driver.run(_In(bob, "moved"), ("install",))
    assert again.returncode == 0, _args(bob, again)
    assert _recorded(bob) == {f"moved/{_LOCAL}"}, _args(bob, again)
