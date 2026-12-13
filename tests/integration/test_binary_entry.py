"""The CLI the suite resolves (the frozen binary in CI) runs the console script's entry.

PROMISE: P-INV-I2 -- repeating a converged install changes no bytes and prints the
same no-op, whichever engine answers. The binary used to freeze ``apm_cli/cli.py``
and skipped the entry's verified-state record, so binary users never got the
replay (#5838). These cells drive the binary itself: it engages the record, its
fast answers print what its full pipeline prints, and its ``--version`` and
``--help`` read as the CLI path printed them before the entry moved.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import apm_cli
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2"),
]

_NO_HIT = ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILD_ID", "GITLAB_CI", "BUILDKITE")
_TRACE = "[i] verdict record: "
# The binary's former entry, under the program name the binary reports.
_CLI_MAIN = "import sys; sys.argv[0] = 'apm'; from apm_cli.cli import main; main()"


@pytest.fixture
def world(apm_binary_path):
    """``run(*args, fast=...)`` of the binary in a fresh tree-10 project."""
    work = Path(tempfile.mkdtemp(prefix="apm-binary-entry-"))
    try:
        tree = build_tree(TREE_RECIPES["tree-10"], work / "tree")
        with serve_offline(tree, work / "world") as served:
            project = work / "project"
            shutil.copytree(tree.project, project)
            env = {k: v for k, v in served.env.items() if k not in _NO_HIT}

            def run(*args: str, fast: str = "verdict") -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [str(apm_binary_path), *args],
                    cwd=project,
                    env=dict(env, APM_INSTALL_FAST_PATH=fast, COLUMNS="100"),
                    capture_output=True,
                    text=True,
                    timeout=600,
                )

            yield run, project, env
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _traces(stderr: str) -> list[str]:
    return [line[len(_TRACE) :] for line in stderr.splitlines() if line.startswith(_TRACE)]


def _normalized(stdout: str) -> str:
    return re.sub(r"\d+\.\d+s", "<t>s", stdout)


def _tree_bytes(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def test_the_binary_engages_the_record_and_prints_what_its_full_pipeline_prints(world) -> None:
    run, project, _env = world
    first = run("install")
    assert first.returncode == 0, first.stdout + first.stderr
    assert "attested" in _traces(first.stderr), first.stderr
    before = _tree_bytes(project)

    attested, replayed, full = run("install"), run("install"), run("install", fast="0")

    assert "attested hit" in _traces(attested.stderr), attested.stderr
    assert "hit" in _traces(replayed.stderr), replayed.stderr
    assert full.returncode == 0 and not _traces(full.stderr), full.stdout + full.stderr
    assert attested.returncode == replayed.returncode == 0
    assert _normalized(attested.stdout) == _normalized(replayed.stdout)
    assert _normalized(replayed.stdout) == _normalized(full.stdout)
    assert _tree_bytes(project) == before


def test_the_binary_version_reads_as_its_cli_path_printed_it(world) -> None:
    run, _project, _env = world

    entry, cli_path = run("--version"), run("--verbose", "--version")

    assert entry.returncode == cli_path.returncode == 0, entry.stderr + cli_path.stderr
    assert "Agent Package Manager (APM) CLI" in entry.stdout
    assert entry.stdout == cli_path.stdout
    assert entry.stderr == cli_path.stderr


def test_the_binary_help_is_the_cli_help(world) -> None:
    run, project, env = world
    source = str(Path(apm_cli.__file__).resolve().parents[1])

    binary = run("--help")
    cli_main = subprocess.run(
        [sys.executable, "-c", _CLI_MAIN, "--help"],
        cwd=project,
        env=dict(
            env, COLUMNS="100", PYTHONPATH=os.pathsep.join((source, env.get("PYTHONPATH", "")))
        ),
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert binary.returncode == cli_main.returncode == 0, binary.stderr + cli_main.stderr
    assert "Common workflows:" in binary.stdout
    assert binary.stdout == cli_main.stdout
