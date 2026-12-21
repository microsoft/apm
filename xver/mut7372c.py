import sys, re
p, which = sys.argv[1], sys.argv[2]
s = open(p).read()
if which == "A":
    old = "    for slug in slugs:\n        _refuse_files_placed_in_a_package(bundle_scope, slug, scope, logger)\n"
    assert s.count(old) == 1; s = s.replace(old, "")
else:
    i = s.index("    for slug in slugs:\n        _state, hook_files, scripts = _bundle_hook_inputs(")
    end = '                paths.append(_hook_root(target, root) / "hooks" / slug / "scripts")\n'
    j = s.index(end, i) + len(end)
    print(s[i:j]); s = s[:i] + s[j:]
open(p, "w").write(s)
print("mutated", which)
