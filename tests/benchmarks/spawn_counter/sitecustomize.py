"""Count subprocess spawns and imported modules of a measured ``apm`` child.

The journey harness puts this directory on ``PYTHONPATH`` when it sets
``APM_PERF_SPAWN_LOG``. An audit hook counts process spawns by executable
name and git spawns by verb; at exit each Python process appends one JSON
line to the log. The cost is one hook call per audited event and one write
at exit.

``APM_PERF_COUNT_FS=1`` (the counters fixture, never a timed run) also counts
files opened for writing and for reading, lockfile reads, ``realpath``,
``stat``, ``lstat`` and ``scandir`` calls, and hashing (objects and bytes).
Opens made by the import system itself (module sources, ``__pycache__``
bytecode) are not counted. Those wrappers cost CPU, so timings taken with
them are not comparable.

``APM_PERF_COUNT_CALLS=1`` also counts top-level ``shutil.copytree`` calls and
``normalize_plugin_directory``, ``discover_primitives`` (every primitive discovery),
``planned_skill_files`` and ``discover_skills`` (every skill-folder walk, #5990) calls, the install hint's instruction walks
(``_parsed_instructions``) and listed directories (``_hint_listing``) and ``Path.home()`` lookups (the ``calls``
table, #5838). They are
engine invariants, not budget rows.
"""

import atexit
import json
import os
import sys
import threading

_LOG = os.environ.get("APM_PERF_SPAWN_LOG")

