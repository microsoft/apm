"""A re-pass writes its verdict record on a Python whose tempfile binds rmtree (#7193).

Debian and Ubuntu ship a python3.12 whose ``tempfile`` binds
``_rmtree = shutil.rmtree`` at import and cleans every ``TemporaryDirectory``
through that reference. The read set wraps ``shutil.rmtree`` only when a run
starts, so on that build a cleanup inside the run looked like an fd-relative
listing and removal, and the converged re-pass never wrote its record. The build
is simulated here on any interpreter: a ``sitecustomize`` binds the reference
before APM starts.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.plugins import build_plugin_world
from tests.utils.apm_launcher import guarded_env, startup_env

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-PERF-count-budgets"),
    pytest.mark.skipif(os.name != "posix", reason="the local re-pass record is POSIX only"),
]

# What Debian's python3.12 tempfile does, applied before APM imports anything.
_BOUND_TEMPFILE = """
import shutil as _shutil
import tempfile as _tempfile
_tempfile._rmtree = _shutil.rmtree
def _bound_cleanup(cls, name, ignore_errors=False, repeated=False):
    _tempfile._rmtree(name, ignore_errors=ignore_errors)
_tempfile.TemporaryDirectory._rmtree = classmethod(_bound_cleanup)
"""
_RECORD = re.compile(r"verdict record: (recorded \(\d+ paths|no record .*)")


def _repass_record(root: Path, apm: tuple[str, ...], preamble: str | None) -> re.Match:
    """Install 9 plugins, add 14, then pass all 23 again; the re-pass's record line."""
    with serve_offline((), root / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        install = [*apm, "install", "-g", "--target", "opencode"]
        for paths in (plugins.pre, plugins.new):
            done = subprocess.run(
                [*install, *map(str, paths)],
                cwd=isolated.home,
                env=guarded_env(env),
                capture_output=True,
                text=True,
            )
            assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-3000:]
        traced = {**env, "APM_INSTALL_FAST_PATH": "verdict"}
        repass = subprocess.run(
            [*install, *map(str, (*plugins.pre, *plugins.new))],
            cwd=isolated.home,
            env=(
                guarded_env(traced)
                if preamble is None
                else startup_env(traced, preamble, root / "bound")
            ),
            capture_output=True,
            text=True,
        )
        assert repass.returncode == 0, repass.stdout[-3000:] + repass.stderr[-3000:]
        found = _RECORD.search(repass.stderr)
        assert found is not None, repass.stderr[-3000:]
        return found


def test_a_re_pass_records_its_verdict_when_tempfile_binds_rmtree(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    bound = _repass_record(tmp_path / "bound", apm_engine_command, _BOUND_TEMPFILE)
    upstream = _repass_record(tmp_path / "upstream", apm_engine_command, None)

    assert bound.group(1).startswith("recorded"), bound.group(0)
    # Control: upstream tempfile records as before. Path counts are not compared:
    # deploy-cache record shards are named by hashes of each world's own temp
    # paths, so two worlds key one or two directories more or fewer.
    assert upstream.group(1).startswith("recorded"), upstream.group(0)
