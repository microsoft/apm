#!/usr/bin/env python3
"""#7393 guard mutations: apply one mutation to src/apm_cli/commands/approve.py in a marked
scratch export of <sha>, run the real linter CLI, record rc and the rule lines. Usage:
gm7393.py <sha> <id> <out-log>"""
import subprocess, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/bin"); import saferm
M = {
 "GM1-all-skips-bundles": ("    if bundles:\n        _approve_bundles(manifest, user_scope, allow, deny, bundles, logger=logger)\n", "    if bundles:\n        pass\n"),
 "GM2-all-lifts-a-deny": ("        bundles = _without_denied_bundles(manifest, user_scope, deny, bundles, logger=logger)\n", "        pass\n"),
 "GM3-pending-lists-its-own-set": ("    pending, bundles, effective, ctx = _pending_set(manifest, logger=logger)\n", "    pending, bundles, effective, ctx = [], [], None, None\n"),
 "GM0-none": None,
}
sha, mid, log = sys.argv[1:4]
d = Path(saferm.new(f"gm7393-{mid}-"))
try:
    a = subprocess.run(["git", "-C", "/opt/vercells/repo", "archive", sha], capture_output=True, check=True).stdout
    subprocess.run(["tar", "x", "-C", str(d)], input=a, check=True)
    f = d / "src/apm_cli/commands/approve.py"; s = f.read_text()
    if M[mid]:
        old, new = M[mid]; n = s.count(old)
        assert n == 1, f"mutation anchor count {n}"
        f.write_text(s.replace(old, new))
    p = subprocess.run(["/opt/vercells/w/G7393/.venv/bin/python", "scripts/lint_architecture_boundaries.py", "--root", "."],
                       cwd=d, capture_output=True, text=True)
    Path(log).write_text(f"mutation={mid} sha={sha} rc={p.returncode}\n{p.stdout}\n{p.stderr}")
    hits = [l for l in (p.stdout + p.stderr).splitlines() if "approve-command" in l or "_pending_set" in l]
    print(f"{mid}: linter rc={p.returncode}; rule lines: {hits[:4]}")
finally:
    saferm.rm(str(d))
