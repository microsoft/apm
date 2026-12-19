"""A post-commit write to this clone's .git/apm state that fails never fails the command.

#6982 (QL ruling, 12 cells): install, uninstall and prune of a project with a personal
layer, for each way to spell the team (omitted, empty, legacy null, explicit), while
every write under .git/apm is refused (as a read-only folder refuses a non-root user,
#6938). The team command converges: exit 0, the failure named once with its repair,
no half-written state (.git/apm keeps its bytes), and .git/info/exclude byte-identical
(Law C).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle import driver
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-transaction.committed_command_finishes"),
]

MEMBER, OUTSIDER = "claude", "cursor"
PACKAGES = ("review", "lint")
DROPPED = "lint"
TEAMS = {
    "omitted": "",
    "empty": "targets: []\n",
    "legacy-null": "target: null\n",
    "explicit": f"targets: [{MEMBER}]\n",
}

# Every write under .git/apm is refused (the team_shape axis' personal-save fault).
STATE_WRITE_FAULT = """
import builtins as _builtins
import errno as _errno
import io as _io
import os as _os

_real = (_os.replace, _os.rename, _os.open, _os.mkdir, _builtins.open)
_DIR = _os.sep + _os.path.join(".git", "apm")


def _personal(path):
    try:
        text = _os.fspath(path)
    except TypeError:
        return False
    text = text.decode() if isinstance(text, bytes) else text
    full = _os.path.abspath(text)
    return (_DIR + _os.sep) in full or full.endswith(_DIR)


def _deny(path):
    raise PermissionError(_errno.EACCES, "Permission denied", _os.fspath(path))


def _replace(src, dst, *args, **kwargs):
    if _personal(dst):
        _deny(dst)
    return _real[0](src, dst, *args, **kwargs)


def _rename(src, dst, *args, **kwargs):
    if _personal(dst):
        _deny(dst)
    return _real[1](src, dst, *args, **kwargs)


def _os_open(path, flags, *args, **kwargs):
    if flags & (_os.O_WRONLY | _os.O_RDWR | _os.O_CREAT) and _personal(path):
        _deny(path)
    return _real[2](path, flags, *args, **kwargs)


def _mkdir(path, *args, **kwargs):
    if _personal(path) and not _os.path.isdir(path):
        _deny(path)
    return _real[3](path, *args, **kwargs)


def _open(file, mode="r", *args, **kwargs):
    if isinstance(mode, str) and set(mode) & set("wax+") and _personal(file):
        _deny(file)
    return _real[4](file, mode, *args, **kwargs)


_os.replace, _os.rename, _os.open, _os.mkdir = _replace, _rename, _os_open, _mkdir
_builtins.open = _io.open = _open
"""


# The lockfile commit fails (ENOSPC), as the team_shape axis' lock-write fault does.
LOCK_WRITE_FAULT = """
import os as _os

_real_replace = _os.replace


def _replace(src, dst, *args, **kwargs):
    if _os.path.basename(_os.fspath(dst)) == "apm.lock.yaml":
        raise OSError(28, "No space left on device", _os.fspath(dst))
    return _real_replace(src, dst, *args, **kwargs)


