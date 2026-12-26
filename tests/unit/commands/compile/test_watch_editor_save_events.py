"""Created and moved events reach the watch rebuild as a modify does (#7557).

PROMISE: an editor's atomic save (a temp file renamed onto the target) or a new file
rebuilds through the same filter and debounce as an in-place save; a path that is gone
again (moved away) and editor noise never rebuild.
OWNER: apm_cli.commands.compile.watcher.APMFileHandler
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from apm_cli.commands.compile.watcher import APMFileHandler

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]


def _handler(root: Path | None = None) -> tuple[APMFileHandler, list[str], MagicMock]:
    warning = MagicMock()
    logger = SimpleNamespace(
        progress=MagicMock(),
        success=MagicMock(),
        error=MagicMock(),
        warning=warning,
        verbose_detail=MagicMock(),
    )
    handler = APMFileHandler("AGENTS.md", None, False, True, logger, root=root)
    rebuilt: list[str] = []
    handler._recompile = rebuilt.append  # the rebuild the routing reaches
    return handler, rebuilt, warning


def _event(src: Path, dest: Path | None = None) -> SimpleNamespace:
    return SimpleNamespace(is_directory=False, src_path=str(src), dest_path=str(dest or ""))


def test_a_rename_onto_apm_yml_rebuilds_from_where_it_landed(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    handler, rebuilt, _warning = _handler()

    handler.on_moved(_event(tmp_path / ".apm.yml.tmp", manifest))

    assert rebuilt == [str(manifest)]
    assert manifest.read_text(encoding="ascii") == "name: p\nversion: 1.0.0\n"


def test_a_created_primitive_rebuilds_once_inside_the_debounce(tmp_path: Path) -> None:
    rule = tmp_path / "tabs.instructions.md"
    rule.write_text("rule\n", encoding="ascii")
    handler, rebuilt, _warning = _handler()

    handler.on_created(_event(rule))
    handler.on_modified(_event(rule))  # the write that follows, inside the window

    assert rebuilt == [str(rule)]
    assert rule.read_text(encoding="ascii") == "rule\n"


@pytest.mark.parametrize(
    "name", [".style.instructions.md.swp", "style.instructions.md~", "4913", "apm.yml.bak"]
)
def test_editor_noise_and_moves_away_never_rebuild(tmp_path: Path, name: str) -> None:
    landed = tmp_path / name
    landed.write_text("x", encoding="ascii")
    handler, rebuilt, _warning = _handler()

    handler.on_created(_event(landed))
    handler.on_moved(_event(tmp_path / "apm.yml", landed))

    assert rebuilt == []
    assert landed.read_text(encoding="ascii") == "x"


def test_an_event_for_a_path_already_gone_never_rebuilds(tmp_path: Path) -> None:
    handler, rebuilt, _warning = _handler()

    handler.on_created(_event(tmp_path / "apm.yml"))
    handler.on_moved(_event(tmp_path / "x.tmp", tmp_path / "apm.yml"))

    assert rebuilt == []
    assert not (tmp_path / "apm.yml").exists()


@pytest.mark.parametrize("filename", ["tabs.instructions.md", "SKILL.md"])
def test_an_emptied_primitive_is_mid_save_and_completing_write_rebuilds(
    tmp_path: Path, filename: str
) -> None:
    target = tmp_path / filename
    target.write_text("", encoding="ascii")
    handler, rebuilt, _warning = _handler()
    handler.debounce_delay = 0.05

    handler.on_modified(_event(target))
    assert rebuilt == [] and handler.last_compile == 0.0

    target.write_text("Prefer tabs.\n", encoding="ascii")
    handler.on_modified(_event(target))
    assert handler.empty_recheck is not None
    handler.empty_recheck.join(timeout=5)

    assert rebuilt == [str(target)]
    assert target.read_text(encoding="ascii") == "Prefer tabs.\n"


def test_a_primitive_still_empty_when_window_ends_rebuilds_once(tmp_path: Path) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("", encoding="ascii")
    handler, rebuilt, _warning = _handler()
    handler.debounce_delay = 0.05

    handler.on_modified(_event(target))
    handler.on_modified(_event(target))
    assert handler.empty_recheck is not None
    handler.empty_recheck.join(timeout=5)

    assert rebuilt == [str(target)]
    assert target.read_bytes() == b""


def test_emptied_primitive_still_rebuilds_when_another_file_consumes_debounce(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first.instructions.md"
    second = tmp_path / "second.instructions.md"
    first.write_text("", encoding="ascii")
    second.write_text("B\n", encoding="ascii")
    handler, rebuilt, _warning = _handler()
    handler.debounce_delay = 0.1

    handler.on_modified(_event(first))  # truncated, arms timer without taking debounce
    handler.on_modified(_event(second))  # consumes debounce slot while first is empty
    first.write_text("A final\n", encoding="ascii")
    handler.on_modified(_event(first))  # dropped by debounce
    assert handler.empty_recheck is not None
    handler.empty_recheck.join(timeout=5)

    assert rebuilt == [str(second), str(first)]
    assert first.read_text(encoding="ascii") == "A final\n"
    assert second.read_text(encoding="ascii") == "B\n"


def test_obsolete_recheck_callback_does_not_clear_replacement_timer(tmp_path: Path) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("", encoding="ascii")
    handler, rebuilt, _warning = _handler()
    handler.debounce_delay = 0.1

    handler.on_modified(_event(target))
    first_token = handler._empty_recheck_tokens[str(target)]
    handler.on_modified(_event(target))  # re-arms with a replacement token
    second_token = handler._empty_recheck_tokens[str(target)]
    assert second_token is not first_token

    # Simulate the cancelled first callback waking up after the replacement was armed.
    handler._rebuild_if_unchanged(str(target), (0, 0, 0), first_token)
    assert rebuilt == []
    assert str(target) in handler._pending_empty
    assert handler._empty_recheck_tokens[str(target)] is second_token

    target.write_text("Prefer tabs.\n", encoding="ascii")
    handler.last_compile = 1e18  # force completing write to be debounced
    handler.on_modified(_event(target))
    assert handler.empty_recheck is not None
    handler.empty_recheck.join(timeout=5)

    assert rebuilt == [str(target)]
    assert target.read_text(encoding="ascii") == "Prefer tabs.\n"


def test_truncated_file_vanished_before_timer_settles_never_rebuilds(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text("", encoding="ascii")
    handler, rebuilt, _warning = _handler()
    handler.debounce_delay = 0.05

    handler.on_modified(_event(manifest))
    manifest.unlink()
    assert handler.empty_recheck is not None
    handler.empty_recheck.join(timeout=5)

    assert rebuilt == []
    assert handler.last_compile == 0.0
    assert not manifest.exists()


def test_completing_write_clears_recheck_timer_entry(tmp_path: Path) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("", encoding="ascii")
    handler, rebuilt, _warning = _handler()
    handler.debounce_delay = 0.05

    handler.on_modified(_event(target))
    assert str(target) in handler._empty_rechecks

    target.write_text("Prefer tabs.\n", encoding="ascii")
    handler.on_modified(_event(target))

    assert rebuilt == [str(target)]
    assert handler._empty_rechecks == {}
    assert handler._empty_recheck_tokens == {}
    assert handler._pending_empty == set()
    assert target.read_text(encoding="ascii") == "Prefer tabs.\n"


def test_late_duplicate_truncate_samples_under_lock_after_timer_rebuilds(tmp_path: Path) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("", encoding="ascii")
    handler, rebuilt, _warning = _handler()
    handler.debounce_delay = 0.05

    handler.on_modified(_event(target))
    target.write_text("Prefer tabs.\n", encoding="ascii")
    assert handler.empty_recheck is not None
    handler.empty_recheck.join(timeout=5)
    assert rebuilt == [str(target)]

    # A late duplicate truncate event arrives right after the timer rebuilt the completed file:
    # sampling under _pending_lock sees the completed file and debounces instead of re-arming.
    handler.on_modified(_event(target))
    assert handler._empty_rechecks == {}
    assert rebuilt == [str(target)]
    assert target.read_text(encoding="ascii") == "Prefer tabs.\n"


def test_slow_rebuild_does_not_duplicate_completed_save_from_timer_and_event(
    tmp_path: Path,
) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("", encoding="ascii")
    logger = SimpleNamespace(
        progress=MagicMock(), success=MagicMock(), error=MagicMock(), verbose_detail=MagicMock()
    )
    handler = APMFileHandler("AGENTS.md", None, False, True, logger)
    handler.recheck = None
    handler.debounce_delay = 0.05
    rebuilt: list[str] = []
    handler._recompile_locked = rebuilt.append

    handler.on_modified(_event(target))
    target.write_text("Prefer tabs.\n", encoding="ascii")

    # Hold self.rebuilding longer than debounce_delay while the timer wakes up and queues on it.
    entered = threading.Event()
    release = threading.Event()

    def hold_rebuild() -> None:
        with handler.rebuilding:
            entered.set()
            release.wait(timeout=5)

    blocker = threading.Thread(target=hold_rebuild, daemon=True)
    blocker.start()
    assert entered.wait(timeout=5)

    time.sleep(0.15)  # timer fires and blocks on self.rebuilding; debounce window expires
    queued_event = threading.Thread(target=handler.on_modified, args=(_event(target),), daemon=True)
    queued_event.start()
    time.sleep(0.05)

    release.set()
    blocker.join(timeout=5)
    assert handler.empty_recheck is not None
    handler.empty_recheck.join(timeout=5)
    queued_event.join(timeout=5)

    assert rebuilt == [str(target)]
    assert target.read_text(encoding="ascii") == "Prefer tabs.\n"
    assert not (tmp_path / "apm.yml").exists()


def test_modified_event_for_missing_apm_yml_warns_once_and_rebuilds_when_returned(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "apm.yml"
    handler, rebuilt, warning = _handler()

    handler.on_modified(_event(manifest))
    handler.on_modified(_event(manifest))

    assert rebuilt == []
    warning.assert_called_once()
    assert "apm.yml" in warning.call_args.args[0]
    assert not manifest.exists()

    manifest.write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    handler.on_moved(_event(tmp_path / "apm.yml.bak", manifest))
    assert rebuilt == [str(manifest)]
    assert manifest.is_file()

    manifest.unlink()
    handler.on_modified(_event(manifest))
    assert warning.call_count == 2
    assert not manifest.exists()


def test_modified_event_for_missing_primitive_neither_warns_nor_rebuilds(tmp_path: Path) -> None:
    gone = tmp_path / ".apm/instructions/gone.instructions.md"
    handler, rebuilt, warning = _handler()

    handler.on_modified(_event(gone))

    assert rebuilt == []
    warning.assert_not_called()
    assert not gone.exists()


def test_moving_apm_yml_into_subdirectory_warns_and_does_not_rebuild(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    archive_manifest = project / "archive" / "apm.yml"
    archive_manifest.parent.mkdir()
    archive_manifest.write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    handler, rebuilt, warning = _handler(root=project)

    handler.on_moved(_event(project / "apm.yml", archive_manifest))

    assert rebuilt == []
    warning.assert_called_once()
    assert "apm.yml" in warning.call_args.args[0]
    assert not (project / "apm.yml").exists()
    assert archive_manifest.read_text(encoding="ascii") == "name: p\nversion: 1.0.0\n"

    # Moving it back from the subdirectory to the root rebuilds as today.
    root_manifest = project / "apm.yml"
    archive_manifest.replace(root_manifest)
    handler.on_moved(_event(archive_manifest, root_manifest))
    assert rebuilt == [str(root_manifest)]
    assert root_manifest.is_file()


def test_moving_apm_yml_outside_project_warns_and_does_not_rebuild(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    outside_manifest = tmp_path / "backup" / "apm.yml"
    outside_manifest.parent.mkdir()
    outside_manifest.write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    handler, rebuilt, warning = _handler(root=project)

    handler.on_moved(_event(project / "apm.yml", outside_manifest))

    assert rebuilt == []
    warning.assert_called_once()
    assert "apm.yml" in warning.call_args.args[0]
    assert not (project / "apm.yml").exists()
    assert outside_manifest.read_text(encoding="ascii") == "name: p\nversion: 1.0.0\n"

    root_manifest = project / "apm.yml"
    outside_manifest.replace(root_manifest)
    handler.on_moved(_event(outside_manifest, root_manifest))
    assert rebuilt == [str(root_manifest)]
    assert root_manifest.is_file()


def test_nested_manifest_create_with_root_absent_does_not_rebuild(tmp_path: Path) -> None:
    project = tmp_path / "project"
    nested = project / ".apm" / "archive" / "apm.yml"
    nested.parent.mkdir(parents=True)
    nested.write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    handler, rebuilt, _warning = _handler(root=project)

    handler.on_created(_event(nested))

    assert rebuilt == []
    assert not (project / "apm.yml").exists()
    assert nested.read_text(encoding="ascii") == "name: p\nversion: 1.0.0\n"


def test_modified_non_primitive_and_non_md_files_are_ignored(tmp_path: Path) -> None:
    handler, rebuilt, _warning = _handler()
    for rel in [
        "script.py",
        "config.json",
        "image.png",
        "Makefile",
        "AGENTS.md",
        "README.md",
        "CHANGELOG.md",
        "docs/notes.md",
    ]:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x\n", encoding="ascii")
        handler.on_modified(_event(target))
        assert target.read_text(encoding="ascii") == "x\n"

    assert rebuilt == []


def test_modified_primitive_and_apm_yml_rebuild_with_debounce(tmp_path: Path) -> None:
    rule = tmp_path / ".apm/agents/foo.agent.md"
    rule.parent.mkdir(parents=True)
    rule.write_text("agent\n", encoding="ascii")
    manifest = tmp_path / "apm.yml"
    manifest.write_text("name: p\nversion: 1.0.0\n", encoding="ascii")
    handler, rebuilt, _warning = _handler(root=tmp_path)

    handler.on_modified(_event(rule))
    handler.on_modified(_event(rule))  # inside debounce window
    assert rebuilt == [str(rule)]
    assert rule.read_text(encoding="ascii") == "agent\n"

    handler.last_compile = time.time() - 2.0
    handler.on_modified(_event(manifest))
    assert rebuilt == [str(rule), str(manifest)]
    assert manifest.read_text(encoding="ascii") == "name: p\nversion: 1.0.0\n"


def test_slow_queued_rebuild_dedups_late_duplicate_and_allows_new_save(tmp_path: Path) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("Initial.\n", encoding="ascii")
    logger = SimpleNamespace(
        progress=MagicMock(), success=MagicMock(), error=MagicMock(), verbose_detail=MagicMock()
    )
    handler = APMFileHandler("AGENTS.md", None, False, True, logger)
    handler.recheck = None
    handler.debounce_delay = 0.05

    first_started = threading.Event()
    release_first = threading.Event()
    rebuilt: list[tuple[str, str]] = []

    def slow_recompile(changed: str) -> None:
        rebuilt.append((changed, Path(changed).read_text(encoding="ascii")))
        if len(rebuilt) == 1:
            first_started.set()
            release_first.wait(timeout=5)

    handler._recompile_locked = slow_recompile

    # Hold self.rebuilding so the first save queues longer than debounce_delay.
    blocker_entered = threading.Event()
    release_blocker = threading.Event()

    def hold_rebuild() -> None:
        with handler.rebuilding:
            blocker_entered.set()
            release_blocker.wait(timeout=5)

    blocker = threading.Thread(target=hold_rebuild, daemon=True)
    blocker.start()
    assert blocker_entered.wait(timeout=5)

    first_thread = threading.Thread(target=handler.on_modified, args=(_event(target),), daemon=True)
    first_thread.start()
    time.sleep(0.08)  # accepted at T0, queued past debounce_delay
    release_blocker.set()
    blocker.join(timeout=5)
    assert first_started.wait(timeout=5)

    # Late duplicate of the same save during the slow rebuild -> no extra rebuild.
    handler.on_modified(_event(target))

    # A new, different save right after the slow rebuild starts -> rebuilt once.
    target.write_text("Updated.\n", encoding="ascii")
    second_thread = threading.Thread(
        target=handler.on_modified, args=(_event(target),), daemon=True
    )
    second_thread.start()
    time.sleep(0.02)

    release_first.set()
    first_thread.join(timeout=5)
    second_thread.join(timeout=5)

    assert rebuilt == [(str(target), "Initial.\n"), (str(target), "Updated.\n")]
    assert target.read_text(encoding="ascii") == "Updated.\n"


def test_overlapping_saves_preserve_newer_in_flight_reservation(tmp_path: Path) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("V1.\n", encoding="ascii")
    logger = SimpleNamespace(
        progress=MagicMock(), success=MagicMock(), error=MagicMock(), verbose_detail=MagicMock()
    )
    handler = APMFileHandler("AGENTS.md", None, False, True, logger)
    handler.recheck = None
    handler.debounce_delay = 0.05

    first_started = threading.Event()
    release_first = threading.Event()
    second_started = threading.Event()
    release_second = threading.Event()
    rebuilt: list[tuple[str, str]] = []

    def slow_recompile(changed: str) -> None:
        rebuilt.append((changed, Path(changed).read_text(encoding="ascii")))
        if len(rebuilt) == 1:
            first_started.set()
            release_first.wait(timeout=5)
        elif len(rebuilt) == 2:
            second_started.set()
            release_second.wait(timeout=5)

    handler._recompile_locked = slow_recompile

    first_thread = threading.Thread(target=handler.on_modified, args=(_event(target),), daemon=True)
    first_thread.start()
    assert first_started.wait(timeout=5)

    # Wait past debounce, then save V2 while V1 is still compiling.
    time.sleep(0.08)
    target.write_text("V2.\n", encoding="ascii")
    second_thread = threading.Thread(
        target=handler.on_modified, args=(_event(target),), daemon=True
    )
    second_thread.start()
    time.sleep(0.02)

    # V1 finishes and must NOT clear V2's in-flight reservation while V2 is still compiling.
    release_first.set()
    first_thread.join(timeout=5)
    assert second_started.wait(timeout=5)

    # A duplicate V2 event after debounce must still be suppressed by V2's reservation.
    time.sleep(0.08)
    handler.on_modified(_event(target))

    release_second.set()
    second_thread.join(timeout=5)

    assert rebuilt == [(str(target), "V1.\n"), (str(target), "V2.\n")]
    assert handler._in_flight_signatures == {}
    assert target.read_text(encoding="ascii") == "V2.\n"


def test_duplicate_empty_event_during_slow_settled_rebuild_does_not_rearm(tmp_path: Path) -> None:
    target = tmp_path / "tabs.instructions.md"
    target.write_text("", encoding="ascii")
    logger = SimpleNamespace(
        progress=MagicMock(), success=MagicMock(), error=MagicMock(), verbose_detail=MagicMock()
    )
    handler = APMFileHandler("AGENTS.md", None, False, True, logger)
    handler.recheck = None
    handler.debounce_delay = 0.05

    started = threading.Event()
    release = threading.Event()
    rebuilt: list[str] = []

    def slow_recompile(changed: str) -> None:
        rebuilt.append(changed)
        started.set()
        release.wait(timeout=5)

    handler._recompile_locked = slow_recompile

    handler.on_modified(_event(target))
    first_timer = handler.empty_recheck
    assert first_timer is not None
    assert started.wait(timeout=5)

    # Duplicate empty event while the settled rebuild is still running must not re-arm.
    handler.on_modified(_event(target))
    second_timer = handler.empty_recheck

    release.set()
    first_timer.join(timeout=5)
    if second_timer is not None and second_timer is not first_timer:
        second_timer.join(timeout=5)

    assert len(rebuilt) == 1
    assert target.read_text(encoding="ascii") == ""
