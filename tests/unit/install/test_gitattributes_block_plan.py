"""Owner contract: the managed ``.gitattributes`` block planner (#3207, laws GA1-GA15)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.helpers.gitattributes import (
    GeneratedMarkingRefused,
    deployed_paths,
    plan,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]

_PATH = Path(".gitattributes")


def _lock(*deployed: str, local: tuple[str, ...] = ()) -> SimpleNamespace:
    dependency = SimpleNamespace(deployed_files=list(deployed))
    return SimpleNamespace(local_deployed_files=list(local), dependencies={"acme/kit": dependency})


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


def test_unrepresentable_paths_are_reported_even_with_nothing_to_mark() -> None:
    outcome = plan("*.md text\n", key="/", prefix="", paths=["sp ace.md"], path=_PATH)
    assert outcome is not None and outcome.text == "*.md text\n"
    assert outcome.skipped == ["sp ace.md"]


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
        "# apm: generated-marking on\n# apm: generated-marking off\n",
        "# apm: generated-marking on\n# apm: generated-marking on\n",
        "# apm: generated-marking ON\n",
        "# BEGIN apm generated files: /\n# apm: generated-marking on\n"
        "# END apm generated files: /\n",
    ],
)
def test_damaged_files_refuse(damaged: str) -> None:
    with pytest.raises(GeneratedMarkingRefused, match=r"\.gitattributes"):
        plan(damaged, key="/", prefix="", paths=["a.md"], path=_PATH)


def test_an_existing_project_is_never_given_a_block_unasked() -> None:
    """0.42 blocker: an upgraded locked project keeps its file byte-identical."""
    withheld = plan("*.md text\n", key="/", prefix="", paths=["a.md"], path=_PATH, create=False)
    assert withheld is not None and withheld.withheld and withheld.text == "*.md text\n"
    nothing = plan("", key="/", prefix="", paths=[], path=_PATH, create=False)
    assert nothing is not None and not nothing.withheld and nothing.text == ""
    # Negative controls: a new project and the opt-in line both get the block, and
    # an existing block is kept fresh even when creation is not allowed.
    created = plan("", key="/", prefix="", paths=["a.md"], path=_PATH, create=True)
    assert created is not None and created.created_block
    opted_in = "# apm: generated-marking on\n"
    added = plan(opted_in, key="/", prefix="", paths=["a.md"], path=_PATH, create=False)
    assert added is not None and added.created_block and (added.text or "").endswith(opted_in)
    assert added.opted_in and not created.opted_in  # the hint replaces the line, never adds 'off'
    block = created.text or ""
    fresh = plan(block, key="/", prefix="", paths=["a.md", "b.md"], path=_PATH, create=False)
    assert fresh is not None and "/b.md linguist-generated" in (fresh.text or "")


def test_opt_out_marker_leaves_the_file_alone() -> None:
    text = "# BEGIN apm generated files: /\n/old linguist-generated\n# END apm generated files: /\n"
    assert (
        plan(text + "# apm: generated-marking off\n", key="/", prefix="", paths=["a"], path=_PATH)
        is None
    )


def test_unrepresentable_paths_are_skipped_never_widened() -> None:
    outcome = plan("", key="/", prefix="", paths=["d/x[1]*?.md", "d/sp ace.md"], path=_PATH)
    assert outcome is not None and outcome.skipped == ["d/sp ace.md"]
    assert outcome.text == (
        "# BEGIN apm generated files: /\n"
        "/d/x\\[1]\\*\\?.md linguist-generated\n"
        "# END apm generated files: /\n"
    )
