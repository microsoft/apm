"""#6035: context files (*.context.md, *.memory.md) are deprecated in 0.40.3.

`apm compile` and `apm install` print ONE warning per run for every context file
they find, naming the dependencies that contribute some. Context files and their
link rewriting keep working unchanged. The documented migration (the text moves
into a skill's references/ folder, linked from that skill's SKILL.md) keeps its
links valid in every deployed copy.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I9"),
]

_MIGRATION = (
    "They work unchanged in this version; to migrate now, move their text into a skill's "
    "references/ folder."
)


def _warnings(result: CommandResult) -> list[str]:
    return [
        line.strip()
        for line in (result.stdout + result.stderr).splitlines()
        if "context files (*.context.md, *.memory.md) are deprecated" in line
    ]


def _world(tmp_path: Path) -> tuple[LocalPackageFactory, dict]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"COLUMNS": "400"})
    return LocalPackageFactory(isolated.work_root), env


def _context(root: Path, name: str, text: str) -> None:
    path = root / ".apm" / "context" / f"{name}.context.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


@pytest.mark.parametrize("contexts", [2, 0])
def test_compile_warns_once_for_every_context_file(
    tmp_path: Path, apm_binary_path: Path, contexts: int
) -> None:
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    project = packages.create("consumer", targets=("copilot",))
    packages.add_instruction(
        project,
        "style",
        "---\napplyTo: '**'\n---\nFollow [the standards](../context/alpha.context.md).\n",
    )
    if contexts:
        _context(project.root, "alpha", "# Alpha standards\n")
        _context(project.root, "beta", "# Beta standards\n")

    result = runner.run(("compile",), cwd=project.root, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.isascii(), output
    warnings = _warnings(result)
    if not contexts:
        assert warnings == [], output
        return
    assert warnings == [
        "[!] 2 context files (*.context.md, *.memory.md) are deprecated and will stop working "
        f"in v0.41.0 (first: .apm/context/alpha.context.md). {_MIGRATION}"
    ], output
    generated = (project.root / "AGENTS.md").read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)]*alpha\.context\.md)\)", generated)
    assert links, generated
    assert all((project.root / link).is_file() for link in links), links


@pytest.mark.parametrize("contexts", [1, 0])
def test_install_warns_once_naming_the_dependencies(
    tmp_path: Path, apm_binary_path: Path, contexts: int
) -> None:
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    shared = packages.create("shared")
    packages.add_agent(
        shared,
        "helper",
        "---\nname: helper\ndescription: d\n---\nRead [facts](../context/shared.context.md).\n",
    )
    if contexts:
        _context(shared.root, "shared", "# Shared facts\n")
    project = packages.create("consumer", targets=("copilot",))
    packages.add_relative_dependency(project, shared)

    result = runner.run(("install",), cwd=project.root, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.isascii(), output
    warnings = _warnings(result)
    if not contexts:
        assert warnings == [], output
        return
    assert len(warnings) == 1, output
    (warning,) = warnings
    assert warning.startswith("[!] 1 context files (*.context.md, *.memory.md)"), warning
    assert "shared.context.md)." in warning and _MIGRATION in warning, warning
    assert re.search(r"\(1 from dependencies: [^)]*shared[^)]*\)$", warning), warning


def test_the_documented_migration_keeps_skill_links_working(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Text moved into a skill's references/ folder stays linked in every deployed copy."""
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    shared = packages.create("shared")
    skill = packages.add_skill(
        shared,
        "api-guide",
        "---\nname: api-guide\ndescription: d\n---\nRead [the API notes](references/api.md).\n",
    )
    (skill.parent / "references").mkdir()
    (skill.parent / "references" / "api.md").write_text("# API notes\n", encoding="ascii")
    project = packages.create("consumer", targets=("copilot", "claude"))
    packages.add_relative_dependency(project, shared)

    result = runner.run(("install",), cwd=project.root, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert _warnings(result) == [], output
    deployed = sorted(
        path for path in project.root.rglob("api-guide/SKILL.md") if "apm_modules" not in path.parts
    )
    assert len(deployed) >= 2, sorted(str(path) for path in project.root.rglob("SKILL.md"))
    for copy in deployed:
        assert "](references/api.md)" in copy.read_text(encoding="utf-8"), copy
        assert (copy.parent / "references" / "api.md").is_file(), copy
