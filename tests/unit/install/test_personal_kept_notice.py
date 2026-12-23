"""The kept-file notice for a personal harness: one line, a short list, a way out (#7712)."""

from __future__ import annotations

import pytest

from apm_cli.install.overlay_withhold import name_conflict_withholds

pytestmark = [pytest.mark.unit]


class _Logger:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.details: list[str] = []

    def warning(self, message: str) -> None:
        self.warnings.append(message)

    def verbose_detail(self, message: str) -> None:
        self.details.append(message)


def _paths(count: int) -> list[str]:
    return [f".agents/skills/s{index}/SKILL.md" for index in range(count)]


def test_one_kept_file_is_named_with_the_way_out_for_that_harness_only() -> None:
    logger = _Logger()

    name_conflict_withholds(logger, {"opencode": _paths(1)}, {})

    assert logger.warnings == [
        "Not deploying your opencode: .agents/skills/s0/SKILL.md already exists and APM did "
        "not write it, so it is kept. Move it aside, then run 'apm install --target opencode' "
        "to replace it with the package's copy for opencode only. To share opencode with the "
        "team instead, run: apm targets add opencode"
    ]
    assert logger.details == []


def test_many_kept_files_are_counted_and_listed_once_in_full_only_under_verbose() -> None:
    logger = _Logger()
    paths = _paths(7)

    name_conflict_withholds(logger, {"opencode": [*paths, paths[0]]}, {})

    assert len(logger.warnings) == 1, logger.warnings
    notice = logger.warnings[0]
    assert notice.startswith(
        "Not deploying your opencode: 7 files already exist and APM did not write them, "
        "so they are kept: "
    ), notice
    assert all(path in notice for path in sorted(paths)[:5]), notice
    assert not any(path in notice for path in sorted(paths)[5:]), notice
    assert ", and 2 more (--verbose lists them). Move them aside, then run " in notice
    assert "to replace them with the package's copy for opencode only." in notice
    assert notice.isascii(), notice
    assert logger.details == [f"    kept: {path}" for path in sorted(paths)]


def test_a_team_owned_collision_keeps_the_team_remedy() -> None:
    logger = _Logger()

    name_conflict_withholds(logger, {}, {"codex": [".agents/skills/review/SKILL.md"]})

    assert logger.warnings == [
        "Not deploying your codex: a team file owns .agents/skills/review/SKILL.md, so your "
        "personal copy was not deployed. To share codex with the team, run: apm targets add codex"
    ]