_os.replace = _replace
"""


def _manifest(team: str, packages=PACKAGES) -> str:
    deps = "".join(f"    - path: ./packages/{name}\n" for name in packages)
    return f"name: team\nversion: 1.0.0\n{TEAMS[team]}dependencies:\n  apm:\n{deps}"


def _tree(root: Path) -> dict[str, bytes]:
    if not root.is_dir():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _state(dev: Dev) -> tuple[dict[str, bytes], bytes | None]:
    exclude = dev.project / ".git" / "info" / "exclude"
    return _tree(dev.project / ".git" / "apm"), exclude.read_bytes() if exclude.is_file() else None


def _edit_deployed(project: Path) -> list[str]:
    """Append a user edit to every deployed copy of the kept skill (a warned edit)."""
    edited = []
    for path in sorted(project.rglob(f"skills/{PACKAGES[0]}/SKILL.md")):
        relative = path.relative_to(project).as_posix()
        if relative.split("/")[0] in ("packages", "apm_modules", ".git"):
            continue
        path.write_text(path.read_text(encoding="utf-8") + "my own note\n", encoding="utf-8")
        edited.append(relative)
    return edited


def _project(tmp_path: Path, team: str) -> Dev:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness=(MEMBER, OUTSIDER))
    (ana.project / KNOWN_TARGETS[MEMBER].root_dir).mkdir(parents=True, exist_ok=True)
    ana.write(".gitignore", "apm_modules/\n")
    for name in PACKAGES:
        ana.write(f"packages/{name}/SKILL.md", f"---\nname: {name}\ndescription: {name}\n---\n")
    ana.write("apm.yml", _manifest(team))
    return ana


def _given(tmp_path: Path, team: str) -> Dev:
    ana = _project(tmp_path, team)
    first = ana.apm("install")
    assert first.returncode == 0, (first.stdout[-1500:], first.stderr[-1500:])
    assert (ana.project / ".git" / "apm").is_dir(), "the personal layer wrote no state"
    return ana


@pytest.mark.parametrize("team", sorted(TEAMS))
@pytest.mark.parametrize("op", ["install", "uninstall", "prune"])
def test_a_failed_post_commit_state_write_never_fails_the_command(
    tmp_path: Path, op: str, team: str
) -> None:
    ana = _given(tmp_path, team)
    if op == "install":
        assert _edit_deployed(ana.project)  # the install now records a warned edit
        argv: tuple[str, ...] = ("install",)
    elif op == "uninstall":
        argv = ("uninstall", f"./packages/{DROPPED}")
    else:
        ana.write("apm.yml", _manifest(team, [n for n in PACKAGES if n != DROPPED]))
        argv = ("prune",)
    state_before, exclude_before = _state(ana)

    result = driver.run(ana, argv, preload=STATE_WRITE_FAULT)
    out = result.stdout + result.stderr
    args = (op, team, result.returncode, out[-2500:])

    assert result.returncode == 0, args
    assert "Traceback" not in out, args
    named = [line for line in out.splitlines() if "[!]" in line and ".git/apm" in line]
    assert len(named) == 1, args
    if op == "install":
        assert _state(ana) == (state_before, exclude_before), args
        return
    # #7029 (QL ruling (A)): a committed uninstall or prune is not a refusal, so Law C's
    # byte-identical block does not bind it. The block keeps every surviving personal
    # file's line and drops only the lines of files this run deleted.
    state_after, exclude_after = _state(ana)
    assert state_after == state_before, args
    lines = (exclude_before or b"").decode("utf-8").splitlines(keepends=True)
    entries = [line.strip() for line in lines if line.startswith("/")]
    gone = [entry for entry in entries if not (ana.project / entry.lstrip("/")).exists()]
    kept = [entry for entry in entries if entry not in gone]
    assert gone and kept, (entries, args)  # the dropped package's copy went, one stayed
    after = (exclude_after or b"").decode("utf-8").splitlines()
    assert all(entry in after for entry in kept), (after, args)
    assert not any(entry in after for entry in gone), (after, args)
    expected = "".join(line for line in lines if line.strip() not in gone)
    assert exclude_after == expected.encode("utf-8"), args


def _checkout(dev: Dev) -> dict[str, bytes]:
    """The checkout's files (no .git, no apm_modules) plus .git/info/exclude."""
    files = {
        p.relative_to(dev.project).as_posix(): p.read_bytes()
        for p in sorted(dev.project.rglob("*"))
        if p.is_file() and not {".git", "apm_modules"} & set(p.relative_to(dev.project).parts)
    }
    exclude = dev.project / ".git" / "info" / "exclude"
    files[".git/info/exclude"] = exclude.read_bytes() if exclude.is_file() else b""
    return files


