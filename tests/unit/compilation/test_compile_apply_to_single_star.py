"""``apm compile`` keeps a single ``*`` in applyTo within one folder (#6304).

A pattern without ``**`` is matched one path segment at a time, so
``src/*.py`` covers ``src/a.py`` but not ``src/api/b.py``. Each case pins the
set of AGENTS.md files that receive the rule in a project with nested folders.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-apply-to-hidden-tool-placement")]

_RULE = "Rules for the Python files."
_NESTED = ("src/a.py", "src/api/b.py", "lib/l.py")


def _compile(
    root: Path, files: tuple[str, ...], apply_to: str, monkeypatch
) -> tuple[str, list[str]]:
    (root / "apm.yml").write_text("name: demo\nversion: 0.1.0\n", encoding="utf-8")
    for rel in files:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x = 1\n", encoding="utf-8")
    instructions = root / ".apm" / "instructions"
    instructions.mkdir(parents=True)
    (instructions / "py.instructions.md").write_text(
        f'---\ndescription: Python\napplyTo: "{apply_to}"\n---\n\n{_RULE}\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(root)

    result = CliRunner().invoke(cli, ["compile", "--local-only"])

    assert result.exit_code == 0, result.output
    placed = sorted(
        path.relative_to(root).as_posix()
        for path in root.rglob("AGENTS.md")
        if _RULE in path.read_text(encoding="utf-8")
    )
    return " ".join(result.output.split()), placed


def test_compile_does_not_place_a_single_star_rule_in_a_subfolder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only ``src/api/b.py`` exists: ``src/*.py`` matches no file and goes to ``src``."""
    output, placed = _compile(tmp_path, ("src/api/b.py", "lib/l.py"), "src/*.py", monkeypatch)

    assert placed == ["src/AGENTS.md"]
    assert "matched no files - placing in 'src'" in output


@pytest.mark.parametrize(
    ("apply_to", "expected"),
    [
        pytest.param("src/*.py", ["src/AGENTS.md"], id="single-star"),
        pytest.param("src/**/*.py", ["src/AGENTS.md"], id="recursive"),
        pytest.param("*.py", ["AGENTS.md"], id="file-name-only"),
    ],
)
def test_compile_places_rules_for_a_project_with_nested_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apply_to: str, expected: list[str]
) -> None:
    output, placed = _compile(tmp_path, _NESTED, apply_to, monkeypatch)

    assert placed == expected
    assert "matched no files" not in output
