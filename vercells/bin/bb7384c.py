#!/usr/bin/env python3
"""#7384 075d70de black-box legs (c)(d)(partial)(e). Usage: bb7384c.py <out-dir> <label>=<apm> ...
World: outer A = apm-fixture-org/demo-catalog (A -> plugins/sub -> plugins/sub/deep) and outer B = apm-fixture-org/other-catalog
(B -> plugins/x), each a local git repo via insteadOf (file://; a missing repo is the local analog of a 404 upstream)."""
import hashlib, json, os, re, shutil, subprocess, sys
from pathlib import Path
sys.path.insert(0, "/opt/vercells/conf/bin"); import linkpre as L
from saferm import rm
import yaml
ORG = "apm-fixture-org"
def skill(n, body=""): return f"---\nname: {n}\ndescription: fixture {n}\n---\n# {n}\n{body}"
def w_(p, data): p.parent.mkdir(parents=True, exist_ok=True); p.write_text(data)
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.is_file() else None
class World:
    def __init__(self, binary):
        self.w = L.W(binary, 0o022); self.b = self.w.base; self.bin = binary
        self.e = dict(self.w.env, GIT_AUTHOR_DATE="2000-01-01T00:00:00+00:00", GIT_COMMITTER_DATE="2000-01-01T00:00:00+00:00")
        self.w.env.update(GIT_ALLOW_PROTOCOL="file", CLAUDE_CONFIG_DIR=str(self.w.home / ".claude"))
        self.cons = self.b / "work/consumer"; self.cons.mkdir(parents=True)
    def git(self, cwd, *a): return subprocess.run(["git", *a], cwd=cwd, env=self.e, check=True, capture_output=True, text=True).stdout.strip()
    def map(self, name, path):
        gc = self.b / "gitconfig"; gc.write_text(gc.read_text() + "".join(f'[url "file://{path}"]\n\tinsteadOf = https://github.com/{ORG}/{name}{s}\n' for s in ("", ".git")))
    def commit(self, src, msg="seed"):
        if not (src / ".git").exists(): self.git(src, "init", "-q", "-b", "main")
        self.git(src, "add", "-A"); self.git(src, "-c", "user.name=t", "-c", "user.email=t@e.invalid", "commit", "-qm", msg); return self.git(src, "rev-parse", "HEAD")
    def outer_a(self, body=""):
        src = self.b / "src/demo-catalog"
        w_(src / "plugins/sub/.claude-plugin/plugin.json", json.dumps({"name": "sub", "version": "1.0.0", "description": "Nested"}))
        w_(src / "plugins/sub/skills/sub-skill/SKILL.md", skill("sub-skill", body))
        w_(src / "plugins/sub/apm.yml", yaml.safe_dump({"name": "sub", "version": "1.0.0", "dependencies": {"apm": [{"path": "./deep"}]}}))
        w_(src / "plugins/sub/deep/.claude-plugin/plugin.json", json.dumps({"name": "deep", "version": "1.0.0", "description": "Deeper"}))
        w_(src / "plugins/sub/deep/skills/deep-skill/SKILL.md", skill("deep-skill", body))
        w_(src / "apm.yml", yaml.safe_dump({"name": "demo-catalog", "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/sub"}]}}))
        return src
    def outer_b(self):
        src = self.b / "src/other-catalog"
        w_(src / "plugins/x/.claude-plugin/plugin.json", json.dumps({"name": "x", "version": "1.0.0", "description": "X"}))
        w_(src / "plugins/x/skills/x-skill/SKILL.md", skill("x-skill"))
        w_(src / "apm.yml", yaml.safe_dump({"name": "other-catalog", "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/x"}]}}))
        return src
    def run(self, *a):
        rc, out = self.w.run([self.bin, *a], self.cons); return rc, " ".join(out.replace(str(self.b), "<W>").split())
    def manifest(self, deps): (self.cons / "apm.yml").write_text(yaml.safe_dump({"name": "consumer", "version": "1.0.0", "targets": ["claude"], "dependencies": {"apm": deps}}))
    def lock(self): p = self.cons / "apm.lock.yaml"; return p.read_bytes() if p.exists() else None
    def rows(self):
        d = yaml.safe_load(self.lock() or b"{}") or {}
        return sorted(((x.get("repo_url"), x.get("virtual_path"), (x.get("resolved_commit") or "")[:10], (x.get("content_hash") or "")[:20]) for x in d.get("dependencies", [])), key=str)
    def checks(self, rec, tag, base_lock):
        rc, o = self.run("audit", "--ci", "--no-policy"); rec[f"{tag}_audit"] = (rc, o)
        rc, o = self.run("install", "--frozen", "--no-policy"); rec[f"{tag}_frozen"] = (rc, o)
        rec[f"{tag}_lock_byte_equal"] = self.lock() == base_lock
