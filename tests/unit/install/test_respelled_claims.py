"""respelled_claims: a prior claim is the old spelling of a current one only at one place (#7537)."""

from __future__ import annotations

import os
import sys
from dataclasses import replace

import pytest

from apm_cli.install.respelled_claims import respelled_claims
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-marking.claims_mark_exact_files"),
    pytest.mark.skipif(sys.platform == "win32", reason="folder links need POSIX here"),
]


def _claude(root_dir: str):
    return replace(KNOWN_TARGETS["claude"], root_dir=root_dir)


def test_a_relinked_harness_folder_drops_the_old_spelling(tmp_path):
    real = tmp_path / "dotfiles" / "claude" / "skills" / "s"
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text("skill\n", encoding="utf-8")
    os.symlink(tmp_path / "dotfiles" / "claude", tmp_path / ".claude")

    dropped = respelled_claims(
        [".claude/skills/s/SKILL.md", ".claude/skills/s", ".claude/skills/gone/SKILL.md"],
        ["dotfiles/claude/skills/s/SKILL.md", "dotfiles/claude/skills/s"],
        [_claude("dotfiles/claude")],
        tmp_path,
        True,
    )

    assert dropped == {".claude/skills/s/SKILL.md", ".claude/skills/s"}


@pytest.mark.parametrize("shape", ["hard-link", "linked-other-folder"])
def test_a_distinct_path_reaching_the_same_file_keeps_its_claim(tmp_path, shape):
    first = tmp_path / ".claude" / "skills" / "a" / "SKILL.md"
    first.parent.mkdir(parents=True)
    first.write_text("skill\n", encoding="utf-8")
    second = tmp_path / ".claude" / "skills" / "b" / "SKILL.md"
    if shape == "hard-link":
        second.parent.mkdir(parents=True)
        os.link(first, second)
    else:
        os.symlink(first.parent, second.parent)

    dropped = respelled_claims(
        [".claude/skills/b/SKILL.md"],
        [".claude/skills/a/SKILL.md"],
        [_claude(".claude")],
        tmp_path,
        True,
    )

    assert dropped == frozenset()
