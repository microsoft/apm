"""os.stat/os.lstat call-site tracer (same wrap point as tests/benchmarks/spawn_counter).
Key = up to 8 apm_cli frames 'module:function:line', innermost first. Dumps <VER_LSTAT_OUT>.<pid> at exit."""
import atexit, json, os, sys

_OUT = os.environ.get("VER_LSTAT_OUT")
if _OUT:
    _data, _paths = {}, {}
    _PLUG = os.environ.get("VER_LSTAT_PLUGROOT", "\0")

    def _key():
        f, out, via = sys._getframe(2), [], ""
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

    @atexit.register
    def _dump():
        with open(f"{_OUT}.{os.getpid()}", "w") as fh:
            json.dump({"argv": sys.argv, "data": _data, "paths": _paths}, fh)
