"""#7186 S140: claude project (targets: [claude]) with an EMPTY regular .claude/settings.json (0 bytes, no link);
`apm install <bundle>` of a packed Claude plugin bundle (hooks + skill). Per build: rc, output, snapshot diff."""
import json, os, sys
sys.path.insert(0, "/opt/ver")
from lib import World, snapshot, diff
import safe_rm

def one(lab, b, repair=None):
    w = World("es-" + lab)
    try:
        prod = w.root / "producer"
        w.write("apm.yml", "name: hkplug\nversion: 1.0.0\nlicense: MIT\ntargets: [claude]\ndependencies:\n  apm: []\n", prod)
        hook = {"type": "command", "command": "${PLUGIN_ROOT}/scripts/check.sh", "timeout": 5}
        w.write(".apm/hooks/guard.json", json.dumps({"hooks": {"PreToolUse": [{"hooks": [hook]}]}}, indent=2) + "\n", prod)
        w.write("scripts/check.sh", "#!/bin/sh\nexit 0\n", prod)
        w.write(".apm/skills/s1/SKILL.md", "---\nname: s1\ndescription: s1\n---\nskill one\n", prod)
        r0 = w.run(b, "install", cwd=prod)
        rp = w.run(b, "pack", "-o", str(w.root / "dist"), cwd=prod)
        bundle = [p for p in (w.root / "dist").iterdir()][0]
        w.write("apm.yml", "name: cons\nversion: 1.0.0\ntargets: [claude]\n")
        (w.proj / ".claude").mkdir(exist_ok=True)
        sj = w.proj / ".claude/settings.json"; sj.write_bytes(b"")
        st = os.lstat(sj)
        pre = {"settings_size": st.st_size, "settings_is_regular": os.path.isfile(sj) and not os.path.islink(sj), "nlink": st.st_nlink}
        s0 = snapshot(w.proj); h0 = snapshot(w.root / "home")
        r = w.run(b, "install", str(bundle), cwd=w.proj)
        s1 = snapshot(w.proj); h1 = snapshot(w.root / "home")
        after = {"settings_size": os.lstat(sj).st_size if sj.exists() else None,
                 "settings_text": sj.read_text()[:400] if sj.exists() else None}
        rep = None
        if repair:
            if repair == "remove":
                sj.unlink()
            else:
                sj.write_text(repair)
            r2 = w.run(b, "install", str(bundle), cwd=w.proj)
            s2 = snapshot(w.proj)
            rep = {"repair": repair, "rc": r2.rc, "out": r2.out.replace(str(w.root), "<W>")[-900:], "proj_diff": diff(s1, s2),
                   "settings_after": sj.read_text() if sj.exists() else None,
                   "copilot_settings": (w.proj / ".github/copilot/settings.json").read_text() if (w.proj / ".github/copilot/settings.json").exists() else None,
                   "success_line": [l for l in r2.out.splitlines() if "declared in" in l]}
        lock = (w.proj / "apm.lock.yaml").read_text() if (w.proj / "apm.lock.yaml").exists() else None
        return {"label": lab, "binary": b, "producer_install_rc": r0.rc, "pack_rc": rp.rc, "pack_out": rp.out[-400:],
                "bundle": bundle.name, "pre": pre, "argv": f"apm install {bundle.name}", "rc": r.rc, "out": r.out.replace(str(w.root), "<W>"),
                "proj_diff": diff(s0, s1), "home_diff": diff(h0, h1), "after": after,
                "lock_has_dep": bool(lock and "hkplug" in lock), "world": str(w.root), "repair": rep}
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(w.root))

REP = os.environ.get("VER_REPAIR")
res = [one(*s.split("=", 1), repair=REP) for s in sys.argv[2:]]
json.dump(res, open(sys.argv[1], "w"), indent=1)
for x in res:
    print(f"===== {x['label']} ({x['binary']}) producer-install rc={x['producer_install_rc']} pack rc={x['pack_rc']} bundle={x['bundle']}")
    print(f"pre: {x['pre']}")
    print(f"$ {x['argv']}  -> rc={x['rc']}")
    print("OUTPUT:"); [print("  |" + l) for l in x["out"].splitlines()]
    if x.get("repair"): print("REPAIR:", json.dumps(x["repair"], indent=1))
    print("PROJECT DIFF:", x["proj_diff"]); print("HOME DIFF:", x["home_diff"]); print("AFTER settings.json:", x["after"], "lock has dep:", x["lock_has_dep"])
