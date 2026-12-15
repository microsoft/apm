"""In-child entry guard for test harness launches (#6295).

Loaded through ``PYTHONPATH`` by ``tests.utils.apm_launcher.guarded_env`` and
active only when ``APM_TEST_ENTRY_GUARD=1``. It wraps
``apm_cli.entrypoint.main`` as that module loads. At exit, a process that ran
the CLI without entering it (``python -m apm_cli.cli``, ``from apm_cli.cli
import main``) prints one line naming how it was entered and exits 86.

With ``APM_TEST_ENTRY_LOG`` set, every process that entered the entrypoint
or ran the CLI appends one JSON receipt line (``entered``, ``invocations``, ``pid``, ``via``, ``package``).

Only one ``sitecustomize`` loads per interpreter, so this one then loads the
next ``sitecustomize`` on ``sys.path`` (the perf counters, fault injectors).
"""

import atexit
import contextlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import os
import sys

_EXIT = 86
_INSTALLED = "_apm_entry_guard_installed"
_ENTRY_MODULE = "apm_cli.entrypoint"
_HERE = os.path.dirname(os.path.realpath(__file__))
_entered = []


def _wrap_main(module) -> None:
    inner = module.main

    def main(*args, **kwargs):
        _entered.append(True)
        return inner(*args, **kwargs)

    main.__wrapped__ = inner
    module.main = main


class _WrappingLoader(importlib.abc.Loader):
    def __init__(self, loader):
        self._loader = loader

    def create_module(self, spec):
        return self._loader.create_module(spec)

    def exec_module(self, module):
        self._loader.exec_module(module)
        _wrap_main(module)


class _EntryFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != _ENTRY_MODULE:
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        if spec is None or spec.loader is None:
            return None
        spec.loader = _WrappingLoader(spec.loader)
        return spec


def _ran_the_cli() -> bool:
    """The root CLI, or a command module dispatched directly (``auth.main([...])``)."""
    main_spec = getattr(sys.modules.get("__main__"), "__spec__", None)
    if "apm_cli.cli" in sys.modules or getattr(main_spec, "name", None) == "apm_cli.cli":
        return True
    return any(name.startswith("apm_cli.commands.") for name in list(sys.modules))


def _receipt(entered: bool) -> None:
    log = os.environ.get("APM_TEST_ENTRY_LOG")
    if not log:
        return
    main_module = sys.modules.get("__main__")
    how = getattr(getattr(main_module, "__spec__", None), "name", None) or getattr(
        main_module, "__file__", None
    )
    package = getattr(sys.modules.get("apm_cli"), "__file__", None)
    row = {
        "entered": entered,
        "invocations": len(_entered),
        "pid": os.getpid(),
        "via": how,
        "package": package,
    }
    try:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
    except OSError as exc:
        # Python ignores an atexit failure: without this a bypass would exit 0 unchecked.
        sys.stderr.write(f"APM_ENTRY_GUARD: cannot write the entry receipt {log}: {exc}\n")
        sys.stderr.flush()
        os._exit(_EXIT)


def _check_entry() -> None:
    ran = _ran_the_cli()
    if _entered or ran:
        _receipt(bool(_entered))
    if _entered or not ran:
        return
    main_module = sys.modules.get("__main__")
    main_spec = getattr(main_module, "__spec__", None)
    how = getattr(main_spec, "name", None) or getattr(main_module, "__file__", None) or "-c"
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(Exception):
            stream.flush()
    sys.stderr.write(
        f"APM_ENTRY_GUARD: the CLI ran without {_ENTRY_MODULE}.main (entered via {how}); "
        "start apm through tests/utils/apm_launcher.py\n"
    )
    sys.stderr.flush()
    os._exit(_EXIT)


def _chain_next_sitecustomize() -> None:
    # Shared with the preloads tests/utils/apm_launcher.py writes: every chained
    # sitecustomize skips the directories already loaded, so two never recurse.
    seen = sys.__dict__.setdefault("_apm_test_sitecustomize_dirs", set())
    seen.add(_HERE)
    rest = [entry for entry in sys.path if os.path.realpath(entry or os.curdir) not in seen]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None:
        return
    # A preload that chains by skipping only its own directory finds this guard
    # again; marking each directory before it runs keeps every link to one run.
    seen.add(os.path.realpath(os.path.dirname(spec.origin or "")))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except BaseException as exc:
        # site would print it and run apm anyway, without the counters or faults it adds.
        sys.stderr.write(
            f"APM_ENTRY_GUARD: the chained sitecustomize {spec.origin} failed "
            f"({type(exc).__name__}: {exc}); apm does not run without it\n"
        )
        sys.stderr.flush()
        os._exit(_EXIT)


# Re-run by such a preload, the guard only continues the chain: one finder, one check.
if os.environ.get("APM_TEST_ENTRY_GUARD") == "1" and not sys.__dict__.get(_INSTALLED):
    sys.__dict__[_INSTALLED] = True
    sys.meta_path.insert(0, _EntryFinder())
    atexit.register(_check_entry)
_chain_next_sitecustomize()
