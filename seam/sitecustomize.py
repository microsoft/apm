"""B2 deterministic interrupt seam (loaded via PYTHONPATH as sitecustomize; test harness only).

B2_INTERRUPT=log                 -> log every publish/create point to B2_INTERRUPT_LOG, never interrupt
B2_INTERRUPT=pub:<N>             -> raise KeyboardInterrupt right AFTER the Nth os.replace/os.rename (a published write)
B2_INTERRUPT=stage:<N>           -> raise KeyboardInterrupt right AFTER the Nth staging create (tempfile.mkstemp / os.open O_EXCL)
"""
import os
import tempfile

_SPEC = os.environ.get("B2_INTERRUPT", "")
_LOG = os.environ.get("B2_INTERRUPT_LOG")
if _SPEC:
    _kind, _, _n = _SPEC.partition(":")
    _target = int(_n) if _n.isdigit() else -1
    _counts = {"pub": 0, "stage": 0}

    def _note(kind, path):
        _counts[kind] += 1
        if _LOG:
            with open(_LOG, "a", encoding="utf-8") as fh:
                fh.write(f"{kind}\t{_counts[kind]}\t{os.fspath(path)}\n")
        if _kind == kind and _counts[kind] == _target:
            raise KeyboardInterrupt(f"B2 seam after {kind} #{_target}: {os.fspath(path)}")

    _replace, _rename, _mkstemp, _osopen = os.replace, os.rename, tempfile.mkstemp, os.open

    def replace(src, dst, *a, **k):
        r = _replace(src, dst, *a, **k)
        _note("pub", dst)
        return r

    def rename(src, dst, *a, **k):
        r = _rename(src, dst, *a, **k)
        _note("pub", dst)
        return r

    def mkstemp(*a, **k):
        r = _mkstemp(*a, **k)
        _note("stage", r[1])
        return r

    def osopen(path, flags, *a, **k):
        r = _osopen(path, flags, *a, **k)
        if flags & os.O_EXCL and flags & os.O_CREAT:
            _note("stage", path)
        return r

    os.replace, os.rename, tempfile.mkstemp, os.open = replace, rename, mkstemp, osopen

# B2_NORESTORE_DIR=<dir>: a REAL OS fault, timed by the seam. The first time anything copies a file INTO <dir>
# (a failed command restoring a deleted deployed file), `chflags uchg <dir>` first, so the copy fails with EPERM
# exactly as if another program held the directory. No APM code is patched.
_NR = os.environ.get("B2_NORESTORE_DIR")
if _NR:
    import shutil as _sh
    import subprocess as _sp
    _copy2, _nrdone = _sh.copy2, []

    def copy2(src, dst, *a, **k):
        if not _nrdone and os.path.abspath(os.path.dirname(os.fspath(dst))) == os.path.abspath(_NR):
            _nrdone.append(1)
            _sp.run(["chflags", "uchg", _NR], check=False)
            if _LOG:
                with open(_LOG, "a", encoding="utf-8") as fh:
                    fh.write(f"norestore\t1\t{os.fspath(dst)}\n")
        return _copy2(src, dst, *a, **k)

    _sh.copy2 = copy2

# B2_MUTATE=<abs path>::<N>::<new text>: a REAL change to a source file, timed by the seam. Every read-open of <path>
# is logged (with the calling functions) to B2_INTERRUPT_LOG; when the Nth read handle CLOSES, <path> is rewritten
# with <new text> (same mode). N=0 logs only. No APM code is patched.
_MU = os.environ.get("B2_MUTATE")
if _MU:
    import builtins as _bi
    import io as _io
    import sys as _sys
    _mp, _mn, _mt = _MU.split("::", 2)
    _mp, _mn = os.path.realpath(_mp), int(_mn)
    _MUNDER = os.path.realpath(os.environ["B2_MUTATE_UNDER"]) if os.environ.get("B2_MUTATE_UNDER") else ""
    _mstate = {"reads": 0, "done": False}
    _bopen = _bi.open

    def _callers():
        f, out = _sys._getframe(2), []
        while f is not None and len(out) < 6:
            if "apm_cli" in f.f_code.co_filename:
                out.append(f.f_code.co_filename.split("apm_cli/")[-1] + ":" + f.f_code.co_name)
            f = f.f_back
        return ",".join(out)

    class _W:
        def __init__(self, fh, n): self._fh, self._n = fh, n
        def __getattr__(self, a): return getattr(self._fh, a)
        def __iter__(self): return iter(self._fh)
        def __enter__(self): self._fh.__enter__(); return self
        def __exit__(self, *a): r = self._fh.__exit__(*a); self._after(); return r
        def close(self): self._fh.close(); self._after()
        def _after(self):
            if self._n == _mn and not _mstate["done"]:
                _mstate["done"] = True
                with _bopen(_mp, "w", encoding="utf-8") as fh: fh.write(_mt)
                if _LOG:
                    with _bopen(_LOG, "a", encoding="utf-8") as fh: fh.write(f"mutated\t{self._n}\t{_mp}\n")

    def _open(file, mode="r", *a, **k):
        fh = _bopen(file, mode, *a, **k)
        try:
            rp = os.path.realpath(os.fsdecode(file)) if isinstance(file, (str, bytes, os.PathLike)) else ""
            hit = "r" in mode and "+" not in mode and (rp == _mp or (_MUNDER and rp.startswith(_MUNDER + os.sep)))
        except Exception:
            hit = False
        if not hit: return fh
        _mstate["reads"] += 1; n = _mstate["reads"]
        if _LOG:
            with _bopen(_LOG, "a", encoding="utf-8") as lf: lf.write(f"read\t{n}\t{rp}\t{_callers()}\n")
        return _W(fh, n)

    _bi.open = _open
    _io.open = _open
