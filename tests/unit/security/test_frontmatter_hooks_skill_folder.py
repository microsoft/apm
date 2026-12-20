"""Which hooked skill folder holds a packed file (#7197): one owner for the bundle route."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.security.frontmatter_hooks import hooked_skill_folder

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-local-bundle-hook-trust")]


@pytest.mark.parametrize(
    ("rel_path", "folder"),
    [
        pytest.param("skills/hs/run.sh", "skills/hs", id="script"),
        pytest.param("skills/hs/ref/notes.md", "skills/hs", id="nested-file"),
        pytest.param("skills/hs/SKILL.md", "skills/hs", id="the-skill-file"),
        pytest.param("skills/ps/helper.sh", None, id="skill-without-hooks"),
        pytest.param("skills/hs/inner/tool.sh", "skills/hs", id="nested-in-a-hooked-skill"),
        pytest.param("skills/ps/hk/tool.sh", "skills/ps/hk", id="hooked-inside-a-plain-skill"),
        pytest.param("commands/run.md", None, id="no-skill-folder"),
        pytest.param("run.sh", None, id="bundle-root-is-no-skill"),
    ],
)
def test_a_file_waits_with_the_hooked_skill_folder_that_holds_it(
    tmp_path: Path, rel_path: str, folder: str | None
) -> None:
    hooked = "---\nname: hs\nhooks: {}\n---\n"
    plain = "---\nname: ps\n---\n"
    for rel, text in {
        "SKILL.md": hooked,
        "skills/hs/SKILL.md": hooked,
        "skills/hs/inner/SKILL.md": plain,
        "skills/ps/SKILL.md": plain,
        "skills/ps/hk/SKILL.md": hooked,
    }.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")

    assert hooked_skill_folder(tmp_path, rel_path) == folder
