"""The team.detect_* engine rows of #5955 (record 7778116911): how a developer's harness is found.

Each lifecycle law in tests/fixtures/lifecycle_bug_ledger/property_catalog/team.detect_*.json
has a check here that runs the real detection owner (``install.harness_overlay``)
in a hermetic git world with its own HOME, and a negative-control mutant: the
same check against a deliberately broken engine must fail, so a green row is
never false credit. Two halves the base does not deliver yet are strict known
cells (forward laws on #5955): a refusal that names the weak signals it found,
and several root harness markers selecting their union (lands with #6607).
"""

from __future__ import annotations

import contextlib
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from apm_cli.core.errors import AmbiguousHarnessError, NoHarnessError
from apm_cli.core.target_detection import TargetSplit, resolve_targets
from apm_cli.install import harness_overlay as overlay
from apm_cli.install import overlay_withhold

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-team.detect_personal_source_order"),
    pytest.mark.promise("P-LAW-team.detect_tracked_folder_is_team"),
    pytest.mark.promise("P-LAW-team.detect_first_result_saved"),
    pytest.mark.promise("P-LAW-team.detect_weak_signals_named_only"),
    pytest.mark.promise("P-LAW-team.detect_no_ambiguity_error"),
    pytest.mark.promise("P-LAW-team.detect_antigravity_never_auto"),
]

# The team set is a harness no row plants, so it never hides a personal result.
_TEAM = TargetSplit(("windsurf",), ("windsurf",), (), "apm.yml", "declared")


class World:
    """One developer's clone: a git project, a HOME and an environment."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.project = root / "project"
        self.home = root / "home"
        self.project.mkdir()
        self.home.mkdir()
        self._monkeypatch = monkeypatch
        for name in [n for n in os.environ if n.startswith("GIT_")]:
            monkeypatch.delenv(name, raising=False)
        for name in ("CLAUDECODE", "CURSOR_TRACE_ID", "CI", "CODEX_HOME", "XDG_CONFIG_HOME"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(root))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("USERPROFILE", str(self.home))
        monkeypatch.setenv("APM_HOME", str(root / "apm-home"))
        subprocess.run(["git", "init", "--quiet", str(self.project)], check=True)

    def home_dir(self, *folders: str) -> None:
        for folder in folders:
            (self.home / folder).mkdir(parents=True, exist_ok=True)

    def file(self, relative: str, *, tracked: bool = False) -> None:
        path = self.project / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")
        if tracked:
            subprocess.run(["git", "-C", str(self.project), "add", relative], check=True)

    def env(self, name: str, value: str) -> None:
        self._monkeypatch.setenv(name, value)

    def unset(self, name: str) -> None:
        self._monkeypatch.delenv(name, raising=False)

    def personal(self) -> overlay.PersonalChoice:
        """The developer's harnesses as install chooses them, minus the team set."""
        return overlay.personal_targets(_TEAM, overlay.personal_choice(self.project))


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


def _mutant_turns_red(check: Callable[[], None]) -> None:
    """Negative control: the row's check must fail against the mutated engine."""
    with pytest.raises(AssertionError):
        check()


# --- team.detect_personal_source_order -------------------------------------------


def _check_source_order(world: World) -> None:
    world.home_dir(".claude", ".cursor")
    world.file(".codex/config.toml")  # untracked: the last source
    world.env("CLAUDECODE", "1")
    overlay.save_choice(world.project, ["pi"])
    assert world.personal() == overlay.PersonalChoice(("pi",), overlay.SOURCE_SAVED)
    (overlay.state_path(world.project)).unlink()
    assert world.personal() == overlay.PersonalChoice(("claude",), overlay.SOURCE_SESSION)
    world.unset("CLAUDECODE")
    assert world.personal() == overlay.PersonalChoice(("claude", "cursor"), overlay.SOURCE_HOME)
    for folder in (".claude", ".cursor"):
        (world.home / folder).rmdir()
    assert world.personal() == overlay.PersonalChoice(("codex",), overlay.SOURCE_UNTRACKED)


def test_detect_personal_source_order(world: World) -> None:
    _check_source_order(world)


def test_detect_personal_source_order_mutant_home_before_session(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overlay, "_SESSION_MARKERS", {})
    _mutant_turns_red(lambda: _check_source_order(world))


# --- team.detect_tracked_folder_is_team ------------------------------------------


def _check_tracked_is_team(world: World) -> None:
    world.file(".cursor/rules/style.mdc", tracked=True)
    world.file(".codex/config.toml")
    assert world.personal().harnesses == ("codex",)


def test_detect_tracked_folder_is_team(world: World) -> None:
    _check_tracked_is_team(world)


def test_detect_tracked_folder_is_team_mutant_ignores_tracking(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overlay, "tracked_or_all", lambda *_: frozenset())
    _mutant_turns_red(lambda: _check_tracked_is_team(world))


# --- team.detect_first_result_saved ----------------------------------------------


