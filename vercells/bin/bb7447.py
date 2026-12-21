#!/usr/bin/env python3
"""#7447 black-box: a user-scope plugin PARKED by skills ['*'] carrying MCP server echo-srv.
install -g (x2), then update -g -y. Records argv, rc, output, full HOME snapshot diffs (raw,
nothing excluded), ~/.claude.json mcpServers and ~/.apm-local writes.
Usage: bb7447.py <out-dir> <label>=<apm> ..."""
import json, os, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm

MAN = ("name: producer\nversion: 1.0.0\ndescription: Producer\n"
       "dependencies:\n  mcp:\n    - name: echo-srv\n      registry: false\n"
       "      transport: stdio\n      command: echo\n      args: [hi]\n")
HOOKS = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}]}}

def servers(home):
    c = home / ".claude.json"
    return sorted((json.loads(c.read_text()).get("mcpServers") or {})) if c.exists() else None

def cell(label, binary, od):
    L.PARENT = "/opt/vercells/work"
    w = L.W(binary, 0o022); b = w.base; home = w.home; log = []
    try:
        p = b / "work/producer"; p.mkdir(parents=True); (p / "apm.yml").write_text(MAN)
        for n in ("s0", "s1"):
            s = p / ".apm/skills" / n / "SKILL.md"; s.parent.mkdir(parents=True); s.write_text(f"---\nname: {n}\ndescription: d\n---\nBody\n")
        h = p / ".apm/hooks/pre.json"; h.parent.mkdir(parents=True); h.write_text(json.dumps(HOOKS))
        sc = p / "scripts/check.sh"; sc.parent.mkdir(parents=True); sc.write_text("#!/bin/sh\nexit 0\n"); sc.chmod(0o755)
        rc, out = w.run([binary, "pack"], p); log.append(("apm pack", str(p), rc, out))
        src = p / "build/producer-1.0.0"
        (home / ".apm/apm.yml").write_text(f"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - path: {src}\n      skills: ['*']\n")
        res = {"build": label}
        s0 = L.snap(b, True)
        for i, argv in enumerate((["install", "-g"], ["install", "-g"], ["update", "-g", "-y"])):
            pre = L.snap(home, True)
            rc, out = w.run([binary, *argv], home)
            post = L.snap(home, True)
            d = L.delta(pre, post)
            log.append(("apm " + " ".join(argv), "<HOME>", rc, out))
            res[f"step{i}"] = {"argv": "apm " + " ".join(argv), "rc": rc, "home_changed": d,
                               "apm_local": [k for k in d if k.startswith(".apm-local")],
                               "claude_json_servers": servers(home), "parked_line": "Parked native plugin" in out}
        res["claude_json_exists"] = (home / ".claude.json").exists()
        with open(od / f"bb7447-{label}.log", "w") as f:
            for a, cwd, rc, out in log:
                f.write(f"$ (cwd {cwd.replace(str(b), '<W>')}) {a}\nrc={rc}\n{out.replace(str(b), '<W>')}\n")
            f.write(json.dumps(res, indent=1) + "\n")
        return res
    finally:
        rm(str(b))

if __name__ == "__main__":
  od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True)
  for a in sys.argv[2:]:
    l, bb = a.split("=", 1); r = cell(l, bb, od)
    for k in ("step0", "step1", "step2"):
        s = r[k]; print(f"{l} {s['argv']}: rc={s['rc']} parked_line={s['parked_line']} claude.json servers={s['claude_json_servers']} apm-local={s['apm_local']} home_changed={s['home_changed']}")
