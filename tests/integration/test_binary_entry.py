"""The CLI the suite resolves (the frozen binary in CI) runs the console script's entry.

PROMISE: P-INV-I2 -- repeating a converged install changes no bytes and prints the
same no-op, whichever engine answers. The binary used to freeze ``apm_cli/cli.py``
and skipped the entry's verified-state record, so binary users never got the
replay (#5838). These cells drive the binary itself: it engages the record, its
fast answers print what its full pipeline prints, and its ``--version`` and
``--help`` read as the CLI path printed them before the entry moved. The bundle
cells (AUD B4, #6069) copy a frozen onedir bundle and change its contents
directory: a replaced bundle misses, a bundle without its build manifest never
records or replays, and a pip install's record never serves the binary.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import apm_cli
from apm_cli.install.verdict_record import FROZEN_MANIFEST
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I2"),
]

_NO_HIT = ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILD_ID", "GITLAB_CI", "BUILDKITE")
_TRACE = "[i] verdict record: "
_SOURCE = str(Path(apm_cli.__file__).resolve().parents[1])
# The binary's former entry, under the program name the binary reports.
_CLI_MAIN = "import sys; sys.argv[0] = 'apm'; from apm_cli.cli import main; main()"
# The pip console script's entry, over the apm_cli this test imports.
_PIP_ENTRY = "import sys; from apm_cli.entrypoint import main; sys.exit(main())"


@pytest.fixture
def world():
    """A fresh tree-10 project and its offline environment."""
    work = Path(tempfile.mkdtemp(prefix="apm-binary-entry-"))
    try:
        tree = build_tree(TREE_RECIPES["tree-10"], work / "tree")
        with serve_offline(tree, work / "world") as served:
            project = work / "project"
            shutil.copytree(tree.project, project)
            env = {k: v for k, v in served.env.items() if k not in _NO_HIT}
            yield project, dict(env, COLUMNS="100"), work
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run(argv: list[str], project: Path, env: dict, fast: str = "verdict"):
    return subprocess.run(
        argv,
        cwd=project,
        env=dict(env, APM_INSTALL_FAST_PATH=fast),
        capture_output=True,
        text=True,
        timeout=600,
    )


def _traces(stderr: str) -> list[str]:
    return [line[len(_TRACE) :] for line in stderr.splitlines() if line.startswith(_TRACE)]


def _normalized(stdout: str) -> str:
    return re.sub(r"\d+\.\d+s", "<t>s", stdout)


def _install_normalized(stdout: str) -> str:
    """A first install's output: timing normalized, its parallel resolve lines sorted."""
    lines = _normalized(stdout).splitlines()
    resolving = sorted(line for line in lines if line.startswith("[>] Resolving "))
    ordered = iter(resolving)
    return "\n".join(next(ordered) if line.startswith("[>] Resolving ") else line for line in lines)


def _cold_cache(env: dict) -> None:
    cache = Path(env["APM_CACHE_DIR"])
    shutil.rmtree(cache)
    cache.mkdir(parents=True)


