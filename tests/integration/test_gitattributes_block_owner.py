"""Owner contract: the managed ``.gitattributes`` block planner (#3207, laws GA1-GA15)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.helpers.gitattributes import (
    GeneratedMarkingRefused,
    deployed_paths,
    plan,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

_PATH = Path(".gitattributes")


def _lock(*deployed: str, local: tuple[str, ...] = ()) -> SimpleNamespace:
    dependency = SimpleNamespace(deployed_files=list(deployed))
    return SimpleNamespace(
        local_deployed_files=list(local), get_all_dependencies=lambda: [dependency]
    )


def test_deployed_paths_lists_files_never_directories_or_user_surfaces() -> None:
    lock = _lock(
        ".claude/skills/a",
        ".claude/skills/a-b.md",
        ".claude/skills/a/SKILL.md",
        ".claude/skills/b/",
        ".claude/settings.json",
        "../outside.md",
        local=(".github/instructions/x.md", ".claude/skills/a/SKILL.md"),
    )
    assert deployed_paths(lock) == [
        ".claude/skills/a-b.md",
        ".claude/skills/a/SKILL.md",
        ".github/instructions/x.md",
    ]
    assert deployed_paths(None) == []


def test_escaped_entries_match_only_their_exact_path_in_git(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    outcome = plan("", key="/", prefix="", paths=["d/x[1]*?.md", "d/sp ace.md"], path=_PATH)
    assert outcome is not None and outcome.skipped == ["d/sp ace.md"]
    (tmp_path / ".gitattributes").write_text(outcome.text or "", encoding="utf-8")

    def attr(path: str) -> str:
        out = subprocess.run(
            ["git", "check-attr", "linguist-generated", "--", path],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return out.rsplit(": ", 1)[-1].strip()

    assert attr("d/x[1]*?.md") == "set"
    assert attr("d/x1ab.md") == "unspecified"
    assert attr("sub/d/x[1]*?.md") == "unspecified"


@pytest.mark.parametrize(
    "user",
    ["", "*.md text", "*.md text\n", "\ufeff* text\r\n/x -linguist-generated", "a\r\nb\n"],
)
def test_block_round_trip_keeps_every_user_byte(user: str) -> None:
    added = plan(user, key="/p", prefix="/p", paths=["b.md", "a.md"], path=_PATH)
    assert added is not None and added.created_block
    text = added.text or ""
    nl = "\r\n" if user.count("\r\n") > user.count("\n") - user.count("\r\n") else "\n"
    assert f"/p/a.md linguist-generated{nl}/p/b.md linguist-generated{nl}" in text
    again = plan(text, key="/p", prefix="/p", paths=["a.md", "b.md"], path=_PATH)
    assert again is not None and again.text == text and not again.created_block
    removed = plan(text, key="/p", prefix="/p", paths=[], path=_PATH)
    assert removed is not None and removed.text == (user or None)


@pytest.mark.parametrize(
    "damaged",
    [
        "# BEGIN apm generated files: /\n/a linguist-generated\n",
        "# END apm generated files: /\n",
        "# BEGIN apm generated files: /\n# BEGIN apm generated files: /x\n",
        "# BEGIN apm generated files\n",
        "a\n<<<<<<< HEAD\nb\n=======\nc\n>>>>>>> x\n",
        "# apm: generated-marking of\n",
        "# APM: generated-marking off\n",
        "# apm: generated-marking off\n# apm: generated-marking off\n",
        "# BEGIN apm generated files: /\n# apm: generated-marking off\n"
        "# END apm generated files: /\n",
    ],
)
def test_damaged_files_refuse(damaged: str) -> None:
    with pytest.raises(GeneratedMarkingRefused, match=r"\.gitattributes"):
        plan(damaged, key="/", prefix="", paths=["a.md"], path=_PATH)


def test_opt_out_marker_leaves_the_file_alone() -> None:
    text = "# BEGIN apm generated files: /\n/old linguist-generated\n# END apm generated files: /\n"
    assert (
        plan(text + "# apm: generated-marking off\n", key="/", prefix="", paths=["a"], path=_PATH)
        is None
    )
