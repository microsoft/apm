"""#7548 S140: `apm install acme/tools` where github.com answers 404 (S142) and the repo is reachable only through a git insteadOf
mirror (local bare repo) configured in the user's git config (HOME/.gitconfig). Control: no rewrite. Policy-ON. Usage: s7548.py <out> label=bin .."""
import json, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
import safe_rm
from s7479m import mask
res = {}
for s in sys.argv[2:]:
    lab, b = s.split("=", 1); w = World(lab + "-7548"); rows = []
    try:
        for variant in ("insteadOf-mirror", "control-no-rewrite"):
            for form, deps, argv in (("cli", None, ["install", "--policy", w.policy, "acme/tools"]), ("declared", ["acme/tools"], ["install", "--policy", w.policy])):
                name = f"{variant}-{form}"; p = w.project(name, deps); env = w.env(name)
                if variant == "insteadOf-mirror":
                    with open(env["HOME"] + "/.gitconfig", "w") as f:
                        f.write(f'[url "file://{w.root}/origin/"]\n\tinsteadOf = https://github.com/acme/\n')
                w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
                r = w.run(b, argv, p, env, name)
                t = mask(w.norm(r["stdout"] + "\n" + r["stderr"], b))
                lock = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
                rows.append({"cell": name, "argv": "apm " + " ".join(argv).replace(w.policy, "<p>"), "rc": r["rc"], "locked": "resolved_commit" in lock,
                             "x": [l.strip()[:300] for l in t.splitlines() if "[x]" in l or "+-" in l][:4], "https": [h for h in r["https"] if "releases/latest" not in h][:6],
                             "remote_https": r["git_remote_https"][:3], "ssh": len(r["ssh_server"]), "tail": [l.strip()[:200] for l in t.splitlines() if l.strip()][-4:]})
        res[lab] = rows
    finally:
        w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, rows in res.items():
    for r in rows:
        print(f"##### {lab} {r['cell']} rc={r['rc']} locked={r['locked']} https={r['https']} git-remote-https={r['remote_https']}")
        for l in (r["x"] or r["tail"]): print("    ", l)