def _tree_bytes(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in sorted(project.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _copied_bundle(binary: Path, work: Path) -> Path:
    """A copy of the frozen onedir bundle *binary* runs from (skip: not a bundle)."""
    if not (binary.parent / "_internal").is_dir():
        pytest.skip("the resolved CLI is not a frozen onedir bundle")
    bundle = work / "bundle"
    shutil.copytree(binary.parent, bundle, symlinks=True)
    return bundle / binary.name


def test_the_binary_engages_the_record_and_prints_what_its_full_pipeline_prints(
    apm_binary_path, world
) -> None:
    project, env, _work = world
    install = [str(apm_binary_path), "install"]
    first = _run(install, project, env)
    assert first.returncode == 0, first.stdout + first.stderr
    assert "attested" in _traces(first.stderr), first.stderr
    before = _tree_bytes(project)

    attested, replayed = _run(install, project, env), _run(install, project, env)
    full = _run(install, project, env, fast="0")

    assert "attested hit" in _traces(attested.stderr), attested.stderr
    assert "hit" in _traces(replayed.stderr), replayed.stderr
    assert full.returncode == 0 and not _traces(full.stderr), full.stdout + full.stderr
    assert attested.returncode == replayed.returncode == 0
    assert _normalized(attested.stdout) == _normalized(replayed.stdout)
    assert _normalized(replayed.stdout) == _normalized(full.stdout)
    assert _tree_bytes(project) == before


def test_the_binary_version_reads_as_its_cli_path_printed_it(apm_binary_path, world) -> None:
    project, env, _work = world

    entry = _run([str(apm_binary_path), "--version"], project, env)
    cli_path = _run([str(apm_binary_path), "--verbose", "--version"], project, env)

    assert entry.returncode == cli_path.returncode == 0, entry.stderr + cli_path.stderr
    assert "Agent Package Manager (APM) CLI" in entry.stdout
    assert entry.stdout == cli_path.stdout
    assert entry.stderr == cli_path.stderr


def test_the_binary_help_is_the_cli_help(apm_binary_path, world) -> None:
    project, env, _work = world
    source_env = dict(env, PYTHONPATH=os.pathsep.join((_SOURCE, env.get("PYTHONPATH", ""))))

    binary = _run([str(apm_binary_path), "--help"], project, env)
    cli_main = _run([sys.executable, "-c", _CLI_MAIN, "--help"], project, source_env)

    assert binary.returncode == cli_main.returncode == 0, binary.stderr + cli_main.stderr
    assert "Common workflows:" in binary.stdout
    assert binary.stdout == cli_main.stdout


def test_a_replaced_bundle_misses_its_old_records(apm_binary_path, world) -> None:
    project, env, work = world
    binary = _copied_bundle(apm_binary_path, work)
    install = [str(binary), "install"]
    assert "attested" in _traces(_run(install, project, env).stderr)
    assert "attested hit" in _traces(_run(install, project, env).stderr)
    contents = binary.parent / "_internal"
    manifest = json.loads((contents / FROZEN_MANIFEST).read_text(encoding="utf-8"))
    # Another build's contents directory behind the same executable.
    (contents / "LICENSE").write_text("another build\n", encoding="utf-8")
    manifest["sha"] = "another-build"
    (contents / FROZEN_MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")

    swapped, full = _run(install, project, env), _run(install, project, env, fast="0")

    assert swapped.returncode == full.returncode == 0, swapped.stdout + swapped.stderr
    assert "attested hit" not in _traces(swapped.stderr), swapped.stderr
    assert "hit" not in _traces(swapped.stderr), swapped.stderr
    assert _normalized(swapped.stdout) == _normalized(full.stdout)


def test_a_bundle_without_its_manifest_never_records_or_replays(apm_binary_path, world) -> None:
    project, env, work = world
    binary = _copied_bundle(apm_binary_path, work)
    (binary.parent / "_internal" / FROZEN_MANIFEST).unlink()
    install = [str(binary), "install"]
    # The full pipeline's own first install, into a fresh copy from a cold cache.
    fresh = work / "fresh-project"
    shutil.copytree(project, fresh)
    first_full = _run(install, fresh, env, fast="0")
    _cold_cache(env)

    # The first run installs; the repeats are no-ops the full pipeline must prove.
    runs = [_run(install, project, env) for _ in range(3)]
    full = _run(install, project, env, fast="0")

    assert not (binary.parent / "_internal" / FROZEN_MANIFEST).exists()
    for run in runs:
        assert run.returncode == 0, run.stdout + run.stderr
        assert not {"attested", "attested hit", "recorded", "hit"} & set(_traces(run.stderr))
    assert first_full.returncode == 0, first_full.stdout + first_full.stderr
    assert _install_normalized(runs[0].stdout) == _install_normalized(first_full.stdout)
    assert "up to date" in full.stdout, full.stdout
    for repeat in runs[1:]:
        assert _normalized(repeat.stdout) == _normalized(full.stdout)


def test_a_pip_install_record_never_serves_the_binary(apm_binary_path, world) -> None:
    project, env, work = world
    binary = _copied_bundle(apm_binary_path, work)
    source_env = dict(env, PYTHONPATH=os.pathsep.join((_SOURCE, env.get("PYTHONPATH", ""))))
    pip = [sys.executable, "-c", _PIP_ENTRY, "install"]
    assert "attested" in _traces(_run(pip, project, source_env).stderr)
    assert "attested hit" in _traces(_run(pip, project, source_env).stderr)

    served = _run([str(binary), "install"], project, env)

    assert served.returncode == 0, served.stdout + served.stderr
    assert "attested hit" not in _traces(served.stderr), served.stderr
    assert "hit" not in _traces(served.stderr), served.stderr
