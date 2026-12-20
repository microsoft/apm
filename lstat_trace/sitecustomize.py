"""os.lstat call-site tracer (same wrap point as tests/benchmarks/spawn_counter): key = innermost 3 apm_cli frames."""
import atexit, json, os, sys

_OUT = os.environ.get("VER_LSTAT_OUT")
if _OUT:
    _sites, _paths = {}, {}
    _real = os.lstat
    _PLUG = os.environ.get("VER_LSTAT_PLUGROOT", "\0")

    def _key():
        f, out = sys._getframe(2), []
        while f is not None and len(out) < 3:
            name = f.f_code.co_filename.replace("\\", "/")
            _, found, mod = name.rpartition("/apm_cli/")
            if found:
                out.append(f"{mod}:{f.f_code.co_name}:{f.f_lineno}")
            elif not out and ("/pathlib" in name or "/posixpath" in name or "/genericpath" in name or "/shutil" in name or "/os.py" in name):
                out.append(f"<{name.rsplit('/', 1)[-1]}:{f.f_code.co_name}>")
            f = f.f_back
        return " <- ".join(out) or "outside apm_cli"

    def lstat(*a, **k):
        key = _key()
        p = str(a[0]) if a else str(k.get("path", ""))
        cls = "plugin" if p.startswith(_PLUG) else "other"
        _sites[key] = _sites.get(key, 0) + 1
        _paths.setdefault(key, {}).setdefault(cls, 0)
        _paths[key][cls] += 1
        return _real(*a, **k)

    for _n in ("supports_dir_fd", "supports_fd", "supports_follow_symlinks"):
        _c = getattr(os, _n, None)
        if _c is not None and _real in _c:
            _c.add(lstat)
    os.lstat = lstat

    @atexit.register
    def _dump():
        with open(f"{_OUT}.{os.getpid()}", "w") as fh:
            json.dump({"argv": sys.argv, "sites": _sites, "cls": _paths}, fh)
