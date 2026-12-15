"""The one way test and benchmark harnesses start APM: the shipped ``apm`` command (#6295).

Users run the installed console script (``apm = apm_cli.entrypoint:main``) or a
packaged binary. The entrypoint replays and records install verdicts before the
CLI runs; ``python -m apm_cli.cli`` skips both, so a harness started that way
measures a path no user takes. :func:`apm_command` resolves, in order, and
fails closed at the first source that is named but unusable:

1. an explicit venv (``venv=`` or ``APM_TEST_VENV``): its ``apm`` console
   script, checked with that venv's own interpreter, e.g. a clean venv holding
   a wheel installed from PyPI;
2. ``APM_BINARY_PATH`` (a packaged binary), unless the caller needs a Python
   child (``instrumented=True``: counters and fault injection load through
   ``sitecustomize``, which a frozen binary never imports);
3. the ``apm`` console script of the running interpreter's environment
   (``bin/apm`` on Linux and macOS, ``Scripts\\apm.exe`` on Windows).

There is no other fallback: never ``python -m apm_cli.cli``, never ``PATH``.

:func:`guarded_env` turns on the in-child entry guard for Python children: a
child that runs the CLI without entering ``apm_cli.entrypoint.main`` exits
:data:`ENTRY_GUARD_EXIT`, and every child appends an entry receipt to the
given log, which :func:`assert_entered` requires to be non-empty.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig
from collections.abc import Mapping, Sequence
from importlib.metadata import entry_points
from pathlib import Path

SHIPPED_ENTRY = "apm_cli.entrypoint:main"
VENV_ENV = "APM_TEST_VENV"
ENTRY_GUARD_ENV = "APM_TEST_ENTRY_GUARD"
ENTRY_LOG_ENV = "APM_TEST_ENTRY_LOG"
ENTRY_GUARD_EXIT = 86
ENTRY_GUARD_DIR = Path(__file__).resolve().parent / "entry_guard"
_SCRIPT = "apm.exe" if os.name == "nt" else "apm"
_BIN = "Scripts" if os.name == "nt" else "bin"
_ENTRY_PROBE = (
    "from importlib.metadata import entry_points; "
    "print('\\n'.join(e.value for e in entry_points(group='console_scripts', name='apm')))"
)


class LauncherError(RuntimeError):
    """The shipped ``apm`` command that was asked for cannot be started."""


def _require_shipped_entry(entries: list[str], where: str) -> None:
    if SHIPPED_ENTRY not in entries:
        raise LauncherError(
            f"the apm console script in {where} points to {entries or 'nothing'}, "
            f"not {SHIPPED_ENTRY}. Reinstall APM there."
        )


def venv_console_script(venv: Path) -> Path:
    """The ``apm`` console script of *venv*, checked with that venv's interpreter."""
    script = venv / _BIN / _SCRIPT
    python = venv / _BIN / ("python.exe" if os.name == "nt" else "python")
    if not all(path.is_file() and os.access(path, os.X_OK) for path in (script, python)):
        raise LauncherError(
            f"{venv} has no apm console script ({script}) or interpreter ({python}). "
            "Install APM into that venv, or name another one."
        )
    probe = subprocess.run(
        [str(python), "-c", _ENTRY_PROBE], capture_output=True, text=True, check=False, timeout=60
    )
    if probe.returncode != 0:
        raise LauncherError(f"{python} could not read its entry points: {probe.stderr.strip()}")
    _require_shipped_entry(probe.stdout.split(), str(venv))
    return script


def console_script() -> Path:
    """The ``apm`` console script of this interpreter's environment, verified."""
    script = Path(sysconfig.get_path("scripts")) / _SCRIPT
    if not script.is_file() or not os.access(script, os.X_OK):
        raise LauncherError(
            f"no apm console script at {script}. Run 'uv sync' so the project is "
            f"installed, set APM_BINARY_PATH to a packaged apm, or {VENV_ENV} to a venv."
        )
    entries = [entry.value for entry in entry_points(group="console_scripts", name="apm")]
    _require_shipped_entry(entries, sys.prefix)
    return script


def _binary_from_env(env: Mapping[str, str]) -> Path | None:
    value = env.get("APM_BINARY_PATH")
    if value is None:
        return None
    candidate = Path(value)
    if not value or not candidate.is_file() or not os.access(candidate, os.X_OK):
        raise LauncherError(
            f"APM_BINARY_PATH={value!r} is not an executable file. "
            "Point it at the packaged apm, or unset it to use this environment's apm."
        )
    return candidate.resolve()


def explicit_console_script(path: str) -> Path:
    """Verify a named Python launcher without substituting another build."""
    script = Path(path).absolute()
    venv = script.parent.parent
    if script != venv / _BIN / _SCRIPT:
        raise LauncherError(f"{path!r} is not a venv's apm console script")
    return venv_console_script(venv)


