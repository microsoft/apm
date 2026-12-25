"""The personal harness overlay owner: source order, per-clone choice, joint plan (#5955)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.install import harness_overlay as overlay
from apm_cli.install.harness_overlay import PersonalChoice, PlannedOutput

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I5")]


def _repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
    return root


def _commit(root: Path, relative: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", relative], check=True)


_HOST_ROOT = Path(__file__).resolve().parents[2]


def _host_exclude() -> Path | None:
    git = _HOST_ROOT / ".git"
    if git.is_dir():
        return git / "info" / "exclude"
    if git.is_file():  # a worktree: its exclude lives in the common git dir
        pointer = git.read_text(encoding="utf-8").split(":", 1)[1].strip()
        return (_HOST_ROOT / pointer).resolve().parents[1] / "info" / "exclude"
    return None


@pytest.fixture(autouse=True)
def host_safe_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """No cell may touch the git dir of the clone the suite runs in (QL host safety).

    Inherited GIT_* routing is dropped and git discovery stops at tmp_path; the
    host clone's shared info/exclude must keep its bytes.
    """
    import os

    for name in [n for n in os.environ if n.startswith("GIT_")]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("HOME", str(tmp_path / "host-home"))
    exclude = _host_exclude()
    before = exclude.read_bytes() if exclude is not None and exclude.is_file() else None
    yield
    after = exclude.read_bytes() if exclude is not None and exclude.is_file() else None
    assert after == before, f"a cell changed the host clone's exclude file {exclude}"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    return home


def _out(destination: str, digest: str = "a", **kw) -> PlannedOutput:
    return PlannedOutput(
        harness=kw.pop("harness", "cursor"), destination=destination, digest=digest, **kw
    )


def test_a_tracked_project_folder_is_the_teams_signal_never_a_personal_one(
    tmp_path: Path, home: Path
) -> None:
    project = _repo(tmp_path / "p")
    _commit(project, ".claude/settings.json")
    (project / ".cursor").mkdir()

    choice = overlay.personal_choice(project, env={}, home=home)

    assert choice == PersonalChoice(("cursor",), overlay.SOURCE_UNTRACKED)
    assert not overlay.state_path(project).exists()  # probing saves nothing


def test_the_saved_choice_lives_in_this_worktrees_git_dir(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")

    path = overlay.save_choice(project, ["cursor", "cursor"])

    assert path == (project / ".git" / "apm" / "harness-overlay.json")
    assert overlay.read_saved_choice(project) == ("cursor",)
    assert (
        subprocess.run(
            ["git", "-C", str(project), "status", "--porcelain"], capture_output=True, text=True
        ).stdout
        == ""
    )


def _exclude(root: Path) -> Path:
    # A git template dir without info/ (host config) must not fail the setup.
    (root / ".git" / "info").mkdir(parents=True, exist_ok=True)
    return root / ".git" / "info" / "exclude"


def test_personal_files_get_one_block_of_exact_anchored_paths(tmp_path: Path) -> None:
    project = _repo(tmp_path / "p")
    foreign = "# the user's own line\n*.log\n"
    _exclude(project).write_text(foreign, encoding="utf-8")
    (project / ".cursor" / "rules").mkdir(parents=True)
    (project / ".cursor" / "rules" / "r.mdc").write_text("x\n", encoding="utf-8")

    overlay.sync_exclude(project, [".cursor/rules/r.mdc"])

    text = _exclude(project).read_text(encoding="utf-8")
    key = project.resolve().as_posix()
    assert text == (
        f"{foreign}{overlay.BLOCK_START}{key}\n/.cursor/rules/r.mdc\n{overlay.BLOCK_END}{key}\n"
    )
    status = subprocess.run(
        ["git", "-C", str(project), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
    ).stdout
    assert status == ""


def test_rewriting_the_same_files_changes_no_bytes_and_an_empty_set_drops_the_block(
    tmp_path: Path,
) -> None:
    project = _repo(tmp_path / "p")
    original = "*.log"  # no trailing newline: kept exactly
    _exclude(project).write_text(original, encoding="utf-8")
    overlay.sync_exclude(project, [".cursor/a.mdc"])
    once = _exclude(project).read_bytes()

    overlay.sync_exclude(project, [".cursor/a.mdc"])
    assert _exclude(project).read_bytes() == once

    overlay.sync_exclude(project, [])
    assert _exclude(project).read_text(encoding="utf-8") == original + "\n"


def test_each_worktree_keeps_its_own_block_in_the_shared_exclude(tmp_path: Path) -> None:
    main = _repo(tmp_path / "main")
    _commit(main, "README.md")
    subprocess.run(
        [
            "git",
            "-C",
            str(main),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qm",
            "init",
        ],
        check=True,
    )
    other = tmp_path / "other"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(other)], check=True)
    overlay.sync_exclude(main, [".cursor/main.mdc"])
    main_block = _exclude(main).read_text(encoding="utf-8")

    overlay.sync_exclude(other, [".claude/other.md"])
    overlay.sync_exclude(other, [])

    assert _exclude(main).read_text(encoding="utf-8") == main_block


def test_crlf_foreign_lines_and_a_sibling_block_keep_every_byte(tmp_path: Path) -> None:
    """Thread 10: an exclude file saved with CRLF keeps its foreign lines and a sibling
    worktree's block byte for byte while this worktree's block comes and goes."""
    project = _repo(tmp_path / "p")
    sibling = (tmp_path / "sibling").as_posix()
    original = (
        b"# the user's own line\r\n*.log\r\n"
        + f"{overlay.BLOCK_START}{sibling}\r\n/.cursor/s.mdc\r\n{overlay.BLOCK_END}{sibling}\r\n".encode()
    )
    _exclude(project).parent.mkdir(parents=True, exist_ok=True)
    _exclude(project).write_bytes(original)

    overlay.sync_exclude(project, [".cursor/a.mdc"])
    added = _exclude(project).read_bytes()
    overlay.sync_exclude(project, [])

    assert added.startswith(original), added
    assert _exclude(project).read_bytes() == original


def test_a_tracked_destination_is_named_with_its_fix(tmp_path: Path) -> None:
    project = _repo(tmp_path / "p")
    _commit(project, ".agents/skills/review/SKILL.md")
    mine = _out(".agents/skills/review/SKILL.md", skill="review")
    tracked = overlay.tracked_paths(project, [mine.destination, ".cursor/x.mdc"])

    plan = overlay.plan_personal([], [mine], team_harnesses=["claude"], tracked=tracked)

    assert tracked == {".agents/skills/review/SKILL.md"}
    assert (project / mine.destination).read_text(encoding="utf-8") == "x\n"
    assert overlay.withheld_lines(plan) == [
        "Not written for your cursor: .agents/skills/review/SKILL.md "
        "(git tracks it; to share it, run: apm targets add cursor)"
    ]


def _written(root: Path, relative: str, text: str = "mine\n") -> overlay.ReceiptEntry:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return overlay.ReceiptEntry("cursor", overlay.file_digest(path))


def test_an_install_without_overlay_state_reads_nothing_for_the_pull_risk_warning(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL on #6840 (cost): with no personal harness and no overlay state file, deciding
    whether to run the pull-risk warning costs two stats (the per-clone folder and the
    state file) and opens nothing under .git/apm."""
    import builtins
    import os

    from apm_cli.install.overlay_pull_risk import personal_state_present

    repo = _repo(tmp_path / "repo")
    apm_dir = os.fspath(repo / ".git" / "apm")
    stats: list[str] = []
    opens: list[str] = []
    real_stat, real_os_open, real_open = os.stat, os.open, builtins.open

    def counted_stat(path, *args, **kwargs):
        if isinstance(path, (str, bytes, os.PathLike)) and os.fspath(path).startswith(apm_dir):
            stats.append(os.fspath(path))
        return real_stat(path, *args, **kwargs)

    def counted_os_open(path, *args, **kwargs):
        if isinstance(path, (str, bytes, os.PathLike)) and os.fspath(path).startswith(apm_dir):
            opens.append(os.fspath(path))
        return real_os_open(path, *args, **kwargs)

    def counted_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.fspath(file).startswith(apm_dir):
            opens.append(os.fspath(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(os, "stat", counted_stat)
    monkeypatch.setattr(os, "open", counted_os_open)
    monkeypatch.setattr(builtins, "open", counted_open)

    present = personal_state_present(repo)

    monkeypatch.undo()
    assert present is False
    # One stat of the per-clone folder (state_path), one of the state file (is_file).
    assert [Path(p).name for p in stats] == ["apm", "harness-overlay.json"], stats
    assert opens == [], opens
    assert not (repo / ".git" / "apm").exists()


def test_retire_removes_only_unchanged_personal_files_and_keeps_edited_ones(
    tmp_path: Path, home: Path
) -> None:
    project = _repo(tmp_path / "p")
    team = _written(project, ".claude/skills/review/SKILL.md", "team\n")
    receipt = {
        ".cursor/rules/a.mdc": _written(project, ".cursor/rules/a.mdc"),
        ".cursor/rules/b.mdc": _written(project, ".cursor/rules/b.mdc"),
        ".cursor/gone.mdc": overlay.ReceiptEntry("cursor", "0" * 64),
    }
    overlay.save_receipt(project, receipt)
    (project / ".cursor/rules/b.mdc").write_text("edited by me\n", encoding="utf-8")

    result = overlay.retire_personal(project, keep=[])

    assert result == overlay.RetireResult((".cursor/rules/a.mdc",), (".cursor/rules/b.mdc",))
    assert not (project / ".cursor/rules/a.mdc").exists()
    assert (project / ".cursor/rules/b.mdc").read_text(encoding="utf-8") == "edited by me\n"
    assert overlay.file_digest(project / ".claude/skills/review/SKILL.md") == team.sha256
    assert set(overlay.load_receipt(project)) == {".cursor/rules/b.mdc"}
    assert "/.cursor/rules/b.mdc" in _exclude(project).read_text(encoding="utf-8")


@pytest.mark.windows_compat
@pytest.mark.parametrize("copy", ["unchanged", "edited"])
def test_retirement_compares_a_crlf_personal_file_by_its_receipt_digest(
    tmp_path: Path, home: Path, copy: str
) -> None:
    """#6846 (overlay_state:380): a receipt records the canonical digest (CRLF read as
    LF), so retirement compares through the same owner. An unchanged CRLF personal file
    retires with its receipt row and exclude line; an edited one is still kept."""
    project = _repo(tmp_path / "p")
    target = ".cursor/rules/a.mdc"
    path = project / target
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"line one\r\nline two\r\n")
    overlay.save_receipt(
        project, {target: overlay.ReceiptEntry("cursor", overlay.file_digest(path))}
    )
    if copy == "edited":
        path.write_bytes(b"line one\r\nline two\r\nmine\r\n")

    result = overlay.retire_personal(project, keep=[])

    if copy == "edited":
        assert result.kept_edited == (target,) and path.is_file(), result
        assert target in overlay.load_receipt(project)
        return
    assert result.deleted == (target,) and not path.exists(), result
    assert target not in overlay.load_receipt(project)
    exclude = _exclude(project)
    assert f"/{target}" not in (exclude.read_text(encoding="utf-8") if exclude.is_file() else "")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes, not root")
def test_a_personal_file_retirement_cannot_read_is_kept_never_dropped_as_missing(
    tmp_path: Path, home: Path
) -> None:
    """#6608 QL FSN04 (data): a denied read is not "missing". The file, its receipt row
    and its exclude line stay, and the kept file is named; only ENOENT means missing."""
    project = _repo(tmp_path / "p")
    target = ".cursor/rules/a.mdc"
    overlay.save_receipt(project, {target: _written(project, target)})
    (project / target).chmod(0)
    try:
        result = overlay.retire_personal(project, keep=[])
    finally:
        (project / target).chmod(0o644)

    assert (project / target).is_file()
    assert target not in result.deleted
    assert target in overlay.load_receipt(project)
    assert f"/{target}" in _exclude(project).read_text(encoding="utf-8")
    assert target in (*result.kept_edited, *result.kept_moved)


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX modes, not root")
def test_a_personal_file_apm_may_not_delete_is_kept_and_the_rest_still_retires(
    tmp_path: Path, home: Path
) -> None:
    """FU-6865a (#6865 review, pinned_delete:74): a hash-verified personal file in a
    folder APM may not write raised PermissionError out of the retire loop, after
    earlier deletes and before the receipt was saved. It is kept with its receipt row
    and exclude line and named, and every other file still retires."""
    project = _repo(tmp_path / "p")
    earlier, denied, later = ".cursor/aa.mdc", ".cursor/rules/a.mdc", ".windsurf/rules/z.md"
    overlay.save_receipt(
        project, {name: _written(project, name) for name in (earlier, denied, later)}
    )
    folder = (project / denied).parent
    folder.chmod(0o500)
    try:
        result = overlay.retire_personal(project, keep=[])
    finally:
        folder.chmod(0o755)

    assert (project / denied).is_file()
    assert not (project / earlier).exists()
    assert not (project / later).exists()
    assert result.deleted == (earlier, later)
    assert result.kept_denied == (denied,)
    # The receipt was saved: rows of files retired before the denial are gone.
    assert set(overlay.load_receipt(project)) == {denied}
    assert f"/{denied}" in _exclude(project).read_text(encoding="utf-8")
    assert [line for line in result.unknown_lines() if denied in line] == [
        f"Kept {denied}: the OS refused to delete it. Close any program that holds it open, "
        "or make it and its folder writable, then run the install again."
    ]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX")
def test_a_fifo_at_a_receipted_path_never_blocks_retirement(tmp_path: Path, home: Path) -> None:
    """#6608 C3f (L1): the held-folder hash opened the file before checking its type, so
    a FIFO where a receipted file was blocked retirement forever. It opens non-blocking:
    the FIFO is not APM's regular file, so it is kept, and the run goes on."""
    import threading

    project = _repo(tmp_path / "p")
    target = ".cursor/rules/a.mdc"
    overlay.save_receipt(project, {target: _written(project, target)})
    (project / target).unlink()
    os.mkfifo(project / target)
    done: list = []
    worker = threading.Thread(
        target=lambda: done.append(overlay.retire_personal(project, keep=[])), daemon=True
    )

    worker.start()
    worker.join(timeout=20)

    assert done, "retirement blocked on a FIFO"
    assert (project / target).exists() and not (project / target).is_file()
    assert target not in done[0].deleted
    # Kept and named like an edited file (QL), and still recorded for the next run.
    assert target in done[0].kept_edited, done[0]
    assert set(overlay.load_receipt(project)) == {target}, done[0]


@pytest.mark.skipif(os.name == "nt", reason="a POSIX symlink stands in for a junction")
@pytest.mark.parametrize("swap_at", range(9), ids=lambda n: f"swap-at-{n}" if n else "control")
def test_a_folder_swapped_for_a_link_mid_retirement_never_deletes_outside(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, swap_at: int
) -> None:
    """#6608 C3e/C3f (QL, security): retirement checks containment and the hash, then
    deletes. A folder on the way (the parent, or an ancestor such as .cursor) swapped
    for a link between those steps redirected the delete to a same-named file outside
    the project. The swap is injected at the Nth filesystem call on that chain
    (os.lstat / os.open, the I/O boundary), so every check-then-act window is tried:
    the outside file always survives byte-identical, and the project's own file is
    either deleted or kept and named. Control (no swap): removed. Cost: one open per
    path component plus one hashed read, per retired file."""
    project = _repo(tmp_path / "p")
    target = ".cursor/rules/a.mdc"
    overlay.save_receipt(project, {target: _written(project, target)})
    outside = tmp_path / "outside"
    (outside / "rules").mkdir(parents=True)
    (outside / "rules" / "a.mdc").write_text("mine\n", encoding="utf-8")
    calls, real_lstat, real_open = [0], os.lstat, os.open

    def on_chain(path) -> bool:
        text = os.fsdecode(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
        return ".cursor" in text or os.path.basename(text) in {"rules", "a.mdc"}

    def counted(real):
        def call(path, *args, **kwargs):
            if swap_at and on_chain(path):
                calls[0] += 1
                if calls[0] == swap_at:
                    (project / ".cursor").rename(project / ".cursor.moved")
                    (project / ".cursor").symlink_to(outside, target_is_directory=True)
            return real(path, *args, **kwargs)

        return call

    monkeypatch.setattr(os, "lstat", counted(real_lstat))
    monkeypatch.setattr(os, "open", counted(real_open))

    result = overlay.retire_personal(project, keep=[])

    monkeypatch.undo()
    assert (outside / "rules" / "a.mdc").read_text(encoding="utf-8") == "mine\n", result
    named = [*result.deleted, *result.kept_edited, *result.kept_moved]
    assert named == [target], result
    if not swap_at:
        assert result.deleted == (target,) and not (project / target).exists(), result
    elif target not in result.deleted:
        assert set(overlay.load_receipt(project)) == {target}, result


@pytest.mark.skipif(os.name == "nt", reason="a POSIX symlink stands in for a junction")
@pytest.mark.parametrize("entry", ["swapped-root", "linked-root"])
def test_a_project_root_swapped_for_a_link_mid_retirement_never_deletes_outside(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """#6608 C3i (security, pinned_delete:73): the project root itself renamed and
    replaced by a link after the receipt and containment checks. The root open never
    follows it, so a same-named file of the same bytes outside survives; the project's
    own file is kept and named. Control (QL): a project reached through a linked root
    path is resolved once first, so its file retires normally. Cost: one realpath."""
    project = _repo(tmp_path / "p")
    target = ".cursor/rules/a.mdc"
    overlay.save_receipt(project, {target: _written(project, target)})
    if entry == "linked-root":
        linked = tmp_path / "p-link"
        linked.symlink_to(project, target_is_directory=True)
        result = overlay.retire_personal(linked, keep=[])
        assert result.deleted == (target,) and not (project / target).exists(), result
        return
    outside = tmp_path / "outside"
    _written(outside, target)
    real_open, swapped = os.open, [False]

    def swapping_open(path, *args, **kwargs):
        if not swapped[0] and os.fsdecode(path) == str(project):
            swapped[0] = True
            project.rename(tmp_path / "p.moved")
            project.symlink_to(outside, target_is_directory=True)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", swapping_open)

    result = overlay.retire_personal(project, keep=[])

    monkeypatch.undo()
    assert swapped[0], result
    assert (outside / target).read_text(encoding="utf-8") == "mine\n", result
    assert target not in result.deleted, result
    assert [*result.kept_edited, *result.kept_moved] == [target], result


@pytest.mark.skipif(os.name == "nt", reason="POSIX unlinkat through a held folder")
@pytest.mark.parametrize(
    "change",
    ["replaced", "edited-in-place", None],
    ids=["replaced-after-hash", "edited-in-place-after-hash", "control"],
)
def test_a_file_replaced_between_the_hash_and_the_delete_is_kept_and_named(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, change: str | None
) -> None:
    """#6608 C3f (QL tightening): the delete runs inside the held folder, but the name
    could point at another file by then. Right before unlinkat the name's stat token
    (dev, ino, size, mtime, ctime) must be the hashed file's: a file swapped in after
    the hash, or the same inode rewritten in place, is kept and named, never deleted.
    Control: removed. Cost: one fstatat per retired file."""
    project = _repo(tmp_path / "p")
    target = ".cursor/rules/a.mdc"
    overlay.save_receipt(project, {target: _written(project, target)})
    hashed: set[int] = set()
    real_open, real_close = os.open, os.close

    def open_(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        if os.fsdecode(path) == "a.mdc" and kwargs.get("dir_fd") is not None:
            hashed.add(fd)
        return fd

    def close(fd):
        real_close(fd)
        if change and fd in hashed:
            hashed.clear()
            if change == "replaced":
                swap = project / ".cursor" / "rules" / "other.mdc"
                swap.write_text("theirs\n", encoding="utf-8")
                swap.replace(project / target)
                return
            before = (project / target).stat()
            with open(project / target, "r+b") as handle:  # same inode, new bytes
                handle.write(b"theirs\n")
                handle.truncate()
            os.utime(project / target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000))

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "close", close)

    result = overlay.retire_personal(project, keep=[])

    monkeypatch.undo()
    if not change:
        assert result.deleted == (target,) and not (project / target).exists(), result
        return
    assert result.deleted == (), result
    assert (project / target).read_text(encoding="utf-8") == "theirs\n"
    if change == "replaced":
        assert result.kept_moved == (target,), result
        assert [line for line in result.unknown_lines() if target in line], result
        return
    assert result.kept_edited == (target,), result
    assert set(overlay.load_receipt(project)) == {target}, result


def _main_and_linked(tmp_path: Path) -> tuple[Path, Path]:
    """A repository with one commit and a linked worktree beside it."""
    project = _repo(tmp_path / "p")
    _commit(project, "README.md")
    env = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x", "GIT_COMMITTER_NAME": "a"}
    subprocess.run(
        ["git", "-C", str(project), "commit", "--quiet", "-m", "init"],
        check=True,
        env={**os.environ, **env, "GIT_COMMITTER_EMAIL": "a@x"},
    )
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(project), "worktree", "add", "--quiet", str(linked)], check=True
    )
    return project, linked


