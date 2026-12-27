"""The kept-file notice for a personal harness: one line, a short list, a way out (#7712)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.install.manifest_journal import shell_words
from apm_cli.install.overlay_withhold import name_conflict_withholds
from apm_cli.install.root_redirect import install_root_redirect

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]


class _Logger:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.details: list[str] = []

    def warning(self, message: str) -> None:
        self.warnings.append(message)

    def verbose_detail(self, message: str) -> None:
        self.details.append(message)


def _entries(count: int) -> list[tuple[str, str | None]]:
    return [
        (f".agents/skills/s{index}/SKILL.md", f".agents/skills/s{index}") for index in range(count)
    ]


def test_one_kept_file_is_named_with_the_way_out_for_that_harness_only() -> None:
    logger = _Logger()

    name_conflict_withholds(logger, {"opencode": _entries(1)}, {})

    assert logger.warnings == [
        "Not deploying your opencode: .agents/skills/s0/SKILL.md already exists and APM did "
        "not write it, so it is kept. Move .agents/skills/s0/ aside, then run "
        "'apm install --target opencode' to replace it with the package's copy for opencode "
        "only. To share opencode with the team, run: apm targets add opencode"
    ]
    assert logger.details == []


def test_a_kept_file_of_a_skill_moves_aside_with_its_whole_folder() -> None:
    """Copilot on #7755: only commands.md differs, but its skill folder is what must move."""
    logger = _Logger()
    kept = [
        (".agents/skills/demo/commands.md", ".agents/skills/demo"),
        (".agents/skills/demo/refs/a.md", ".agents/skills/demo"),
        (".opencode/agents/review.md", None),
    ]

    name_conflict_withholds(logger, {"opencode": kept}, {})

    (notice,) = logger.warnings
    assert notice.startswith("Not deploying your opencode: 3 files already exist"), notice
    assert (
        "Move .agents/skills/demo/, .opencode/agents/review.md aside, then run "
        "'apm install --target opencode' to replace them" in notice
    ), notice


def test_under_root_the_way_out_names_the_deploy_folder_and_its_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Copilot on #7755: an install with --root DIR prints a command that deploys into DIR."""
    deploy = tmp_path / "out dir"
    monkeypatch.chdir(tmp_path)
    logger = _Logger()

    with install_root_redirect(deploy):
        name_conflict_withholds(logger, {"opencode": _entries(1)}, {})

    (notice,) = logger.warnings
    root = deploy.resolve().as_posix()
    assert f"Move {root}/.agents/skills/s0/ aside" in notice, notice
    # The redirect's bound word, quoted for this platform's shell (#7721).
    word = shell_words([str(deploy.resolve())])
    assert f"apm install --target opencode --root {word}" in notice, notice


def test_under_a_root_no_shell_word_can_carry_the_way_out_names_the_placeholder_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O13a review: a root whose name is not printable ASCII is printed as the redirect's
    <deploy-root> placeholder with its substitution step, never as a mangled path."""
    deploy = tmp_path / "caf\u00e9"
    monkeypatch.chdir(tmp_path)
    logger = _Logger()

    with install_root_redirect(deploy):
        name_conflict_withholds(logger, {"opencode": _entries(1)}, {})

    (notice,) = logger.warnings
    assert "apm install --target opencode --root <deploy-root>" in notice, notice
    assert "Replace <deploy-root> with the path of" in notice, notice


def test_many_kept_files_are_counted_and_listed_once_in_full_only_under_verbose() -> None:
    logger = _Logger()
    entries = _entries(7)

    name_conflict_withholds(logger, {"opencode": [*entries, entries[0]]}, {})

    assert len(logger.warnings) == 1, logger.warnings
    notice = logger.warnings[0]
    paths = sorted(path for path, _ in entries)
    assert notice.startswith(
        "Not deploying your opencode: 7 files already exist and APM did not write them, "
        "so they are kept: "
    ), notice
    assert all(path in notice.split(" Move ")[0] for path in paths[:5]), notice
    assert not any(path in notice for path in paths[5:]), notice
    assert ", and 2 more (--verbose lists them). Move " in notice
    assert "to replace them with the package's copy for opencode only." in notice
    assert notice.isascii(), notice
    folders = sorted(f"{folder}/" for _, folder in entries)
    # The folders to move are capped the same way (#7755 review): five, then a count.
    assert f"Move {', '.join(folders[:5])}, and 2 more (--verbose lists them) aside" in notice
    assert logger.details == [f"    kept: {path}" for path in paths] + [
        f"    move aside: {folder}" for folder in folders
    ]


def test_after_legacy_skill_paths_the_way_out_keeps_the_flag() -> None:
    """#7755 review: without the flag the command would deploy to .agents/skills instead."""
    logger = _Logger()
    kept = [(".opencode/skills/demo/SKILL.md", ".opencode/skills/demo")]

    name_conflict_withholds(logger, {"opencode": kept}, {}, legacy=True)

    (notice,) = logger.warnings
    assert (
        "Move .opencode/skills/demo/ aside, then run "
        "'apm install --target opencode --legacy-skill-paths' to replace it" in notice
    ), notice


def test_a_team_owned_collision_keeps_the_team_remedy() -> None:
    logger = _Logger()

    name_conflict_withholds(logger, {}, {"codex": [".agents/skills/review/SKILL.md"]})

    assert logger.warnings == [
        "Not deploying your codex: a team file owns .agents/skills/review/SKILL.md, so your "
        "personal copy was not deployed. To share codex with the team, run: apm targets add codex"
    ]
