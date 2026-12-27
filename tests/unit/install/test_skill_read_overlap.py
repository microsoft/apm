"""The skill read-overlap notice under a HOME whose own path holds ``skills`` (#6254)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install.skill_read_overlap import OVERLAP_PREFIX, skill_read_overlap

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]

_DEPLOYED = (".agents/skills/demo/SKILL.md", ".claude/skills/demo/SKILL.md")


@pytest.mark.parametrize("home_parts", [("alice",), ("skills", "alice")], ids=["plain", "skills"])
@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_a_harness_reading_a_skill_twice_is_named_under_any_home(
    tmp_path: Path, home_parts: tuple[str, ...], absolute: bool
) -> None:
    home = tmp_path.joinpath(*home_parts)
    for entry in _DEPLOYED:
        (home / entry).parent.mkdir(parents=True)
        (home / entry).write_text("# demo\n", encoding="utf-8")
    entries = [str(home / entry) if absolute else entry for entry in _DEPLOYED]

    line = skill_read_overlap(entries, ("cursor",), root=home, home=home, env={}, platform="linux")

    assert line == OVERLAP_PREFIX + "cursor (~/.agents/skills, ~/.claude/skills)"


# Path identity (#6254): a skill root is a directory, not a spelling. The volume
# decides, probed here (never by platform): APFS, HFS+ and NTFS fold letter case,
# and APFS/HFS+ also fold Unicode normalization; ext4 folds neither.
_CURSOR_LINE = OVERLAP_PREFIX + "cursor (~/.agents/skills, ~/.claude/skills)"
_NFC, _NFD = "caf\u00e9", "cafe\u0301"


def _folds(base: Path, written: str, probed: str) -> bool:
    """Whether the volume under *base* opens *written* by the *probed* spelling."""
    base.mkdir(parents=True, exist_ok=True)
    (base / written).write_text("", encoding="utf-8")
    try:
        return (base / probed).exists()
    finally:
        (base / written).unlink()


def _deploy(base: Path, *entries: str) -> list[str]:
    for entry in entries:
        (base / entry).parent.mkdir(parents=True, exist_ok=True)
        (base / entry).write_text("# x\n", encoding="utf-8")
    return list(entries)


def _cursor_line(entries: list[str], home: Path) -> str | None:
    return skill_read_overlap(entries, ("cursor",), root=home, home=home, env={}, platform="linux")


def test_a_case_only_spelling_of_a_read_root_is_that_root_on_a_case_insensitive_volume(
    tmp_path: Path,
) -> None:
    if not _folds(tmp_path / "probe", "Aa", "aA"):
        pytest.skip("case-sensitive volume: case-only spellings are two directories here")
    home = tmp_path / "home"
    _deploy(home, ".agents/skills/x/SKILL.md", ".claude/skills/x/SKILL.md")

    line = _cursor_line([".agents/skills/x/SKILL.md", ".Claude/skills/x/SKILL.md"], home)

    assert line == _CURSOR_LINE


def test_an_nfd_spelling_of_an_nfc_read_root_is_that_root_on_a_normalizing_volume(
    tmp_path: Path,
) -> None:
    if not _folds(tmp_path / "probe", _NFC, _NFD):
        pytest.skip("non-normalizing volume: NFC and NFD spellings are two directories here")
    home = tmp_path / _NFC
    _deploy(home, ".agents/skills/x/SKILL.md", ".claude/skills/x/SKILL.md")
    entries = [str(tmp_path / _NFD / ".claude/skills/x/SKILL.md"), ".agents/skills/x/SKILL.md"]

    assert _cursor_line(entries, home) == _CURSOR_LINE


def test_two_directories_differing_only_in_case_stay_two_roots_on_a_case_sensitive_volume(
    tmp_path: Path,
) -> None:
    if _folds(tmp_path / "probe", "Aa", "aA"):
        pytest.skip("case-insensitive volume: .Claude and .claude are one directory here")
    home = tmp_path / "home"
    entries = _deploy(home, ".agents/skills/x/SKILL.md", ".Claude/skills/x/SKILL.md")
    (home / ".claude/skills/x").mkdir(parents=True)

    assert _cursor_line(entries, home) is None


def _samefile_on_a_folding_volume(left, right) -> bool:
    """os.path.samefile where case and Unicode normalization never split a name."""
    from apm_cli.utils.paths import spelling_key

    return spelling_key(os.path.normpath(left)) == spelling_key(os.path.normpath(right))


@pytest.mark.parametrize(
    ("home_name", "entry_prefix"),
    [("home", ".Claude"), (_NFC, None)],
    ids=["case", "nfc-nfd"],
)
def test_a_folding_volume_is_asked_through_the_os_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home_name: str, entry_prefix: str | None
) -> None:
    """The same two cells on any host: the volume answer comes from os.path.samefile."""
    monkeypatch.setattr(os.path, "samefile", _samefile_on_a_folding_volume)
    home = tmp_path / home_name
    _deploy(home, ".agents/skills/x/SKILL.md", ".claude/skills/x/SKILL.md")
    spelled = (
        f"{entry_prefix}/skills/x/SKILL.md"
        if entry_prefix
        else str(tmp_path / _NFD / ".claude/skills/x/SKILL.md")
    )

    assert _cursor_line([".agents/skills/x/SKILL.md", spelled], home) == _CURSOR_LINE


def test_copilot_brings_vscode_local_sessions_reading_both_written_folders(tmp_path: Path) -> None:
    home = tmp_path / "home"
    entries = _deploy(home, *_DEPLOYED)

    line = skill_read_overlap(
        entries, ("claude", "copilot"), root=home, home=home, env={}, platform="linux"
    )

    assert line == OVERLAP_PREFIX + "VS Code (Local sessions) (~/.agents/skills, ~/.claude/skills)"