@pytest.mark.parametrize("team", sorted(TEAMS))
@pytest.mark.parametrize("op", ["uninstall", "prune"])
def test_a_committed_removal_converges_in_one_run_when_its_state_cannot_be_saved(
    tmp_path: Path, op: str, team: str
) -> None:
    """#7029 (QL ruling (A), I2): the uninstall or prune whose .git/apm writes are refused
    still retires the dropped package's personal copy; the next unfaulted command
    (install after uninstall, prune after prune) changes nothing in the checkout or in
    .git/info/exclude. Before the fix the retirement waited for that rerun."""
    ana = _given(tmp_path, team)
    if op == "uninstall":
        argv: tuple[str, ...] = ("uninstall", f"./packages/{DROPPED}")
        rerun: tuple[str, ...] = ("install",)
    else:
        ana.write("apm.yml", _manifest(team, [n for n in PACKAGES if n != DROPPED]))
        argv = rerun = ("prune",)
    exclude = (ana.project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    personal = [  # the dropped package's personal copies (every harness, without a team)
        ana.project / e.lstrip("/")
        for e in exclude.splitlines()
        if e.endswith(f"/skills/{DROPPED}/SKILL.md")
    ]
    assert personal and all(path.is_file() for path in personal), exclude

    result = driver.run(ana, argv, preload=STATE_WRITE_FAULT)
    settled = _checkout(ana)
    again = ana.apm(*rerun)

    args = (op, team, result.returncode, (result.stdout + result.stderr)[-2000:])
    assert result.returncode == 0, args
    assert not any(path.exists() for path in personal), args
    assert again.returncode == 0, (again.stdout[-1500:], again.stderr[-1500:])
    now = _checkout(ana)
    changed = sorted(path for path in {*settled, *now} if settled.get(path) != now.get(path))
    assert changed == [], (changed, again.stdout[-1500:])


@pytest.mark.parametrize("team", sorted(TEAMS))
def test_a_first_install_whose_personal_state_cannot_be_created_still_installs(
    tmp_path: Path, team: str
) -> None:
    """team.personal_failure_never_aborts_team (#6982, the team_shape personal-init rows):
    a first install whose .git/apm cannot be created deploys the team, exits 0 and names
    the personal-state failure once with its repair; the fault-free rerun converges."""
    ana = _project(tmp_path, team)

    result = driver.run(ana, ("install",), preload=STATE_WRITE_FAULT)
    out = result.stdout + result.stderr
    args = (team, result.returncode, out[-2500:])

    assert result.returncode == 0, args
    assert "Traceback" not in out, args
    named = [line for line in out.splitlines() if "[!]" in line and ".git/apm" in line]
    assert len(named) == 1, args
    assert not (ana.project / ".git" / "apm").exists(), args
    rerun = ana.apm("install")
    assert rerun.returncode == 0, (rerun.stdout[-1500:], rerun.stderr[-1500:])
    assert (ana.project / ".git" / "apm").is_dir(), rerun.stdout[-1500:]
    state = _state(ana)
    again = ana.apm("install")
    assert again.returncode == 0, (again.stdout[-1500:], again.stderr[-1500:])
    assert ".git/apm" not in again.stdout + again.stderr, again.stdout[-1500:]
    assert _state(ana) == state, again.stdout[-1500:]


def _personal_files(out: str) -> list[str]:
    """The personal files an install names ("|-- 2 personal files -> a, b")."""
    named = []
    for line in out.splitlines():
        if "personal file" in line and "->" in line:
            named += [path.strip() for path in line.split("->", 1)[1].split(",")]
    return sorted(named)


@pytest.mark.parametrize("team", sorted(set(TEAMS) - {"explicit"}))
def test_a_failed_install_restores_the_exclude_block_it_wrote_for_rolled_back_files(
    tmp_path: Path, team: str
) -> None:
    """S-H2-3 (#6980): the personal layer covers its files in .git/info/exclude before
    their bytes are written (Law C). When the lockfile commit then fails, the journal
    rolls those files back, and it restores the exclude block too: the failed install
    leaves .git/info/exclude byte-identical. Negative control: the same install without
    the fault excludes every personal file it wrote, so none is ever stageable."""
    ana = _project(tmp_path, team)
    exclude = ana.project / ".git" / "info" / "exclude"
    before = exclude.read_bytes() if exclude.is_file() else None
    folder_before = exclude.parent.is_dir()

    failed = driver.run(ana, ("install",), preload=LOCK_WRITE_FAULT, fault=True)
    out = failed.stdout + failed.stderr
    args = (team, failed.returncode, out[-2500:])

    assert failed.returncode == 1, args
    assert "No space left on device" in out, args
    rolled_back = _personal_files(out)
    assert rolled_back, args  # the failed install did write personal files first
    assert not any((ana.project / path).exists() for path in rolled_back), args
    assert (exclude.read_bytes() if exclude.is_file() else None) == before, args
    assert exclude.parent.is_dir() == folder_before, args  # a folder it created goes too

    done = ana.apm("install")
    assert done.returncode == 0, (done.stdout[-1500:], done.stderr[-1500:])
    written = _personal_files(done.stdout)
    assert written, done.stdout[-1500:]
    assert all((ana.project / path).is_file() for path in written), done.stdout[-1500:]
    block = exclude.read_text(encoding="utf-8")
    assert all(f"/{path}" in block.splitlines() for path in written), (written, block)


# Right before the lockfile commit fails: another writer edits .git/info/exclude (a sibling
# worktree's install appends, or the user edits it).
_DURING_RUN = """
import os as _os

_real_replace = _os.replace
_EXCLUDE = {exclude!r}


def _replace(src, dst, *args, **kwargs):
    if _os.path.basename(_os.fspath(dst)) == "apm.lock.yaml":
        if {edit!r}:
            with open(_EXCLUDE, encoding="utf-8", newline="") as handle:
                text = handle.read()
            with open(_EXCLUDE, "w", encoding="utf-8", newline="") as handle:
                handle.write({edit!r}.replace("{{text}}", text))
        raise OSError(28, "No space left on device", _os.fspath(dst))
    return _real_replace(src, dst, *args, **kwargs)


_os.replace = _replace
"""


def _failed_install(ana: Dev, *, edit: str):
    exclude = ana.project / ".git" / "info" / "exclude"
    preload = _DURING_RUN.format(exclude=str(exclude), edit=edit)
    result = driver.run(ana, ("install",), preload=preload, fault=True)
    out = result.stdout + result.stderr
    assert result.returncode == 1, out[-2500:]
    assert "No space left on device" in out, out[-2500:]
    return exclude, out


@pytest.mark.parametrize(
    "edit",
    ["{text}/another-worktree/notes.md\n", "# my own note\n{text}"],
    ids=["sibling-worktree-append", "user-edit"],
)
def test_a_failed_install_keeps_every_exclude_line_another_writer_added_meanwhile(
    tmp_path: Path, edit: str
) -> None:
    """S-H2-3 (QL): .git/info/exclude is shared by every worktree and the user. A failed
    install drops only the lines it added itself: a line a sibling worktree's install or
    the user wrote while it ran survives byte for byte (no whole-file restore)."""
    ana = _project(tmp_path, "empty")
    exclude = ana.project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text("# the user's own line\n*.log\n", encoding="utf-8")
    before = exclude.read_text(encoding="utf-8")

    exclude, out = _failed_install(ana, edit=edit)

    assert exclude.read_text(encoding="utf-8") == edit.replace("{text}", before), out[-2500:]


@pytest.mark.parametrize("op", ["uninstall", "prune"])
def test_an_edited_personal_copy_is_named_even_when_the_state_cannot_be_saved(
    tmp_path: Path, op: str
) -> None:
    """#7029 review (overlay_retire:193): the dropped package's personal copy was edited, so
    its retirement keeps it; .git/apm refuses the state save. The run still names that
    kept file once and the record failure once, and no other personal-layer [!] (prune's
    own orphan report keeps its lines)."""
    ana = _given(tmp_path, "explicit")
    exclude = (ana.project / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    (entry,) = [e for e in exclude.splitlines() if e.endswith(f"/skills/{DROPPED}/SKILL.md")]
    edited = ana.project / entry.lstrip("/")
    edited.write_text(edited.read_text(encoding="utf-8") + "my own note\n", encoding="utf-8")
    before = edited.read_bytes()
    if op == "uninstall":
        argv: tuple[str, ...] = ("uninstall", f"./packages/{DROPPED}")
    else:
        ana.write("apm.yml", _manifest("explicit", [n for n in PACKAGES if n != DROPPED]))
        argv = ("prune",)

    result = driver.run(ana, argv, preload=STATE_WRITE_FAULT)

    out = result.stdout + result.stderr
    args = (op, result.returncode, out[-2500:])
    assert result.returncode == 0, args
    assert edited.read_bytes() == before, args  # kept, as the edit asks
    warned = [line for line in out.splitlines() if "[!]" in line]
    record = [line for line in warned if ".git/apm" in line]
    kept = [line for line in warned if entry.lstrip("/") in line]
    assert len(record) == 1, args
    assert len(kept) == 1 and "edited" in kept[0], args
    personal = [line for line in warned if "personal" in line or ".git/" in line]
    assert sorted(record + kept) == sorted(personal), args  # no other personal-layer [!]
