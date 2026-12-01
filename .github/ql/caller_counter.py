"""Probe only: make the counting sitecustomize also record caller sites per counter."""
p = "tests/benchmarks/spawn_counter/sitecustomize.py"
s = open(p).read()
old = """            def wrapper(*a, **k):
                _bump(_fs, key)
                return real(*a, **k)"""
new = """            def wrapper(*a, **k):
                _bump(_fs, key)
                import traceback as _tb
                where = "<non-apm>"
                for fr in reversed(_tb.extract_stack(limit=14)[:-1]):
                    if "apm_cli" in fr.filename:
                        where = fr.filename.split("apm_cli/", 1)[-1] + ":" + fr.name + ":" + str(fr.lineno)
                        break
                _bump(_callers, key + " " + where)
                return real(*a, **k)"""
assert old in s, "counter wrapper shape changed"
s = s.replace(old, new)
s = s.replace("    _fs = {}\n", "    _fs = {}\n    _callers = {}\n", 1)
anchor = '        if _fs:\n            record["fs"] = _fs\n'
assert anchor in s
s = s.replace(anchor, anchor + '        if _callers:\n            with open("/tmp/qlcallers/" + os.path.basename(_LOG), "a") as cf:\n                cf.write(json.dumps(_callers) + "\\n")\n', 1)
open(p, "w").write(s)
print("patched")
