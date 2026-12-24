"""Deterministic performance counters for one ``apm`` command: counts, never time.

A lifecycle test (or the bench) runs a command with :func:`counted_env`, then
reads :func:`read_spawn_log`. The audit hook in
``tests/benchmarks/spawn_counter/sitecustomize.py`` records, summed over
every Python process of the command:

- ``spawns``: processes by executable (``git.exe`` counts as ``git``);
- ``git_verbs``: git spawns by subcommand (``-c``/``-C``/``--git-dir`` values skipped);
- ``modules``: the most modules one process imported;
- ``fs`` (with ``fs=True``): ``files_written``, ``open_reads``,
  ``lockfile_reads``, ``realpath_calls``, ``stat_calls``, ``lstat_calls``,
  ``scandir_calls``, ``hash_objects``, ``hashed_bytes``. Opens made by
  the import system (module sources, ``__pycache__`` bytecode) are not counted.

HTTP requests, round trips and connects come from the offline world
(``tests.fixtures.perf.serve_offline``) the command talks to.

The ``fs`` wrappers cost CPU: never compare timings taken with them.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from tests.utils.apm_launcher import ENTRY_GUARD_DIR, guarded_env

SPAWN_COUNTER_DIR = Path(__file__).resolve().parents[2] / "benchmarks" / "spawn_counter"
_TABLES = ("spawns", "git_verbs", "fs", "calls", "fallbacks", "fills", "self")

# Rule (e), the harness env: a count row's child reads no host-dependent string. The
# install verdict key hashes the env the run reads (as it must), so an inherited PATH,
# PWD, VIRTUAL_ENV or checkout PYTHONPATH made hashed_bytes follow the host.
_HOST_ONLY = ("PWD", "OLDPWD", "VIRTUAL_ENV")
_SYSTEM_PATH = ("/usr/bin", "/bin") if os.name == "posix" else ()


def pinned_env(env: dict[str, str], root: Path) -> dict[str, str]:
    """*env* with no host-only variable, ``PATH`` and ``PYTHONPATH`` pinned under *root*.

    Both keep only the world's own folders under *root* (its git shims, its network
    guard); ``PATH`` then gets a ``git`` link. *root* has the same length on every
    host (the perf tmp root), so both do too.
    """
    pinned = {name: value for name, value in env.items() if name not in _HOST_ONLY}
    for name in ("PATH", "PYTHONPATH"):
        kept = [part for part in env.get(name, "").split(os.pathsep) if _under(part, root)]
        pinned[name] = os.pathsep.join(kept)
    if not pinned["PYTHONPATH"]:
        del pinned["PYTHONPATH"]
    tools = root / ".pinned" / "bin"
    tools.mkdir(parents=True, exist_ok=True)
    entries = [*filter(None, pinned["PATH"].split(os.pathsep)), str(tools)]
    git = shutil.which("git", path=env.get("PATH"))
    if git is not None:
        link = tools / Path(git).name
        try:
            if not link.exists():
                link.symlink_to(git)
        except OSError:  # no symlink privilege (Windows): git's own folder instead
            entries.append(str(Path(git).parent))
    pinned["PATH"] = os.pathsep.join([*entries, *_SYSTEM_PATH])
    return pinned


def spawn_counter_module():
    """The counter's ``sitecustomize``, loaded by path: no hook, no chained file."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "apm_perf_spawn_counter", SPAWN_COUNTER_DIR / "sitecustomize.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _under(entry: str, root: Path) -> bool:
    return bool(entry) and Path(entry).is_relative_to(root)


def _pinned_hooks(root: Path) -> dict[str, str]:
    """The harness ``sitecustomize`` folders, copied under *root*: their checkout path
    (any length) never reaches ``PYTHONPATH``."""
    hooks = {}
    for name, folder in (("guard", ENTRY_GUARD_DIR), ("counter", SPAWN_COUNTER_DIR)):
        copy = root / ".pinned" / name
        copy.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(folder) / "sitecustomize.py", copy / "sitecustomize.py")
        hooks[str(folder)] = str(copy)
    return hooks


def counted_env(
    env: dict[str, str],
    log: Path,
    *,
    fs: bool = True,
    calls: bool = False,
    journal: bool = False,
    phases: bool = False,
    pin: Path | None = None,
) -> dict[str, str]:
    """*env* with the counters on, appending one JSON line per process to *log*.

    With *pin*, the child gets :func:`pinned_env` and hook folders copied under *pin*.
    """
    counted = pinned_env(env, pin) if pin is not None else dict(env)
    counted["APM_PERF_SPAWN_LOG"] = str(log)
    path = counted.get("PYTHONPATH")
    counted["PYTHONPATH"] = (
        str(SPAWN_COUNTER_DIR) if not path else os.pathsep.join((str(SPAWN_COUNTER_DIR), path))
    )
    if fs:
        counted["APM_PERF_COUNT_FS"] = "1"
    if calls:
        counted["APM_PERF_COUNT_CALLS"] = "1"
    if journal:  # opt-in: only the journal journeys budget it (#6383)
        counted["APM_PERF_COUNT_JOURNAL"] = "1"
    if phases:  # opt-in: fs counts per install phase, for the #5838 floor table
        counted["APM_PERF_COUNT_PHASES"] = "1"
    guarded = guarded_env(counted)
    if pin is not None:
        hooks = _pinned_hooks(pin)
        parts = guarded["PYTHONPATH"].split(os.pathsep)
        guarded["PYTHONPATH"] = os.pathsep.join(hooks.get(part, part) for part in parts)
    return guarded


def read_spawn_log(path: Path | None) -> dict:
    """The counters summed over every process that wrote *path*; the log is removed."""
    counters: dict = {table: {} for table in _TABLES} | {"modules": 0, "written": []}
    counters["phases"] = {}
    if path is None or not path.is_file():
        return counters
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        counters["modules"] = max(counters["modules"], record["modules"])
        counters["written"].extend(record.get("written", ()))
        for phase, counts in record.get("phases", {}).items():
            summed = counters["phases"].setdefault(phase, {})
            for name, count in counts.items():
                summed[name] = summed.get(name, 0) + count
        for table in _TABLES:
            for name, count in record.get(table, {}).items():
                counters[table][name] = counters[table].get(name, 0) + count
    path.unlink()
    for table in _TABLES:
        counters[table] = dict(sorted(counters[table].items()))
    return counters


def run_counted(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log: Path,
    fs: bool = True,
    calls: bool = False,
    journal: bool = False,
    phases: bool = False,
    pin: bool = False,
) -> tuple[subprocess.CompletedProcess, dict]:
    """Run *argv* with the counters on; return the result and its counters.

    *pin* runs the child in :func:`pinned_env` under *log*'s folder (a count row's root).
    """
    log.unlink(missing_ok=True)
    result = subprocess.run(
        argv,
        # Keep count budgets independent of the runner's group-write policy.
        umask=0o022 if os.name == "posix" else -1,
        cwd=cwd,
        env=counted_env(
            env,
            log,
            fs=fs,
            calls=calls,
            journal=journal,
            phases=phases,
            pin=log.parent if pin else None,
        ),
        capture_output=True,
        text=True,
        check=False,
    )
    return result, read_spawn_log(log)