if _LOG:
    _counts = {}
    _git_verbs = {}
    _fs = {}
    _calls = {}
    _GIT_VALUE_FLAGS = {"-c", "-C", "--git-dir", "--work-tree", "--namespace"}

    _bump_lock = threading.Lock()

    def _bump(table, key, by=1):
        with _bump_lock:  # counted calls run on parallel workers too
            table[key] = table.get(key, 0) + by

    def _split_command_line(text):
        """Split a ``list2cmdline`` string (Windows) on spaces outside double quotes."""
        parts, current, quoted, any_char = [], [], False, False
        for char in text:
            if char == '"':
                quoted, any_char = not quoted, True
            elif char in " \t" and not quoted:
                if current or any_char:
                    parts.append("".join(current))
                current, any_char = [], False
            else:
                current.append(char)
                any_char = True
        if current or any_char:
            parts.append("".join(current))
        return parts

    def _git_verb(argv):
        rest = iter(argv[1:])
        for item in rest:
            item = item.decode(errors="replace") if isinstance(item, bytes) else str(item)
            if item in _GIT_VALUE_FLAGS:
                next(rest, None)
            elif not item.startswith("-"):
                return item
        return "?"

    def _program(command_line):
        """The first program of a command line; Windows quotes a path with spaces."""
        text = command_line.lstrip()
        if text.startswith('"'):
            return text[1:].split('"', 1)[0]
        return (text.split() or [""])[0]

    def _target(event, args):
        """``(target, is_command_line)``: a command line is parsed, a path is not.

        On Windows ``subprocess.Popen`` audits the joined command line.
        """
        if event == "subprocess.Popen":
            executable, argv = args[0], args[1]
            if executable is None:
                if isinstance(argv, (str, bytes)):
                    return argv, True
                return (list(argv) or ["?"])[0], False
            return executable, False
        if event == "os.system":
            return args[0], True
        if event == "os.exec":
            return args[0], False
        if event == "os.spawn":
            return args[1], False
        return None, False

    def _hook(event, args):
        if event not in ("subprocess.Popen", "os.system", "os.exec", "os.spawn"):
            return
        target, command_line = _target(event, args)
        if isinstance(target, bytes):
            target = target.decode(errors="replace")
        target = str(target) if target else ""
        if command_line:
            target = _program(target)
        name = os.path.basename(target) or "?"
        # ``git.exe`` on Windows counts as ``git``, so counts compare across OSes.
        if os.name == "nt" and name.lower().endswith(".exe"):
            name = name[:-4]
        _counts[name] = _counts.get(name, 0) + 1
        if name.lower() == "git" and event == "subprocess.Popen":
            argv = args[1]
            if isinstance(argv, (list, tuple)):
                _bump(_git_verbs, _git_verb(list(argv)))
            elif isinstance(argv, (str, bytes)):
                text = argv.decode(errors="replace") if isinstance(argv, bytes) else argv
                _bump(_git_verbs, _git_verb(_split_command_line(text)))

    def _flush():
        record = {"pid": os.getpid(), "spawns": _counts, "modules": len(sys.modules)}
        record["git_verbs"] = _git_verbs
        if _fs:
            record["fs"] = _fs
        if _calls:
            record["calls"] = _calls
        with open(_LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")

    sys.addaudithook(_hook)
    atexit.register(_flush)

    if os.environ.get("APM_PERF_COUNT_CALLS") == "1":
        import importlib.abc
        import importlib.machinery
        import shutil

        _real_copytree = shutil.copytree
        # Per thread: resolve copies local packages on parallel workers.
        _copy_depth = threading.local()

        def _copytree(*a, **k):
            depth = getattr(_copy_depth, "n", 0)
            if depth == 0:
                _bump(_calls, "copytree")
            _copy_depth.n = depth + 1
            try:
                return _real_copytree(*a, **k)
            finally:
                _copy_depth.n = depth

        shutil.copytree = _copytree

        # module -> functions counted under their own name when it first loads.
        _COUNTED = {
            "apm_cli.deps.plugin_parser": ("normalize_plugin_directory",),
            "apm_cli.primitives.discovery": ("discover_primitives",),
            "apm_cli.compilation.user_root_context": ("_parsed_instructions", "_hint_listing"),
            "apm_cli.integration.skill_preflight": ("planned_skill_files",),
            "apm_cli.integration.skill_discovery": ("discover_skills",),
        }

        class _CallCounter(importlib.abc.MetaPathFinder):
            """Wrap each function in ``_COUNTED`` when its module first loads."""

            def find_spec(self, name, path, target=None):
                if name not in _COUNTED:
                    return None
                spec = importlib.machinery.PathFinder.find_spec(name, path)
                if spec is None or spec.loader is None:
                    return spec
                real_exec = spec.loader.exec_module

                def exec_module(module):
                    real_exec(module)
                    for attr in _COUNTED[name]:
                        setattr(module, attr, _counting(attr, getattr(module, attr)))

                spec.loader.exec_module = exec_module
                return spec

        def _counting(key, real):
            def counted(*a, **k):
                _bump(_calls, key)
                return real(*a, **k)

            return counted

        sys.meta_path.insert(0, _CallCounter())

        import pathlib

        _real_home = pathlib.Path.home.__func__

        def _home(cls):
            _bump(_calls, "path_home")
            return _real_home(cls)

        pathlib.Path.home = classmethod(_home)

    if os.environ.get("APM_PERF_COUNT_FS") == "1":
        import hashlib

        _WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC

        _HOOK_FILE = __file__

        def _import_system_io():
            """Whether the open being audited comes from the import system itself.

            importlib reads module sources and bytecode and, on a cold run only,
            writes ``__pycache__`` bytecode (``_write_atomic``: an ``os.open`` of a
            temporary path, then ``FileIO`` on its descriptor). Counting that I/O
            made ``files_written`` depend on the checkout's state.
            """
            frame = sys._getframe(1)
            for _ in range(4):  # step over this hook's own frames, not a fixed depth
                if frame is None or frame.f_code.co_filename != _HOOK_FILE:
                    break
                frame = frame.f_back
            # Only the immediate caller decides: module code an import runs is still counted.
            return frame is not None and frame.f_code.co_filename.startswith("<frozen importlib")

        def _fs_hook(event, args):
            if event != "open":
                return
            path, mode, flags = args
            if _import_system_io():
                return
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & _WRITE_FLAGS
            )
            if writing:
                _bump(_fs, "files_written")
                return
            _bump(_fs, "open_reads")
            if os.path.basename(str(path)) == "apm.lock.yaml":
                _bump(_fs, "lockfile_reads")

        sys.addaudithook(_fs_hook)

        def _counted(module, attr, key):
            real = getattr(module, attr)

            def wrapper(*a, **k):
                _bump(_fs, key)
                return real(*a, **k)

            # Keep platform capability checks (``f in os.supports_dir_fd``) true.
            for name in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks"):
                capabilities = getattr(os, name, None)
                if capabilities is not None and real in capabilities:
                    capabilities.add(wrapper)
            setattr(module, attr, wrapper)

        _counted(os.path, "realpath", "realpath_calls")
        _counted(os, "stat", "stat_calls")
        _counted(os, "lstat", "lstat_calls")
        _counted(os, "scandir", "scandir_calls")  # os.walk lists through it

        class _Hash:
            __slots__ = ("_h",)

            def __init__(self, h):
                self._h = h

            def update(self, data):
                _bump(_fs, "hashed_bytes", len(data))
                self._h.update(data)

            def copy(self):
                return _Hash(self._h.copy())

            def __getattr__(self, name):
                return getattr(self._h, name)

        def _hash_factory(real):
            def make(*a, **k):
                _bump(_fs, "hash_objects")
                data = a[0] if a else k.get("data", k.get("string", b""))
                if data:
                    _bump(_fs, "hashed_bytes", len(data))
                return _Hash(real(*a, **k))

            return make

        for _name in ("sha256", "sha1", "sha512", "md5"):
            setattr(hashlib, _name, _hash_factory(getattr(hashlib, _name)))

        _real_new = hashlib.new

        def _new(name, *a, **k):
            # ``hashlib.file_digest`` also builds through the module's ``new``.
            _bump(_fs, "hash_objects")
            data = a[0] if a else k.get("data", k.get("string", b""))
            if data:
                _bump(_fs, "hashed_bytes", len(data))
            return _Hash(_real_new(name, *a, **k))

        hashlib.new = _new


