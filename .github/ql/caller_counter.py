"""Probe only: make the counting sitecustomize also record caller sites per counter."""
p = "tests/benchmarks/spawn_counter/sitecustomize.py"
s = open(p).read()
old = """            def wrapper(*a, **k):
                _bump(_fs, key)
                return real(*a, **k)"""
new = """            def wrapper(*a, **k):
                _bump(_fs, key)
                where = "<non-apm>"
                f = sys._getframe(1)
                depth = 0
                while f is not None and depth < 14:
                    fn = f.f_code.co_filename
                    if "apm_cli" in fn:
                        where = fn.split("apm_cli/", 1)[-1] + ":" + f.f_code.co_name + ":" + str(f.f_lineno)
                        break
                    f = f.f_back
                    depth += 1
                _bump(_callers, key + " " + where)
                if where.startswith("utils/path_security.py:_walk_foreign_link") or where.startswith("core/scope.py:is_user_scope_root") or where.startswith("integration/cleanup.py:_stale_content_outcome"):
                    chain = []
                    g = sys._getframe(1)
                    while g is not None and len(chain) < 9:
                        if "apm_cli" in g.f_code.co_filename:
                            chain.append(g.f_code.co_filename.split("apm_cli/", 1)[-1] + ":" + g.f_code.co_name + ":" + str(g.f_lineno))
                        g = g.f_back
                    _bump(_callers, "CHAIN " + key + " " + " < ".join(chain))
                return real(*a, **k)"""
assert old in s, "counter wrapper shape changed"
s = s.replace(old, new)
s = s.replace("    _fs = {}\n", "    _fs = {}\n    _callers = {}\n", 1)
anchor = '        if _fs:\n            record["fs"] = _fs\n'
assert anchor in s
s = s.replace(anchor, anchor + '        if _callers:\n            with open("/tmp/qlcallers/" + os.path.basename(_LOG), "a") as cf:\n                cf.write(json.dumps(_callers) + "\\n")\n', 1)
# files_written attribution
w_old = '                _bump(_fs, "files_written")\n'
assert w_old in s, "write hook shape changed"
s = s.replace(w_old, w_old + (
    '                _w = "<non-apm>"\n'
    '                _f = sys._getframe(1)\n'
    '                _d = 0\n'
    '                while _f is not None and _d < 20:\n'
    '                    if "apm_cli" in _f.f_code.co_filename:\n'
    '                        _w = _f.f_code.co_filename.split("apm_cli/", 1)[-1] + ":" + _f.f_code.co_name + ":" + str(_f.f_lineno)\n'
    '                        break\n'
    '                    _f = _f.f_back\n'
    '                    _d += 1\n'
    '                _bump(_callers, "files_written " + "/".join(str(path).split("/")[-3:]) + " @ " + _w)\n'), 1)
open(p, "w").write(s)
print("patched")
