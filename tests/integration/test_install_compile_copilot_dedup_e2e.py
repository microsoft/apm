"""Integration: install -> compile deduplication for Copilot (issues #1550 and #3099).

Pins the user-visible promise across the install and compile boundaries:
after ``apm install --target copilot`` populates ``.github/instructions/``
with per-instruction files, a subsequent ``apm compile --target agents``
must omit the instructions content from ``AGENTS.md`` and matching global
instructions from ``copilot-instructions.md`` so Copilot does not load
duplicate content into its context window.

This is the parity guard for #1550 (sibling of the Claude dedup in #1445).
The unit suite covers the compiler logic in isolation; this regression trap
fires if a future refactor of ``apm install``'s write path silently breaks
the contract between them: under a declared ``targets: [copilot]``, compile
leaves out of AGENTS.md exactly what install deploys to
``.github/instructions/``, decided from the sources, not the files on disk (#6981).

Both stages run through the real CLI as subprocesses to exercise the full
code path, not just the unit logic.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot

APM_YML = """name: test-copilot-dedup
version: 1.0.0
description: Install->compile dedup regression trap for Copilot/AGENTS.md
author: Test
targets:
  - copilot
"""

INSTRUCTION_BODY = (
    "---\n"
    "description: Style rule for the Copilot dedup test\n"
    "applyTo: '**/*.py'\n"
    "---\n"
    "# Style rule\n"
    "Use type hints everywhere.\n"
)

INSTRUCTION_SENTINEL = "Use type hints everywhere."
GLOBAL_INSTRUCTION_SENTINEL = "Use shared configuration for all repository changes."

pytestmark = pytest.mark.e2e


def _run(apm_binary_path: Path, cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(apm_binary_path), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def project_with_instruction():
    with tempfile.TemporaryDirectory(prefix="apm-copilot-dedup-e2e-") as tmp:
        proj = Path(tmp).resolve()
        (proj / "apm.yml").write_text(APM_YML, encoding="utf-8")
        instr_dir = proj / ".apm" / "instructions"
        instr_dir.mkdir(parents=True)
        (instr_dir / "style.instructions.md").write_text(INSTRUCTION_BODY, encoding="utf-8")
        yield proj


@pytest.fixture
def project_with_global_instruction(tmp_path: Path):
    """Create a Copilot project containing one unscoped local instruction."""
    (tmp_path / "apm.yml").write_text(APM_YML, encoding="utf-8")
    instr_dir = tmp_path / ".apm" / "instructions"
    instr_dir.mkdir(parents=True)
    (instr_dir / "global.instructions.md").write_text(
        "---\n"
        "description: Global Copilot guidance for the dedup test\n"
        "---\n"
        "# Shared configuration\n"
        f"{GLOBAL_INSTRUCTION_SENTINEL}\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.mark.integration
def test_install_then_compile_skips_duplicated_instructions(
    project_with_instruction, apm_binary_path: Path
):
    """After install populates .github/instructions/, compile must drop the
    instructions content from AGENTS.md. Pre-fix, the content was duplicated
    into both files on every compile.
    """
    proj = project_with_instruction

    install_res = _run(apm_binary_path, proj, "install", "--target", "copilot")
    assert install_res.returncode == 0, (
        f"install stdout:\n{install_res.stdout}\ninstall stderr:\n{install_res.stderr}"
    )
    instructions_dir = proj / ".github" / "instructions"
    assert instructions_dir.exists(), (
        "install --target copilot must populate .github/instructions/ "
        "(this is the precondition the dedup logic reads)"
    )
    instr_files = sorted(instructions_dir.glob("*.md"))
    assert instr_files, "install must emit at least one *.md instructions file"

    compile_res = _run(apm_binary_path, proj, "compile", "--target", "agents")
    assert compile_res.returncode == 0, (
        f"compile stdout:\n{compile_res.stdout}\ncompile stderr:\n{compile_res.stderr}"
    )

    agents_files = sorted(proj.rglob("AGENTS.md"))
    assert not agents_files, (
        "AGENTS.md must be suppressed entirely when install already populated "
        f".github/instructions/. Found: {agents_files}"
    )
    assert "AGENTS.md not generated" in compile_res.stdout


@pytest.mark.integration
def test_compile_before_install_already_leaves_out_what_install_deploys(
    project_with_instruction, apm_binary_path: Path
):
    """#6981: the team declares ``targets: [copilot]``, so ``apm install`` delivers
    the project's .apm/ instruction to Copilot through .github/instructions/.
    Compile decides that from the sources and the declaration, not from the rule
    files on disk: a compile before any install already leaves it out of
    AGENTS.md, exactly as the compile after install does. (Projects with no
    ``targets:`` keep the on-disk check: install may never deliver there.)
    """
    proj = project_with_instruction

    compile_res = _run(apm_binary_path, proj, "compile", "--target", "agents")
    assert compile_res.returncode == 0, (
        f"compile stdout:\n{compile_res.stdout}\ncompile stderr:\n{compile_res.stderr}"
    )

    assert not (proj / ".github" / "instructions").exists()
    agents_files = sorted(proj.rglob("AGENTS.md"))
    assert not agents_files, (
        "AGENTS.md must already omit what install deploys to .github/instructions/. "
        f"Found: {agents_files}"
    )
    assert "AGENTS.md not generated" in compile_res.stdout


@pytest.mark.integration
def test_install_then_compile_deduplicates_global_copilot_root_and_force_restores_it(
    project_with_global_instruction: Path,
    apm_binary_path: Path,
):
    """Installed no-applyTo rules stay out of the root file unless forced."""
    proj = project_with_global_instruction

    install_res = _run(apm_binary_path, proj, "install", "--target", "copilot")
    assert install_res.returncode == 0, (
        f"install stdout:\n{install_res.stdout}\ninstall stderr:\n{install_res.stderr}"
    )
    installed_rule = proj / ".github" / "instructions" / "global.instructions.md"
    assert installed_rule.exists(), "install must deploy the no-applyTo Copilot instruction"
    assert GLOBAL_INSTRUCTION_SENTINEL in installed_rule.read_text(encoding="utf-8")

    compile_res = _run(apm_binary_path, proj, "compile", "--target", "copilot")
    assert compile_res.returncode == 0, (
        f"compile stdout:\n{compile_res.stdout}\ncompile stderr:\n{compile_res.stderr}"
    )
    root_file = proj / ".github" / "copilot-instructions.md"
    assert not root_file.exists(), (
        "default Copilot compile must not repeat an installed global instruction "
        "in copilot-instructions.md"
    )

    forced_compile = _run(
        apm_binary_path,
        proj,
        "compile",
        "--target",
        "copilot",
        "--force-instructions",
    )
    assert forced_compile.returncode == 0, (
        f"forced compile stdout:\n{forced_compile.stdout}\n"
        f"forced compile stderr:\n{forced_compile.stderr}"
    )
    assert root_file.exists(), "--force-instructions must restore the aggregated root file"
    assert GLOBAL_INSTRUCTION_SENTINEL in root_file.read_text(encoding="utf-8")


@pytest.mark.integration
def test_install_then_compile_partial_dedup_retains_non_deployed_global_instructions(
    project_with_global_instruction: Path, apm_binary_path: Path
):
    """Partial native coverage retains only the uncovered root guidance."""
    proj = project_with_global_instruction
    retained_sentinel = "Keep the uncovered repository guidance."
    (proj / ".apm/instructions/uncovered.instructions.md").write_text(
        f"---\ndescription: Uncovered global guidance\n---\n{retained_sentinel}\n",
        encoding="utf-8",
    )
    installed = _run(apm_binary_path, proj, "install", "--target", "copilot")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    (proj / ".github/instructions/uncovered.instructions.md").unlink()

    compiled = _run(apm_binary_path, proj, "compile", "--target", "copilot")
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    root = proj / ".github/copilot-instructions.md"
    assert root.exists()
    content = root.read_text(encoding="utf-8")
    assert retained_sentinel in content
    assert GLOBAL_INSTRUCTION_SENTINEL not in content


@pytest.mark.integration
@pytest.mark.parametrize("dry_run", [False, True])
def test_compile_cleanup_preserves_root_under_linked_parent(
    project_with_global_instruction: Path, apm_binary_path: Path, dry_run: bool
):
    """The real compile command refuses cleanup outside the project root."""
    proj = project_with_global_instruction
    generated = _run(apm_binary_path, proj, "compile", "--target", "copilot")
    assert generated.returncode == 0, generated.stdout + generated.stderr
    github_dir = proj / ".github"
    external = proj.with_name(proj.name + "-external")
    github_dir.rename(external)
    retained = (external / "copilot-instructions.md").read_bytes()
    try:
        github_dir.symlink_to(external, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")
    instruction = proj / ".apm/instructions/global.instructions.md"
    instruction.write_text(
        instruction.read_text(encoding="utf-8").replace(
            "description:", "applyTo: '**/*.py'\ndescription:", 1
        ),
        encoding="utf-8",
    )
    args = ("--dry-run",) if dry_run else ()
    compiled = _run(apm_binary_path, proj, "compile", "--target", "copilot", *args)
    assert compiled.returncode != 0, compiled.stdout + compiled.stderr
    assert (external / "copilot-instructions.md").read_bytes() == retained
    assert github_dir.is_symlink()


@pytest.mark.integration
@pytest.mark.parametrize("compile_target", ["copilot", "agents"])
def test_compile_after_full_dedup_does_not_warn_about_zero_output(
    tmp_path: Path, apm_binary_path: Path, compile_target: str
) -> None:
    """An explained AGENTS.md skip is not a zero-output misconfiguration (#4209)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = dict(isolated.subprocess_env())
    env.pop("CI", None)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    proj = isolated.work_root / "consumer"
    (proj / ".apm" / "instructions").mkdir(parents=True)
    (proj / "apm.yml").write_text(APM_YML, encoding="utf-8")
    (proj / ".apm" / "instructions" / "style.instructions.md").write_text(
        INSTRUCTION_BODY, encoding="utf-8"
    )

    installed = runner.run(("install",), cwd=proj, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (proj / ".github" / "instructions" / "style.instructions.md").is_file()
    before = LifecycleStateSnapshot.capture(proj, targets=("copilot",))

    compiled = runner.run(("compile", "--target", compile_target), cwd=proj, env=env)
    output = compiled.stdout + compiled.stderr
    assert compiled.returncode == 0, output
    assert output.isascii(), output
    flat = " ".join(output.split())
    assert flat.count("AGENTS.md not generated (1 file) -- .github/instructions/ already") == 1
    assert "produced no output files" not in flat, output
    assert "[!]" not in output, output
    assert not list(proj.rglob("AGENTS.md"))
    assert LifecycleStateSnapshot.capture(proj, targets=("copilot",)) == before
