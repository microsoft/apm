"""git's effective ignore decides a personal file, for any number of paths (#6608 _heD).

overlay_state._effectively_ignored hands every candidate to ONE ``git check-ignore
--stdin -z`` call, so a long receipt never meets a command-line limit (Windows argv)
and a re-included or tracked path is never counted as ignored. Real git, nothing
patched.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.install.overlay_state import _effectively_ignored

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]

_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "PATH": os.environ["PATH"]}


def test_many_candidates_are_judged_in_one_batch(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, env=_ENV)
    (tmp_path / ".gitignore").write_text(
        "skills/*/SKILL.md\n!skills/keep-0/SKILL.md\n", encoding="utf-8"
    )
    names = [f"skills/s-{index:05d}/SKILL.md" for index in range(6000)]
    names.append("skills/keep-0/SKILL.md")  # re-included by the negation
    (tmp_path / "skills" / "keep-0").mkdir(parents=True)
    (tmp_path / "skills" / "keep-0" / "SKILL.md").write_text("keep\n", encoding="utf-8")
    assert sum(len(name) + 1 for name in names) > 32767  # past the Windows argv limit

    found = _effectively_ignored(tmp_path, names)

    assert len(found) == 6000
    assert "skills/keep-0/SKILL.md" not in found
    # git's own view agrees: the re-included file is one git would stage.
    status = subprocess.run(
        ["git", "-C", str(tmp_path), "status", "--porcelain", "-uall", "--", "skills/keep-0"],
        capture_output=True,
        text=True,
        env=_ENV,
        check=False,
    )
    assert status.stdout.strip() == "?? skills/keep-0/SKILL.md"