def _block(text: str, worktree: Path) -> list[str]:
    start = overlay.BLOCK_START + worktree.as_posix()
    end = overlay.BLOCK_END + worktree.as_posix()
    lines = text.splitlines()
    if start not in lines:
        return []
    return lines[lines.index(start) : lines.index(end) + 1]


def test_a_moved_worktree_re_keys_its_own_exclude_block_and_keeps_its_sibling(
    tmp_path: Path, home: Path
) -> None:
    """#6608 C3g (Copilot FQ6YE, QL data): a worktree that moves kept its old block
    (looked up only by the new path) and gained a second one, so stale patterns went
    on ignoring its paths in every worktree, and a promoted harness's team files stayed
    ignored. The block is re-keyed once, by the receipt's verified identity; the
    sibling worktree's block keeps every byte; promoting afterwards ignores nothing."""
    project, linked = _main_and_linked(tmp_path)
    overlay.save_receipt(project, {".cursor/main.mdc": _written(project, ".cursor/main.mdc")})
    receipt = {".cursor/mine.mdc": _written(linked, ".cursor/mine.mdc")}
    overlay.save_receipt(linked, receipt)
    exclude = _exclude(project)
    sibling = _block(exclude.read_text(encoding="utf-8"), project)
    moved = tmp_path / "moved"
    subprocess.run(
        ["git", "-C", str(project), "worktree", "move", str(linked), str(moved)], check=True
    )

    overlay.save_receipt(moved, overlay.load_receipt(moved))

    text = exclude.read_text(encoding="utf-8")
    assert _block(text, linked) == [], text
    assert _block(text, moved)[1:-1] == ["/.cursor/mine.mdc"], text
    assert text.count(overlay.BLOCK_START) == 2, text
    assert _block(text, project) == sibling and sibling, text
    overlay.save_receipt(moved, {})  # cursor promoted to the team: nothing personal left
    ignored = subprocess.run(
        ["git", "-C", str(moved), "check-ignore", "-q", ".cursor/mine.mdc"], check=False
    )
    assert ignored.returncode == 1, exclude.read_text(encoding="utf-8")


def test_a_worktree_moved_without_git_writes_nothing_personal_and_names_the_repair(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6608 C3h (QL, B2): a plain ``mv`` of a linked worktree leaves a ``.git`` file
    whose Git directory no longer points back. APM must not make git's broken link
    worse: no personal state, no exclude edit. C3i S2 (QL): it is still a git checkout
    whose tracking is unknown, so the team split applies and the personal layer is
    disabled as an unreadable record, named by the install's one [!] with git's own
    fix; nothing is printed here."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_state import exclude_target
    from apm_cli.install.overlay_state_file import (
        OverlayStateUnreadable,
        unreadable_line,
        unreadable_state,
    )

    project, linked = _main_and_linked(tmp_path)
    overlay.save_receipt(linked, {".cursor/mine.mdc": _written(linked, ".cursor/mine.mdc")})
    exclude = _exclude(project)
    before = exclude.read_bytes()
    moved = tmp_path / "moved"
    os.rename(linked, moved)
    capsys.readouterr()

    with invocation_scope():
        assert overlay.in_git_checkout(moved) is True
        assert exclude_target(moved) is None
        error = unreadable_state(moved)
        assert error is not None and error.path == moved / ".git", error
        line = unreadable_line(error)
        assert "git worktree repair" in line and "git worktree move" in line, line
        assert "`mv " not in line, line
        with pytest.raises(OverlayStateUnreadable):
            overlay.save_receipt(moved, {".cursor/x.mdc": _written(moved, ".cursor/x.mdc")})

    assert exclude.read_bytes() == before
    said = capsys.readouterr().out
    assert "git worktree repair" not in said, said


def _submodule(tmp_path: Path, name: str = "sub") -> Path:
    """A real submodule ``parent/<name>``: its ``.git`` file names
    ``parent/.git/modules/<name>``."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "a",
        "GIT_AUTHOR_EMAIL": "a@x",
        "GIT_COMMITTER_NAME": "a",
        "GIT_COMMITTER_EMAIL": "a@x",
    }
    child = _repo(tmp_path / "child")
    _commit(child, "README.md")
    subprocess.run(["git", "-C", str(child), "commit", "--quiet", "-m", "c"], check=True, env=env)
    parent = _repo(tmp_path / "parent")
    subprocess.run(
        [
            "git",
            "-c",
            "protocol.file.allow=always",
            "-C",
            str(parent),
            "submodule",
            "add",
            "--quiet",
            str(child),
            name,
        ],
        check=True,
        env=env,
    )
    sub = parent / name
    assert (sub / ".git").is_file()
    return sub


def test_a_git_submodule_is_a_normal_checkout_with_its_own_personal_record(
    tmp_path: Path, home: Path
) -> None:
    """#7510: a submodule's ``.git`` file names a Git directory under the parent's
    ``.git/modules/`` that has no ``gitdir`` back-link; it was never moved, so its
    personal record is read and written as in any other checkout."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_state_file import unreadable_state

    sub = _submodule(tmp_path)

    with invocation_scope():
        assert unreadable_state(sub) is None
        overlay.save_receipt(sub, {".cursor/mine.mdc": _written(sub, ".cursor/mine.mdc")})
        assert set(overlay.load_receipt(sub)) == {".cursor/mine.mdc"}
    assert (sub.parent / ".git" / "modules" / "sub" / "apm" / "harness-overlay.json").is_file()


@pytest.mark.parametrize(
    "written",
    [
        "commented",
        pytest.param(
            "quoted",
            marks=pytest.mark.skipif(os.name == "nt", reason='a " cannot name a Windows folder'),
        ),
    ],
)
def test_a_submodule_whose_core_worktree_git_quotes_or_comments_is_its_own_checkout(
    tmp_path: Path, home: Path, written: str
) -> None:
    """#7581: ``core.worktree`` is read as Git reads it: a trailing ``# comment`` ends
    the value, and a quoted value (Git quotes a path holding ``#``) has its quotes
    removed and ``\\"`` decoded, so the submodule keeps its personal record."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_state_file import unreadable_state

    sub = _submodule(tmp_path, 'su"b #1' if written == "quoted" else "sub")
    git_dir = sub.parent / ".git" / "modules" / sub.name
    config = git_dir / "config"
    text = config.read_text(encoding="utf-8")
    if written == "commented":
        assert "\tworktree = ../../../sub\n" in text
        config.write_text(
            text.replace("worktree = ../../../sub", "worktree = ../../../sub # location"),
            encoding="utf-8",
        )
    else:
        assert '\tworktree = "../../../su\\"b #1"\n' in text

    with invocation_scope():
        assert unreadable_state(sub) is None
        overlay.save_receipt(sub, {".cursor/mine.mdc": _written(sub, ".cursor/mine.mdc")})
        assert set(overlay.load_receipt(sub)) == {".cursor/mine.mdc"}
    assert (git_dir / "apm" / "harness-overlay.json").is_file()


_WORKTREE_LINE = "\tworktree = ../../../sub\n"


def _included(header: str):
    """A rewrite moving ``core.worktree`` into a file the config includes under *header*."""

    def rewrite(config: Path, text: str) -> None:
        (config.parent / "worktree.inc").write_text("[core]\n" + _WORKTREE_LINE, "utf-8")
        text = text.replace(_WORKTREE_LINE, "", 1)
        config.write_text(f"{text}{header}\n\tpath = worktree.inc\n", "utf-8")

    return rewrite


def _past_the_cap(config: Path, text: str) -> None:
    pad = ("\t# " + "x" * 76 + "\n") * 1000
    config.write_text(text.replace(_WORKTREE_LINE, pad + _WORKTREE_LINE, 1), "utf-8")
    assert config.stat().st_size > 1 << 16


def _malformed(line: str):
    """A rewrite adding *line*, which Git rejects, before ``core.worktree``."""

    def rewrite(config: Path, text: str) -> None:
        config.write_text(text.replace(_WORKTREE_LINE, line + _WORKTREE_LINE, 1), "utf-8")

    return rewrite


# #7581: a config is this checkout's only when it was fully read and fully evaluated.
_UNREAD_CONFIGS = {
    "long-config": _past_the_cap,
    "include": _included("[include]"),
    "include-cased": _included("[Include]"),
    "includeIf": _included('[includeIf "gitdir:../"]'),
    "includeIf-cased": _included('[INCLUDEIF "onbranch:main"]'),
    "includeIf-spaced": _included('[ includeIf "gitdir:x" ]'),
    "includeIf-userinfo": _included(
        '[includeIf "hasconfig:remote.*.url:https://user:password@host/**"]'
    ),
    "includeIf-control": _included('[includeIf "gitdir:a\x1b[31mb"]'),
    "malformed-key": _malformed("\t!not a setting\n"),
    "malformed-header": _malformed("[core ]\n"),
}
# The include header as the refusal shows it: userinfo masked, control characters
# replaced, so a credential or a terminal escape in the config is never printed.
_SHOWN_INCLUDES = {
    "includeIf-userinfo": '[includeIf "hasconfig:remote.*.url:https://***@host/**"]',
    "includeIf-control": '[includeIf "gitdir:a?[31mb"]',
}


# APM may turn off personal settings only for a Git config Git itself refuses (#7581,
# #7753): each row is one header or line form, written as bytes, that must read the
# same way to `git config --file <config> --list` and to APM, core.worktree included.
_GIT_CONFIG_FORMS = {
    "plain": b"[core]\n\tworktree = a\n",
    "section-cased": b"[Core]\n\tWorkTree = a\n",
    "section-subsection": b'[core "x"]\n\tworktree = a\n',
    "section-subsection-tab": b'[core\t"x"]\n\tworktree = a\n',
    "section-subsection-empty": b'[core ""]\n\tworktree = a\n',
    "section-subsection-escaped-quote": b'[core "a\\"b"]\n\tworktree = a\n',
    "section-subsection-bracket": b'[core "a]b"]\n\tworktree = a\n',
    "section-dotted": b"[core.sub]\n\tworktree = a\n",
    "section-dash": b"[my-sec]\n\tk = v\n[core]\n\tworktree = a\n",
    "header-then-key": b"[core] worktree = a\n",
    "header-then-comment": b"[core] # c\n\tworktree = a\n",
    "key-tab-indent": b"[core]\n\t\tworktree = a\n",
    "key-no-indent": b"[core]\nworktree = a\n",
    "key-dash": b"[core]\n\tmy-key = v\n\tworktree = a\n",
    "key-without-value": b"[core]\n\tbare\n\tworktree = a\n",
    "key-empty-value": b"[core]\n\tworktree =\n",
    "key-spaced-equals": b"[core]\n\tworktree \t=\t a \t\n",
    "value-continued": b"[core]\n\tworktree = a\\\nb\n",
    "value-continued-quoted": b'[core]\n\tworktree = "a\\\nb"\n',
    "value-semicolon-comment": b"[core]\n\tworktree = a ; c\n",
    "value-hash-comment": b"[core]\n\tworktree = a # c\n",
    "value-quoted-semicolon": b'[core]\n\tworktree = "a;b"\n',
    "value-quote-mid": b'[core]\n\tworktree = a"b c"d\n',
    "value-escapes": b"[core]\n\tworktree = a\\tb\\\\c\n",
    "value-nul": b"[core]\n\tworktree = a\x00b\n",
    "value-latin1": b"[user]\n\tname = caf\xe9\n[core]\n\tworktree = a\n",
    "comments-first": b"# c\n; c\n[core]\n\tworktree = a\n",
    "key-before-any-section": b"k = v\n[core]\n\tworktree = a\n",
    "crlf": b"[core]\r\n\tworktree = a\r\n",
    "lone-cr": b"[core]\r\tworktree = a\n",
    "utf8-bom": b"\xef\xbb\xbf[core]\n\tworktree = a\n",
    "no-final-newline": b"[core]\n\tworktree = a",
    "backslash-at-eof": b"[core]\n\tworktree = a\\",
    "empty": b"",
    "reject-unknown-escape": b"[core]\n\tworktree = a\\qb\n",
    "reject-unclosed-quote": b'[core]\n\tworktree = "a\n',
    "reject-key-underscore": b"[core]\n\tmy_key = v\n",
    "reject-key-digit-first": b"[core]\n\t1key = v\n",
    "reject-key-non-ascii": b"[core]\n\tk\xc3\xa9 = v\n",
    "reject-section-underscore": b"[my_sec]\n\tk = v\n",
    "reject-section-non-ascii": b"[c\xc3\xb6re]\n\tk = v\n",
    "reject-section-space-inside": b"[core ]\n\tk = v\n",
    "reject-section-space-before": b"[ core]\n\tk = v\n",
    "reject-section-empty": b"[]\n\tk = v\n",
    "reject-section-unclosed": b"[core\n\tk = v\n",
    "reject-subsection-space-after": b'[core "x" ]\n\tk = v\n',
    "reject-subsection-newline": b'[core "a\nb"]\n\tk = v\n',
    "reject-subsection-unquoted": b"[core x]\n\tk = v\n",
    "reject-indent-form-feed": b"[core]\n\x0ck = v\n",
    "reject-indent-vertical-tab": b"[core]\n\x0bk = v\n",
    "reject-indent-nbsp": b"[core]\n\xc2\xa0k = v\n",
    "reject-key-then-junk": b"[core]\n\tk v\n",
}


@pytest.mark.parametrize("form", sorted(_GIT_CONFIG_FORMS))
def test_apm_reads_a_git_config_as_git_does(tmp_path: Path, form: str) -> None:
    from apm_cli.core.git_checkout import _core_settings

    config = tmp_path / "config"
    data = _GIT_CONFIG_FORMS[form]
    config.write_bytes(data)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    git = ("git", "config", "--file", str(config), "--no-includes")
    listed = subprocess.run([*git, "--list"], cwd=tmp_path, env=env, capture_output=True)
    worktree = subprocess.run([*git, "core.worktree"], cwd=tmp_path, env=env, capture_output=True)
    read = _core_settings(data.decode("utf-8", errors="replace"))

    assert (listed.returncode == 0) == isinstance(read, dict), (form, listed.stderr)
    assert (listed.returncode == 0) == (not form.startswith("reject-")), form
    if isinstance(read, dict):
        git_worktree = (
            worktree.stdout.decode().removesuffix("\n") if worktree.returncode == 0 else None
        )
        assert read.get("worktree") == git_worktree, form


def _refused_line(project: Path, named: Path, target: str) -> str:
    """The one line refusing *project*'s ``.git`` file naming *named* (#7510, #7581)."""
    head = f"Ignoring this clone's personal harness record {project / '.git'} ("
    tail = "APM writes no personal file until it can read it; "
    from apm_cli.policy._remote import command_path_argument

    shape = target.removeprefix("copied-submodule-")
    if shape not in _UNREAD_CONFIGS:
        return (
            f"{head}the .git file names {named}, which is not this checkout's Git "
            f"directory): {tail}correct or remove that .git file, then rerun."
        )
    config = named / "config"
    off = "only personal settings are off for this checkout; the team install is complete"
    if shape.startswith("include") and shape != "includeIf-spaced":  # Git rejects that one
        include = _SHOWN_INCLUDES.get(shape) or next(
            ln for ln in config.read_text("utf-8").splitlines() if "nclude" in ln.lower()
        )
        return (
            f"{head}the Git config {config} includes other files ({include}), so APM cannot "
            f"tell whether its Git directory is this checkout's; {off}): {tail}to use personal "
            f"settings here, remove every [include] and [includeIf] section from {config} "
            "(copy the settings the included files set into that file first), then rerun."
        )
    return (
        f"{head}the Git config {config} is over 64 KiB or has a line APM cannot read, so APM "
        f"cannot tell whether its Git directory is this checkout's; {off}): {tail}to use "
        f"personal settings here, keep {config} under 64 KiB with no line "
        f"`git config --file {command_path_argument(str(config))} --list` rejects, then rerun."
    )


@pytest.mark.parametrize(
    "target",
    [
        "other-repository",
        "plain-folder",
        "no-head-objects",
        "copied-submodule",
        *(f"copied-submodule-{shape}" for shape in _UNREAD_CONFIGS),
        "bare-repository",
        "bare-key-only",
    ],
)
def test_a_git_file_naming_a_git_dir_that_is_not_this_checkouts_writes_nothing_personal(
    tmp_path: Path, home: Path, target: str
) -> None:
    """#7510: a ``.git`` file naming another checkout's ``.git``, a folder that is no Git
    directory, a copy of a submodule still reaching the original's (its ``core.worktree``
    names the original, in a config not fully read or evaluated) or a bare repository
    (``core.bare`` true, a bare ``bare`` key included) is not this checkout's; it stays
    refused with the step that fixes that ``.git`` file, and nothing is written anywhere
    (the original's record included)."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_state_file import (
        OverlayStateUnreadable,
        unreadable_line,
        unreadable_state,
    )

    if target.startswith("copied-submodule"):
        sub = _submodule(tmp_path)
        with invocation_scope():
            overlay.save_receipt(sub, {".cursor/mine.mdc": _written(sub, ".cursor/mine.mdc")})
        project = sub.parent / "sub2"
        shutil.copytree(sub, project)
        named = project / "../.git/modules/sub"
        if target != "copied-submodule":
            # its core.worktree still names the original, in a config not fully read
            config = sub.parent / ".git" / "modules" / "sub" / "config"
            text = config.read_text(encoding="utf-8")
            assert _WORKTREE_LINE in text
            _UNREAD_CONFIGS[target.removeprefix("copied-submodule-")](config, text)
    else:
        if target == "other-repository":
            named = _repo(tmp_path / "other") / ".git"
        elif target.startswith("bare"):
            named = tmp_path / "bare-store"
            subprocess.run(["git", "init", "--quiet", "--bare", str(named)], check=True)
            if target == "bare-key-only":
                config = named / "config"
                text = config.read_text(encoding="utf-8")
                assert "\tbare = true\n" in text
                config.write_text(text.replace("\tbare = true\n", "\tbare\n"), encoding="utf-8")
        else:
            named = tmp_path / "plain"
            named.mkdir()
            if target == "no-head-objects":
                (named / "config").write_text("[core]\n\tbare = false\n", encoding="utf-8")
        project = tmp_path / "project"
        project.mkdir()
        (project / ".git").write_text(f"gitdir: {named}\n", encoding="utf-8")
    receipt = {".cursor/x.mdc": _written(project, ".cursor/x.mdc")}
    before = {p: p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}

    with invocation_scope():
        error = unreadable_state(project)
        assert error is not None and error.path == project / ".git", error
        assert unreadable_line(error) == _refused_line(project, named, target), target
        with pytest.raises(OverlayStateUnreadable):
            overlay.save_receipt(project, receipt)
    assert {p: p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")} == before


def test_the_printed_git_worktree_repair_heals_a_worktree_moved_without_git(
    tmp_path: Path, home: Path
) -> None:
    """#7510 negative control: a linked worktree really moved without git (it has
    ``commondir``) is still refused, and git's own repair makes it a checkout again."""
    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_state_file import unreadable_line, unreadable_state

    _project, linked = _main_and_linked(tmp_path)
    moved = tmp_path / "moved"
    os.rename(linked, moved)

    with invocation_scope():
        error = unreadable_state(moved)
        assert error is not None and "'git worktree repair'" in unreadable_line(error), error

    subprocess.run(["git", "-C", str(moved), "worktree", "repair"], check=True)

    with invocation_scope():
        assert unreadable_state(moved) is None
        overlay.save_receipt(moved, {".cursor/mine.mdc": _written(moved, ".cursor/mine.mdc")})
        assert set(overlay.load_receipt(moved)) == {".cursor/mine.mdc"}
    ignored = subprocess.run(
        ["git", "-C", str(moved), "check-ignore", "-q", ".cursor/mine.mdc"], check=False
    )
    assert ignored.returncode == 0


