"""APMLifecycle: ``apm compile --watch`` rebuilds after an editor's atomic save (#7557).

PROMISE: P-INV-I7 -- nothing is skipped silently: an editor that saves by writing a temp
file and renaming it onto apm.yml or a primitive (vim, JetBrains safe write, most atomic
writers) changes the watched project exactly as an in-place save does, so the watcher
rebuilds once to the final content. Editor noise (``.swp``, a trailing ``~``, vim's
``4913`` probe) never rebuilds, and moving apm.yml away never crashes the watcher
(source: #7557 record v2). While apm.yml is missing, no edit rebuilds: one ``[!]`` line
says so until it is back (source: #8011 record v1).
CELL: OP=compile --watch SCOPE=project GATE=block (allow claude, copilot)
SAVE={replace apm.yml, replace a new primitive, both in one debounce, in place, noise,
move away, a primitive while apm.yml is removed or moved away, a primitive once it is back}
OWNER: apm_cli.commands.compile.watcher.APMFileHandler
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.integration._target_compile_kit import write
from tests.integration.test_compile_target_policy_lifecycle import _git, _world

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX rename-onto saves"),
    pytest.mark.promise("P-INV-I7", "P-INV-I9"),
]

_RULES = "compilation:\n  target:\n    allow: [claude, copilot]\n"
_GLOBAL_RULE = "---\ndescription: kind\n---\nBe kind.\n"
_STYLE = ".apm/instructions/style.instructions.md"
_NEW_RULE = '---\ndescription: tabs\napplyTo: "**"\n---\nPrefer tabs.\n'


def _atomic_save(path: Path, text: str) -> None:
    """Write *text* beside *path*, then rename it onto *path*: one atomic save."""
    temp = path.parent / f".{path.name}.tmp-save"
    temp.write_text(text, encoding="ascii")
    os.replace(temp, path)


def _watch(
    tmp_path: Path,
    binary: Path,
    save: Callable[[Path], None],
    setup: Callable[[Path], None] | None = None,
    exits: list[int] | None = None,
) -> tuple[str, bool, Path]:
    """Start ``apm compile --watch`` under a blocking policy, let it settle, run *save*,
    and return what it printed after the save, whether it is alive, and the project."""
    scenario, project, _ = _world(tmp_path, binary, rules=_RULES)
    _git(project, scenario.env, "init", "-q")
    if setup is not None:
        setup(project)
    log = tmp_path / "watch.log"
    with log.open("w", encoding="ascii") as sink:
        watch = subprocess.Popen(
            (str(binary), "compile", "--watch"),
            cwd=project,
            env=scenario.env,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
        try:
            time.sleep(8)
            started = len(log.read_text(encoding="ascii"))
            save(project)
            time.sleep(6)
            alive = watch.poll() is None
        finally:
            watch.send_signal(signal.SIGINT)
            code = watch.wait(timeout=30)
            if exits is not None:
                exits.append(code)
    return log.read_text(encoding="ascii")[started:], alive, project


def test_an_atomic_save_of_apm_yml_rebuilds_once_to_the_new_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    copilot_existed_before_save: list[bool] = []

    def setup(project: Path) -> None:
        # A rule with no applyTo: only a copilot target renders it into copilot-instructions.md.
        write(project / ".apm/instructions/kind.instructions.md", _GLOBAL_RULE)

    def save(project: Path) -> None:
        copilot_existed_before_save.append(
            (project / ".github" / "copilot-instructions.md").exists()
        )
        _atomic_save(
            project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude, copilot]\n"
        )

    after, alive, project = _watch(tmp_path, apm_binary_path, save, setup)

    # Only a rebuild that read the saved targets writes the copilot target's own output.
    assert copilot_existed_before_save == [False], after
    assert alive, after
    assert after.count("Recompiled to") == 1, after
    assert (project / ".github" / "copilot-instructions.md").is_file(), after
    assert "Traceback" not in after and "[x]" not in after, after


def test_a_new_primitive_saved_atomically_rebuilds_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    def save(project: Path) -> None:
        _atomic_save(project / ".apm/instructions/tabs.instructions.md", _NEW_RULE)

    after, alive, project = _watch(tmp_path, apm_binary_path, save)

    assert alive, after
    assert after.count("Recompiled to") == 1, after
    assert "Prefer tabs." in (project / "AGENTS.md").read_text(encoding="utf-8"), after


def test_a_primitive_and_apm_yml_saved_inside_one_debounce_rebuild_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    def save(project: Path) -> None:
        _atomic_save(project / ".apm/instructions/tabs.instructions.md", _NEW_RULE)
        time.sleep(0.2)
        _atomic_save(project / "apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\n")

    after, alive, project = _watch(tmp_path, apm_binary_path, save)

    assert alive, after
    assert after.count("Recompiled to") == 1, after
    assert after.count("File changed:") == 1, after
    assert "Prefer tabs." in (project / "AGENTS.md").read_text(encoding="utf-8"), after


def test_an_in_place_save_of_a_primitive_rebuilds_once_as_before(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    def save(project: Path) -> None:
        rule = project / ".apm/instructions/style.instructions.md"
        with rule.open("a", encoding="ascii") as handle:
            handle.write("Wrap at 100 columns.\n")

    after, alive, project = _watch(tmp_path, apm_binary_path, save)

    assert alive, after
    assert after.count("Recompiled to") == 1, after
    assert "Wrap at 100 columns." in (project / "AGENTS.md").read_text(encoding="utf-8")


def test_editor_swap_backup_and_probe_files_never_rebuild(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    def save(project: Path) -> None:
        folder = project / ".apm/instructions"
        write(folder / ".style.instructions.md.swp", "swap")
        write(folder / "style.instructions.md~", "backup")
        write(folder / "4913", "")
        os.replace(folder / "4913", folder / "4913.gone")

    after, alive, project = _watch(tmp_path, apm_binary_path, save)

    assert alive, after
    assert "File changed:" not in after and "Recompil" not in after, after
    assert "backup" not in (project / "AGENTS.md").read_text(encoding="utf-8")


@pytest.mark.platform_sensitive  # FSEvents vs inotify report the move apart
def test_moving_apm_yml_away_neither_crashes_nor_rebuilds(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    def save(project: Path) -> None:
        os.replace(project / "apm.yml", project / "apm.yml.bak")

    after, alive, project = _watch(tmp_path, apm_binary_path, save)

    assert alive, after
    assert after.isascii(), after
    assert after.count("[!]") == 1, after
    assert "apm.yml" in after, after
    assert "Traceback" not in after and "File changed:" not in after, after
    assert "Recompiled to" not in after, after
    assert not (project / "apm.yml").exists()
    assert (project / "apm.yml.bak").is_file()


@pytest.mark.platform_sensitive  # FSEvents vs inotify report the move apart
def test_moving_apm_yml_back_rebuilds(tmp_path: Path, apm_binary_path: Path) -> None:
    log = tmp_path / "watch.log"

    def save(project: Path) -> None:
        before = len(log.read_text(encoding="ascii"))
        os.replace(project / "apm.yml", project / "apm.yml.bak")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if "[!]" in log.read_text(encoding="ascii")[before:]:
                break
            time.sleep(0.2)
        os.replace(project / "apm.yml.bak", project / "apm.yml")

    after, alive, project = _watch(tmp_path, apm_binary_path, save)

    assert alive, after
    assert after.isascii(), after
    assert after.count("[!]") == 1, after
    assert after.count("Recompiled to") == 1, after
    assert "Traceback" not in after and "[x]" not in after, after
    assert (project / "apm.yml").is_file()


def _outputs(project: Path) -> dict[str, bytes]:
    """Every file of *project* outside git's own folder, with its bytes."""
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and ".git" not in path.relative_to(project).parts
    }


