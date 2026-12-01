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
s = s.replace(w_old, w_old + '                _bump(_callers, "files_written " + "/".join(str(path).split("/")[-3:]))\n', 1)
open(p, "w").write(s)
print("patched")
