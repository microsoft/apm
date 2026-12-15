"""Resolve doc conflicts: keep the branch's block, but main's (#6326) Copilot-token line."""
import re, sys
from pathlib import Path
STALE = ("REAL_HARNESS_COPILOT_TOKEN", "`real-harness` environment token")
for name in sys.argv[1:]:
    p = Path(name)
    text = p.read_text()
    def fix(m):
        ours, theirs = m.group(1).splitlines(True), m.group(2).splitlines(True)
        token = [l for l in ours if "GITHUB_TOKEN" in l]
        out = []
        for line in theirs:
            if any(s in line for s in STALE):
                out.extend(token or [line])
            else:
                out.append(line)
        return "".join(out)
    new = re.sub(r"<<<<<<< [^\n]*\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n", fix, text, flags=re.S)
    p.write_text(new)
    print(name, "resolved" if "<<<<<<<" not in new else "STILL CONFLICTED")
