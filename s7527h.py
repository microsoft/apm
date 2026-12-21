"""#7527 4a7ebbe1 vs main e59e5e08 (L3207 world): project scope, targets [claude, codex], policy-ON (APM_POLICY_SOURCE, block).
Deps: hookonly (local; ONLY an inline hook command, no scripts, no primitive files: its whole deployment is merged hook
config entries) + ap (a local Agent Plugin, target-excluded for claude/codex). Steps: install, install --frozen,
audit --ci -f json --no-fail-fast. Variant "hook-alone" drops the plugin (control). Usage: s7527h.py <out> label=bin ..."""
import json, os, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, "/opt/ver")
import safe_rm

POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
SCHEMA = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"


def run_one(lab, b, variant):
    w = Path(tempfile.mkdtemp(prefix=f"ver-h7527-{lab}-", dir="/tmp")); (w / safe_rm.MARK).write_text(safe_rm.OWNER_ID + "\n")
    try:
        home = w / "home"; home.mkdir(); proj = w / "proj"; proj.mkdir()
        (w / "pol.yml").write_text(POLICY)
        hk = w / "hookonly"; (hk / ".apm/hooks").mkdir(parents=True)
        (hk / "apm.yml").write_text("name: hookonly\nversion: 1.0.0\n")
        (hk / ".apm/hooks/guard.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo guard"}]}]}}))
        ap = w / "ap"; (ap / "skills/one").mkdir(parents=True)
        (ap / "plugin.json").write_text(json.dumps({"$schema": SCHEMA, "name": "ap", "description": "d"}))
        (ap / "skills/one/SKILL.md").write_text("---\nname: one\ndescription: one skill.\n---\none\n")
        deps = "    - path: ../hookonly\n" + ("    - path: ../ap\n" if variant != "hook-alone" else "")
        (proj / "apm.yml").write_text(f"name: consumer\nversion: 1.0.0\ndescription: c\ntargets: [claude, codex]\ndependencies:\n  apm:\n{deps}")
        (proj / ".claude").mkdir(); (proj / ".codex").mkdir()
        env = {"HOME": str(home), "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "COLUMNS": "400",
               "XDG_CONFIG_HOME": str(home / ".config"), "XDG_CACHE_HOME": str(w / "xc"), "GIT_CONFIG_NOSYSTEM": "1",
               "APM_POLICY_SOURCE": str(w / "pol.yml")}
        subprocess.run(["git", "init", "-q"], cwd=proj, env=env)
        steps = []
        for argv in (["install"], ["install", "--frozen"], ["audit", "--ci", "-f", "json", "--no-fail-fast"]):
            r = subprocess.run([b, *argv], cwd=proj, env=env, capture_output=True, text=True, timeout=240)
            t = (r.stdout + r.stderr).replace(str(w), "<W>")
            rec = {"argv": "apm " + " ".join(argv), "rc": r.returncode, "full": t[-2500:] if argv[-1] == "--frozen" else None}
            if argv[0] == "audit":
                try:
                    j = json.loads(r.stdout[r.stdout.find("{"):])
                    checks = j.get("checks") or j.get("results") or []
                    rec["failed_checks"] = [(c.get("name"), c.get("message", "")[:260]) for c in checks if not c.get("passed", True)]
                    rec["summary"] = {k: v for k, v in j.items() if k not in ("checks", "results")}
                except Exception as e:
                    rec["raw"] = t[-1500:]
            rec["key"] = [l.strip()[:400] for l in t.splitlines() if l.strip().startswith(("[x]", "[!]", "[*]", "[+]", "[i] Targets", "+-", "|--")) or "deployed" in l.lower()][-14:]
            steps.append(rec)
        lock = (proj / "apm.lock.yaml").read_text() if (proj / "apm.lock.yaml").exists() else None
        return {"variant": variant, "steps": steps, "lock": lock[:1500] if lock else None,
                "claude_settings": (proj / ".claude/settings.json").read_text()[:400] if (proj / ".claude/settings.json").exists() else None,
                "codex_hooks": sorted(str(p.relative_to(proj)) for p in (proj / ".codex").rglob("*") if p.is_file())}
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(w))


res = {}
for spec in sys.argv[2:]:
    lab, b = spec.split("=", 1)
    res[lab] = [run_one(lab, b, v) for v in ("with-plugin", "hook-alone")]
json.dump(res, open(sys.argv[1], "w"), indent=1)
for lab, rows in res.items():
    for row in rows:
        print(f"===== {lab} {row['variant']}  claude_settings={'yes' if row['claude_settings'] else 'no'} codex_files={row['codex_hooks']}")
        for st in row["steps"]:
            print(f"  rc={st['rc']} {st['argv']}")
            for l in st["key"]: print("     |", l[:330])
            if "failed_checks" in st: print("     failed checks:", st["failed_checks"]); print("     summary:", str(st["summary"])[:300])
            if "raw" in st: print("     raw:", st["raw"][-600:])
