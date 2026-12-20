"""os.stat/os.lstat call-site tracer (same wrap point as tests/benchmarks/spawn_counter).
Key = up to 8 apm_cli frames 'module:function:line', innermost first. Dumps <VER_LSTAT_OUT>.<pid> at exit."""
import atexit, json, os, sys

_OUT = os.environ.get("VER_LSTAT_OUT")
if _OUT:
    _data, _paths = {}, {}
    _PLUG = os.environ.get("VER_LSTAT_PLUGROOT", "\0")

    def _key(depth=2):
        try:
            f = sys._getframe(depth)
        except ValueError:
            return "outside apm_cli"
        out, via = [], ""
        while f is not None:
            name = f.f_code.co_filename.replace("\\", "/")
            _, found, mod = name.rpartition("/apm_cli/")
            if found and len(out) < 8:
                out.append(f"{mod}:{f.f_code.co_name}:{f.f_lineno}")
            elif (name.endswith("posixpath.py") or name == "<frozen posixpath>") and f.f_code.co_name in ("realpath", "_joinrealpath"):
                via = "[via realpath] "
            f = f.f_back
        return via + (" <- ".join(out) or "outside apm_cli")

    def _wrap(attr):
        mod = os.path if attr == "realpath" else os
        real = getattr(mod, attr)

        def wrapper(*a, **k):
            p = str(a[0]) if a else str(k.get("path", ""))
            key = _key()
            d = _data.setdefault(attr, {}).setdefault(key, [0, 0])
            d[0] += 1
            d[1] += p.startswith(_PLUG)
            ps = _paths.setdefault(attr, {}).setdefault(key, [])
            if len(ps) < int(os.environ.get("VER_TRACE_PATHCAP", "100000")):
                ps.append(p)
            return real(*a, **k)

        for n in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks"):
            c = getattr(os, n, None)
            if c is not None and real in c:
                c.add(wrapper)
        setattr(mod, attr, wrapper)

    for _a in os.environ.get("VER_TRACE_FUNCS", "lstat,stat,realpath").split(","):
        _wrap(_a)

    _imports, _opens = {}, {}

    def _hook(event, args):
        try:
            _hook_inner(event, args)
        except Exception:
            pass  # an exception in an audit hook would abort the audited operation

    def _hook_inner(event, args):
        if event == "import":
            name = args[0]
            if name not in _imports:
                _imports[name] = _key(3)  # _key <- _hook_inner <- _hook <- importer
        elif event == "open":
            path, mode, flags = args
            caller = sys._getframe(2)  # _hook_inner <- _hook <- opener
            if caller is not None and caller.f_code.co_filename.startswith("<frozen importlib"):
                return  # the import system's own reads (the lane's _import_system_io rule)
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (
                isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            if not writing:
                k = _key(3)
                _opens[k] = _opens.get(k, 0) + 1
                _paths.setdefault("open", {}).setdefault(k, []).append(str(path))

    if os.environ.get("VER_TRACE_AUDIT", "1") == "1":
        sys.addaudithook(_hook)

    @atexit.register
    def _dump():
        _data["open"] = {k: [n, 0] for k, n in _opens.items()}
        with open(f"{_OUT}.{os.getpid()}", "w") as fh:
            json.dump({"argv": sys.argv, "data": _data, "paths": _paths, "imports": _imports,
                       "modules": sorted(sys.modules)}, fh)