def test_a_checkout_copied_elsewhere_never_takes_the_original_block(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """FQ6YE (QL): a copy, or a move across filesystems, has another folder identity, so
    the old block is not re-keyed: when its checkout is gone it is named once and kept,
    never deleted, and the copy writes its own block."""
    import shutil

    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    copy = tmp_path / "copy"
    shutil.copytree(project, copy, symlinks=True)
    shutil.rmtree(project)

    overlay.save_receipt(copy, {".cursor/b.mdc": _written(copy, ".cursor/b.mdc")})
    overlay.save_receipt(copy, {".cursor/b.mdc": _written(copy, ".cursor/b.mdc")})

    text = _exclude(copy).read_text(encoding="utf-8")
    assert _block(text, project)[1:-1] == ["/.cursor/a.mdc"], text
    assert "/.cursor/b.mdc" in _block(text, copy), text
    said = capsys.readouterr().out
    assert said.count("Kept the personal-file block for " + project.as_posix()) == 1, said


@pytest.mark.parametrize(
    "lock", ["<<<<<<< HEAD\nlockfile_version: '1'\n=======\n>>>>>>> theirs\n", "\x00\xff not yaml"]
)
def test_retire_keeps_every_personal_file_when_the_team_lock_cannot_be_read(
    tmp_path: Path, home: Path, lock: str
) -> None:
    """#6846 Copilot (data, :557): an unreadable or conflicted apm.lock.yaml is not
    "no claims": the team may own any receipted path, so retirement deletes nothing,
    keeps each file and names the unreadable lock once per file."""
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    (project / "apm.lock.yaml").write_text(lock, encoding="utf-8", errors="surrogateescape")

    result = overlay.retire_personal(project, keep=[])

    assert result.deleted == () and (project / ".cursor" / "a.mdc").is_file(), result
    assert result.kept_unknown == (".cursor/a.mdc",), result
    lines = result.unknown_lines()
    assert len(lines) == 1 and "apm.lock.yaml cannot be read" in lines[0], lines


def _lock_claiming(project: Path, claim: str) -> None:
    (project / "apm.lock.yaml").write_text(
        "lockfile_version: '1'\ngenerated_at: '2025-01-01T00:00:00Z'\ndependencies:\n"
        "  - repo_url: owner/repo\n    resolved_ref: v1.0.0\n    deployed_files:\n"
        f"      - {claim}\n",
        encoding="utf-8",
    )


@pytest.mark.parametrize("claim", [".cursor/rules/", ".Cursor/rules/a.mdc"])
def test_a_folder_or_case_variant_lock_claim_makes_a_receipted_file_the_teams(
    tmp_path: Path, home: Path, claim: str
) -> None:
    """#6846 Copilot (data, overlay_state:844/:585): the lock claiming a receipted file's
    folder, or the file in another letter case, makes it the team's: retirement never
    deletes it and personal_entries never records it as personal."""
    project = _repo(tmp_path / "p")
    entry = _written(project, ".cursor/rules/a.mdc")
    overlay.save_receipt(project, {".cursor/rules/a.mdc": entry})
    _lock_claiming(project, claim)

    personal = overlay.personal_entries(project, {".cursor/rules/a.mdc": entry})
    result = overlay.retire_personal(project, keep=[])

    assert personal == {}, personal
    assert result.deleted == () and (project / ".cursor" / "rules" / "a.mdc").is_file(), result


@pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, reason="POSIX mode 000"
)
def test_an_unreadable_receipted_file_is_named_once_and_never_aborts_the_check(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#6846 Copilot (overlay_state:498): a receipted personal file that cannot be read
    is not proven personal; the check names it once and goes on, never aborting the
    team install or audit (#5955: a personal-layer failure never stops the team's)."""
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    unreadable = project / ".cursor" / "a.mdc"
    unreadable.chmod(0o000)
    capsys.readouterr()
    from apm_cli.install import overlay_state

    try:
        personal = overlay_state.excluded_personal_files(project)
    finally:
        unreadable.chmod(0o644)

    assert personal == frozenset(), personal
    said = capsys.readouterr()
    assert (said.out + said.err).count(".cursor/a.mdc") == 1, said


def test_retire_prunes_only_folders_it_emptied(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/rules/a.mdc": _written(project, ".cursor/rules/a.mdc")})
    _written(project, ".cursor/mine.txt", "user\n")

    overlay.retire_personal(project, keep=[])

    assert not (project / ".cursor" / "rules").exists()
    assert (project / ".cursor" / "mine.txt").is_file()
    assert overlay.sync_exclude(project, []) is not None
    assert overlay.BLOCK_START not in _exclude(project).read_text(encoding="utf-8")


def test_reconcile_writes_reads_the_disk_not_the_receipt(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    ours = _written(project, ".cursor/ours.mdc", "old\n")
    same = _written(project, ".cursor/same.mdc", "planned\n")
    _written(project, ".cursor/user.mdc", "user\n")
    receipt = {".cursor/ours.mdc": ours}
    planned = [
        _out(".cursor/absent.mdc", "p1"),
        _out(".cursor/same.mdc", same.sha256),
        _out(".cursor/ours.mdc", "p2"),
        _out(".cursor/user.mdc", "p3"),
    ]

    write, adopt, withheld = overlay.reconcile_writes(project, planned, receipt)

    assert [o.destination for o in write] == [".cursor/absent.mdc", ".cursor/ours.mdc"]
    assert [o.destination for o in adopt] == [".cursor/same.mdc"]
    assert [(w.output.destination, w.reason) for w in withheld] == [
        (".cursor/user.mdc", overlay.WITHHELD_EDITED)
    ]


def test_a_moved_git_clone_keeps_its_personal_receipt(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    moved = tmp_path / "moved"
    project.rename(moved)

    result = overlay.retire_personal(moved, keep=[])

    assert result.deleted == (".cursor/a.mdc",)
    assert not (moved / ".cursor/a.mdc").exists()


def test_adding_a_local_harness_saves_it_for_this_clone_only(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_choice(project, ["codex"])

    harnesses, unchanged = overlay.add_personal_target(project, ["cursor", "codex"])

    assert harnesses == ["codex", "cursor"] and unchanged == ["codex"]
    assert overlay.state_path(project).is_file()
    assert overlay.read_saved_choice(project) == ("codex", "cursor")


def test_removing_a_local_harness_retires_only_its_files(tmp_path: Path, home: Path) -> None:
    project = _repo(tmp_path / "p")
    overlay.save_choice(project, ["codex", "cursor"])
    cursor_file = _written(project, ".cursor/rules/a.mdc")
    codex_file = overlay.ReceiptEntry("codex", _written(project, ".codex/AGENTS.md").sha256)
    overlay.save_receipt(
        project, {".cursor/rules/a.mdc": cursor_file, ".codex/AGENTS.md": codex_file}
    )

    harnesses, unchanged, retired = overlay.remove_personal_target(project, ["cursor", "claude"])

    assert harnesses == ["codex"] and unchanged == ["claude"]
    assert retired.deleted == (".cursor/rules/a.mdc",)
    assert (project / ".codex/AGENTS.md").is_file()
    assert set(overlay.load_receipt(project)) == {".codex/AGENTS.md"}


def test_targets_add_local_never_touches_apm_yml(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from click.testing import CliRunner

    from apm_cli.commands.targets import targets

    project = _repo(tmp_path / "p")
    manifest = project / "apm.yml"
    manifest.write_text("name: t\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8")
    before = manifest.read_bytes()
    monkeypatch.chdir(project)

    result = CliRunner().invoke(targets, ["add", "cursor", "--local"])

    assert result.exit_code == 0, result.output
    assert "Your harnesses in this clone: cursor" in result.output
    assert "the next install deploys to it" in result.output
    assert "deploys to them" not in result.output
    assert manifest.read_bytes() == before
    assert overlay.read_saved_choice(project) == ("cursor",)


def test_a_project_in_a_monorepo_subfolder_compares_and_excludes_its_own_paths(
    tmp_path: Path, home: Path
) -> None:
    repo = _repo(tmp_path / "repo")
    _commit(repo, "sub/.claude/settings.json")
    project = repo / "sub"
    (project / ".cursor").mkdir()
    (project / ".cursor" / "a.mdc").write_text("x\n", encoding="utf-8")

    tracked = overlay.tracked_paths(project, [".claude/settings.json", ".cursor/a.mdc"])
    overlay.sync_exclude(project, [".cursor/a.mdc"])

    assert tracked == {".claude/settings.json"}
    assert "\n/sub/.cursor/a.mdc\n" in _exclude(repo).read_text(encoding="utf-8")
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
    ).stdout
    assert ".cursor/a.mdc" not in status


def _two_projects_in_one_worktree(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = _repo(tmp_path / "repo")
    first, second = repo / "first", repo / "second"
    first.mkdir()
    second.mkdir()
    overlay.save_receipt(first, {".cursor/a.mdc": _written(first, ".cursor/a.mdc")})
    overlay.save_receipt(second, {".cursor/b.mdc": _written(second, ".cursor/b.mdc")})
    return repo, first, second


def test_a_second_project_in_the_worktree_never_retires_the_first_projects_files(
    tmp_path: Path, home: Path
) -> None:
    """Thread 12: the receipt is per checkout plus root identity, so retiring the second
    project's personal files never deletes the first project's."""
    _, first, second = _two_projects_in_one_worktree(tmp_path)

    overlay.retire_personal(second, keep=[])

    assert (first / ".cursor" / "a.mdc").read_text(encoding="utf-8") == "mine\n"


def test_two_projects_in_one_worktree_each_keep_their_receipt_and_exclusion(
    tmp_path: Path, home: Path
) -> None:
    """Thread 12: the first project's personal file stays recorded (so its own retire
    removes it) and git-excluded after the second project saves its receipt."""
    repo, first, _ = _two_projects_in_one_worktree(tmp_path)

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
    ).stdout
    retired = overlay.retire_personal(first, keep=[])

    assert "first/.cursor/a.mdc" not in status, status
    assert retired.deleted == (".cursor/a.mdc",)
    assert not (first / ".cursor" / "a.mdc").exists()


def test_outside_git_there_is_no_personal_state_and_no_home_write(
    tmp_path: Path, home: Path
) -> None:
    project = tmp_path / "plain"
    project.mkdir()

    assert overlay.state_path(project) is None
    assert overlay.read_saved_choice(project) is None
    assert overlay.save_receipt(project, {}) is None
    with pytest.raises(ValueError, match="git checkout"):
        overlay.save_choice(project, ["cursor"])
    assert not (home / ".apm" / "projects").exists()


@pytest.mark.parametrize("ci", [False, True], ids=["local", "ci"])
def test_a_dry_run_previews_the_home_harness_as_personal_and_spawns_nothing(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, ci: bool
) -> None:
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.write_seam import previewing
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.models.apm_package import APMPackage

    # A developer's machine: no CI marker, whatever the runner exports.
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", *CI_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    if ci:
        monkeypatch.setenv("CI", "true")
    (tmp_path / "host-home" / ".codex").mkdir(parents=True)
    project = _repo(tmp_path / "p")
    (project / ".cursor").mkdir()  # an untracked project folder: not probed in a dry run
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [claude]\n", "utf-8")
    hints: list[str] = []
    ctx = SimpleNamespace(
        project_root=project,
        apm_package=APMPackage.from_apm_yml(project / "apm.yml"),
        target_override=None,
        scope=InstallScope.PROJECT,
        frozen=False,
        logger=SimpleNamespace(info=hints.append),
    )
    before = sorted(p.relative_to(project).as_posix() for p in project.rglob("*"))

    with previewing():  # any process spawn or unseamed write raises here
        chosen = overlay.select_personal_targets(ctx, user_scope=False)

    assert sorted(p.relative_to(project).as_posix() for p in project.rglob("*")) == before
    assert overlay.state_path(project) is not None and not overlay.state_path(project).exists()
    if ci:
        # CI detects nothing (T7): no personal harness is previewed.
        assert chosen == ()
        return
    assert chosen == ("codex",)
    assert ctx.personal_source == overlay.SOURCE_HOME


def test_a_linked_worktree_keeps_overlay_and_profile_state_side_by_side(
    tmp_path: Path, home: Path
) -> None:
    from apm_cli.personal import store

    project = _repo(tmp_path / "p")
    _commit(project, "README.md")
    env = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x", "GIT_COMMITTER_NAME": "a"}
    subprocess.run(
        ["git", "-C", str(project), "commit", "--quiet", "-m", "init"],
        check=True,
        env={**os.environ, **env, "GIT_COMMITTER_EMAIL": "a@x"},
    )
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(project), "worktree", "add", "--quiet", str(linked)], check=True
    )
    checkout = store.find_checkout(linked)

    saved = overlay.save_choice(linked, ["cursor"])
    record = checkout.record_path
    record.write_text("{}\n", encoding="utf-8")  # the profile record, same folder
    store.write_record(checkout, store.Record())  # reset: the record goes, overlay state stays

    assert saved == store.checkout_state_file(checkout, "harness-overlay")
    assert saved.parent == checkout.git_dir / "apm"
    assert "worktrees" in saved.parts and not record.exists()
    assert overlay.read_saved_choice(linked) == ("cursor",)
    assert overlay.read_saved_choice(project) is None  # the main worktree has its own


def _reuse_inode_of(monkeypatch, *git_dirs: Path) -> None:
    """At the os boundary: *git_dirs* now report another inode, as a new checkout
    whose project folder reuses a deleted one's (dev, ino) would."""
    real = os.stat
    fresh = {os.path.realpath(path) for path in git_dirs}

    def stat(path, *args, **kwargs):
        found = real(path, *args, **kwargs)
        if isinstance(path, (str, Path)) and os.fspath(path) in fresh:
            fields = list(found[:10])
            fields[1] += 1_000_003
            return os.stat_result(fields)
        return found

    monkeypatch.setattr(os, "stat", stat)


def _recorded_files(project: Path) -> list[str]:
    state = json.loads(overlay.state_path(project).read_text(encoding="utf-8"))
    return sorted(state["receipt"]["files"])


def test_a_reused_inode_in_a_new_worktree_of_the_same_repo_retires_nothing(
    tmp_path: Path, home: Path, monkeypatch, capsys
) -> None:
    """QL/L1 (#6608): (st_dev, st_ino) alone matched a new linked worktree (same
    common git dir) whose folder reuses a deleted one's inode. The worktree's own git
    dir is part of the identity: a partial match keeps the receipt, warns once, and
    retires nothing (fail closed)."""
    from apm_cli.personal import store

    project = _repo(tmp_path / "p")
    _commit(project, "README.md")
    env = {"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x", "GIT_COMMITTER_NAME": "a"}
    subprocess.run(
        ["git", "-C", str(project), "commit", "--quiet", "-m", "init"],
        check=True,
        env={**os.environ, **env, "GIT_COMMITTER_EMAIL": "a@x"},
    )
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(project), "worktree", "add", "--quiet", str(linked)], check=True
    )
    overlay.save_receipt(linked, {".cursor/a.mdc": _written(linked, ".cursor/a.mdc")})
    _reuse_inode_of(monkeypatch, store.find_checkout(linked).git_dir)

    with invocation_scope():
        result = overlay.retire_personal(linked, keep=[])
        overlay.retire_personal(linked, keep=[])

    assert result.deleted == () and (linked / ".cursor/a.mdc").is_file()
    assert _recorded_files(linked) == [".cursor/a.mdc"]
    assert capsys.readouterr().out.count("were kept, not removed") == 1


def test_each_command_in_one_process_names_a_foreign_receipt_once(
    tmp_path: Path, home: Path, monkeypatch, capsys
) -> None:
    """QL (#6608 follow-up): the partial-match warning is scoped per command, so a
    second command in the same process (a watcher) names it again, once."""
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    _reuse_inode_of(monkeypatch, project / ".git")

    for _command in range(2):
        with invocation_scope():
            overlay.retire_personal(project, keep=[])
            overlay.retire_personal(project, keep=[])

    assert capsys.readouterr().out.count("were kept, not removed") == 2
    assert (project / ".cursor/a.mdc").is_file()


def test_a_reused_inode_with_another_project_retires_nothing(
    tmp_path: Path, home: Path, monkeypatch
) -> None:
    """QL/L1 (#6608): a new clone (own and common git dir both new) at a reused
    folder inode never inherits the old receipt; nothing is retired."""
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    _reuse_inode_of(monkeypatch, project / ".git")

    result = overlay.retire_personal(project, keep=[])

    assert overlay.load_receipt(project) == {}
    assert result.deleted == () and (project / ".cursor/a.mdc").is_file()
    assert _recorded_files(project) == [".cursor/a.mdc"]


def test_an_empty_save_by_another_identity_never_drops_a_receipt(
    tmp_path: Path, home: Path, monkeypatch
) -> None:
    """QL (#6608): another identity at the same folder (same common git dir) that
    saves an EMPTY receipt must not overwrite this project's root: its receipt
    stays recorded and is applied again once its identity is back."""
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    state, exclude = overlay.state_path(project), _exclude(project)
    before = (state.read_bytes(), exclude.read_bytes())
    with monkeypatch.context() as patched:
        _reuse_inode_of(patched, project / ".git")
        overlay.save_receipt(project, {})  # the other identity, nothing to record

    assert (state.read_bytes(), exclude.read_bytes()) == before
    assert "/.cursor/a.mdc" in exclude.read_text(encoding="utf-8")
    assert set(overlay.load_receipt(project)) == {".cursor/a.mdc"}
    result = overlay.retire_personal(project, keep=[])
    assert result.deleted == (".cursor/a.mdc",) and not (project / ".cursor/a.mdc").exists()


def test_a_non_empty_save_replaces_its_own_entries(tmp_path: Path, home: Path) -> None:
    """Control: a project's non-empty save still replaces its own earlier entries."""
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    overlay.save_receipt(project, {".cursor/b.mdc": _written(project, ".cursor/b.mdc")})

    state = json.loads(overlay.state_path(project).read_text(encoding="utf-8"))
    assert sorted(state["receipt"]["files"]) == [".cursor/b.mdc"]
    lines = _exclude(project).read_text(encoding="utf-8").splitlines()
    assert "/.cursor/b.mdc" in lines and "/.cursor/a.mdc" not in lines


def test_a_real_move_keeps_the_receipt_under_the_full_identity(tmp_path: Path, home: Path) -> None:
    """Control: the same clone moved (folder and git dirs keep their inodes) keeps
    its receipt, so its stale personal file is retired."""
    project = _repo(tmp_path / "p")
    overlay.save_receipt(project, {".cursor/a.mdc": _written(project, ".cursor/a.mdc")})
    moved = tmp_path / "moved"
    project.rename(moved)

    result = overlay.retire_personal(moved, keep=[])

    assert result.deleted == (".cursor/a.mdc",) and not (moved / ".cursor/a.mdc").exists()


def test_a_saved_harness_a_committed_run_deployed_with_no_file_counts_as_served(
    tmp_path: Path,
) -> None:
    """#6616 LS1 (QL): with an empty inferred team, a config-chosen harness is saved and
    deployed as personal; when the package gives it no file, the replay must still read
    it as served, or a converged install never no-ops. Negative control: a saved harness
    no committed run deployed stays unserved, so a replay never stands in for its deploy."""
    from apm_cli.install import overlay_withhold
    from apm_cli.models.apm_package import APMPackage

    repo = _repo(tmp_path / "repo")
    (repo / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    manifest = APMPackage.from_apm_yml(repo / "apm.yml")
    overlay.save_choice(repo, ["cursor"])
    unserved = overlay_withhold.unserved_personal(repo, manifest)

    overlay_withhold.note_served(repo, ["cursor"])

    assert unserved == ["cursor"]
    assert overlay_withhold.unserved_personal(repo, manifest) == []
    state = (repo / ".git" / "apm" / "harness-overlay.json").read_text(encoding="utf-8")
    assert json.loads(state)["served"] == ["cursor"]


@pytest.mark.parametrize("team", [("claude",), ()], ids=["claude-team", "empty-team"])
def test_a_service_decision_of_only_personal_harnesses_falls_back_to_the_inferred_team(
    tmp_path: Path, team: tuple[str, ...]
) -> None:
    """#6616 Copilot overlay_services:49 and LS3b (QL): when every harness the run names
    is personal, the MCP/LSP decision falls back to the team's whole inferred set
    (Copilot overlay_services:51: --target narrows only the run), possibly empty, never to
    config or detection again: an untracked .cursor/ is this developer's and must never
    reach a shared MCP file or the team lock, nor make detection ambiguous."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import (
        FLAG_TARGET_SOURCE,
        EffectiveTargetDecision,
        TargetSplit,
    )
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK, InferredTeam
    from apm_cli.install.overlay_services import mcp_service_decision, team_service_decision
    from apm_cli.models.apm_package import APMPackage

    repo = _repo(tmp_path / "repo")
    (repo / "apm.yml").write_text("name: t\nversion: 1.0.0\n", encoding="utf-8")
    (repo / ".cursor").mkdir()
    (repo / ".codex").mkdir()
    (repo / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    package = APMPackage.from_apm_yml(repo / "apm.yml")
    ctx = SimpleNamespace(
        apm_package=package,
        project_root=repo,
        scope=None,
        target_split=TargetSplit(team, (), ("cursor",), INFERRED_FROM_LOCK, "inferred"),
        inferred_team=InferredTeam(frozenset(team), INFERRED_FROM_LOCK),
        personal_targets=("cursor",),
    )

    result = team_service_decision(
        ctx, EffectiveTargetDecision("cursor", FLAG_TARGET_SOURCE), package
    )

    assert result is not None and result.value == list(team)
    assert result.canonical_targets == team
    assert (repo / ".cursor").is_dir() and not (repo / ".cursor" / "mcp.json").exists()
    # #7278: the MCP write's projection is exact, so the same list gets no MCP server.
    mcp = mcp_service_decision(ctx, EffectiveTargetDecision("cursor", FLAG_TARGET_SOURCE), package)
    assert mcp is not None and mcp.value == [] and mcp.canonical_targets == ()


def test_a_stated_target_mixing_team_and_personal_keeps_only_the_team_services(
    tmp_path: Path,
) -> None:
    """[mixed] (QL 07:20): `--target claude,cursor` with claude the team's and cursor this
    run's personal harness gives the services claude only; the personal cursor never
    reaches a shared MCP file."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import (
        FLAG_TARGET_SOURCE,
        EffectiveTargetDecision,
        TargetSplit,
    )
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK, InferredTeam
    from apm_cli.install.overlay_services import team_service_decision
    from apm_cli.models.apm_package import APMPackage

    repo = _repo(tmp_path / "repo")
    (repo / "apm.yml").write_text("name: t\nversion: 1.0.0\n", encoding="utf-8")
    (repo / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    package = APMPackage.from_apm_yml(repo / "apm.yml")
    ctx = SimpleNamespace(
        apm_package=package,
        project_root=repo,
        scope=None,
        target_split=TargetSplit(
            ("claude",), ("claude",), ("cursor",), INFERRED_FROM_LOCK, "inferred"
        ),
        inferred_team=InferredTeam(frozenset({"claude"}), INFERRED_FROM_LOCK),
        personal_targets=("cursor",),
    )

    result = team_service_decision(
        ctx, EffectiveTargetDecision(["claude", "cursor"], FLAG_TARGET_SOURCE), package
    )

    assert result is not None and result.canonical_targets == ("claude",)
    assert not (repo / ".cursor" / "mcp.json").exists()


@pytest.mark.parametrize(
    ("team", "decided"),
    [((), None), (("claude", "gemini"), "claude")],
    ids=["empty-team-unrestricted", "config-names-part-of-the-team"],
)
def test_a_non_flag_service_decision_is_the_whole_inferred_team(
    tmp_path: Path, team: tuple[str, ...], decided: str | None
) -> None:
    """#6616 Copilot overlay_services:44 and service_integration:100 (QL): an inferred run
    whose services were decided by config, detection or a service-only re-resolution
    serves the whole inferred team: an empty team is an explicit empty set (never an
    unrestricted decision that rediscovers an untracked .cursor/ into the shared lock),
    and a config naming one team harness never drops the other's MCP/LSP."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import EffectiveTargetDecision, TargetSplit
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK, InferredTeam
    from apm_cli.install.overlay_services import team_service_decision
    from apm_cli.models.apm_package import APMPackage

    repo = _repo(tmp_path / "repo")
    (repo / "apm.yml").write_text("name: t\nversion: 1.0.0\n", encoding="utf-8")
    (repo / ".cursor").mkdir()
    (repo / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    package = APMPackage.from_apm_yml(repo / "apm.yml")
    ctx = SimpleNamespace(
        apm_package=package,
        project_root=repo,
        scope=None,
        target_split=TargetSplit(team, team, (), INFERRED_FROM_LOCK, "inferred"),
        inferred_team=InferredTeam(frozenset(team), INFERRED_FROM_LOCK),
        personal_targets=(),
    )

    result = team_service_decision(ctx, EffectiveTargetDecision(decided, "apm config"), package)

    assert result is not None and result.value == list(team)
    assert result.canonical_targets == team
    # #6616 (Copilot overlay_services:43): a config decision never reads as a --target
    # flag, so MCP reconciliation still retires servers on unselected runtimes.
    assert not result.from_flag, result.source
    assert (repo / ".cursor").is_dir() and not (repo / ".cursor" / "mcp.json").exists()


@pytest.mark.parametrize(
    ("signal", "locked", "ci"),
    [
        (True, True, False),
        (False, True, False),
        (True, False, False),
        (True, False, True),
    ],
    ids=["untracked-cursor", "no-signal", "new-project", "new-project-ci"],
)
def test_an_empty_inferred_team_with_no_personal_harness_never_takes_detections_set(
    tmp_path: Path, signal: bool, locked: bool, ci: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6616 Copilot team_split:213 (QL, team-lock integrity): an inferred run with an
    empty team and no personal harness (CI, or a saved empty choice) resolves to an
    authoritative empty set when the checkout holds harness folders, so an untracked
    .cursor/ never deploys as the team's or enters the shared lock. With no folder at
    all there is nothing to resolve and "No harness detected" stands (None); a new
    project (no lock anywhere, no team on record) keeps today's auto-detection (None)."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import TargetSplit
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK, InferredTeam
    from apm_cli.install.team_split import untracked_only_resolution
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.models.apm_package import APMPackage

    for name in CI_ENV_VARS:  # [dev] a developer's box; [ci] D3 (QL)
        monkeypatch.delenv(name, raising=False)
    if ci:
        monkeypatch.setenv("CI", "true")
    repo = _repo(tmp_path / "repo")
    (repo / "apm.yml").write_text("name: t\nversion: 1.0.0\n", encoding="utf-8")
    if signal:
        (repo / ".cursor").mkdir()
    if locked:
        (repo / "apm.lock.yaml").write_text("lockfile_version: '1'\n", encoding="utf-8")
    ctx = SimpleNamespace(
        apm_package=APMPackage.from_apm_yml(repo / "apm.yml"),
        project_root=repo,
        scope=None,
        target_split=TargetSplit((), (), (), INFERRED_FROM_LOCK, "inferred"),
        inferred_team=InferredTeam(frozenset(), INFERRED_FROM_LOCK),
        personal_targets=(),
    )

    resolved = untracked_only_resolution(ctx)

    if signal and (locked or ci):
        # D3: in CI a new project's untracked folder is never detection's either.
        assert resolved is not None and resolved.targets == []
    else:
        assert resolved is None
    assert (repo / ".cursor").is_dir() is signal


def test_a_new_projects_explicit_target_keeps_its_service_decision(tmp_path: Path) -> None:
    """#6616 (QL: a new project keeps today's behaviour): with no lock anywhere an explicit
    --target selects the team (P01), so the MCP/LSP decision keeps the flag's harness
    instead of an empty team set (test_install_commit_order_lifecycle red at 3eca3e41)."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import (
        FLAG_TARGET_SOURCE,
        EffectiveTargetDecision,
        TargetSplit,
    )
    from apm_cli.core.team_inference import INFERRED_FROM_LOCK, InferredTeam
    from apm_cli.install.overlay_services import team_service_decision
    from apm_cli.models.apm_package import APMPackage

    repo = _repo(tmp_path / "repo")
    (repo / "apm.yml").write_text("name: t\nversion: 1.0.0\n", encoding="utf-8")
    (repo / ".github").mkdir()
    package = APMPackage.from_apm_yml(repo / "apm.yml")
    ctx = SimpleNamespace(
        apm_package=package,
        project_root=repo,
        scope=None,
        target_split=TargetSplit((), (), ("copilot",), INFERRED_FROM_LOCK, "inferred"),
        inferred_team=InferredTeam(frozenset(), INFERRED_FROM_LOCK),
        personal_targets=("copilot",),
    )
    decision = EffectiveTargetDecision("copilot", FLAG_TARGET_SOURCE)

    result = team_service_decision(ctx, decision, package)

    assert result == decision
    assert not (repo / "apm.lock.yaml").exists()


def test_a_targets_add_whose_manifest_write_fails_keeps_the_personal_instruction_section(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (harness_overlay.py:681): ``apm targets add claude`` promotes the
    personal harness, but apm.yml is never published (its replace fails), so claude
    stays personal: CLAUDE.local.md keeps its bytes, its record and its exclude line.
    The section is retired only once apm.yml names claude."""
    from apm_cli.compilation import personal_instructions as personal
    from apm_cli.core.team_targets import add_team_target
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", *CI_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    project = _repo(tmp_path / "p")
    rule = '---\napplyTo: "**"\ndescription: Team rule\n---\nTeam rule.\n'
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "team.instructions.md").write_text(rule, "utf-8")
    (project / "CLAUDE.md").write_text("# Team\n", "utf-8")
    subprocess.run(["git", "-C", str(project), "add", "CLAUDE.md", ".apm"], check=True)
    manifest = project / "apm.yml"
    manifest.write_text("name: p\nversion: 1.0.0\ntargets: [cursor]\n", "utf-8")
    overlay.save_choice(project, ("claude",))
    written = personal.compile_personal_instructions(
        project, None, dry_run=False, info=lambda _m: None, warn=lambda _m: None
    )
    assert written == ["CLAUDE.local.md"], written
    local = project / "CLAUDE.local.md"
    exclude = project / ".git" / "info" / "exclude"
    before = (local.read_bytes(), exclude.read_bytes(), personal.instruction_paths(project))
    declared = manifest.read_bytes()
    real_replace = os.replace

    def manifest_never_lands(source, destination, *args, **kwargs):
        if os.path.basename(os.fspath(destination)) == "apm.yml":
            raise OSError(28, "No space left on device")
        return real_replace(source, destination, *args, **kwargs)

    monkeypatch.setattr(os, "replace", manifest_never_lands)
    with pytest.raises(OSError):
        add_team_target(project, ["claude"])
    monkeypatch.setattr(os, "replace", real_replace)

    assert manifest.read_bytes() == declared
    after = (local.read_bytes(), exclude.read_bytes(), personal.instruction_paths(project))
    assert after == before, "a failed targets add retired the personal instructions"


def test_an_install_refused_after_the_team_adds_claude_keeps_its_personal_file(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (harness_overlay.py:701): the team adds claude, and this clone's
    install is refused later (org policy allows only cursor), so its lockfile never
    commits. CLAUDE.local.md keeps its bytes, its record and its exclude line; only
    the commit retires them, as it retires the rest of a promoted harness."""
    from types import SimpleNamespace

    from apm_cli.compilation import personal_instructions as personal
    from apm_cli.core.scope import InstallScope
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.models.apm_package import APMPackage, clear_apm_yml_cache

    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", *CI_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    project = _repo(tmp_path / "p")
    rule = '---\napplyTo: "**"\ndescription: Team rule\n---\nTeam rule.\n'
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "team.instructions.md").write_text(rule, "utf-8")
    (project / "CLAUDE.md").write_text("# Team\n", "utf-8")
    subprocess.run(["git", "-C", str(project), "add", "CLAUDE.md", ".apm"], check=True)
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [cursor]\n", "utf-8")
    overlay.save_choice(project, ("claude",))
    written = personal.compile_personal_instructions(
        project, None, dry_run=False, info=lambda _m: None, warn=lambda _m: None
    )
    assert written == ["CLAUDE.local.md"], written
    local = project / "CLAUDE.local.md"
    exclude = project / ".git" / "info" / "exclude"
    before = (local.read_bytes(), exclude.read_bytes(), personal.instruction_paths(project))
    (project / "apm.yml").write_text(
        "name: p\nversion: 1.0.0\ntargets: [cursor, claude]\n", "utf-8"
    )
    clear_apm_yml_cache()  # the next command is a new process: it reads apm.yml afresh
    ctx = SimpleNamespace(
        project_root=project,
        apm_package=APMPackage.from_apm_yml(project / "apm.yml"),
        target_override=None,
        scope=InstallScope.PROJECT,
        frozen=False,
        logger=None,
    )

    overlay.select_personal_targets(ctx, user_scope=False)  # the policy refuses next

    after = (local.read_bytes(), exclude.read_bytes(), personal.instruction_paths(project))
    assert after == before, "a refused install retired the personal instructions"
    for action in getattr(ctx, "personal_publish", None) or ():
        action()  # the lockfile commits: the promoted harness's section goes
    assert not local.exists()
    assert personal.instruction_paths(project) == []


def test_a_pre_write_exclude_sync_keeps_a_returning_projects_orphans_excluded(
    tmp_path: Path, home: Path
) -> None:
    """QL on #6841 (:280, privacy): a run's pre-write exclude sync (no rows given) reads
    the orphans too, so a returning project's kept files never become committable if the
    run stops before it publishes its receipt."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    shared, only_p = ".cursor/x.mdc", ".cursor/only-p.mdc"
    p_shared, p_only = _written(p_dir, shared), _written(p_dir, only_p, "only mine\n")
    q_shared = _written(q_dir, shared, "theirs\n")
    overlay.save_receipt(p_dir, {shared: p_shared, only_p: p_only})
    overlay.save_receipt(q_dir, {shared: q_shared})
    away = tmp_path / "away"
    p_dir.rename(away)
    q_dir.rename(repo / "a")
    overlay.save_receipt(repo / "a", {shared: q_shared})  # Q orphans P's rows
    away.rename(repo / "c")

    overlay.sync_exclude(repo / "c", [])  # the pre-write cover of a run that then stops

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "c/.cursor" not in status, status
    assert (repo / "c" / only_p).read_text(encoding="utf-8") == "only mine\n"


def test_a_returning_projects_remove_keeps_its_orphaned_files_and_names_them_once(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """QL on #6841 (FVv27): P's rows were orphaned while it was away; back at c/, its
    receipt carries them (load) and `targets remove --local` (a retire keeping nothing)
    keeps every orphaned file, still git-excluded, named once, never silently dropped."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    shared, only_p = ".cursor/x.mdc", ".cursor/only-p.mdc"
    p_shared, p_only = _written(p_dir, shared), _written(p_dir, only_p, "only mine\n")
    q_shared = _written(q_dir, shared, "theirs\n")
    overlay.save_receipt(p_dir, {shared: p_shared, only_p: p_only})
    overlay.save_receipt(q_dir, {shared: q_shared})
    away = tmp_path / "away"
    p_dir.rename(away)
    q_dir.rename(repo / "a")
    overlay.save_receipt(repo / "a", {shared: q_shared})  # Q orphans P's rows
    away.rename(repo / "c")
    p_now = repo / "c"
    state = repo / ".git" / "apm" / "harness-overlay.json"
    capsys.readouterr()

    loaded = overlay.load_receipt(p_now)
    result = overlay.retire_personal(p_now, keep=[])
    again = overlay.retire_personal(p_now, keep=list(overlay.load_receipt(p_now)))

    assert set(loaded) == {shared, only_p}
    assert result.deleted == () and again.deleted == ()
    assert (p_now / shared).read_text(encoding="utf-8") == "mine\n"
    assert (p_now / only_p).read_text(encoding="utf-8") == "only mine\n"
    text = state.read_text(encoding="utf-8")
    assert p_shared.sha256 in text and p_only.sha256 in text, text
    for path in ("c/.cursor/x.mdc", "c/.cursor/only-p.mdc"):
        ignored = subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", path])
        assert ignored.returncode == 0, path
    out = capsys.readouterr()
    said = [line for line in (out.out + out.err).splitlines() if "Kept" in line]
    assert len(said) == 1 and only_p in said[0] and shared in said[0], (out.out, out.err)


def test_two_monorepo_projects_that_swap_folders_each_keep_rows_identity_and_exclusion(
    tmp_path: Path, home: Path
) -> None:
    """#5955 record (#6608 review follow-up): P (a/) and Q (b/) each receipt the same
    relative path, then swap folders. Q's first save at a/ must not overwrite P's row or
    root, and P's file (now at b/) stays recorded and git-excluded until P saves; after
    both save, each loads its own row and both paths are excluded."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    name = ".cursor/x.mdc"
    p_entry = _written(p_dir, name)
    (q_dir / ".cursor").mkdir()
    (q_dir / name).write_text("theirs\n", encoding="utf-8")
    q_entry = overlay.ReceiptEntry("cursor", overlay.file_digest(q_dir / name))
    overlay.save_receipt(p_dir, {name: p_entry})
    overlay.save_receipt(q_dir, {name: q_entry})
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    p_now, q_now = repo / "b", repo / "a"

    def stageable() -> str:
        return subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    overlay.save_receipt(q_now, {name: q_entry})  # Q installs first, at a/

    assert overlay.load_receipt(q_now) == {name: q_entry}
    assert {k: v.sha256 for k, v in overlay.load_receipt(p_now).items()} == {name: p_entry.sha256}
    assert "b/.cursor/x.mdc" not in stageable() and "a/.cursor/x.mdc" not in stageable()

    overlay.save_receipt(p_now, {name: p_entry})  # then P, at b/

    assert {k: v.sha256 for k, v in overlay.load_receipt(p_now).items()} == {name: p_entry.sha256}
    assert {k: v.sha256 for k, v in overlay.load_receipt(q_now).items()} == {name: q_entry.sha256}
    status = stageable()
    assert "b/.cursor/x.mdc" not in status and "a/.cursor/x.mdc" not in status, status
    assert (p_now / name).is_file() and (q_now / name).read_text(encoding="utf-8") == "theirs\n"


def test_an_empty_save_right_after_a_folder_swap_still_rehomes_the_other_project(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6841 review, FXl-h): P (a/) and Q (b/) swap folders, then Q retires its
    last personal output, so its first save is empty. The swap is still verified and P's
    rows move with P to b/: P's file stays git-excluded and loads there."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    name = ".cursor/x.mdc"
    p_entry = _written(p_dir, name)
    q_entry = _written(q_dir, name, "theirs\n")
    overlay.save_receipt(p_dir, {name: p_entry})
    overlay.save_receipt(q_dir, {name: q_entry})
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    p_now, q_now = repo / "b", repo / "a"
    (q_now / name).unlink()  # Q retired its last personal output

    overlay.save_receipt(q_now, {})  # Q's first save after the swap is empty

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "b/.cursor/x.mdc" not in status, status
    assert {k: v.sha256 for k, v in overlay.load_receipt(p_now).items()} == {name: p_entry.sha256}
    assert overlay.load_receipt(q_now) == {}


def test_the_pre_write_cover_after_a_folder_swap_keeps_the_other_projects_file_excluded(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6841 review, FXl_B): P (a/) and Q (b/) swap folders, and Q's next install
    covers its paths before writing them (the pre-write exclude sync, no projected rows).
    Until Q's receipt is published, P's file at b/ keeps its exclude line, so a run that
    stops there leaves nothing personal stageable."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    name = ".cursor/x.mdc"
    p_entry = _written(p_dir, name)
    q_entry = _written(q_dir, name, "theirs\n")
    overlay.save_receipt(p_dir, {name: p_entry})
    overlay.save_receipt(q_dir, {name: q_entry})
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    q_now = repo / "a"

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_withhold import cover_personal, establish_exclude

    with invocation_scope():  # Q's install: the cover is established, then grown
        assert establish_exclude(q_now) is None
        assert cover_personal(q_now, [name, ".cursor/new.mdc"]) is None

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "b/.cursor/x.mdc" not in status and "a/.cursor/x.mdc" not in status, status


def test_the_pre_write_cover_after_a_folder_swap_excludes_the_other_projects_own_files(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6858 review, FYHAh): P (a/) and Q (b/) swap folders, and P holds a file Q
    never had. Q's pre-write cover keeps the old lines and also covers the rows the save
    will re-home, so P's own file at its new folder is excluded before Q's receipt is
    published, and a run that stops there leaves nothing personal stageable."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    name, only_p = ".cursor/x.mdc", ".cursor/only-p.mdc"
    p_entries = {name: _written(p_dir, name), only_p: _written(p_dir, only_p, "p only\n")}
    overlay.save_receipt(p_dir, p_entries)
    overlay.save_receipt(q_dir, {name: _written(q_dir, name, "theirs\n")})
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    q_now = repo / "a"

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_withhold import cover_personal, establish_exclude

    with invocation_scope():  # Q's install: the cover is established, then grown
        assert establish_exclude(q_now) is None
        assert cover_personal(q_now, [name, ".cursor/new.mdc"]) is None

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "b/.cursor/only-p.mdc" not in status and "b/.cursor/x.mdc" not in status, status


def test_the_pre_write_cover_after_a_folder_swap_covers_the_other_projects_files_with_no_new_name(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6858 review, FYuvC): as FYHAh, but Q's run only rewrites the file it had
    already receipted (no new name). The cover still writes the lines the save will
    re-home, so P's own file at its new folder is excluded before Q's receipt is
    published, and a run that stops there leaves nothing personal stageable."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    name, only_p = ".cursor/x.mdc", ".cursor/only-p.mdc"
    p_entries = {name: _written(p_dir, name), only_p: _written(p_dir, only_p, "p only\n")}
    overlay.save_receipt(p_dir, p_entries)
    overlay.save_receipt(q_dir, {name: _written(q_dir, name, "theirs\n")})
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    q_now = repo / "a"

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_withhold import cover_personal, establish_exclude

    with invocation_scope():  # Q's install rewrites only its receipted file, then stops
        assert establish_exclude(q_now) is None
        assert cover_personal(q_now, [name]) is None

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "b/.cursor/only-p.mdc" not in status and "b/.cursor/x.mdc" not in status, status


def test_the_pre_write_cover_after_a_folder_swap_covers_the_installing_projects_own_files(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6858 review, FYW7o): P (a/) and Q (b/) swap folders, and Q holds a file P
    never had. Q's run only rewrites its already-receipted files (no new name), so the
    cover must still write Q's own lines at its new folder: Q's unique file is excluded
    before Q's receipt is published, and a run that stops there leaves nothing stageable."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    name, only_q = ".cursor/x.mdc", ".cursor/only-q.mdc"
    overlay.save_receipt(p_dir, {name: _written(p_dir, name)})
    q_entries = {
        name: _written(q_dir, name, "theirs\n"),
        only_q: _written(q_dir, only_q, "q only\n"),
    }
    overlay.save_receipt(q_dir, q_entries)
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    q_now = repo / "a"

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_withhold import cover_personal, establish_exclude

    with invocation_scope():  # Q's install rewrites only its receipted files, then stops
        assert establish_exclude(q_now) is None
        assert cover_personal(q_now, [name, only_q]) is None

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "a/.cursor/only-q.mdc" not in status and "a/.cursor/x.mdc" not in status, status


def test_an_interrupted_install_then_a_checkout_move_keeps_the_covered_file_excluded(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6858 review, FYXRF): an install covers a new personal file, writes it and
    stops before publishing its receipt; the checkout then moves. The next install's
    pre-write cover keeps the lines of the block the receipt was saved under, so that
    file stays excluded at the new location if this run stops before publishing too."""
    old = _repo(tmp_path / "old" / "repo")
    p_dir = old / "a"
    p_dir.mkdir()
    name, extra = ".cursor/x.mdc", ".cursor/extra.mdc"
    overlay.save_receipt(p_dir, {name: _written(p_dir, name)})

    from apm_cli.core.invocation_memo import invocation_scope
    from apm_cli.install.overlay_withhold import cover_personal, establish_exclude

    with invocation_scope():  # the first install covers and writes extra, then stops
        assert establish_exclude(p_dir) is None
        assert cover_personal(p_dir, [extra]) is None
        _written(p_dir, extra, "extra\n")
    (tmp_path / "new").mkdir()
    old.rename(tmp_path / "new" / "repo")
    repo = tmp_path / "new" / "repo"
    p_now = repo / "a"

    with invocation_scope():  # the next install covers its paths, then stops too
        assert establish_exclude(p_now) is None
        assert cover_personal(p_now, [name, ".cursor/new.mdc"]) is None

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "a/.cursor/extra.mdc" not in status and "a/.cursor/x.mdc" not in status, status


def test_a_displaced_projects_note_never_claims_its_moved_files_are_excluded(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#5955 (#6841 review, FXmuQ): P moves a/ -> c/ and Q takes a/. Q's save keeps P's
    rows at their recorded a/ paths, but P's files now sit under c/, where APM does not
    know them. The note says the recorded paths stay excluded and asks for a rerun of
    install in the moved project before staging; it never claims the moved files are
    excluded."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    name = ".cursor/x.mdc"
    overlay.save_receipt(p_dir, {name: _written(p_dir, name)})
    q_entry = _written(q_dir, name, "theirs\n")
    overlay.save_receipt(q_dir, {name: q_entry})
    p_dir.rename(repo / "c")
    q_dir.rename(repo / "a")
    capsys.readouterr()

    overlay.save_receipt(repo / "a", {name: q_entry})

    out = capsys.readouterr()
    said = " ".join((out.out + out.err).split())
    assert "run install again in the moved project before staging" in said, said
    assert "that project's next install reclaims them" not in said, said


def test_a_moved_checkout_whose_projects_then_swap_keeps_each_projects_row_and_exclusion(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6853 review, FXrBz): the whole checkout moves, then alpha (a/) and beta
    (b/) swap folders before either saves. The roots still name the old checkout, so the
    swap is found by offset under that old root and verified by identity: alpha's first
    save at b/ re-homes beta's row to a/ instead of overwriting it, and both personal
    files stay excluded right after that save."""
    old = _repo(tmp_path / "old" / "repo")
    a_dir, b_dir = old / "a", old / "b"
    a_dir.mkdir()
    b_dir.mkdir()
    name = ".cursor/x.mdc"
    a_entry = _written(a_dir, name)
    b_entry = _written(b_dir, name, "theirs\n")
    overlay.save_receipt(a_dir, {name: a_entry})
    overlay.save_receipt(b_dir, {name: b_entry})
    (tmp_path / "new").mkdir()
    old.rename(tmp_path / "new" / "repo")
    repo = tmp_path / "new" / "repo"
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    alpha, beta = repo / "b", repo / "a"

    overlay.save_receipt(alpha, {name: a_entry})  # alpha saves first, now at b/

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "a/.cursor/x.mdc" not in status and "b/.cursor/x.mdc" not in status, status
    assert {k: v.sha256 for k, v in overlay.load_receipt(beta).items()} == {name: b_entry.sha256}
    assert {k: v.sha256 for k, v in overlay.load_receipt(alpha).items()} == {name: a_entry.sha256}


def test_a_checkout_moved_to_its_parent_whose_projects_then_swap_keeps_each_row(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6863 review, FYJ1c): the checkout moves up into its parent folder
    (wrapper/repo -> wrapper, by a temporary rename), so its recorded roots now sit
    under the new checkout. alpha (a/) and beta (b/) then swap folders before either
    saves: alpha's first save at b/ re-homes beta's row to a/ instead of overwriting it,
    and both personal files stay excluded right after that save."""
    old = _repo(tmp_path / "wrapper" / "repo")
    a_dir, b_dir = old / "a", old / "b"
    a_dir.mkdir()
    b_dir.mkdir()
    name = ".cursor/x.mdc"
    a_entry = _written(a_dir, name)
    b_entry = _written(b_dir, name, "theirs\n")
    overlay.save_receipt(a_dir, {name: a_entry})
    overlay.save_receipt(b_dir, {name: b_entry})
    old.rename(tmp_path / "stage")
    (tmp_path / "wrapper").rmdir()
    (tmp_path / "stage").rename(tmp_path / "wrapper")
    repo = tmp_path / "wrapper"
    (repo / "a").rename(repo / "swap")
    (repo / "b").rename(repo / "a")
    (repo / "swap").rename(repo / "b")
    alpha, beta = repo / "b", repo / "a"

    overlay.save_receipt(alpha, {name: a_entry})  # alpha saves first, now at b/

    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "a/.cursor/x.mdc" not in status and "b/.cursor/x.mdc" not in status, status
    assert {k: v.sha256 for k, v in overlay.load_receipt(beta).items()} == {name: b_entry.sha256}
    assert {k: v.sha256 for k, v in overlay.load_receipt(alpha).items()} == {name: a_entry.sha256}


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need privileges on Windows")
def test_a_directory_link_left_at_the_old_folder_never_proves_a_swap(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6863 review, FYZ0mf): after the checkout moves, beta moves b/ -> c/, alpha
    a/ -> b/, and a link a -> c is left behind. Following that link would find beta's
    folder at alpha's old offset and prove a swap that never happened, re-keying beta's
    row under a/; a link is never swap proof, so no row of beta's lands under a/."""
    old = _repo(tmp_path / "old" / "repo")
    a_dir, b_dir = old / "a", old / "b"
    a_dir.mkdir()
    b_dir.mkdir()
    name = ".cursor/x.mdc"
    a_entry = _written(a_dir, name)
    b_entry = _written(b_dir, name, "theirs\n")
    overlay.save_receipt(a_dir, {name: a_entry})
    overlay.save_receipt(b_dir, {name: b_entry})
    (tmp_path / "new").mkdir()
    old.rename(tmp_path / "new" / "repo")
    repo = tmp_path / "new" / "repo"
    (repo / "b").rename(repo / "c")
    (repo / "a").rename(repo / "b")
    (repo / "a").symlink_to(repo / "c", target_is_directory=True)
    alpha = repo / "b"

    overlay.save_receipt(alpha, {name: a_entry})  # alpha saves first, now at b/

    from apm_cli.install.overlay_state import _receipt_files

    rows = _receipt_files(alpha)
    assert not any(
        key.startswith("a/") and row.get("sha256") == b_entry.sha256 for key, row in rows.items()
    ), sorted(rows)
    assert (repo / "c" / name).read_text(encoding="utf-8") == "theirs\n"  # beta's bytes kept


@pytest.mark.skipif(os.name == "nt", reason="directory symlinks need privileges on Windows")
def test_a_linked_parent_folder_never_proves_a_swap(tmp_path: Path, home: Path) -> None:
    """#5955 (#6863 review, QL on :164): after the checkout moves, beta moves c/x -> e/x,
    alpha d/x -> c/x, and d is replaced by a link to e. alpha's old offset d/x then
    reaches beta's folder through the linked PARENT (the leaf x is a real folder), so
    no folder reached through a link anywhere below the checkout proves a swap: no row
    of beta's lands under d/x/."""
    old = _repo(tmp_path / "old" / "repo")
    a_dir, b_dir = old / "d" / "x", old / "c" / "x"
    a_dir.mkdir(parents=True)
    b_dir.mkdir(parents=True)
    name = ".cursor/x.mdc"
    a_entry = _written(a_dir, name)
    b_entry = _written(b_dir, name, "theirs\n")
    overlay.save_receipt(a_dir, {name: a_entry})
    overlay.save_receipt(b_dir, {name: b_entry})
    (tmp_path / "new").mkdir()
    old.rename(tmp_path / "new" / "repo")
    repo = tmp_path / "new" / "repo"
    (repo / "e").mkdir()
    (repo / "c" / "x").rename(repo / "e" / "x")
    (repo / "d" / "x").rename(repo / "c" / "x")
    (repo / "d").rmdir()
    (repo / "d").symlink_to(repo / "e", target_is_directory=True)
    alpha = repo / "c" / "x"

    overlay.save_receipt(alpha, {name: a_entry})  # alpha saves first, now at c/x/

    from apm_cli.install.overlay_state import _receipt_files

    rows = _receipt_files(alpha)
    assert not any(
        key.startswith("d/x/") and row.get("sha256") == b_entry.sha256 for key, row in rows.items()
    ), sorted(rows)
    assert (repo / "e" / "x" / name).read_text(encoding="utf-8") == "theirs\n"  # beta's bytes kept


@pytest.mark.windows_compat
@pytest.mark.skipif(os.name != "nt", reason="directory junctions exist only on Windows")
def test_a_junctioned_parent_folder_never_proves_a_swap(tmp_path: Path, home: Path) -> None:
    """#5955 (#6863 review, FaPdv): as the linked-parent cell, with d a Windows directory
    junction to e. A junction has directory mode (S_ISLNK misses it), so it is caught as a
    name-surrogate reparse point: no row of beta's lands under d/x/."""
    import _winapi

    old = _repo(tmp_path / "old" / "repo")
    a_dir, b_dir = old / "d" / "x", old / "c" / "x"
    a_dir.mkdir(parents=True)
    b_dir.mkdir(parents=True)
    name = ".cursor/x.mdc"
    a_entry = _written(a_dir, name)
    b_entry = _written(b_dir, name, "theirs\n")
    overlay.save_receipt(a_dir, {name: a_entry})
    overlay.save_receipt(b_dir, {name: b_entry})
    (tmp_path / "new").mkdir()
    old.rename(tmp_path / "new" / "repo")
    repo = tmp_path / "new" / "repo"
    (repo / "e").mkdir()
    (repo / "c" / "x").rename(repo / "e" / "x")
    (repo / "d" / "x").rename(repo / "c" / "x")
    (repo / "d").rmdir()
    _winapi.CreateJunction(str(repo / "e"), str(repo / "d"))
    alpha = repo / "c" / "x"

    overlay.save_receipt(alpha, {name: a_entry})  # alpha saves first, now at c/x/

    from apm_cli.install.overlay_state import _receipt_files

    rows = _receipt_files(alpha)
    assert not any(
        key.startswith("d/x/") and row.get("sha256") == b_entry.sha256 for key, row in rows.items()
    ), sorted(rows)
    assert (repo / "e" / "x" / name).read_text(encoding="utf-8") == "theirs\n"  # beta's bytes kept


def test_projects_moved_into_a_folder_named_like_the_checkout_keep_their_own_rows(
    tmp_path: Path, home: Path
) -> None:
    """#5955 (#6863 review, FYsTb): the checkout stays at work/project; alpha moves
    a/ -> project/b/ and beta b/ -> project/a/. Under work/ (an ancestor that is not the
    old checkout) the offsets look like a swap, but each project's old checkout is its
    root minus its recorded offset, so no swap is proven: alpha's save never re-keys
    beta's row under a path beta never had, and beta still loads its own row."""
    repo = _repo(tmp_path / "work" / "project")
    a_dir, b_dir = repo / "a", repo / "b"
    a_dir.mkdir()
    b_dir.mkdir()
    name = ".cursor/x.mdc"
    a_entry = _written(a_dir, name)
    b_entry = _written(b_dir, name, "theirs\n")
    overlay.save_receipt(a_dir, {name: a_entry})
    overlay.save_receipt(b_dir, {name: b_entry})
    (repo / "project").mkdir()
    a_dir.rename(repo / "project" / "b")
    b_dir.rename(repo / "project" / "a")
    alpha = repo / "project" / "b"

    overlay.save_receipt(alpha, {name: a_entry})  # alpha saves first, now at project/b/

    from apm_cli.install.overlay_state import _receipt_files

    rows = _receipt_files(alpha)
    assert "project/a/b/.cursor/x.mdc" not in rows, sorted(rows)
    assert rows["b/.cursor/x.mdc"]["sha256"] == b_entry.sha256, sorted(rows)
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "project/b/.cursor/x.mdc" not in status, status  # alpha's own file stays excluded


def test_a_displaced_project_not_found_at_the_vacated_folder_keeps_its_rows_as_an_orphan(
    tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#5955 (QL on #6841): P (a/) moved out of the worktree and Q moved into a/. Q's save
    never drops P's colliding row: it stays as an orphan with its exclude lines (the safe,
    over-excluding side), named once by an [i] line, and nothing becomes stageable. When P
    comes back at c/ and saves, it reclaims its rows by root identity."""
    repo = _repo(tmp_path / "repo")
    p_dir, q_dir = repo / "a", repo / "b"
    p_dir.mkdir()
    q_dir.mkdir()
    shared, only_p = ".cursor/x.mdc", ".cursor/only-p.mdc"
    p_shared, p_only = _written(p_dir, shared), _written(p_dir, only_p, "only mine\n")
    q_shared = _written(q_dir, shared, "theirs\n")
    overlay.save_receipt(p_dir, {shared: p_shared, only_p: p_only})
    overlay.save_receipt(q_dir, {shared: q_shared})
    away = tmp_path / "away"
    p_dir.rename(away)
    q_dir.rename(repo / "a")
    q_now = repo / "a"
    state = repo / ".git" / "apm" / "harness-overlay.json"
    capsys.readouterr()

    def ignored(path: str) -> bool:
        return subprocess.run(["git", "-C", str(repo), "check-ignore", "-q", path]).returncode == 0

    overlay.save_receipt(q_now, {shared: q_shared})  # Q installs first, at a/

    out = capsys.readouterr()
    said = [line for line in (out.out + out.err).splitlines() if "[i]" in line and "a/" in line]
    assert len(said) == 1 and shared in said[0], (out.out, out.err)
    text = state.read_text(encoding="utf-8")
    assert p_shared.sha256 in text and p_only.sha256 in text, text
    assert ignored("a/.cursor/only-p.mdc") and ignored("a/.cursor/x.mdc")
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert ".cursor" not in status, status
    assert overlay.load_receipt(q_now) == {shared: q_shared}

    overlay.save_receipt(q_now, {shared: q_shared})  # named once, not on every save
    again = capsys.readouterr()
    assert [line for line in (again.out + again.err).splitlines() if "[i]" in line] == []

    away.rename(repo / "c")
    overlay.save_receipt(repo / "c", {shared: p_shared, only_p: p_only})  # P comes back

    assert {k: v.sha256 for k, v in overlay.load_receipt(repo / "c").items()} == {
        shared: p_shared.sha256,
        only_p: p_only.sha256,
    }
    assert overlay.load_receipt(q_now) == {shared: q_shared}
    rows = json.loads(state.read_text(encoding="utf-8"))["receipt"]
    assert not rows.get("orphans"), rows


def _personal_claude_project(root: Path, monkeypatch: pytest.MonkeyPatch, rule_body: str) -> Path:
    """A git project whose team targets cursor while this clone's claude is personal."""
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", *CI_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    (root / ".apm" / "instructions").mkdir(parents=True)
    rule = f'---\napplyTo: "**"\ndescription: Team rule\n---\n{rule_body}'
    (root / ".apm" / "instructions" / "team.instructions.md").write_text(rule, "utf-8")
    (root / "CLAUDE.md").write_text("# Team\n", "utf-8")
    (root / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [cursor]\n", "utf-8")
    overlay.save_choice(root, ("claude",))
    return root


def _compile_personal(project: Path, warned: list[str] | None = None) -> list[str]:
    from apm_cli.compilation import personal_instructions as personal

    sink = warned if warned is not None else []
    return personal.compile_personal_instructions(
        project, None, dry_run=False, info=lambda _m: None, warn=sink.append
    )


def test_an_edit_saved_between_the_read_and_the_write_is_kept(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (personal_instructions.py:363): your editor saves CLAUDE.local.md
    after compile read it and before compile writes it. The publication is guarded by
    the file as read: your edit survives, the file is named, and the section the
    compile did not publish is not recorded."""
    from apm_cli.compilation import personal_instructions as personal

    project = _personal_claude_project(_repo(tmp_path / "p"), monkeypatch, "Team rule.\n")
    assert _compile_personal(project) == ["CLAUDE.local.md"]
    local = project / "CLAUDE.local.md"
    rows_before = personal.instruction_paths(project)
    (project / ".apm" / "instructions" / "team.instructions.md").write_text(
        '---\napplyTo: "**"\ndescription: Team rule\n---\nA newer team rule.\n', "utf-8"
    )
    saved = b"# My notes, saved while compile ran\n"
    real_open, real_close = os.open, os.close
    reading: set[int] = set()

    def tracking_open(path, *args, **kwargs):
        descriptor = real_open(path, *args, **kwargs)
        if os.fspath(path) == os.fspath(local):
            reading.add(descriptor)
        return descriptor

    def close_then_editor_saves(descriptor):
        real_close(descriptor)
        if descriptor in reading:  # compile has read the file; the editor saves now
            reading.discard(descriptor)
            monkeypatch.setattr(os, "open", real_open)
            local.write_bytes(local.read_bytes() + saved)

    monkeypatch.setattr(os, "open", tracking_open)
    monkeypatch.setattr(os, "close", close_then_editor_saves)
    warned: list[str] = []
    written = _compile_personal(project, warned)
    monkeypatch.undo()

    assert written == [], written
    assert local.read_bytes().endswith(saved), local.read_bytes()
    assert b"A newer team rule." not in local.read_bytes()
    assert [line for line in warned if "CLAUDE.local.md" in line], warned
    assert personal.instruction_paths(project) == rows_before


def test_a_section_with_a_build_id_line_is_retired_by_targets_remove(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (personal_instructions.py:346): an instruction holding a standalone
    Build ID placeholder line is stabilized when it is written. The recorded section
    hash is the published section's, so retiring claude removes the unedited section."""
    from apm_cli.compilation import personal_instructions as personal
    from apm_cli.compilation.constants import BUILD_ID_PLACEHOLDER

    project = _personal_claude_project(
        _repo(tmp_path / "p"), monkeypatch, f"Team rule.\n\n{BUILD_ID_PLACEHOLDER}\n"
    )
    assert _compile_personal(project) == ["CLAUDE.local.md"]
    local = project / "CLAUDE.local.md"
    assert "__BUILD_ID__" not in local.read_text("utf-8")

    retired = personal.retire_personal_instructions(project, ["claude"])

    assert retired.kept_edited == (), retired
    assert not local.exists()
    assert personal.instruction_paths(project) == []


def test_a_path_recorded_for_another_project_is_never_published(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (personal_instructions.py:356): a new project sits where another
    project recorded its CLAUDE.local.md. Its row is not stored, so nothing is
    published: no file APM could never retire, and the reason is named."""
    from apm_cli.compilation import personal_instructions as personal

    repo = _repo(tmp_path / "r")
    first = _personal_claude_project(repo / "a", monkeypatch, "Team rule.\n")
    assert _compile_personal(first) == ["CLAUDE.local.md"]
    first.rename(repo / "a-moved")
    second = _personal_claude_project(repo / "a", monkeypatch, "Team rule.\n")
    warned: list[str] = []

    written = _compile_personal(second, warned)

    assert written == [], written
    assert not (second / "CLAUDE.local.md").exists()
    assert [line for line in warned if "CLAUDE.local.md" in line], warned
    assert personal.instruction_paths(second) == []


def test_your_build_id_placeholder_outside_the_section_is_kept(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (personal_instructions.py:349): only APM's section is stabilized. A
    Build ID placeholder line in your own notes keeps its bytes through a compile and
    through a retirement."""
    from apm_cli.compilation import personal_instructions as personal
    from apm_cli.compilation.constants import BUILD_ID_PLACEHOLDER

    project = _personal_claude_project(_repo(tmp_path / "p"), monkeypatch, "Team rule.\n")
    assert _compile_personal(project) == ["CLAUDE.local.md"]
    local = project / "CLAUDE.local.md"
    notes = f"# My notes\n{BUILD_ID_PLACEHOLDER}\n".encode()
    local.write_bytes(notes + local.read_bytes())
    (project / ".apm" / "instructions" / "team.instructions.md").write_text(
        '---\napplyTo: "**"\ndescription: Team rule\n---\nA newer team rule.\n', "utf-8"
    )

    assert _compile_personal(project) == ["CLAUDE.local.md"]
    assert local.read_bytes().startswith(notes), local.read_bytes()
    assert b"A newer team rule." in local.read_bytes()

    retired = personal.retire_personal_instructions(project, ["claude"])

    assert retired.kept_edited == (), retired
    assert local.read_bytes() == notes


def test_an_editor_save_while_the_output_is_staged_is_kept(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (personal_instructions.py:392): your editor saves CLAUDE.local.md
    after compile's last check, while the new content is staged. Publication compares
    the file with the one compile read, so your save survives, the file is named and
    the record keeps the section that is on disk."""
    import tempfile

    from apm_cli.install.overlay_state import state_path

    project = _personal_claude_project(_repo(tmp_path / "p"), monkeypatch, "Team rule.\n")
    assert _compile_personal(project) == ["CLAUDE.local.md"]
    local = project / "CLAUDE.local.md"
    record = json.loads(state_path(project).read_bytes())["instructions"]
    (project / ".apm" / "instructions" / "team.instructions.md").write_text(
        '---\napplyTo: "**"\ndescription: Team rule\n---\nA newer team rule.\n', "utf-8"
    )
    saved = b"# My notes, saved while compile staged its output\n"
    real_mkstemp = tempfile.mkstemp

    def staged_then_editor_saves(*args, **kwargs):
        made = real_mkstemp(*args, **kwargs)
        if os.fspath(kwargs.get("dir", "")) == os.fspath(project):
            monkeypatch.setattr(tempfile, "mkstemp", real_mkstemp)
            local.write_bytes(local.read_bytes() + saved)
        return made

    monkeypatch.setattr(tempfile, "mkstemp", staged_then_editor_saves)
    warned: list[str] = []
    written = _compile_personal(project, warned)
    monkeypatch.undo()

    assert written == [], written
    assert local.read_bytes().endswith(saved), local.read_bytes()
    assert b"A newer team rule." not in local.read_bytes()
    assert [line for line in warned if "CLAUDE.local.md" in line], warned
    assert json.loads(state_path(project).read_bytes())["instructions"] == record
    assert not [p for p in project.iterdir() if p.name.startswith(".apm-") or "tmp" in p.name]


def test_a_target_remove_under_an_unreadable_lock_keeps_the_personal_file(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (personal_instructions.py:145, personal_target_edit.py:61): with
    apm.lock.yaml unreadable the team's claims are unknown, never "none". Removing
    claude keeps CLAUDE.local.md, its record and its exclude line, and the kept line
    names the lockfile, not git tracking."""
    from apm_cli.compilation import personal_instructions as personal

    project = _personal_claude_project(_repo(tmp_path / "p"), monkeypatch, "Team rule.\n")
    assert _compile_personal(project) == ["CLAUDE.local.md"]
    local = project / "CLAUDE.local.md"
    before = local.read_bytes()
    (project / "apm.lock.yaml").write_bytes(b"<<<<<<< HEAD\nlockfile_version: [\n")

    _updated, _unchanged, retired = overlay.remove_personal_target(project, ["claude"])

    assert local.read_bytes() == before
    assert personal.instruction_paths(project) == ["CLAUDE.local.md"]
    exclude = (project / ".git" / "info" / "exclude").read_text("utf-8")
    assert "CLAUDE.local.md" in exclude, exclude
    lines = retired.unknown_lines()
    assert retired.lock is True, retired
    assert [line for line in lines if "CLAUDE.local.md" in line and "apm.lock.yaml" in line]
    assert not [line for line in lines if "git could not say" in line], lines


def test_an_unreadable_overlay_record_skips_the_personal_compile(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6761 review (personal_instructions.py:82): an unreadable harness-overlay.json is
    named once and the personal phase writes nothing; the record keeps its bytes and
    the team compile's success stands."""
    from apm_cli.install.overlay_state import state_path

    project = _personal_claude_project(_repo(tmp_path / "p"), monkeypatch, "Team rule.\n")
    record = state_path(project)
    record.write_bytes(b'{"choice": ')
    warned: list[str] = []

    written = _compile_personal(project, warned)

    assert written == [], written
    assert record.read_bytes() == b'{"choice": '
    assert not (project / "CLAUDE.local.md").exists()
    assert len([line for line in warned if os.fspath(record) in line]) == 1, warned


def _no_ci(monkeypatch) -> None:
    from apm_cli.lens.ci_scope import CI_ENV_VARS

    for name in CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("swap", [True, False], ids=["unreadable-after-scan", "readable"])
def test_a_record_unreadable_after_the_scan_never_fails_the_publish(
    tmp_path: Path, monkeypatch, swap: bool
) -> None:
    """#6938 Copilot overlay_pull_risk.py:172 (QL FOLD): the state becomes unreadable
    between the pull-risk scan and its deferred record write (after the lockfile
    commits). The publish step names the record once with its remedy and keeps its bytes,
    never raising into the team install. Control: a readable state records the edit."""
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    rel = ".cursor/rules/a.mdc"
    overlay.save_receipt(repo, {rel: _written(repo, rel)})
    (repo / rel).write_text("mine, edited\n", encoding="utf-8")
    lines: list[str] = []
    ctx = _warn_ctx(repo, lines)
    warn_personal_at_risk(ctx)  # the scan: names the edit and queues its record
    state = repo / ".git" / "apm" / "harness-overlay.json"
    if swap:
        state.write_text("{not json", encoding="utf-8")
    before = state.read_bytes()

    for action in ctx.personal_publish:  # the lockfile committed: publish runs
        action()

    if swap:
        assert state.read_bytes() == before
        named = [line for line in lines if str(state) in line or "harness record" in line]
        assert len(named) == 1 and "move it aside" in named[0], lines
    else:
        recorded = json.loads(state.read_text(encoding="utf-8"))["at_risk"]["files"]
        assert list(recorded) == [rel], recorded


def test_a_record_unreadable_after_the_scan_leaves_the_exclude_block_for_both_steps(
    tmp_path: Path, monkeypatch
) -> None:
    """#6938 Copilot overlay_pull_risk.py:156: the scan queues both the warned-edit record
    and the forget step for a teammate-tracked file, then the state turns unreadable.
    Neither step changes anything: the forget step reads the state strictly before it
    touches the receipt, so the exclude block still covers the kept personal file."""
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    kept, tracked = ".cursor/rules/a.mdc", ".cursor/rules/b.mdc"
    overlay.save_receipt(repo, {kept: _written(repo, kept), tracked: _written(repo, tracked)})
    (repo / kept).write_text("mine, edited\n", encoding="utf-8")
    (repo / tracked).write_text("theirs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", tracked], check=True)
    lines: list[str] = []
    ctx = _warn_ctx(repo, lines)
    state = repo / ".git" / "apm" / "harness-overlay.json"
    exclude = _exclude(repo).read_bytes()
    with invocation_scope():  # one command: a named record is read as no state after
        warn_personal_at_risk(ctx)  # queues the record (kept) and the forget step (tracked)
        assert len(ctx.personal_publish) == 2, lines
        state.write_text("{not json", encoding="utf-8")
        for action in ctx.personal_publish:
            action()

    assert state.read_bytes() == b"{not json"
    assert _exclude(repo).read_bytes() == exclude, "the exclude block changed"
    assert f"/{kept}".encode() in exclude
    # Control: the TEAM's tracked file stays stageable; the kept personal file does not.
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert f"A  {tracked}" in status and kept not in status, status
    named = [line for line in lines if str(state) in line or "harness record" in line]
    assert len(named) == 1, lines


def test_an_unwritable_state_folder_is_named_once_for_both_deferred_steps(
    tmp_path: Path, monkeypatch
) -> None:
    """#6938 Copilot overlay_pull_risk.py:182: the scan queues the warned-edit record and
    the forget step, and the state folder is readable but not writable. Both steps fail
    alike; the repair is named exactly once (the once-per-run diagnostic)."""
    import tempfile

    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    kept, tracked = ".cursor/rules/a.mdc", ".cursor/rules/b.mdc"
    overlay.save_receipt(repo, {kept: _written(repo, kept), tracked: _written(repo, tracked)})
    (repo / kept).write_text("mine, edited\n", encoding="utf-8")
    (repo / tracked).write_text("theirs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", tracked], check=True)
    lines: list[str] = []
    ctx = _warn_ctx(repo, lines)
    warn_personal_at_risk(ctx)
    assert len(ctx.personal_publish) == 2, lines
    state = repo / ".git" / "apm" / "harness-overlay.json"
    before = state.read_bytes()
    real = tempfile.mkstemp

    def refused(*args, **kwargs):  # the state folder is readable, not writable (I/O)
        if str(kwargs.get("dir", args[2] if len(args) > 2 else "")) == str(state.parent):
            raise PermissionError(13, "Permission denied", str(state.parent))
        return real(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(tempfile, "mkstemp", refused)
        for action in ctx.personal_publish:
            action()

    repair = [line for line in lines if "Could not save the edits APM warned about" in line]
    assert len(repair) == 1, lines
    assert state.read_bytes() == before  # nothing saved, nothing torn
    assert (repo / kept).read_text(encoding="utf-8") == "mine, edited\n"


def _committed(warn, ctx) -> None:
    """Run *warn*, then the personal steps a committed install publishes (#6840 I7)."""
    warn(ctx)
    for action in getattr(ctx, "personal_publish", None) or ():
        action()


def _warn_ctx(root: Path, lines: list[str]):
    """A context whose logger, like CommandLogger, names a warning_once line once."""
    from types import SimpleNamespace

    def once(message: str, symbol: str = "warning") -> None:
        if message not in lines:
            lines.append(message)

    logger = SimpleNamespace(warning=lines.append, warning_once=once)
    return SimpleNamespace(project_root=root, logger=logger)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_linked_overlay_state_never_aborts_the_team_install_in_the_pull_risk_path(
    tmp_path: Path, monkeypatch
) -> None:
    """#6840 Copilot targets.py:528 (QL A, #6608 C3i): a linked .git/apm is already named
    once and disables only the personal layer; the pull-risk path never raises on it."""
    from apm_cli.install.overlay_pull_risk import personal_state_present, warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (repo / ".git" / "apm").symlink_to(elsewhere, target_is_directory=True)
    lines: list[str] = []

    present = personal_state_present(repo)
    warn_personal_at_risk(_warn_ctx(repo, lines))

    assert present is False
    assert lines == []
    assert list(elsewhere.iterdir()) == []


def test_an_edited_personal_file_is_never_warned_under_ci(tmp_path: Path, monkeypatch) -> None:
    """#6840 Copilot (QL D): the pull-risk scan runs outside CI only; under CI=true an
    edited receipted file is not named and no warned edit is recorded."""
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    overlay.save_receipt(repo, {".cursor/rules/a.mdc": _written(repo, ".cursor/rules/a.mdc")})
    (repo / ".cursor/rules/a.mdc").write_text("mine, edited\n", encoding="utf-8")
    monkeypatch.setenv("CI", "true")
    lines: list[str] = []

    warn_personal_at_risk(_warn_ctx(repo, lines))

    assert lines == []
    state = (repo / ".git" / "apm" / "harness-overlay.json").read_text(encoding="utf-8")
    assert "at_risk" not in json.loads(state)


def test_a_sibling_projects_install_keeps_the_warned_edit_of_another(
    tmp_path: Path, monkeypatch
) -> None:
    """#6840 Copilot overlay_pull_risk.py:122 (QL C): projects in one worktree share the
    state file, so a warned edit is keyed by its worktree path; installing project b
    never drops project a's record of the same project-relative path."""
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    rel = ".cursor/rules/a.mdc"
    a, b = repo / "a", repo / "b"
    a.mkdir()
    b.mkdir()
    overlay.save_receipt(a, {rel: _written(a, rel)})
    overlay.save_receipt(b, {rel: _written(b, rel)})
    (a / rel).write_text("mine, edited\n", encoding="utf-8")
    state = repo / ".git" / "apm" / "harness-overlay.json"
    _committed(warn_personal_at_risk, _warn_ctx(a, []))  # the record lands at commit (I7)
    recorded = json.loads(state.read_text(encoding="utf-8")).get("at_risk", {}).get("files", {})
    assert list(recorded) == [f"a/{rel}"], recorded

    _committed(warn_personal_at_risk, _warn_ctx(b, []))

    after = json.loads(state.read_text(encoding="utf-8"))["at_risk"]["files"]
    assert after == recorded


def _aged(repo: Path, rel: str) -> overlay.ReceiptEntry:
    """A receipt row whose stat token was verified long after the write: it proves the
    bytes with no hash where the filesystem stamps with this host's clock."""
    import time

    from apm_cli.utils.stat_token import stamp_of

    path = repo / rel
    stamp = stamp_of(os.lstat(path))
    later = time.time_ns() + 600 * 10**9
    return overlay.ReceiptEntry("cursor", overlay.file_digest(path), stamp=stamp, verified_at=later)


def _replayable(repo: Path, text: str = "mine\n", *, aged: bool = False) -> str:
    (repo / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [claude]\n", encoding="utf-8")
    rel = ".cursor/rules/a.mdc"
    entry = _written(repo, rel, text)
    overlay.save_receipt(repo, {rel: _aged(repo, rel) if aged else entry})
    overlay.save_choice(repo, ["cursor"])
    return rel


_HOST_CLOCK_ONLY = pytest.mark.skipif(
    os.name == "nt", reason="ctime is not a change time on Windows: every check hashes"
)


@pytest.mark.parametrize("token", ["young", pytest.param("aged", marks=_HOST_CLOCK_ONLY)])
def test_an_edited_personal_file_is_never_replayed(tmp_path: Path, token: str) -> None:
    """#6840 Copilot targets.py:532 (QL B, data): a converged replay must not stand in
    for the run that names an edited personal file's pull risk, so an edit declines it,
    whether a young token sends it to the hash or an aged token's size and ctime differ;
    the unedited control still replays."""
    from apm_cli.install.overlay_withhold import personal_replay_refusal

    repo = _repo(tmp_path / "repo")
    rel = _replayable(repo, aged=token == "aged")
    unedited = personal_replay_refusal(repo, None, policy_constrains=False, probe_home=False)
    (repo / rel).write_text("mine, edited\n", encoding="utf-8")

    edited = personal_replay_refusal(repo, None, policy_constrains=False, probe_home=False)

    assert unedited is None
    assert edited == "personal file edited"
    assert (repo / rel).read_text(encoding="utf-8") == "mine, edited\n"


@pytest.mark.parametrize("token", ["young", pytest.param("aged", marks=_HOST_CLOCK_ONLY)])
def test_the_replay_edit_check_hashes_only_a_young_token(
    tmp_path: Path, monkeypatch, token: str
) -> None:
    """#6840 (QL B cost, rule (e): OLD 3 stat syscalls and 1 read per receipted file;
    NEW 1 lstat when aged): the replay's own lstat serves the missing check and the bytes
    owner. An aged, unchanged token on a host-clock filesystem proves the bytes with no
    hash; a young (racy) token still hashes: file_digest's two stat checks and one read."""
    from apm_cli.install.overlay_withhold import personal_replay_refusal
    from apm_cli.utils.stat_token import clock_is_host

    repo = _repo(tmp_path / "repo")
    rel = _replayable(repo, aged=token == "aged")
    if token == "aged" and not clock_is_host(repo):
        pytest.skip("this filesystem does not stamp with the host clock: every check hashes")
    target = os.fspath(repo / rel)
    calls: list[str] = []
    real_lstat, real_stat = os.lstat, os.stat

    def counted_lstat(path, *args, **kwargs):
        if os.fspath(path) == target:
            calls.append("lstat")
        return real_lstat(path, *args, **kwargs)

    def counted_stat(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == target:
            calls.append("stat")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", counted_lstat)
    monkeypatch.setattr(os, "stat", counted_stat)

    refusal = personal_replay_refusal(repo, None, policy_constrains=False, probe_home=False)

    monkeypatch.undo()
    assert refusal is None
    assert len(calls) == (1 if token == "aged" else 3), calls
    assert (repo / rel).read_text(encoding="utf-8") == "mine\n"


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="chmod 000 does not deny reads on Windows or to root",
)
def test_an_unreadable_receipted_file_never_aborts_the_pull_risk_scan(
    tmp_path: Path, monkeypatch
) -> None:
    """#6840 Copilot overlay_pull_risk:119 (QL E, C3i): a receipted file the scan cannot
    read is never classified as edited or replaced and never aborts the team install;
    its receipt and its recorded edit stay (naming stays with the _bytes_held owner)."""
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    rel = ".cursor/rules/a.mdc"
    overlay.save_receipt(repo, {rel: _written(repo, rel)})
    (repo / rel).write_text("mine, edited\n", encoding="utf-8")
    warn_personal_at_risk(_warn_ctx(repo, []))
    state = repo / ".git" / "apm" / "harness-overlay.json"
    before = state.read_bytes()
    (repo / rel).chmod(0)
    lines: list[str] = []
    try:
        warn_personal_at_risk(_warn_ctx(repo, lines))
    finally:
        (repo / rel).chmod(0o644)

    assert [line for line in lines if rel in line] == []
    assert state.read_bytes() == before
    assert (repo / rel).read_text(encoding="utf-8") == "mine, edited\n"


def test_a_warned_edit_declines_the_replay_until_the_full_run_settles_it(
    tmp_path: Path,
) -> None:
    """#6840 Copilot overlay_withhold:724 (QL F, data): a warned edit a pull replaced with
    the receipt's own bytes passes the bytes check, so the shared replay check consults
    the pull-risk record: while a recorded edit sits on a receipt path, the replay never
    stands in for the run that names it replaced. Control: no record, the replay stands."""
    from apm_cli.install.overlay_withhold import personal_replay_refusal

    repo = _repo(tmp_path / "repo")
    rel = _replayable(repo)
    control = personal_replay_refusal(repo, None, policy_constrains=False, probe_home=False)
    state = repo / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    state.write_text(json.dumps({**data, "at_risk": {"files": {rel: "0" * 64}}}), "utf-8")

    refusal = personal_replay_refusal(repo, None, policy_constrains=False, probe_home=False)

    assert control is None
    assert refusal == "personal edit warned"
    assert (repo / rel).read_text(encoding="utf-8") == "mine\n"


def test_the_replay_reads_the_state_file_no_more_for_the_warned_edit_check(
    tmp_path: Path, monkeypatch
) -> None:
    """#6840 (QL F cost): the warned-edit check reuses the state the replay check already
    read; with no record the replay opens harness-overlay.json 7 times, the same count as
    before the check (measured at 0c3b24ad), so it adds no read."""
    import builtins

    from apm_cli.install.overlay_withhold import personal_replay_refusal

    repo = _repo(tmp_path / "repo")
    _replayable(repo)
    target = os.fspath(repo / ".git" / "apm" / "harness-overlay.json")
    opens: list[str] = []
    real_os_open, real_open = os.open, builtins.open

    def counted_os_open(path, *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == target:
            opens.append(target)
        return real_os_open(path, *args, **kwargs)

    def counted_open(file, *args, **kwargs):
        if isinstance(file, (str, os.PathLike)) and os.fspath(file) == target:
            opens.append(target)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(os, "open", counted_os_open)
    monkeypatch.setattr(builtins, "open", counted_open)

    refusal = personal_replay_refusal(repo, None, policy_constrains=False, probe_home=False)

    monkeypatch.undo()
    assert refusal is None
    assert len(opens) == 7, opens
    assert (repo / ".git" / "apm" / "harness-overlay.json").exists()


_STATE_WRITERS = frozenset(
    {
        "_write_state",
        "save_receipt",
        "save_choice",
        "sync_exclude",
        "stash_promoted",
        "atomic_write_text",
        "write_text",
        "write_bytes",
        "_remember_left_team",
    }
)
# The span the replay refusal threads its one state read through (t4b (B), #6840):
# module -> functions. None may write the state file, so the threaded state is never stale.
_THREADED_SPAN = {
    "overlay_withhold.py": (
        "_readable_replay_refusal",
        "unserved_personal",
        "_noted_served",
    ),
    "overlay_pull_risk.py": ("warned_pending", "_receipt_refusal"),
    "overlay_state.py": ("exclude_current", "_receipt_files", "_moved_worktrees"),
    "overlay_exclude.py": ("_rendered_exclude",),
    "overlay_rehome.py": ("orphan_paths",),
}


def test_the_threaded_state_never_spans_a_state_write(tmp_path: Path) -> None:
    """t4b (B) negative control (QL): the replay refusal reads the state file once and
    threads it to the exclude check; no function in that span writes the state file, so
    the threaded copy is never stale, and the refusal leaves the file's bytes as found."""
    import ast

    from apm_cli import install
    from apm_cli.install.overlay_withhold import personal_replay_refusal

    root = Path(install.__file__).parent
    for module, names in _THREADED_SPAN.items():
        tree = ast.parse((root / module).read_text(encoding="utf-8"))
        bodies = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
        for name in names:
            called = {
                c.func.id if isinstance(c.func, ast.Name) else getattr(c.func, "attr", "")
                for c in ast.walk(bodies[name])
                if isinstance(c, ast.Call)
            }
            assert not called & _STATE_WRITERS, (module, name, sorted(called & _STATE_WRITERS))

    repo = _repo(tmp_path / "repo")
    _replayable(repo)
    state = repo / ".git" / "apm" / "harness-overlay.json"
    before = state.read_bytes()

    assert personal_replay_refusal(repo, None, policy_constrains=False, probe_home=False) is None
    assert state.read_bytes() == before


def _seed_record(repo: Path, rel: str) -> None:
    """A REAL deployment record of *rel* in this clone's records (APM home)."""
    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.scope import InstallScope
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.utils.content_hash import compute_file_hash

    seeded = DeploymentMaterializationSession(repo, InstallScope.PROJECT, None)
    target = KNOWN_TARGETS["cursor" if rel.startswith(".cursor/") else "copilot"]
    seeded.record({repo / rel: compute_file_hash(repo / rel)}, [target], "./p")
    seeded.flush()


def _records_name(repo: Path, rel: str) -> bool:
    """Whether this clone's deployment records on disk (APM home) hold a record keyed *rel*."""
    from apm_cli.core.deployment_ledger import (
        DeploymentLedgerCodec,
        materialization_evidence_paths,
    )
    from apm_cli.core.scope import InstallScope

    records = materialization_evidence_paths(repo, InstallScope.PROJECT)[0]
    if not records.is_file():
        return False
    rows = json.loads(records.read_text(encoding="utf-8"))["records"]
    ledger = DeploymentLedgerCodec.from_rows(rows)
    return rel in {record.locator.value for record in ledger.records.values()}


def _records_folder(repo: Path) -> Path:
    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    return materialization_evidence_paths(repo, InstallScope.PROJECT)[0].parent


def _fault_records_writes(monkeypatch, repo: Path, call: str) -> list[str]:
    """Fail the I/O boundary *call* (``os.replace``/``os.link`` or ``tempfile.mkstemp``)
    only for this clone's deployment-records folder; every other write goes through."""
    import tempfile

    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    folder = str(materialization_evidence_paths(repo, InstallScope.PROJECT)[0].parent)
    module, name = (tempfile, "mkstemp") if call == "mkstemp" else (os, call)
    real = getattr(module, name)
    hits: list[str] = []  # the fault fired: a cell can never pass without it

    def faulted(*args, **kwargs):
        named = [str(a) for a in args] + [str(v) for v in kwargs.values()]
        if any(text.startswith(folder) for text in named):
            hits.append(name)
            raise PermissionError(13, "Permission denied", folder)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, faulted)
    return hits


@pytest.mark.parametrize("lock", ["team-lock-claims-it", "no-lock-claim"])
def test_the_lock_wins_over_a_tracked_personal_claim_in_the_cleanup_predicate(
    tmp_path: Path, lock: str
) -> None:
    """t5a (QL): cleanup_keeps keeps a path only when this clone's personal record claims
    it, git tracks it AND the team lock does not claim it. A dual-claimed path is a team
    record: the lock wins, so an unedited team leftover still retires (J29). Control:
    with no lock claim the tracked personal path is kept."""
    from apm_cli.install.overlay_pull_risk import cleanup_keeps

    project = _repo(tmp_path / "p")
    rel = ".agents/skills/review/SKILL.md"
    overlay.save_receipt(project, {rel: _written(project, rel)})
    subprocess.run(["git", "-C", str(project), "add", "-f", rel], check=True)
    if lock == "team-lock-claims-it":
        _lock_claiming(project, rel)

    kept = cleanup_keeps(project, [rel])

    assert kept == (frozenset() if lock == "team-lock-claims-it" else frozenset({rel}))
    assert (project / rel).read_text(encoding="utf-8") == "mine\n"  # the predicate deletes nothing
    assert rel in overlay.load_receipt(project)


@pytest.mark.parametrize("lock", ["team-lock-claims-it", "no-lock-claim", "unreadable-lock"])
def test_releasing_a_replaced_path_never_retires_a_team_record(
    tmp_path: Path, monkeypatch, lock: str
) -> None:
    """t5a (QL gating): the forget step releases APM's deployment records of a path a
    teammate commit replaced, but never a path the team lock claims (the lock wins, so
    J29 still retires that leftover later). An unreadable lock releases nothing (fail
    closed). Control: with no lock claim the personal record is released."""
    from apm_cli.core import receipt_orphans

    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    project = _repo(tmp_path / "p")
    rel = ".agents/skills/review/SKILL.md"
    _written(project, rel)
    _seed_record(project, rel)  # a REAL record of the path
    assert _records_name(project, rel)
    if lock == "team-lock-claims-it":
        _lock_claiming(project, rel)
    elif lock == "unreadable-lock":
        (project / "apm.lock.yaml").write_text("\x00\xff not yaml", encoding="latin-1")

    freed = receipt_orphans.release_team_replaced(project, [rel])

    # What the release retired, read back from the records on disk.
    retired = [] if _records_name(project, rel) else [project / rel]
    assert (project / rel).read_text(encoding="utf-8") == "mine\n"

    assert retired == ([project / rel] if lock == "no-lock-claim" else []), retired
    # The claim may drop only for a path released or the lock claims; never after an
    # unreadable lock (the t5a setup: a claim gone while its record stays).
    assert freed == (frozenset() if lock == "unreadable-lock" else frozenset({rel})), freed


def test_an_unreadable_lock_keeps_the_personal_claim_so_the_next_run_keeps_the_file(
    tmp_path: Path, monkeypatch
) -> None:
    """t5a (PGM review of f2c700c8): the forget step under an unreadable lock releases no
    record, so it drops no claim either. The next run, with a readable lock that does not
    claim the path, still finds the claim and keeps the team's tracked file."""
    from apm_cli.install.overlay_pull_risk import cleanup_keeps, warn_personal_at_risk

    _no_ci(monkeypatch)
    repo = _repo(tmp_path / "repo")
    rel = ".cursor/rules/b.mdc"
    overlay.save_receipt(repo, {rel: _written(repo, rel)})
    (repo / rel).write_text("theirs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", rel], check=True)
    lines: list[str] = []
    ctx = _warn_ctx(repo, lines)
    warn_personal_at_risk(ctx)
    (repo / "apm.lock.yaml").write_text("\x00\xff not yaml", encoding="latin-1")
    for action in ctx.personal_publish:
        action()

    assert rel in overlay.load_receipt(repo), lines
    _lock_claiming(repo, ".github/other.md")  # the next run: readable, not claiming it
    assert cleanup_keeps(repo, [rel]) == frozenset({rel})
    assert (repo / rel).read_text(encoding="utf-8") == "theirs\n"
    assert any("Your personal copy of" in line and rel in line for line in lines), lines


def test_a_failed_record_release_keeps_the_personal_claim(tmp_path: Path, monkeypatch) -> None:
    """t5a (QL gating): the forget step releases the records BEFORE it drops the claim, so
    a release that fails leaves the claim in place and cleanup_keeps still keeps the
    team's tracked file: never a claim gone with its record left (the t5a deletion)."""
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    repo = _repo(tmp_path / "repo")
    rel = ".cursor/rules/b.mdc"
    overlay.save_receipt(repo, {rel: _written(repo, rel)})
    _seed_record(repo, rel)
    (repo / rel).write_text("theirs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", rel], check=True)

    lines: list[str] = []
    ctx = _warn_ctx(repo, lines)
    warn_personal_at_risk(ctx)
    with monkeypatch.context() as patched:
        hits = _fault_records_writes(patched, repo, "mkstemp")  # the records write fails
        for action in ctx.personal_publish:  # never raises: the team install goes on
            action()

    assert hits, "the records fault never fired"
    folder = str(_records_folder(repo))
    named = [line for line in lines if "Could not save" in line]
    assert len(named) == 1 and folder in named[0], lines

    assert rel in overlay.load_receipt(repo), lines
    assert (repo / rel).read_text(encoding="utf-8") == "theirs\n"
    assert _records_name(repo, rel)


def test_unreadable_deployment_records_keep_the_personal_claim(tmp_path: Path, monkeypatch) -> None:
    """t5a (PGM review of 4cfd79e7): when APM's deployment records cannot be loaded
    (_bound_session is None: EACCES, an unbound or invalid records file), the forget step
    releases nothing, so it drops no claim either: the claim and the file survive."""
    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk

    _no_ci(monkeypatch)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    repo = _repo(tmp_path / "repo")
    rel = ".cursor/rules/b.mdc"
    overlay.save_receipt(repo, {rel: _written(repo, rel)})
    _seed_record(repo, rel)
    records = materialization_evidence_paths(repo, InstallScope.PROJECT)[0]
    records.write_text("{not json", encoding="utf-8")  # the records cannot be loaded
    (repo / rel).write_text("theirs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", rel], check=True)
    lines: list[str] = []
    ctx = _warn_ctx(repo, lines)
    warn_personal_at_risk(ctx)
    for action in ctx.personal_publish:
        action()

    assert rel in overlay.load_receipt(repo), lines
    assert (repo / rel).read_text(encoding="utf-8") == "theirs\n"
    assert records.read_text(encoding="utf-8") == "{not json"  # never rewritten


def test_a_records_write_that_fails_keeps_the_claim_and_the_record(
    tmp_path: Path, monkeypatch
) -> None:
    """t5a (L1c on (a)): the REAL deployment-records write fails mid-release (the
    session's _persist raises). Nothing was released, so the personal claim, the file and
    APM's record of it all survive: never a claim gone with its record left."""
    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.scope import InstallScope
    from apm_cli.install.overlay_pull_risk import warn_personal_at_risk
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.utils.content_hash import compute_file_hash

    _no_ci(monkeypatch)
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    repo = _repo(tmp_path / "repo")
    rel = ".cursor/rules/b.mdc"
    overlay.save_receipt(repo, {rel: _written(repo, rel)})
    seeded = DeploymentMaterializationSession(repo, InstallScope.PROJECT, None)
    seeded.record({repo / rel: compute_file_hash(repo / rel)}, [KNOWN_TARGETS["cursor"]], "./p")
    seeded.flush()
    (repo / rel).write_text("theirs\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", rel], check=True)

    lines: list[str] = []
    ctx = _warn_ctx(repo, lines)
    warn_personal_at_risk(ctx)
    with monkeypatch.context() as patched:
        hits = _fault_records_writes(patched, repo, "replace")  # never published
        hits += _fault_records_writes(patched, repo, "link")
        for action in ctx.personal_publish:  # never raises: the team install goes on
            action()

    assert hits, "the records fault never fired"
    folder = str(_records_folder(repo))
    named = [line for line in lines if "Could not save" in line]
    assert len(named) == 1 and folder in named[0], lines

    assert rel in overlay.load_receipt(repo), lines
    assert (repo / rel).read_text(encoding="utf-8") == "theirs\n"
    fresh = DeploymentMaterializationSession(repo, InstallScope.PROJECT, None)
    assert any(path.endswith(rel) for path in fresh.receipt_records()), "the record was lost"


def test_orphan_cleanup_consults_the_predicate_for_a_tracked_personal_claim(
    tmp_path: Path, home: Path
) -> None:
    """t5a step B (per-path proof): orphan cleanup keeps a path this clone's personal
    record claims and git tracks, whatever the deployment records say. Control: an
    unclaimed, untracked orphan recorded the same way is deleted by the same run, so
    the kept path is a real keep decision, not a cleanup that deletes nothing."""
    from apm_cli.core.receipt_orphans import remove_receipt_orphans
    from apm_cli.core.scope import InstallScope
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.utils.diagnostics import DiagnosticCollector

    project = _repo(tmp_path / "p")
    rel = ".agents/skills/review/SKILL.md"
    other = ".agents/skills/other/SKILL.md"
    overlay.save_receipt(project, {rel: _written(project, rel)})
    _written(project, other)
    subprocess.run(["git", "-C", str(project), "add", "-f", rel], check=True)
    _seed_record(project, rel)
    _seed_record(project, other)
    lock = LockFile.from_yaml("lockfile_version: '4'\ndependencies: []\n")

    result = remove_receipt_orphans(
        project,
        InstallScope.PROJECT,
        lock,
        diagnostics=DiagnosticCollector(),
        targets=[KNOWN_TARGETS["copilot"]],
    )

    assert result.deleted == [other]
    assert not (project / other).exists()
    assert (project / rel).read_text(encoding="utf-8") == "mine\n"
    assert rel in overlay.load_receipt(project)


@pytest.mark.parametrize(
    ("claim", "claimed"),
    [("./CLAUDE.local.md", True), ("claude.LOCAL.md", True), ("notes/CLAUDE.local.md", False)],
    ids=["dot-slash", "case-variant", "unclaimed"],
)
def test_a_lock_claim_in_any_spelling_keeps_the_personal_compile_off_the_teams_file(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, claim: str, claimed: bool
) -> None:
    """#6761 Copilot (personal_instructions.py:293): the lock claims CLAUDE.local.md in
    another spelling while the team's file is absent. The one claim predicate
    (lock_claimed) makes it the team's, so the personal compile writes and records
    nothing there; a claim on another path leaves the personal file written."""
    from apm_cli.compilation import personal_instructions as personal

    project = _personal_claude_project(_repo(tmp_path / "p"), monkeypatch, "Team rule.\n")
    _lock_claiming(project, claim)

    written = _compile_personal(project)

    local = project / "CLAUDE.local.md"
    if claimed:
        assert written == [], written
        assert not local.exists()
        assert personal.instruction_paths(project) == []
    else:
        assert written == ["CLAUDE.local.md"], written
        assert b"Team rule." in local.read_bytes()


def test_compile_routes_personal_outputs_from_installs_team_decision(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """QL (pre-tag compose): compile and install route personal outputs from the same
    team decision. With no apm.yml targets: the team is inferred from git (a tracked
    .cursor marker), so this clone's saved claude is personal for install; compile
    writes the team's instructions to CLAUDE.local.md for it, never a team file."""
    from apm_cli.compilation import personal_instructions as personal
    from apm_cli.install.team_split import manifest_split
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.models.apm_package import APMPackage

    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", *CI_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    project = _repo(tmp_path / "p")
    _commit(project, ".cursor/rules/team.mdc")
    rule = '---\napplyTo: "**"\ndescription: Team rule\n---\nTeam rule.\n'
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / ".apm" / "instructions" / "team.instructions.md").write_text(rule, "utf-8")
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\n", "utf-8")
    overlay.save_choice(project, ("claude",))
    split = manifest_split(project, APMPackage.from_apm_yml(project / "apm.yml"))
    install_personal = overlay.personal_targets(split, overlay.personal_choice(project)).harnesses

    written = personal.compile_personal_instructions(
        project, None, dry_run=False, info=lambda _m: None, warn=lambda _m: None
    )

    assert split.mode == "inferred" and "cursor" in split.team, split
    assert "claude" in install_personal, install_personal
    assert written == ["CLAUDE.local.md"], written
    assert b"Team rule." in (project / "CLAUDE.local.md").read_bytes()
    assert personal.instruction_paths(project) == ["CLAUDE.local.md"]


def _narrowed_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A team that declares copilot (its lock records .github), and an install run with
    ``--target cursor``: the target phase only, before the policy gate and the commit."""
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.models.apm_package import APMPackage

    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", *CI_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    project = _repo(tmp_path / "p")
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [copilot]\n", "utf-8")
    _lock_claiming(project, ".github/copilot-instructions.md")
    ctx = SimpleNamespace(
        project_root=project,
        apm_package=APMPackage.from_apm_yml(project / "apm.yml"),
        target_override="cursor",
        scope=InstallScope.PROJECT,
        frozen=False,
        logger=None,
    )
    overlay.select_personal_targets(ctx, user_scope=False)
    return project, ctx


def test_a_dropped_lock_harness_is_recorded_as_left_only_once_the_install_commits(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E08 step 5 (Copilot review): the manifest genuinely drops a harness the lock
    records (copilot), so the run has a left harness to remember. Before the commit
    actions run (a refused install never runs them) the overlay state keeps its bytes;
    once the install commits, copilot is recorded as left."""
    from types import SimpleNamespace

    from apm_cli.core.scope import InstallScope
    from apm_cli.lens.ci_scope import CI_ENV_VARS
    from apm_cli.models.apm_package import APMPackage

    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", *CI_ENV_VARS):
        monkeypatch.delenv(name, raising=False)
    project = _repo(tmp_path / "p")
    (project / "apm.yml").write_text("name: p\nversion: 1.0.0\ntargets: [claude]\n", "utf-8")
    _lock_claiming(project, ".github/copilot-instructions.md")
    state = project / ".git" / "apm" / "harness-overlay.json"
    before = state.read_bytes() if state.exists() else None
    ctx = SimpleNamespace(
        project_root=project,
        apm_package=APMPackage.from_apm_yml(project / "apm.yml"),
        target_override=None,
        scope=InstallScope.PROJECT,
        frozen=False,
        logger=None,
    )

    overlay.select_personal_targets(ctx, user_scope=False)

    assert (state.read_bytes() if state.exists() else None) == before
    for action in getattr(ctx, "personal_publish", None) or ():
        action()  # the lockfile commits
    recorded = json.loads(state.read_text(encoding="utf-8"))
    assert "copilot" in recorded.get("left_team", ()), recorded


def test_a_refused_narrowed_install_never_records_the_team_as_left(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E08 step 5 (QL): a policy-refused `apm install --target cursor` changes nothing,
    and that includes this clone's overlay state: the left-team record is written only
    once the install commits (the refused run never runs its commit actions)."""
    project, _ctx = _narrowed_install(tmp_path, monkeypatch)

    state = project / ".git" / "apm" / "harness-overlay.json"
    recorded = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    assert "left_team" not in recorded, recorded


def test_a_narrowed_install_never_records_the_declared_team_as_left(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E08 (b) (QL): `--target cursor` narrows one run, not the team; even once that
    install commits, the declared copilot is never recorded as a harness the team left."""
    project, ctx = _narrowed_install(tmp_path, monkeypatch)

    for action in getattr(ctx, "personal_publish", None) or ():
        action()  # the lockfile commits

    state = project / ".git" / "apm" / "harness-overlay.json"
    recorded = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    assert "copilot" not in (recorded.get("left_team") or ()), recorded
