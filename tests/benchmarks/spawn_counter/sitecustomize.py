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

``APM_PERF_COUNT_OPENED=<basename>[,...]`` (with the fs counters) also counts reads
of files with those basenames as ``fs["opened.<basename>"]``, for a cell's own oracle.

``APM_PERF_COUNT_JOURNAL=1`` counts every durable install-journal write
(``calls.journal_writes``, #6383). ``APM_PERF_COUNT_CALLS=1`` also counts top-level ``shutil.copytree`` calls, every
``shutil.copyfile`` (``copyfile``: each file copy, inside a copytree or not) and
``normalize_plugin_directory``, ``discover_primitives`` (every primitive discovery),
``planned_skill_files``, ``package_payload_paths``, ``package_digests`` and ``discover_skills``
(every skill-folder walk, #5990) calls, the install hint's instruction walks
(``_parsed_instructions``) and listed directories (``_hint_listing``), retired-shape renders
(``render_retired``, #6382) and ``Path.home()`` lookups (the ``calls`` table, #5838). They are
engine invariants, not budget rows.

Always (with the log): each in-process ref listing or fetch that falls back to
git is recorded by reason in ``fallbacks`` (not a budget row), so an over-budget
git counter names its cause.

``APM_PERF_COUNT_MASKS=1`` counts the output masking of resolved credential values
(#6768): ``secret_mask_calls`` (texts rendered while a value is registered) and
``secret_mask_scans`` (one substring scan per registered form per text), in ``calls``.

``APM_PERF_PIN_CLOCK=1`` makes ``time.time()`` whole seconds (rule (e)). A verdict
record hashes ``repr()`` of its timestamps, whose width follows the clock's last
digits, so hashed_bytes moves by two bytes per character. With the pin every
timestamp has one width, and two runs hash the same bytes.
"""

import atexit
import json
import os
import sys
import threading

_LOG = os.environ.get("APM_PERF_SPAWN_LOG")


def whole_seconds(clock):
    """*clock* truncated to whole seconds: ``repr()`` of each reading and of a whole
    number of seconds added to it has one width (until the year 2286)."""

    def pinned():
        return float(int(clock()))

    return pinned


if os.environ.get("APM_PERF_PIN_CLOCK") == "1":
    import time

    time.time = whole_seconds(time.time)

if _LOG:
    _counts = {}
    _git_verbs = {}
    _fs = {}
    _written = []  # each path counted in files_written, so a budget can name them
    _calls = {}
    _fallbacks = {}
    # apm's own dist-info RECORD, which the install build identity hashes
    # (install/verdict_core.compute_build_identity): reported here, never in
    # fs.hashed_bytes, so a PR that adds or resizes a src file does not move every
    # no-op row by its RECORD line (QL, RC2 step).
    _self = {}

    def _own_record():
        """The installed apm_cli dist-info RECORD, read once before any counter is on.

        Matched by identity (byte-equal), never by content markers, so no other
        buffer can hide in self_record_bytes (L1c).
        """
        for entry in sys.path:
            try:
                names = os.listdir(entry or ".")
            except OSError:
                continue
            for name in names:
                if not (name.startswith("apm_cli-") and name.endswith(".dist-info")):
                    continue
                try:
                    with open(os.path.join(entry or ".", name, "RECORD"), "rb") as handle:
                        data = handle.read()
                except OSError:
                    continue
                if b"apm_cli/__init__.py," in data:
                    return data
        return None

    _SELF_RECORD = _own_record()
    _GIT_VALUE_FLAGS = {"-c", "-C", "--git-dir", "--work-tree", "--namespace"}

    _bump_lock = threading.Lock()
    # Opt-in (#5838 floor table): each fs count is also kept under the install
    # phase running when it happened: "pre" (startup and imports) until the install
    # command's callback starts, "cli" (CLI validation and manifest) from there to the
    # first phase, "after <phase>" between one phase and the next, or after the last.
    _PHASES_ON = os.environ.get("APM_PERF_COUNT_PHASES") == "1"
    _phases = {}
    _phase_stack = []
    _phase_after = ["pre"]

    def _bump(table, key, by=1):
        with _bump_lock:  # counted calls run on parallel workers too
            table[key] = table.get(key, 0) + by
            if _PHASES_ON and table is _fs:
                phase = _phase_stack[-1] if _phase_stack else _phase_after[0]
                counts = _phases.setdefault(phase, {})
                counts[key] = counts.get(key, 0) + by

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
        if _written:
            record["written"] = _written
        if _calls:
            record["calls"] = _calls
        if _fallbacks:
            record["fallbacks"] = _fallbacks
        if _phases:
            record["phases"] = _phases
        flights = sys.modules.get("apm_cli.core.single_flight")
        if flights is not None:  # duplicate-fill diagnostic (#5838), never a budget row
            record["fills"] = flights.fill_counts()
        if _self:
            record["self"] = _self
        with open(_LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")

    sys.addaudithook(_hook)
    atexit.register(_flush)

    import logging as _logging

    class _FallbackRecorder(_logging.Handler):
        """Each in-process ref listing that ran ``git ls-remote`` instead, by reason.

        Not a budget row: it names why a run took the git path (one more
        ``git.ls-remote`` and ``http.connects``), so an over-budget line says it.
        """

        def emit(self, record):
            message = record.getMessage()
            head, sep, reason = message.partition(" falls back to git: ")
            if sep:
                _bump(_fallbacks, f"{head}: {reason}"[:120])
            elif message.startswith("in-process fetch ") and ": " in message:
                outcome = message.split(": ", 1)[1]  # never the URL
                if "fallback" in outcome:
                    _bump(_fallbacks, f"in-process fetch: {outcome}"[:120])
                elif outcome.startswith("rate limited"):
                    _bump(_fallbacks, "in-process fetch: skipped, rate limited")
            # The command's own output is unchanged: a record the root would
            # show still reaches it; the debug lines this level adds do not.
            if record.levelno >= _logging.getLogger("apm_cli").getEffectiveLevel():
                _logging.getLogger().handle(record)

    for _name in ("apm_cli.deps.anonymous_ref_listing", "apm_cli.cache.inprocess_fetch"):
        _recorded = _logging.getLogger(_name)
        _recorded.setLevel(_logging.DEBUG)
        _recorded.propagate = False
        _recorded.addHandler(_FallbackRecorder(_logging.DEBUG))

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

        _real_copyfile = shutil.copyfile

        def _copyfile(*a, **k):
            # Every file copy, top level or inside a copytree (#5838): copy2 and
            # copytree reach it through the module global.
            _bump(_calls, "copyfile")
            return _real_copyfile(*a, **k)

        shutil.copyfile = _copyfile

        # module -> functions counted under their own name when it first loads.
        _COUNTED = {
            "apm_cli.deps.plugin_parser": ("normalize_plugin_directory",),
            "apm_cli.primitives.discovery": ("discover_primitives",),
            "apm_cli.compilation.user_root_context": ("_parsed_instructions", "_hint_listing"),
            "apm_cli.integration.skill_preflight": ("planned_skill_files",),
            "apm_cli.utils.content_hash": ("package_payload_paths",),
            "apm_cli.install.source_helpers": ("package_digests",),
            "apm_cli.integration.skill_discovery": ("discover_skills",),
            "apm_cli.install.retired_renders": ("render_retired",),
        }
        if os.environ.get("APM_PERF_COUNT_STAGING") == "1":
            # Opt-in, never a budget row: each staged copy the resolve phase publishes
            # (one per fetch it did not reuse; #6901 restart reuse).
            _COUNTED["apm_cli.install.phases.resolve"] = ("_activate_validated_candidate",)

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

    if _PHASES_ON:
        import importlib.abc
        import importlib.machinery

        class _PhaseTracker(importlib.abc.MetaPathFinder):
            """Wrap ``pipeline._run_phase`` so fs counts know the phase they belong to."""

            def find_spec(self, name, path, target=None):
                if name not in ("apm_cli.install.pipeline", "apm_cli.commands.install"):
                    return None
                spec = importlib.machinery.PathFinder.find_spec(name, path)
                if spec is None or spec.loader is None:
                    return spec
                real_exec = spec.loader.exec_module

                def exec_module(module):
                    real_exec(module)
                    if name == "apm_cli.commands.install":
                        command = module.install
                        callback = command.callback

                        def started(*a, **k):
                            with _bump_lock:
                                if _phase_after[0] == "pre" and not _phase_stack:
                                    _phase_after[0] = "cli"
                            return callback(*a, **k)

                        command.callback = started
                        return
                    real = module._run_phase

                    def run_phase(name, phase, ctx):
                        with _bump_lock:
                            _phase_stack.append(name)
                        try:
                            return real(name, phase, ctx)
                        finally:
                            with _bump_lock:
                                _phase_stack.pop()
                                _phase_after[0] = "after " + name

                    module._run_phase = run_phase

                spec.loader.exec_module = exec_module
                return spec

        sys.meta_path.insert(0, _PhaseTracker())

    if os.environ.get("APM_PERF_COUNT_JOURNAL") == "1":
        import importlib.abc
        import importlib.machinery

        # Every durable install-journal write (#6383): a deploy journal line, or a
        # manifest record (re)write. Counted as calls.journal_writes.
        _JOURNAL = {
            "apm_cli.install.journal_modes": "append_held",
            "apm_cli.install.manifest_journal": "_write",
        }

        class _JournalCounter(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path, target=None):
                if name not in _JOURNAL:
                    return None
                spec = importlib.machinery.PathFinder.find_spec(name, path)
                if spec is None or spec.loader is None:
                    return spec
                real_exec = spec.loader.exec_module

                def exec_module(module):
                    real_exec(module)
                    real = getattr(module, _JOURNAL[name])

                    def counted(*a, **k):
                        _bump(_calls, "journal_writes")
                        return real(*a, **k)

                    setattr(module, _JOURNAL[name], counted)

                spec.loader.exec_module = exec_module
                return spec

        sys.meta_path.insert(0, _JournalCounter())

    if os.environ.get("APM_PERF_COUNT_MASKS") == "1":
        import importlib.abc
        import importlib.machinery

        _REGISTRY = "apm_cli.utils.secret_registry"

        class _MaskCounter(importlib.abc.MetaPathFinder):
            """Count ``mask_registered`` calls and form scans once the registry loads."""

            def find_spec(self, name, path, target=None):
                if name != _REGISTRY:
                    return None
                spec = importlib.machinery.PathFinder.find_spec(name, path)
                if spec is None or spec.loader is None:
                    return spec
                real_exec = spec.loader.exec_module

                def exec_module(module):
                    real_exec(module)
                    real_mask = module.mask_registered

                    def mask_registered(text, mask):
                        forms = len(module._longest_first)
                        if forms and text:
                            _bump(_calls, "secret_mask_calls")
                            _bump(_calls, "secret_mask_scans", forms)
                        return real_mask(text, mask)

                    module.mask_registered = mask_registered

                spec.loader.exec_module = exec_module
                return spec

        sys.meta_path.insert(0, _MaskCounter())

    if os.environ.get("APM_PERF_COUNT_FS") == "1":
        import hashlib

        # Opt-in per-file read counts (``opened.<basename>``), never a budget row.
        _OPENED = frozenset(filter(None, os.environ.get("APM_PERF_COUNT_OPENED", "").split(",")))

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

        # Read plumbing between a reader and the open: attribution skips it (rule (b), Smoke 4).
        _LOCK_READ_PLUMBING = (
            "utils/path_security.py",
            "deps/lockfile_regular.py",
            "install/read_set.py",
            "install/verdict_core.py",
            "utils/atomic_io.py",
            "utils/yaml_io.py",
        )

        def _lockfile_reader():
            """``<module path under apm_cli>:<function>`` of the code that read apm.lock.yaml."""
            frame = sys._getframe(2)
            while frame is not None:
                name = frame.f_code.co_filename.replace("\\", "/")
                _, found, module = name.rpartition("/apm_cli/")
                if found and module not in _LOCK_READ_PLUMBING:
                    return f"{module}:{frame.f_code.co_name}"
                frame = frame.f_back
            return "outside apm_cli"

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
                with _bump_lock:
                    _written.append(str(path))
                return
            _bump(_fs, "open_reads")
            base = os.path.basename(str(path))
            if base == "apm.lock.yaml":
                _bump(_fs, "lockfile_reads")
                _bump(_fs, f"lockfile_read_by.{_lockfile_reader()}")
            if base in _OPENED:
                _bump(_fs, f"opened.{base}")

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

        def _hashed(data):
            # apm's own installed RECORD, byte-equal: build-identity work, reported as
            # self_record_bytes; every other byte is hashed_bytes.
            if (
                _SELF_RECORD is not None
                and isinstance(data, (bytes, bytearray, memoryview))
                and len(data) == len(_SELF_RECORD)
                and bytes(data) == _SELF_RECORD
            ):
                _bump(_self, "self_record_bytes", len(data))
            else:
                _bump(_fs, "hashed_bytes", len(data))

        class _Hash:
            __slots__ = ("_h",)

            def __init__(self, h):
                self._h = h

            def update(self, data):
                _hashed(data)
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
                    _hashed(data)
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
                _hashed(data)
            return _Hash(_real_new(name, *a, **k))

        hashlib.new = _new


def _chain_next_sitecustomize():
    """Run the next ``sitecustomize`` on ``sys.path`` (e.g. a test network guard).

    Prepending this directory shadows it, and the counters must never drop
    the isolation the measured environment installs. The visited directories are
    shared with the entry guard and the launcher's preloads
    (tests/utils/apm_launcher.py), so chained ``sitecustomize`` files never recurse.
    """
    import importlib.machinery
    import importlib.util

    seen = sys.__dict__.setdefault("_apm_test_sitecustomize_dirs", set())
    seen.add(os.path.dirname(os.path.realpath(__file__)))
    rest = [entry for entry in sys.path if os.path.realpath(entry or os.curdir) not in seen]
    spec = importlib.machinery.PathFinder.find_spec("sitecustomize", rest)
    if spec is None or spec.loader is None:
        return
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


if __name__ == "sitecustomize":  # a test loading this file by path chains nothing
    _chain_next_sitecustomize()
