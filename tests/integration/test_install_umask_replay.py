"""An unchanged install can reuse files copied with a fixed mode (#7351)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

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
