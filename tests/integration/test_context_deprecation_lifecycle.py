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

_DOCS = "See https://microsoft.github.io/apm/reference/primitive-types/#migrate-context-files."
_MIGRATION = (
    "They work unchanged in this version; to migrate now, move their text into a skill's "
    f"references/ folder. {_DOCS}"
)
_MIGRATION_ONE = (
    "It works unchanged in this version; to migrate now, move its text into a skill's "
    f"references/ folder. {_DOCS}"
)


def _warnings(result: CommandResult) -> list[str]:
    return [
        line.strip()
        for line in (result.stdout + result.stderr).splitlines()
        if "(*.context.md, *.memory.md)" in line and "deprecated" in line
    ]


def _world(tmp_path: Path) -> tuple[LocalPackageFactory, dict]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"COLUMNS": "400"})
    return LocalPackageFactory(isolated.work_root), env


def _context(root: Path, name: str, text: str, kind: str = "context") -> None:
    folder = "context" if kind == "context" else "memory"
    path = root / ".apm" / folder / f"{name}.{kind}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


@pytest.mark.parametrize("shape", ["same-name-pair", "shadowed-dependency", "none"])
def test_compile_warns_once_for_every_context_file(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """Every file counts, before same-name resolution, and keeps the dependency it came from."""
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    project = packages.create("consumer", targets=("copilot",))
    packages.add_instruction(
        project,
        "style",
        "---\napplyTo: '**'\n---\nFollow [the standards](../context/api.context.md).\n",
    )
    if shape != "none":
        _context(project.root, "api", "# API standards\n")
    if shape == "same-name-pair":
        _context(project.root, "api", "# API memory\n", kind="memory")
    if shape == "shadowed-dependency":
        shared = packages.create("shared")
        _context(shared.root, "api", "# Shared API standards\n")
        packages.add_relative_dependency(project, shared)
        installed = runner.run(("install",), cwd=project.root, env=env)
        assert installed.returncode == 0, installed.stdout + installed.stderr

    result = runner.run(("compile",), cwd=project.root, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.isascii(), output
    warnings = _warnings(result)
    if shape == "none":
        assert warnings == [], output
        return
    assert len(warnings) == 1, output
    if shape == "same-name-pair":
        assert warnings == [
            "[!] 2 context files (*.context.md, *.memory.md) are deprecated and will stop "
            f"working in v0.41.0 (first: .apm/context/api.context.md). {_MIGRATION}"
        ], output
    else:
        assert warnings[0].startswith("[!] 2 context files"), warnings
        assert re.search(r"\(1 from dependencies: [^)]*shared[^)]*\)$", warnings[0]), warnings
        return
    # Compile output is unchanged apart from the warning: the context link resolves.
    generated = (project.root / "AGENTS.md").read_text(encoding="utf-8")
    links = re.findall(r"\]\(([^)]*api\.context\.md)\)", generated)
    assert links, generated
    assert all((project.root / link).is_file() for link in links), links


@pytest.mark.parametrize("shape", ["dependency-only-context", "project-only-context", "none"])
def test_install_warns_once_naming_the_dependencies(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """A package holding only context files warns too, whatever its integrators deploy."""
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    shared = packages.create("shared")
    project = packages.create("consumer", targets=("copilot",))
    if shape == "none":
        packages.add_agent(shared, "helper", "---\nname: helper\ndescription: d\n---\nHelp.\n")
    if shape == "dependency-only-context":
        _context(shared.root, "shared", "# Shared facts\n")
    if shape == "project-only-context":
        _context(project.root, "local", "# Local facts\n")
    packages.add_relative_dependency(project, shared)

    result = runner.run(("install",), cwd=project.root, env=env)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert output.isascii(), output
    warnings = _warnings(result)
    if shape == "none":
        assert warnings == [], output
        return
    assert len(warnings) == 1, output
    (warning,) = warnings
    # One file reads in the singular (QL).
    assert warning.startswith(
        "[!] 1 context file (*.context.md, *.memory.md) is deprecated and will stop working "
        "in v0.41.0 (first: "
    ), warning
    assert _MIGRATION_ONE in warning, warning
    if shape == "dependency-only-context":
        assert "shared.context.md)." in warning, warning
        assert re.search(r"\(1 from dependencies: [^)]*shared[^)]*\)$", warning), warning
    else:
        assert warning.endswith(_MIGRATION_ONE), warning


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
