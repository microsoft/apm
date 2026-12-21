"""APMLifecycle: a dependency's instructions in sub-folders are named, never dropped silently (#7574).

PROMISE: P-INV-I7 -- nothing is skipped silently: a dependency's instruction files
in sub-folders of .apm/instructions are read by neither install nor compile (both
read that folder flat), so each command prints one line per dependency naming how
many were not read; what install deploys and compile writes, and every exit code,
equal the same commands without those files (source: issue #7574).
CELL: OP=install,compile SRC=local PRIM=instruction SCOPE=project TGT=codex|claude
LAYOUT=sub-folder|flat GATE=policy-on
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7", "P-INV-I9"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_RULE = "---\napplyTo: '**/*.py'\ndescription: py rules\n---\n\nUse type hints.\n"
_SUB_RULE = "---\napplyTo: '**'\ndescription: nested\n---\n\nNESTED-RULE\n"
_NESTED = (
    ".apm/instructions/python/style.instructions.md",
    ".apm/instructions/python/deep/more.instructions.md",
)
_NOTICE = (
    "2 instruction file(s) in sub-folders of .apm/instructions were not read; a "
    "dependency's instructions are read from .apm/instructions/*.instructions.md only"
)
_OUTPUTS = ("AGENTS.md", "src/AGENTS.md", "CLAUDE.md", ".claude", ".codex", ".agents")


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _lines(result: CommandResult) -> list[str]:
    # Durations and world paths vary by run; every other byte is compared.
    text = re.sub(r"\b\d+(\.\d+)?\s?(ms|s)\b", "<DUR>", result.stdout + result.stderr)
    return re.sub(r"/\S*/(nested|flat)/world/", "<W>/", text).splitlines()


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, target: str, nested: bool) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
        policy = tmp_path / "org-policy.yml"
        policy.write_text(_POLICY, encoding="ascii")
        # Policy ON: an explicit org policy source replaces discovery at project scope.
        self.env = {**self.isolated.subprocess_env(), "APM_POLICY_SOURCE": str(policy)}
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)
        packages = LocalPackageFactory(self.isolated.work_root)
        self.package = packages.create("shared")
        packages.add_instruction(self.package, "py", _RULE)
        if nested:
            for rel in _NESTED:
                path = self.package.root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(_SUB_RULE, encoding="ascii")
        self.project = packages.create("consumer", targets=(target,))
        packages.add_relative_dependency(self.project, self.package)
        (self.project.root / "src").mkdir()
        (self.project.root / "src" / "a.py").write_text("x = 1\n", encoding="ascii")

    def apm(self, *args: str) -> CommandResult:
        result = self.runner.run(args, cwd=self.project.root, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    def outputs(self) -> dict[str, bytes]:
        root = self.project.root
        found: dict[str, bytes] = {}
        for rel in _OUTPUTS:
            path = root / rel
            files = sorted(path.rglob("*")) if path.is_dir() else [path]
            for file in files:
                if file.is_file():
                    found[file.relative_to(root).as_posix()] = file.read_bytes()
        return found


def _run(tmp_path: Path, apm_binary_path: Path, target: str, nested: bool):
    world = _World(tmp_path / ("nested" if nested else "flat"), apm_binary_path, target, nested)
    installed = world.apm("install")
    compiled = world.apm("compile")
    return world, installed, compiled


@pytest.mark.parametrize("target", ["codex", "claude"])
def test_sub_folder_instructions_are_named_once_and_change_nothing_else(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Install names the dependency's unread sub-folder instructions once, and so does an
    AGENTS.md compile Claude does not consume (codex). Deployed and compiled bytes, exit
    codes and every other line equal the same commands without those files."""
    world, installed, compiled = _run(tmp_path, apm_binary_path, target, nested=True)
    nested_outputs = world.outputs()
    flat_world, flat_installed, flat_compiled = _run(tmp_path, apm_binary_path, target, False)

    assert installed.returncode == flat_installed.returncode == 0, _evidence(installed)
    assert compiled.returncode == flat_compiled.returncode == 0, _evidence(compiled)
    assert "enforcement=block" in installed.stdout + installed.stderr, _evidence(installed)
    assert nested_outputs == flat_world.outputs(), _evidence(compiled)
    for content in nested_outputs.values():
        assert b"NESTED-RULE" not in content, _evidence(compiled)

    install_notice = [line for line in _lines(installed) if "sub-folders of" in line]
    # Each command names the package as its other diagnostics do: install by the
    # declared dependency, compile by its apm_modules key.
    assert install_notice == [f"  [!] [../shared] {_NOTICE}"], _evidence(installed)
    compile_notice = [line for line in _lines(compiled) if "sub-folders of" in line]
    expected = [f"[!] _local/shared: {_NOTICE}"] if target == "codex" else []
    assert compile_notice == expected, _evidence(compiled)

    def others(result: CommandResult) -> list[str]:
        return [line for line in _lines(result) if "sub-folders of" not in line]

    assert others(compiled) == others(flat_compiled), _evidence(compiled)
    assert others(installed) == others(flat_installed), _evidence(installed)


def test_a_flat_layout_dependency_prints_no_sub_folder_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: a dependency with every instruction at .apm/instructions/ is silent."""
    _world, installed, compiled = _run(tmp_path, apm_binary_path, "codex", nested=False)

    assert installed.returncode == compiled.returncode == 0, _evidence(installed)
    assert "sub-folders of" not in installed.stdout + installed.stderr, _evidence(installed)
    assert "sub-folders of" not in compiled.stdout + compiled.stderr, _evidence(compiled)


def test_a_sub_folder_link_out_of_the_package_is_neither_counted_nor_read(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A link under .apm/instructions/<sub>/ is not counted and its target never read."""
    world = _World(tmp_path, apm_binary_path, "codex", nested=False)
    installed = world.apm("install")
    assert installed.returncode == 0, _evidence(installed)
    outside = tmp_path / "outside.instructions.md"
    outside.write_text(_SUB_RULE, encoding="ascii")
    sub = world.project.root / "apm_modules" / "_local" / "shared" / ".apm" / "instructions" / "x"
    sub.mkdir(parents=True)
    (sub / "link.instructions.md").symlink_to(outside)
    shutil.copy(outside, sub / "real.instructions.md")

    compiled = world.apm("compile")

    output = compiled.stdout + compiled.stderr
    assert compiled.returncode == 0, _evidence(compiled)
    assert "1 instruction file(s) in sub-folders of .apm/instructions" in output, output
    assert "NESTED-RULE" not in "".join(v.decode() for v in world.outputs().values())