def _chain_next_sitecustomize():
    """Run the next ``sitecustomize`` on ``sys.path`` (e.g. a test network guard).

    Prepending this directory shadows it, and the counters must never drop
    the isolation the measured environment installs.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    found_self = False
    for entry in sys.path:
        directory = os.path.abspath(entry or os.curdir)
        if directory == here:
            found_self = True
            continue
        candidate = os.path.join(directory, "sitecustomize.py")
        if found_self and os.path.isfile(candidate):
            import importlib.util

            spec = importlib.util.spec_from_file_location("_chained_sitecustomize", candidate)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return



def _diag_scandir_log():
    """[diag, count-jitter] Log every scandir path of this process (never merged)."""
    target = os.environ.get("APM_DIAG_SCANDIR_LOG")
    if not target:
        return
    real, seen = os.scandir, []

    def scandir(path=None, *a, **k):
        seen.append(os.fspath(path) if path is not None and not isinstance(path, int) else repr(path))
        return real(path, *a, **k) if path is not None else real(*a, **k)

    os.scandir = scandir

    def flush():
        head = " ".join(sys.argv[1:])[:200]
        with open(target, "a", encoding="utf-8") as log:
            log.write("".join(f"{os.getpid()}\t{head}\t{p}\n" for p in seen))

    atexit.register(flush)


_diag_scandir_log()


def _diag_call_tally():
    """[diag, count-jitter] Per process: calls per op, and how many repeat an earlier
    (op, path) on the same thread or on another thread (never merged)."""
    target = os.environ.get("APM_DIAG_CALL_TALLY")
    if not target:
        return
    lock, first, tally, sites = threading.Lock(), {}, {}, {}

    def _apm_site():
        frame, chain = sys._getframe(2), []
        while frame is not None and len(chain) < 3:
            name = frame.f_code.co_filename
            if "apm_cli" in name:
                chain.append(f"{name.split('apm_cli/')[-1]}:{frame.f_code.co_name}")
            frame = frame.f_back
        return " < ".join(chain) or "-"

    def note(op, path):
        try:
            key = (op, os.fspath(path) if not isinstance(path, int) else None)
        except TypeError:
            return
        if key[1] is None:
            return
        me = threading.get_ident()
        with lock:
            row = tally.setdefault(op, [0, 0, 0])  # calls, same-thread repeats, cross-thread
            row[0] += 1
            seen = first.get(key)
            if seen is None:
                first[key] = {me}
            elif me in seen:
                row[1] += 1
            else:
                row[2] += 1
                seen.add(me)
                site = _apm_site()
                sites[(op, site)] = sites.get((op, site), 0) + 1

    def wrap(module, attr, op):
        real = getattr(module, attr)

        def wrapper(path, *a, **k):
            note(op, path)
            return real(path, *a, **k)

        for name in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks"):
            caps = getattr(os, name, None)
            if caps is not None and real in caps:
                caps.add(wrapper)
        setattr(module, attr, wrapper)

    wrap(os, "stat", "stat")
    wrap(os, "lstat", "lstat")
    wrap(os.path, "realpath", "realpath")

    def hook(event, args):
        if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):
            note("open", args[0])

    sys.addaudithook(hook)

    def flush():
        head = " ".join(sys.argv[1:])[:300]
        with open(target, "a", encoding="utf-8") as log:
            top = sorted(sites.items(), key=lambda kv: -kv[1])[:25]
            log.write(
                json.dumps({"argv": head, "tally": tally, "sites": [[o, s, n] for (o, s), n in top]})
                + "\n"
            )

    atexit.register(flush)


_diag_call_tally()

_chain_next_sitecustomize()
