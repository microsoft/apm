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

import json
import os
import re
import subprocess
from collections import Counter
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
_RECORDED = "[i] verdict record: recorded ("
# Only these named families carry names APM derives from each world's own temp
# paths or picks at random; each is normalized to a fixed name and still counted.
_WORLD_NAMES = (
    (
        re.compile(r"(/env/cache/deploy_v1/records/)[0-9a-f]{2}/[0-9a-f]{64}\.json$"),
        r"\1<shard>/<record>.json",
    ),
    (
        re.compile(r"(/\.apm/deployment-receipts/(?:mcp/|released/)?)[0-9a-f]{64}(?=\.json)"),
        r"\1<project>",
    ),
    (re.compile(r"(/env/cache/normalized-images/)[0-9a-f]{64}\.build$"), r"\1<image>.build"),
    (re.compile(r"(/\.apm/install-snapshots/manifest-)[0-9a-f]{32}\.json$"), r"\1<id>.json"),
    (re.compile(r"(/\.apm/install-snapshots/settled-)[0-9a-f]{16}$"), r"\1<id>"),
    (re.compile(r"(/apm_modules/\.apm-resolution-staging/)[0-9a-f]{12}$"), r"\1<run>"),
    (re.compile(r"(/env/tmp/apm-synth-)[a-z0-9_]{8}(?=/|$)"), r"\1<tmp>"),
)
# A deploy record's two-hex shard directory: how many there are depends on which
# record names collide in a shard, so these rows are left out (their files count).
_SHARD_DIR = re.compile(r"/env/cache/deploy_v1/records/[0-9a-f]{2}$")


def _recorded_paths(config_root: Path, leg: Path) -> Counter[str]:
    """The paths the re-pass record keys, as a multiset relative to the leg, the
    world-derived names normalized (see _WORLD_NAMES)."""
    (record,) = config_root.glob("verdicts/repass-*.rec")
    body = json.loads(record.read_bytes().partition(b"\n")[2])
    keyed: Counter[str] = Counter()
    for path in body["reads"]["paths"]:
        relative = path.replace(str(leg), "<leg>", 1)
        if _SHARD_DIR.search(relative):
            continue
        for pattern, name in _WORLD_NAMES:
            relative = pattern.sub(name, relative)
        keyed[relative] += 1
    return keyed


def _repass(
    root: Path, apm: tuple[str, ...], preamble: str | None
) -> tuple[subprocess.CompletedProcess[str], Counter[str]]:
    """Install 9 plugins, add 14, then pass all 23 again; the re-pass and the paths its
    record keys."""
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
        recorded = (
            _recorded_paths(isolated.config_root, root) if _RECORDED in repass.stderr else Counter()
        )
        return repass, recorded


def test_a_re_pass_records_its_verdict_when_tempfile_binds_rmtree(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    bound, bound_paths = _repass(tmp_path / "bound", apm_engine_command, _BOUND_TEMPFILE)
    upstream, upstream_paths = _repass(tmp_path / "upstream", apm_engine_command, None)

    assert _RECORDED in bound.stderr, bound.stderr[-3000:]
    # Control: upstream tempfile records as before, keying exactly the same paths
    # (names derived from the world's temp paths normalized, see _WORLD_NAMES).
    assert _RECORDED in upstream.stderr, upstream.stderr[-3000:]
    assert bound_paths == upstream_paths
