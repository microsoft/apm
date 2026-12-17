"""Removing a package whose instructions were compiled must point at ``apm compile``.

Codex, Gemini and OpenCode read dependency instructions only from the compiled
root context file (AGENTS.md / GEMINI.md).  ``apm uninstall`` and ``apm prune``
do not recompile, so they reuse the install compile hint to say which file is
now stale.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

pytestmark = pytest.mark.component

_HINT = "Instructions removed for codex. Run 'apm compile' to update AGENTS.md."


def _write_project(root: Path, *, target: str, declared: bool, instructions: bool) -> None:
    data = {
        "name": "test-project",
        "version": "1.0.0",
        "targets": [target],
        "dependencies": {"apm": ["acme/tools"] if declared else []},
    }
    (root / "apm.yml").write_text(yaml.safe_dump(data), encoding="utf-8")
    package = root / "apm_modules" / "acme" / "tools"
    (package / ".apm" / "instructions").mkdir(parents=True)
    (package / "apm.yml").write_text("name: tools\nversion: 1.0.0\n", encoding="utf-8")
    if instructions:
        (package / ".apm" / "instructions" / "glossary.instructions.md").write_text(
            "---\napplyTo: '**'\n---\nUse the agreed team glossary.\n", encoding="utf-8"
        )


def _remove(command: str) -> list[str]:
    return ["uninstall", "acme/tools"] if command == "uninstall" else ["prune"]


@pytest.mark.parametrize("command", ["uninstall", "prune"])
def test_removal_hints_compile_for_compiled_instructions(
    tmp_path: Path, monkeypatch, command: str
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project(tmp_path, target="codex", declared=command == "uninstall", instructions=True)
    from apm_cli.cli import cli

    result = CliRunner().invoke(cli, _remove(command))

    assert result.exit_code == 0, result.output
    assert not (tmp_path / "apm_modules" / "acme" / "tools").exists()
    assert result.output.count(_HINT) == 1, result.output


@pytest.mark.parametrize(
    ("command", "target", "instructions"),
    [
        ("uninstall", "copilot", True),
        ("prune", "cursor", True),
        ("uninstall", "codex", False),
    ],
)
def test_removal_skips_hint_without_compiled_instructions(
    tmp_path: Path, monkeypatch, command: str, target: str, instructions: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_project(
        tmp_path, target=target, declared=command == "uninstall", instructions=instructions
    )
    from apm_cli.cli import cli

    result = CliRunner().invoke(cli, _remove(command))

    assert result.exit_code == 0, result.output
    assert "Run 'apm compile'" not in result.output, result.output


def test_removal_hint_under_an_empty_team_names_the_harness(tmp_path: Path, monkeypatch) -> None:
    """G1/J34 S4: under ``targets: []`` a plain ``apm compile`` exits 2, so install's
    and the removal's compile hint name the developer's harness (here Claude): the
    printed command runs. (prune shares the removal hint; a local package is never
    orphaned, so uninstall drives it.)"""
    import subprocess

    project = tmp_path / "project"
    kit = project / "packages" / "kit"
    (kit / ".apm" / "instructions").mkdir(parents=True)
    (kit / "apm.yml").write_text("name: kit\nversion: 1.0.0\n", encoding="utf-8")
    (kit / ".apm" / "instructions" / "style.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nUse the agreed team glossary.\n", encoding="utf-8"
    )
    declared = "name: p\nversion: 1.0.0\ntargets: []\n"
    manifest = project / "apm.yml"
    manifest.write_text(
        declared + "dependencies:\n  apm:\n    - path: ./packages/kit\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (tmp_path / "home" / ".claude").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for name in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "APM_NON_INTERACTIVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(project)
    from apm_cli.cli import cli

    installed = CliRunner().invoke(cli, ["install"])
    removed = CliRunner().invoke(cli, ["uninstall", "./packages/kit"])

    hint = "Run 'apm compile --target claude' to update"
    assert installed.exit_code == 0, installed.output
    assert removed.exit_code == 0, removed.output
    assert hint in installed.output, installed.output
    assert hint in removed.output, removed.output
    assert "Run 'apm compile' to" not in installed.output + removed.output
