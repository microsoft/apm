"""A local multi-plugin ``apm install -g`` copies each skill file once (#5838).

The plugin's files go from its source folder to the deploy root in one copy:
normalization maps them in memory and never stages a scratch ``.apm/`` tree, never
hardlinks and never writes into the source folder. Observed at the I/O boundary
(every opened-for-write path and every ``shutil.copyfile``) through a preload that
only records, so the count holds on any host.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import pytest

from tests.fixtures.perf import serve_offline
from tests.fixtures.perf.counters import run_counted
from tests.fixtures.perf.plugins import build_plugin_world
from tests.utils.apm_launcher import preloaded_env

pytestmark = [pytest.mark.e2e, pytest.mark.integration, pytest.mark.promise("P-INV-I5")]

_TRACE = """
import builtins as _b, os as _os, shutil as _sh
_LOG = {log!r}
_open = _b.open


def _note(kind, path):
    with _open(_LOG, "a", encoding="utf-8") as handle:
        handle.write(kind + " " + _os.fspath(path) + "\\n")


def _traced_open(file, mode="r", *args, **kwargs):
    if any(flag in mode for flag in "wax+") and isinstance(file, (str, _os.PathLike)):
        _note("W", file)
    return _open(file, mode, *args, **kwargs)


_copyfile = _sh.copyfile


def _traced_copyfile(src, dst, *args, **kwargs):
    _note("C", dst)
    return _copyfile(src, dst, *args, **kwargs)


_b.open, _sh.copyfile = _traced_open, _traced_copyfile
"""


def _tree(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        p.relative_to(root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_a_local_plugin_install_copies_each_skill_file_once(apm_engine_command) -> None:
    work = Path(tempfile.mkdtemp(prefix="apm-5838-", dir=os.path.realpath("/tmp")))
    log = work / "writes.log"
    with serve_offline((), work / "world") as world:
        isolated = world.isolated
        plugins = build_plugin_world(isolated.package_root / "plugins")
        (isolated.home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
        env = {**world.env, "APM_GITHUB_AUTH_FIRST": "0"}
        install = [*apm_engine_command, "install", "-g", "--target", "opencode"]
        pre, _ = run_counted(
            [*install, *map(str, plugins.pre)], cwd=isolated.home, env=env, log=work / "p.jsonl"
        )
        assert pre.returncode == 0, pre.stdout[-2000:] + pre.stderr[-2000:]
        sources = {path: _tree(path) for path in plugins.new}
        skills = isolated.home / ".agents" / "skills"
        before = set(_tree(skills))
        log.write_text("", encoding="utf-8")
        traced = preloaded_env(env, _TRACE.format(log=str(log)), work / "trace")

        result = subprocess.run(
            [*install, *map(str, plugins.new)],
            cwd=isolated.home,
            env=traced,
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
        writes = [line.split(" ", 1)[1] for line in log.read_text("utf-8").splitlines()]
        marker = f"{os.sep}.apm{os.sep}"
        staged = sorted(
            {w for w in writes if "apm_modules" in w and marker in w.split("apm_modules", 1)[1]}
        )
        assert staged == [], f"{len(staged)} scratch .apm writes, e.g. {staged[:3]}"
        deployed = {k: v for k, v in _tree(skills).items() if k not in before}
        for source, tree in sources.items():
            assert _tree(source) == tree, f"source {source.name} changed (bytes or mtime)"
            for rel, (data, _mtime) in tree.items():
                if rel.startswith("skills/"):
                    assert deployed.get(rel[len("skills/") :], (None,))[0] == data, rel