def apm_command(
    *,
    instrumented: bool = False,
    venv: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """The argv prefix that starts the shipped ``apm`` command (see the module doc)."""
    source = os.environ if env is None else env
    chosen_venv = venv if venv is not None else source.get(VENV_ENV)
    if chosen_venv is not None:
        if not str(chosen_venv):
            raise LauncherError(f"{VENV_ENV} is set but empty. Name a venv or unset it.")
        # Absolute, so a caller running in another cwd starts the same apm (#6346).
        return (str(venv_console_script(Path(chosen_venv).absolute())),)
    if not instrumented:
        binary = _binary_from_env(source)
        if binary is not None:
            return (str(binary),)
    return (str(console_script()),)


def is_engine_command(command: Sequence[str]) -> bool:
    """Recognize a copied engine tuple without probing a venv again on every spawn."""
    venv = os.environ.get(VENV_ENV)
    scripts = Path(venv).absolute() / _BIN if venv else Path(sysconfig.get_path("scripts"))
    return len(command) == 1 and Path(command[0]) == scripts / _SCRIPT


def guarded_env(env: Mapping[str, str], *, entry_log: Path | None = None) -> dict[str, str]:
    """*env* with the in-child entry guard on, ahead of any other ``sitecustomize``.

    With *entry_log*, every Python child appends one JSON line saying whether it
    entered ``apm_cli.entrypoint.main``; :func:`assert_entered` reads it.
    """
    guarded = dict(env)
    guarded[ENTRY_GUARD_ENV] = "1"
    if entry_log is not None:
        guarded[ENTRY_LOG_ENV] = str(entry_log)
    guard = str(ENTRY_GUARD_DIR)
    existing = guarded.get("PYTHONPATH", "")
    paths = existing.split(os.pathsep) if existing else []
    guarded["PYTHONPATH"] = os.pathsep.join([guard, *(path for path in paths if path != guard)])
    return guarded


_FAULT_RECORD_POLICY = """

# A preloaded child is not the build its identity names: it neither replays nor
# writes a verified-state record, so no later run trusts a proof it made.
import apm_cli.install.verdict_record as _apm_test_records

_apm_test_records._hits_allowed = lambda: False
"""

_PRELOAD_CHAIN = """

def _apm_test_chain():
    import importlib.machinery, importlib.util, os, sys
    seen = sys.__dict__.setdefault("_apm_test_sitecustomize_dirs", set())
    seen.add(os.path.dirname(os.path.realpath(__file__)))
    rest = [entry for entry in sys.path if os.path.realpath(entry or os.curdir) not in seen]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is not None and spec.loader is not None:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))


_apm_test_chain()
"""


def preloaded_env(env: Mapping[str, str], preamble: str, directory: Path) -> dict[str, str]:
    """*env* whose Python children run *preamble* before APM starts.

    Fault injection and probes ride on a ``sitecustomize`` written to
    *directory*, so the child still starts through the shipped ``apm`` command
    (pair it with ``apm_command(instrumented=True)``; a frozen binary never
    loads it). The preamble may patch modules, add audit hooks and register
    ``atexit`` reports; it then loads the next ``sitecustomize`` on the path.
    The child neither replays nor writes verdict and local re-pass records:
    they key on the build, and a patched engine is not the build they name.
    """
    return startup_env(env, preamble + _FAULT_RECORD_POLICY, directory)


def startup_env(
    env: Mapping[str, str], preamble: str, directory: Path, *, after_chain: bool = False
) -> dict[str, str]:
    """Chain a probe behind the guard. Run command-bearing probes after isolation."""
    directory.mkdir(parents=True, exist_ok=True)
    source = _PRELOAD_CHAIN + preamble if after_chain else preamble + _PRELOAD_CHAIN
    (directory / "sitecustomize.py").write_text(source, encoding="utf-8")
    loaded = dict(env)
    existing = loaded.get("PYTHONPATH")
    loaded["PYTHONPATH"] = os.pathsep.join([str(directory), *([existing] if existing else [])])
    return guarded_env(loaded)


def historical_env(
    env: Mapping[str, str], directory: Path, source: Path, version: str
) -> dict[str, str]:
    """Pin the producer's source, banner and lockfile stamp, even before verdicts existed."""
    source = source.resolve(strict=True)
    if not (source / "apm_cli" / "entrypoint.py").is_file():
        raise LauncherError(f"no APM entrypoint in historical source {source}")
    stamp = f"""
import importlib.metadata as md
import sys
sys.path.insert(0, {str(source)!r})
real_version = md.version
md.version = lambda name: {version!r} if name == "apm-cli" else real_version(name)
import apm_cli.version as v
v.__BUILD_VERSION__ = {version!r}
"""
    return startup_env(env, stamp, directory)


def assert_entered(entry_log: Path) -> int:
    """Require *entry_log* to hold at least one receipt, every one through the entrypoint.

    Returns the number of receipts. An empty or missing log means the child never
    loaded the guard (a frozen binary, or a launch that dropped ``PYTHONPATH``),
    so instrumented numbers from it would be measuring something else.
    """
    lines = entry_log.read_text(encoding="utf-8").splitlines() if entry_log.is_file() else []
    receipts = [json.loads(line) for line in lines if line.strip()]
    if not receipts:
        raise AssertionError(
            f"no entry receipt in {entry_log}: the child did not load the entry guard"
        )
    bypassed = [receipt for receipt in receipts if not receipt.get("entered")]
    if bypassed:
        raise AssertionError(f"APM ran without apm_cli.entrypoint.main: {bypassed}")
    return len(receipts)