def _check_first_result_kept(world: World) -> None:
    world.home_dir(".cursor")
    overlay.save_choice(world.project, ["cursor"])
    world.home_dir(".codex")  # installed after the first run
    assert world.personal() == overlay.PersonalChoice(("cursor",), overlay.SOURCE_SAVED)
    detected = overlay.detected_choice(world.project)
    first = overlay_withhold.new_harness_hints(world.project, ("cursor",), ("windsurf",), detected)
    again = overlay_withhold.new_harness_hints(world.project, ("cursor",), ("windsurf",), detected)
    assert len(first) == 1 and first[0].startswith("Found codex ("), first
    assert "apm targets add codex --local" in first[0], first
    assert again == []
    assert overlay.read_saved_choice(world.project) == ("cursor",)


def test_detect_first_result_saved(world: World) -> None:
    _check_first_result_kept(world)


def test_detect_first_result_saved_mutant_ignores_the_saved_choice(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overlay, "read_saved_choice", lambda _root: None)
    _mutant_turns_red(lambda: _check_first_result_kept(world))


def test_detect_first_result_saved_mutant_hints_every_run(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overlay_withhold, "_write_hinted", lambda *_: None)
    _mutant_turns_red(lambda: _check_first_result_kept(world))


# --- team.detect_weak_signals_named_only -----------------------------------------

_WEAK = (".github/workflows/ci.yml", "AGENTS.md", ".mcp.json", ".agents/skills/x/SKILL.md")


def _weak_world(world: World) -> None:
    for relative in _WEAK:
        world.file(relative)
    bin_dir = world.home / "bin"
    bin_dir.mkdir()
    for program in ("claude", "cursor", "codex"):
        tool = bin_dir / program
        tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        tool.chmod(0o755)
    world.env("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def _check_weak_never_select(world: World) -> None:
    _weak_world(world)
    assert world.personal().harnesses == ()
    with pytest.raises(NoHarnessError):
        resolve_targets(world.project)


def test_detect_weak_signals_never_select(world: World) -> None:
    _check_weak_never_select(world)


def test_detect_weak_signals_mutant_reads_github_as_a_harness_folder(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(overlay, "_NOT_A_HARNESS_DIR", frozenset())
    _mutant_turns_red(lambda: _check_weak_never_select(world))


@pytest.mark.xfail(
    strict=True,
    reason="#5955: the NoHarnessError refusal does not yet name the weak signals it found",
)
def test_detect_weak_signals_are_named_in_the_refusal(world: World) -> None:
    _weak_world(world)
    with pytest.raises(NoHarnessError) as refusal:
        resolve_targets(world.project)
    message = str(refusal.value)
    assert all(name in message for name in ("AGENTS.md", ".mcp.json", ".agents/")), message


# --- team.detect_no_ambiguity_error ----------------------------------------------


def _check_several_personal(world: World) -> None:
    world.home_dir(".claude", ".cursor", ".codex")
    assert world.personal() == overlay.PersonalChoice(
        ("claude", "codex", "cursor"), overlay.SOURCE_HOME
    )


def test_detect_several_personal_harnesses_are_all_selected(world: World) -> None:
    _check_several_personal(world)


def test_detect_no_ambiguity_mutant_refuses_several(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = overlay.detected_choice

    def refuses(*args, **kwargs):
        found = real(*args, **kwargs)
        if len(found.harnesses) > 1:
            raise AmbiguousHarnessError("Multiple harnesses detected")
        return found

    monkeypatch.setattr(overlay, "detected_choice", refuses)
    _mutant_turns_red(lambda: _check_several_personal_or_fail(world))


def _check_several_personal_or_fail(world: World) -> None:
    try:
        _check_several_personal(world)
    except AmbiguousHarnessError as exc:
        raise AssertionError(f"team.detect_no_ambiguity_error: {exc}") from exc


@pytest.mark.xfail(
    strict=True,
    reason="#5955: two root harness markers still raise AmbiguousHarnessError (union is #6607)",
)
def test_detect_several_root_markers_select_their_union(world: World) -> None:
    world.file("CLAUDE.md", tracked=True)
    world.file(".github/copilot-instructions.md", tracked=True)
    assert resolve_targets(world.project).targets == ["claude", "copilot"]


# --- team.detect_antigravity_never_auto ------------------------------------------


def _check_antigravity_never_auto(world: World) -> None:
    from apm_cli.integration.targets import KNOWN_TARGETS

    profile = KNOWN_TARGETS["antigravity"]
    world.home_dir(*(d for d in (profile.user_root_dir, profile.root_dir) if d))
    world.file(f"{profile.root_dir}/rules/x.md")
    assert "antigravity" not in world.personal().harnesses
    with contextlib.suppress(NoHarnessError):
        assert "antigravity" not in resolve_targets(world.project).targets


def test_detect_antigravity_never_auto(world: World) -> None:
    _check_antigravity_never_auto(world)


def test_detect_antigravity_mutant_allows_it(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    allowed = overlay._known_harnesses()
    monkeypatch.setattr(overlay, "_known_harnesses", lambda: (*allowed, "antigravity"))
    _mutant_turns_red(lambda: _check_antigravity_never_auto(world))