def leg_named(binary):
    W = World(binary); rec = {"leg": "c/d named install keeps lock + unselected nested rows"}
    try:
        a = W.commit(W.outer_a()); bb = W.commit(W.outer_b()); W.map("demo-catalog", W.b / "src/demo-catalog"); W.map("other-catalog", W.b / "src/other-catalog")
        A, B = f"{ORG}/demo-catalog#{a}", f"{ORG}/other-catalog#{bb}"; W.manifest([A, B])
        rc, o = W.run("install", "--no-policy"); rec["full_rc"] = rc; L0 = W.lock(); rec["rows_full"] = W.rows()
        W.checks(rec, "after_full", L0)
        for name, ref in (("A", A), ("B", B)):
            rc, o = W.run("install", "--no-policy", ref); rec[f"named_{name}_rc"] = (rc, o[-250:])
            rec[f"named_{name}_rows_equal"] = W.rows() == rec["rows_full"]; rec[f"named_{name}_lock_byte_equal"] = W.lock() == L0
            if not rec[f"named_{name}_lock_byte_equal"]:
                rec[f"named_{name}_rows"] = W.rows()
            W.checks(rec, f"after_named_{name}", L0)
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:500]}"; return rec
    finally: rm(str(W.b))
def leg_partial(binary):
    W = World(binary); rec = {"leg": "partial: a failing named add keeps the lock; fixed, it converges"}
    try:
        a = W.commit(W.outer_a()); bb = W.commit(W.outer_b()); W.map("demo-catalog", W.b / "src/demo-catalog"); W.map("other-catalog", W.b / "src/other-catalog")
        A, B = f"{ORG}/demo-catalog#{a}", f"{ORG}/other-catalog#{bb}"; W.manifest([A, B])
        rc, o = W.run("install", "--no-policy"); L0 = W.lock(); rows0 = W.rows(); rec["full_rc"] = rc
        cdir = W.b / "src/third-catalog"; W.map("third-catalog", cdir)  # mapped but absent
        man0 = (W.cons / "apm.yml").read_bytes()
        rc, o = W.run("install", "--no-policy", f"{ORG}/third-catalog"); rec["fail_rc"] = (rc, o[-300:])
        rec["fail_lock_byte_equal"] = W.lock() == L0; rec["fail_manifest_equal"] = (W.cons / "apm.yml").read_bytes() == man0
        W.checks(rec, "after_fail", L0)
        w_(cdir / "plugins/y/.claude-plugin/plugin.json", json.dumps({"name": "y", "version": "1.0.0", "description": "Y"}))
        w_(cdir / "plugins/y/skills/y-skill/SKILL.md", skill("y-skill"))
        w_(cdir / "apm.yml", yaml.safe_dump({"name": "third-catalog", "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/y"}]}})); W.commit(cdir)
        rc, o = W.run("install", "--no-policy", f"{ORG}/third-catalog"); rec["fixed_rc"] = (rc, o[-250:])
        rows1 = W.rows(); rec["kept_rows"] = all(r in rows1 for r in rows0); rec["third_rows"] = [r for r in rows1 if r not in rows0]
        L1 = W.lock(); W.checks(rec, "after_fixed", L1)
        rc, o = W.run("install", "--no-policy"); rec["rerun_rc"] = (rc, o[-900:]); rec["rerun_lock_byte_equal"] = W.lock() == L1
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:500]}"; return rec
    finally: rm(str(W.b))