def _edit_style(project: Path, line: str) -> None:
    with (project / _STYLE).open("a", encoding="ascii") as handle:
        handle.write(line)


@pytest.mark.platform_sensitive  # FSEvents vs inotify report a removal and a move apart
@pytest.mark.parametrize("gone", ["removed", "moved-away"])
def test_editing_a_primitive_while_apm_yml_is_missing_warns_once_and_never_rebuilds(
    tmp_path: Path, apm_binary_path: Path, gone: str
) -> None:
    before: list[dict[str, bytes]] = []
    exits: list[int] = []

    def save(project: Path) -> None:
        manifest = project / "apm.yml"
        if gone == "removed":
            manifest.unlink()
        else:
            os.replace(manifest, project / "apm.yml.bak")
        time.sleep(1.5)
        before.append(_outputs(project))
        _edit_style(project, "Wrap at 100 columns.\n")
        time.sleep(1.5)  # past the debounce: a second edit would rebuild on its own
        _edit_style(project, "Prefer short names.\n")

    after, alive, project = _watch(tmp_path, apm_binary_path, save, exits=exits)

    assert alive, after
    assert after.isascii(), after
    assert after.count("[!]") == 1, after
    assert "[!] Manifest missing, skipping rebuild: ./apm.yml" in after, after
    assert "File changed:" not in after and "Recompil" not in after, after
    assert "Traceback" not in after and "[x]" not in after, after
    assert "Wrap at 100" not in (project / "AGENTS.md").read_text(encoding="utf-8"), after
    left = _outputs(project)
    assert left.pop(_STYLE).endswith(b"Wrap at 100 columns.\nPrefer short names.\n")
    before[0].pop(_STYLE)
    assert "AGENTS.md" in left and left == before[0], after
    assert exits == [0], after


@pytest.mark.platform_sensitive  # FSEvents vs inotify report a removal and a move apart
def test_a_primitive_edited_once_apm_yml_is_back_rebuilds(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    rebuilt_from_restore: list[str] = []

    def save(project: Path) -> None:
        manifest = project / "apm.yml"
        text = manifest.read_text(encoding="utf-8")
        manifest.unlink()
        time.sleep(1.5)
        _edit_style(project, "Wrap at 100 columns.\n")
        time.sleep(1.5)
        _atomic_save(manifest, text)
        time.sleep(3)
        rebuilt_from_restore.append((project / "AGENTS.md").read_text(encoding="utf-8"))
        _edit_style(project, "Prefer short names.\n")

    after, alive, project = _watch(tmp_path, apm_binary_path, save)

    assert alive, after
    assert after.count("Manifest missing, skipping rebuild") == 1, after
    # apm.yml coming back rebuilds, with the edit made while it was gone; so does the next edit.
    assert "Wrap at 100 columns." in rebuilt_from_restore[0], after
    assert "Prefer short names." not in rebuilt_from_restore[0], after
    assert after.count("Recompiled to") == 2, after
    assert "Prefer short names." in (project / "AGENTS.md").read_text(encoding="utf-8"), after
    assert "Traceback" not in after and "[x]" not in after, after
