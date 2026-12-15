"""#6035: context files are reference resources an instruction links to (1.0).

``apm compile`` resolves each instruction's links from that instruction's own file:
a project instruction links the project's context file even when a dependency ships
one with the same name, and a dependency's instruction links that package's copy.
A bare name that two packages ship is ambiguous: one diagnostic names both, and
the link is left as written. Context files are not deprecated. A link that
resolves correctly today compiles byte for byte as before.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackage, LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I9"),
]

_STEP = "#6035: per-instruction link resolution and reclassification land in steps 2-4"


def _world(tmp_path: Path) -> tuple[LocalPackageFactory, dict]:
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env(overrides={"COLUMNS": "400"})
    return LocalPackageFactory(isolated.work_root), env


def _context(package: LocalPackage, name: str, text: str) -> None:
    path = package.root / ".apm" / "context" / f"{name}.context.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


def _compiled(
    tmp_path: Path, binary: Path, target: str, *, applies: str, local: bool, dependency: bool
) -> tuple[Path, CommandResult, CommandResult]:
    """A project and a dependency, each with an instruction linking ``arch.context.md``.

    Returns the project root, the compile result and the install result.
    """
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)
    project = packages.create("consumer", targets=(target,))
    rule = f"---\napplyTo: '{applies}'\n---\n"
    packages.add_instruction(
        project, "local-rules", rule + "Local rules: [arch](../context/arch.context.md).\n"
    )
    if local:
        _context(project, "arch", "# Local architecture\n")
    if dependency:
        shared = packages.create("shared")
        packages.add_instruction(
            shared, "shared-rules", rule + "Shared rules: [arch](../context/arch.context.md).\n"
        )
        _context(shared, "arch", "# Shared architecture\n")
        packages.add_relative_dependency(project, shared)
    (project.root / "src" / "api").mkdir(parents=True)
    (project.root / "src" / "api" / "app.py").write_text("x = 1\n", encoding="ascii")
    installed = runner.run(("install",), cwd=project.root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    result = runner.run(("compile", "--force-instructions"), cwd=project.root, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    return project.root, result, installed


def _target(project: Path, link: str, output: Path) -> str:
    return (output.parent / link).resolve().relative_to(project.resolve()).as_posix()


def _link(text: str, label: str) -> str:
    found = re.findall(rf"{label} rules: \[arch\]\(([^)]*)\)", text)
    assert len(found) == 1, text
    return found[0]


_OUTPUTS = [
    ("copilot", "**", "AGENTS.md"),
    ("copilot", "src/api/**", "src/api/AGENTS.md"),
    # Claude's nested CLAUDE.md imports the AGENTS.md beside it (@AGENTS.md).
    ("claude", "src/api/**", "src/api/AGENTS.md"),
]
_IDS = ["agents-root", "agents-nested", "claude-nested"]


@pytest.mark.xfail(strict=True, reason=_STEP)
@pytest.mark.parametrize(("target", "applies", "output"), _OUTPUTS, ids=_IDS)
def test_each_instruction_links_the_context_file_of_its_own_package(
    tmp_path: Path, apm_binary_path: Path, target: str, applies: str, output: str
) -> None:
    """The project and its dependency both ship ``arch.context.md``: each instruction's
    link names its own package's file, never the other one."""
    project, _, _ = _compiled(
        tmp_path, apm_binary_path, target, applies=applies, local=True, dependency=True
    )
    compiled = project / output
    text = compiled.read_text(encoding="utf-8")

    local = _target(project, _link(text, "Local"), compiled)
    shared = _target(project, _link(text, "Shared"), compiled)

    assert local == ".apm/context/arch.context.md", text
    assert shared.endswith("/shared/.apm/context/arch.context.md"), text
    assert shared.startswith("apm_modules/"), text


@pytest.mark.parametrize(("target", "applies", "output"), _OUTPUTS, ids=_IDS)
def test_a_link_that_resolves_today_compiles_as_before(
    tmp_path: Path, apm_binary_path: Path, target: str, applies: str, output: str
) -> None:
    """Control: one context file, linked from the project's own instruction."""
    project, _, _ = _compiled(
        tmp_path, apm_binary_path, target, applies=applies, local=True, dependency=False
    )
    compiled = project / output
    text = compiled.read_text(encoding="utf-8")

    link = _link(text, "Local")

    assert _target(project, link, compiled) == ".apm/context/arch.context.md", text
    assert link == os.path.relpath(
        project / ".apm/context/arch.context.md", compiled.parent
    ).replace(os.sep, "/"), text


@pytest.mark.xfail(strict=True, reason=_STEP)
def test_a_bare_name_two_packages_ship_is_named_once_and_left_as_written(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``[arch](arch.context.md)`` names no file next to the instruction, and two
    dependencies ship one: compile cannot choose, so it says so and keeps the link."""
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    project = packages.create("consumer", targets=("copilot",))
    packages.add_instruction(
        project, "local-rules", "---\napplyTo: '**'\n---\nLocal rules: [arch](arch.context.md).\n"
    )
    for name in ("first", "second"):
        dependency = packages.create(name)
        _context(dependency, "arch", f"# {name} architecture\n")
        packages.add_relative_dependency(project, dependency)
    installed = runner.run(("install",), cwd=project.root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    result = runner.run(("compile", "--force-instructions"), cwd=project.root, env=env)

    output = " ".join(f"{result.stdout} {result.stderr}".split())
    assert result.returncode == 0, output
    assert _link((project.root / "AGENTS.md").read_text(encoding="utf-8"), "Local") == (
        "arch.context.md"
    )
    named = [
        line
        for line in (result.stdout + result.stderr).splitlines()
        if "arch.context.md" in line and "first" in line and "second" in line
    ]
    assert len(named) == 1, output


@pytest.mark.xfail(strict=True, reason=_STEP)
def test_compile_and_install_do_not_call_context_files_deprecated(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, compiled, installed = _compiled(
        tmp_path, apm_binary_path, "copilot", applies="**", local=True, dependency=True
    )

    output = installed.stdout + installed.stderr + compiled.stdout + compiled.stderr

    assert "deprecated" not in output.lower(), output
    assert "context file" not in output.lower(), output
    assert (project / "AGENTS.md").is_file()


def test_a_project_without_context_files_compiles_its_links_as_written(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: an instruction with a plain Markdown link and no context file."""
    packages, env = _world(tmp_path)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    project = packages.create("consumer", targets=("copilot",))
    packages.add_instruction(
        project, "local-rules", "---\napplyTo: '**'\n---\nLocal rules: [arch](../docs/arch.md).\n"
    )
    installed = runner.run(("install",), cwd=project.root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr

    result = runner.run(("compile", "--force-instructions"), cwd=project.root, env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    text = (project.root / "AGENTS.md").read_text(encoding="utf-8")
    assert _link(text, "Local") == "../docs/arch.md", text
    assert "context file" not in (result.stdout + result.stderr).lower()
