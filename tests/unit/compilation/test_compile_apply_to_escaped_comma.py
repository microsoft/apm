"""``apm compile`` places a sole applyTo pattern with an escaped comma like a listed one (#5939).

The cases are the reporter's (@Shizoqua, #5970): a sole pattern matches the
same file it matches inside a list, escaped or not, so compile places the
instruction next to that file and prints no "matched no files" warning.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-apply-to-hidden-tool-placement")]

_RULE = "Rules for the quarterly file."


@pytest.mark.parametrize(
    "apply_to",
    [
        pytest.param('["data/q1,q2.csv"]', id="sole-escaped"),
        pytest.param('["**/q1,q2.csv"]', id="sole-escaped-recursive"),
        pytest.param('["data/q1,q2.csv", "**/*.nope"]', id="listed-escaped"),
        pytest.param('"data/*.csv"', id="sole-plain"),
        pytest.param('"data/*.csv,**/*.nope"', id="listed-plain"),
    ],
)
def test_compile_places_a_sole_escaped_pattern_like_a_listed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apply_to: str
) -> None:
    (tmp_path / "apm.yml").write_text("name: demo\nversion: 0.1.0\n", encoding="utf-8")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "q1,q2.csv").write_text("q\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print(1)\n", encoding="utf-8")
    instructions = tmp_path / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "csv.instructions.md").write_text(
        f"---\ndescription: Quarterly CSV\napplyTo: {apply_to}\n---\n\n{_RULE}\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli, ["compile", "--local-only"])

    assert result.exit_code == 0, result.output
    assert "matched no files" not in result.output
    assert _RULE in (tmp_path / "data" / "AGENTS.md").read_text(encoding="utf-8")


def test_compile_falls_back_to_the_decoded_directory_of_a_sole_escaped_pattern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A sole pattern whose directory name carries the escaped comma and matches no
    file yet is placed in that directory, decoded, as the listed form is."""
    (tmp_path / "apm.yml").write_text("name: demo\nversion: 0.1.0\n", encoding="utf-8")
    (tmp_path / "q1,q2").mkdir()
    (tmp_path / "q1,q2" / "data.csv").write_text("q\n", encoding="utf-8")
    instructions = tmp_path / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "notes.instructions.md").write_text(
        f'---\ndescription: Quarterly notes\napplyTo: ["q1,q2/*.md"]\n---\n\n{_RULE}\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli, ["compile", "--local-only"])

    assert result.exit_code == 0, result.output
    assert "matched no files - placing in 'q1,q2'" in " ".join(result.output.split())
    assert _RULE in (tmp_path / "q1,q2" / "AGENTS.md").read_text(encoding="utf-8")
