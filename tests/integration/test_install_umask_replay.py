"""An unchanged install can reuse files copied with a fixed mode (#7351).

A package deploys skill files copied from the git cache (``0o644``) and rendered
files (``0o666``), each under the umask. ``cache/deploy_store.replayable_file_modes``
owns the modes a deploy record binds. A file a replay restores is written
``0o666 & ~umask`` and never gains an exec bit; a package with an executable file
is recorded with its mode, and a replay never writes an executable file (#7352).
"""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import load_yaml
from tests.fixtures.perf import TREE_RECIPES, build_tree, serve_offline

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-replay.equals_full_run"),
    pytest.mark.skipif(sys.platform != "linux", reason="POSIX deployment modes"),
]


@pytest.mark.parametrize("mask", [0o022, 0o002], ids=["0022", "0002"])
def test_second_install_replays_copied_files(tmp_path: Path, apm_wheel_binary: Path, mask: int):
    tree = build_tree(TREE_RECIPES["tree-10"], tmp_path / "tree")
    project = tree.project

    def snapshot():
        return {
            path.relative_to(project): (path.read_bytes(), path.stat().st_mode)
            for path in project.rglob("*")
            if path.is_file()
        }

    with serve_offline(tree, tmp_path / "world") as world:

        def install():
            # Run the wheel's CLI directly so the outer verdict cache cannot
            # satisfy this check in place of the package replay path.
            result = subprocess.run(
                [str(apm_wheel_binary.with_name("python")), "-m", "apm_cli.cli", "install"],
                cwd=project,
                env={**world.env, "APM_INSTALL_FAST_PATH": "trace"},
                umask=mask,
                capture_output=True,
                text=True,
                timeout=90,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            return result.stderr

        install()
        before = snapshot()
        assert Path("apm.lock.yaml") in before
        trace = install()
        assert snapshot() == before
        assert "install fast path: no-op (desired state already deployed)" in trace, trace


_FAST = "[i] install fast path: "


def _install(apm: Path, project: Path, env: dict[str, str], umask: str) -> str:
    """Run ``apm install`` under *umask*; return the fast-path decision line."""
    result = subprocess.run(
        ["sh", "-c", f'umask {umask}; exec "$0" install', str(apm)],
        cwd=project,
        env={**env, "APM_INSTALL_FAST_PATH": "trace"},
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    decisions = [line for line in result.stderr.splitlines() if line.startswith(_FAST)]
    assert len(decisions) == 1, result.stderr[-3000:]
    return decisions[0].removeprefix(_FAST)


def _deployed(project: Path) -> dict[str, list[str]]:
    lock = load_yaml(project / "apm.lock.yaml")
    return {
        dep["repo_url"]: sorted(dep["deployed_file_hashes"])
        for dep in lock["dependencies"]
        if dep.get("deployed_file_hashes")
    }


def _state(project: Path, paths: list[str]) -> dict[str, tuple[bytes, int]]:
    return {
        rel: ((project / rel).read_bytes(), stat.S_IMODE((project / rel).stat().st_mode))
        for rel in paths
    }


def _records(cache: Path) -> int:
    return sum(1 for _ in (cache / "deploy_v1" / "records").rglob("*.json"))


@pytest.mark.requires_apm_binary
@pytest.mark.parametrize("umask", ["0022", "0002"])
def test_deleted_deployed_files_replay_from_the_store_under_either_umask(
    apm_binary_path: Path, tmp_path: Path, umask: str
) -> None:
    mask = int(umask, 8)
    tree = build_tree(TREE_RECIPES["tree-10"], tmp_path / "fixture")
    with serve_offline(tree, tmp_path / "world") as world:
        project = tmp_path / "project"
        shutil.copytree(tree.project, project)

        assert _install(apm_binary_path, project, world.env, umask).startswith("full run")
        deployed = _deployed(project)
        paths = sorted(rel for rels in deployed.values() for rel in rels)
        full = _state(project, paths)
        # Copied skills and rendered files: both modes APM writes, no exec bit.
        assert {mode for _data, mode in full.values()} <= {0o644 & ~mask, 0o666 & ~mask}
        assert _records(world.cache_dir) == len(deployed)

        for rel in paths:
            (project / rel).unlink()
        decision = _install(apm_binary_path, project, world.env, umask)

        assert decision == f"applied a verified diff ({len(paths)} files)"
        restored = _state(project, paths)
        assert {rel: data for rel, (data, _m) in restored.items()} == {
            rel: data for rel, (data, _m) in full.items()
        }
        for rel, (_data, mode) in restored.items():
            assert mode == 0o666 & ~mask, (rel, oct(mode))
            assert not mode & 0o111, rel

        assert _install(apm_binary_path, project, world.env, umask).startswith("no-op")
        assert _state(project, paths) == restored


@pytest.mark.requires_apm_binary
def test_a_package_with_an_executable_file_stays_on_the_full_run(
    apm_binary_path: Path, tmp_path: Path
) -> None:
    """An executable skill script is recorded with its mode (#7352), so its package has
    a record; a replay never writes an executable file, so deleting the package's
    files takes the full run, which restores the script executable."""
    tree = build_tree(TREE_RECIPES["tree-10"], tmp_path / "fixture")
    name = tree.roots[0]
    script = tree.packages[name] / "skills" / f"{name}-skill-0" / "scripts" / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\necho ok\n", encoding="ascii")
    script.chmod(0o755)
    with serve_offline(tree, tmp_path / "world") as world:
        project = tmp_path / "project"
        shutil.copytree(tree.project, project)

        _install(apm_binary_path, project, world.env, "0002")
        deployed = _deployed(project)
        executable = [
            rel for rels in deployed.values() for rel in rels if rel.endswith("/scripts/run.sh")
        ]
        assert len(executable) == 1, deployed
        assert stat.S_IMODE((project / executable[0]).stat().st_mode) & 0o111, (
            "the script stays executable"
        )
        assert _records(world.cache_dir) == len(deployed)

        owner = next(rels for rels in deployed.values() if executable[0] in rels)
        for rel in owner:
            (project / rel).unlink()
        decision = _install(apm_binary_path, project, world.env, "0002")

        assert decision == "full run (missing executable file)", decision
        assert stat.S_IMODE((project / executable[0]).stat().st_mode) & 0o111, (
            "the script stays executable"
        )
