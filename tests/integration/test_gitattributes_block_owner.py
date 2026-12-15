"""Escaped block entries match only their exact path in git (#3207, SC-GA C6)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from apm_cli.install.helpers.gitattributes import plan

pytestmark = [
    pytest.mark.component,
    pytest.mark.integration,
    pytest.mark.promise("P-DOC-gitattributes-generated-marking"),
]


def test_escaped_entries_match_only_their_exact_path_in_git(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    outcome = plan("", key="/", prefix="", paths=["d/x[1]*?.md"], path=Path(".gitattributes"))
    assert outcome is not None and outcome.text
    (tmp_path / ".gitattributes").write_text(outcome.text, encoding="utf-8")

    checked = subprocess.run(
        [
            "git",
            "check-attr",
            "linguist-generated",
            "--",
            "d/x[1]*?.md",
            "d/x1ab.md",
            "e/d/x[1]*?.md",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )

    assert checked.stdout.splitlines() == [
        "d/x[1]*?.md: linguist-generated: set",
        "d/x1ab.md: linguist-generated: unspecified",
        "e/d/x[1]*?.md: linguist-generated: unspecified",
    ]