def leg_outer_fail(binary, parallel):
    W = World(binary); rec = {"leg": f"e failed outer fetch then fixed ({'parallel default' if parallel else '--parallel-downloads 0'})"}
    try:
        served = W.outer_a(); a1 = W.commit(served); W.map("demo-catalog", served)
        A1 = f"{ORG}/demo-catalog#{a1}"; W.manifest([A1]); pd = [] if parallel else ["--parallel-downloads", "0"]
        rc, o = W.run("install", "--no-policy", *pd); rec["v1_rc"] = rc
        side = W.b / "side/demo-catalog"; shutil.copytree(served, side, symlinks=True)
        w_(side / "plugins/sub/skills/sub-skill/SKILL.md", skill("sub-skill", "VERSION-TWO\n")); w_(side / "plugins/sub/deep/skills/deep-skill/SKILL.md", skill("deep-skill", "VERSION-TWO\n"))
        a2 = W.commit(side, "v2"); rec["a1"], rec["a2"] = a1[:10], a2[:10]
        W.manifest([f"{ORG}/demo-catalog#{a2}"]); L0 = W.lock()
        rc, o = W.run("install", "--no-policy", *pd); rec["fail_rc"] = (rc, o[-300:]); rec["fail_lock_byte_equal"] = W.lock() == L0
        W.git(served, "fetch", "-q", str(side), "main:refs/heads/v2")
        rc, o = W.run("install", "--no-policy", *pd); rec["fixed_rc"] = (rc, o[-200:])
        mods = W.cons / "apm_modules" / ORG / "demo-catalog"
        rec["module_sub_is_v2"] = sha(mods / "plugins/sub/skills/sub-skill/SKILL.md") == sha(side / "plugins/sub/skills/sub-skill/SKILL.md")
        rec["module_deep_is_v2"] = sha(mods / "plugins/sub/deep/skills/deep-skill/SKILL.md") == sha(side / "plugins/sub/deep/skills/deep-skill/SKILL.md")
        dep = {str(p.relative_to(W.cons)): ("VERSION-TWO" in p.read_text()) for p in (W.cons / ".claude/skills").rglob("SKILL.md")} if (W.cons / ".claude/skills").exists() else {}
        rec["deployed_v2"] = dep
        d = yaml.safe_load(W.lock()); rec["lock_commits"] = sorted({(x.get("virtual_path"), (x.get("resolved_commit") or "")[:10]) for x in d.get("dependencies", [])}, key=str)
        L1 = W.lock(); W.checks(rec, "after_fixed", L1)
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:500]}"; return rec
    finally: rm(str(W.b))
def leg_pinned(binary):
    W = World(binary); rec = {"leg": "L1 pinned descendant: named install drops a nested row whose user-edited file cleanup keeps"}
    try:
        src = W.b / "src/demo-catalog"
        w_(src / "plugins/sub/.apm/skills/sub-skill/SKILL.md", skill("sub-skill"))
        w_(src / "plugins/sub/apm.yml", yaml.safe_dump({"name": "sub", "version": "1.0.0", "dependencies": {"apm": [{"path": "./deep"}]}}))
        w_(src / "plugins/sub/deep/.apm/skills/deep-skill/SKILL.md", skill("deep-skill"))
        w_(src / "plugins/sub/deep/apm.yml", yaml.safe_dump({"name": "deep", "version": "1.0.0"}))
        w_(src / "apm.yml", yaml.safe_dump({"name": "demo-catalog", "version": "1.0.0", "dependencies": {"apm": [{"path": "./plugins/sub"}]}}))
        a1 = W.commit(src); W.map("demo-catalog", src); W.manifest([f"{ORG}/demo-catalog#{a1}"])
        rc, o = W.run("install", "--no-policy"); rec["full_rc"] = rc; rec["rows_full"] = W.rows()
        deployed = sorted(str(p.relative_to(W.cons)) for p in (W.cons / ".claude").rglob("*") if p.is_file()); rec["deployed"] = deployed
        edit = next((W.cons / p for p in deployed if "deep-skill" in p), None); rec["edited"] = str(edit.relative_to(W.cons)) if edit else None
        if edit: edit.write_text(edit.read_text() + "user edit\n")
        w_(src / "plugins/sub/apm.yml", yaml.safe_dump({"name": "sub", "version": "1.0.0", "dependencies": {"apm": []}})); a2 = W.commit(src, "drop deep")
        rc, o = W.run("install", "--no-policy", f"{ORG}/demo-catalog#{a2}"); rec["named_rc"] = (rc, o[-450:])
        rec["rows_after"] = W.rows(); rec["deep_row_kept"] = any(r[1] == "plugins/sub/deep" for r in rec["rows_after"])
        rec["edited_file_kept"] = edit.is_file() if edit else None
        rec["manifest_deps"] = yaml.safe_load((W.cons / "apm.yml").read_text())["dependencies"]["apm"]
        L1 = W.lock(); W.checks(rec, "after_named", L1)
        return rec
    except Exception as ex: rec["harness_error"] = f"{type(ex).__name__}: {str(ex)[:500]}"; return rec
    finally: rm(str(W.b))
if __name__ == "__main__":
    od = Path(sys.argv[1]); od.mkdir(parents=True, exist_ok=True)
    for arg in sys.argv[2:]:
        lab, binary = arg.split("=", 1)
        legs = os.environ.get("LEGS", "named,partial,efail,efail0,pinned").split(","); fn = {"named": lambda: leg_named(binary), "partial": lambda: leg_partial(binary), "efail": lambda: leg_outer_fail(binary, True), "efail0": lambda: leg_outer_fail(binary, False), "pinned": lambda: leg_pinned(binary)}
        res = [fn[x]() for x in legs]
        (od / f"bb7384c-{lab}.json").write_text(json.dumps(res, indent=1, default=str))
        for r in res:
            print(f"== {lab} {r['leg']}"); [print(f"   {k}: {str(v)[:330]}") for k, v in r.items() if k != "leg"]
