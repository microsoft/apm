"""A project primitive whose frontmatter cannot be parsed is always reported (#7748).

``compile --validate`` fails and names each such file; ``compile`` and ``install``
name it and count it as a warning. A valid project is unaffected.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-frontmatter-bom-bounded-yaml"),
]

_BAD = '---\ndescription: "unclosed\napplyTo: "**"\n---\nSome rule.\n'
_GOOD = "---\ndescription: ok\napplyTo: '**'\n---\n# Good\n"


def _run(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...], *, target: str, bad: bool
) -> subprocess.CompletedProcess[str]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    project = isolated.work_root / "project"
    rules = project / ".apm" / "instructions"
    rules.mkdir(parents=True)
    (project / "apm.yml").write_text(
        f"name: project\nversion: 1.0.0\ntargets: [{target}]\n", encoding="utf-8"
    )
    (rules / "good.instructions.md").write_text(_GOOD, encoding="utf-8")
    if bad:
        (rules / "bad.instructions.md").write_text(_BAD, encoding="utf-8")
    return ApmLifecycleRunner((str(apm_binary_path),)).run(
        args, cwd=project, env=isolated.subprocess_env()
    )


@pytest.mark.parametrize("target", ["claude", "copilot", "codex"])
def test_validate_fails_and_names_the_file(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    result = _run(tmp_path, apm_binary_path, ("compile", "--validate"), target=target, bad=True)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert "bad.instructions.md" in text, text
    assert "validated successfully" not in text, text


@pytest.mark.parametrize("target", ["claude", "copilot", "codex"])
def test_compile_names_and_counts_the_file(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    result = _run(tmp_path, apm_binary_path, ("compile",), target=target, bad=True)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "completed with 1 warning(s)" in text, text
    assert text.count("could not be parsed") == 1, text
    assert "Failed to parse" not in text, text


# claude deploys instructions, so it already refuses (exit 1); codex does not.
@pytest.mark.parametrize(("target", "exit_code"), [("claude", 1), ("codex", 0)])
def test_install_names_the_file(
    tmp_path: Path, apm_binary_path: Path, target: str, exit_code: int
) -> None:
    result = _run(tmp_path, apm_binary_path, ("install", "--no-policy"), target=target, bad=True)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == exit_code, text
    assert text.count("could not be parsed") == 1, text
    assert "bad.instructions.md" in text, text
    assert "Warning: Failed to parse" not in text, text


def test_a_valid_project_still_validates(tmp_path: Path, apm_binary_path: Path) -> None:
    result = _run(tmp_path, apm_binary_path, ("compile", "--validate"), target="claude", bad=False)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "All primitives validated successfully!" in text, text


def test_validate_ignores_a_file_in_an_excluded_directory(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    project = isolated.work_root / "project"
    fixtures = project / "a" / "test-fixtures"
    fixtures.mkdir(parents=True)
    (project / ".apm" / "instructions").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: project\nversion: 1.0.0\ncompilation:\n  exclude: ['**/test-fixtures']\n",
        encoding="utf-8",
    )
    (project / ".apm" / "instructions" / "good.instructions.md").write_text(_GOOD, encoding="utf-8")
    (fixtures / "bad.instructions.md").write_text(_BAD, encoding="utf-8")

    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        ("compile", "--validate"), cwd=project, env=isolated.subprocess_env()
    )

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "could not be parsed" not in text, text


def test_install_without_an_instructions_directory_still_succeeds(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    project = isolated.work_root / "project"
    (project / ".apm" / "prompts").mkdir(parents=True)
    (project / "apm.yml").write_text(
        "name: project\nversion: 1.0.0\ntargets: [codex]\n", encoding="utf-8"
    )
    (project / ".apm" / "prompts" / "p.prompt.md").write_text("Say hi.\n", encoding="utf-8")

    result = ApmLifecycleRunner((str(apm_binary_path),)).run(
        ("install", "--no-policy"), cwd=project, env=isolated.subprocess_env()
    )

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, text
    assert "could not be parsed" not in text, text
