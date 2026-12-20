#!/usr/bin/env python3
"""INT questions: PROJECT-scope install of an MCP server for hermes / windsurf writes a HOME config.
Usage: hw.py <out-json> <plain-mcp-bundle> <label>=<bin> ...
Per binary x target x route (bundle | yml): HOME config pre-seeded with a user entry "user-srv"
(and, for hermes, an unrelated top-level key). Install at project scope, then uninstall from the
project. Reports: the HOME config after install / after uninstall, whether the project lock and
receipts record the HOME write, rc of each step, and leftovers."""
import json, re, shlex, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import saferm
from reloc import env_for, run, norm, snap

CFG = {"hermes": ".hermes/config.yaml", "windsurf": ".codeium/windsurf/mcp_config.json"}
SEED = {"hermes": "model: user-model\nmcp_servers:\n  user-srv:\n    command: mine\n    args: []\n    enabled: true\n",
        "windsurf": json.dumps({"mcpServers": {"user-srv": {"command": "mine", "args": []}}}, indent=2) + "\n"}
YML = """name: proj
version: 1.0.0
targets: [{t}]
dependencies:
  mcp:
    - {{"name": "nb-hooked-mcp", "registry": false, "transport": "stdio", "command": "node", "args": ["--stdio"]}}
"""


def lines(o, base):
    return [l.strip() for l in norm(o, base).splitlines() if l.strip()[:3] in ("[x]", "[!]", "[+]", "[*]", "[i]") or "wrote" in l or "removed" in l.lower()][:12]


def one(b, bundle, t, route):
    base = Path(saferm.new(f"vercell-hw-{t}-"))
    try:
        home = base / "home"; (home / ".apm").mkdir(parents=True)
        st = home / ".cache/apm/last_version_check"; st.parent.mkdir(parents=True); st.touch()
        cfg = home / CFG[t]; cfg.parent.mkdir(parents=True); cfg.write_text(SEED[t])
        proj = base / "proj"; proj.mkdir(); env = env_for(base, home, None, None)
        if route == "yml":
            (proj / "apm.yml").write_text(YML.format(t=t)); args = ["install", "--target", t]
        else:
            (proj / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{t}]\n"); args = ["install", "--target", t, str(bundle)]
        h0 = snap(home, base)
        rc1, o1, _ = run(b, args, proj, env)
        after_install = cfg.read_text() if cfg.exists() else None
        lock = proj / "apm.lock.yaml"; lk = lock.read_text() if lock.exists() else ""
        rec_dir = home / ".apm" / "deployment-receipts"
        receipts_naming_cfg = sorted(p.relative_to(home).as_posix() for p in rec_dir.rglob("*.json")
                                     if str(cfg) in p.read_text()) if rec_dir.exists() else []
        h1 = snap(home, base)
        home_writes = sorted(k for k in set(h0) | set(h1) if h0.get(k) != h1.get(k)
                             and "deployment-receipts" not in k and "lifecycle.lock" not in k and ".apm-local" not in k and ".cache" not in k)
        _, dl, _ = run(b, ["deps", "list"], proj, env)
        deps_list = [l.rstrip() for l in norm(dl, base).splitlines() if l.strip()][:12]
        if route == "yml":  # VER hint rule: take the printed command verbatim, run exactly that argv
            _, oh, _ = run(b, ["uninstall", "nb-hooked-mcp"], proj, env)
            m = re.search(r"then run '([^']+)'", " ".join(oh.split()))
            printed = m.group(1) if m else None
            (proj / "apm.yml").write_text(f"name: proj\nversion: 1.0.0\ntargets: [{t}]\n")  # the edit the hint asks for
            argv = shlex.split(printed)[1:] if printed and printed.startswith("apm ") else None
            name = f"hint verbatim: {printed!r}"
            rc2, o2, _ = run(b, argv, proj, env) if argv else (99, "NO PRINTED COMMAND", 0)
        else:
            name = f"apm uninstall <bundle path>"; rc2, o2, _ = run(b, ["uninstall", str(bundle)], proj, env)
        after_un = cfg.read_text() if cfg.exists() else None
        h2 = snap(home, base)
        home_left = sorted(k for k in set(h0) | set(h2) if h0.get(k) != h2.get(k)
                           and "deployment-receipts" not in k and "lifecycle.lock" not in k and ".apm-local" not in k and ".cache" not in k)
        return {"install_rc": rc1, "install_out": lines(o1, base), "home_writes": home_writes,
                "cfg_after_install": after_install,
                "lock_records": {"mcp_target_servers": f"{t}:" in lk and "nb-hooked-mcp" in lk,
                                 "names_cfg_path": CFG[t] in lk or str(cfg) in lk},
                "receipts_naming_cfg": receipts_naming_cfg,
                "uninstall_cmd": name, "deps_list": deps_list, "uninstall_rc": rc2, "uninstall_out": lines(o2, base),
                "cfg_after_uninstall": after_un, "cfg_restored_to_seed": after_un == SEED[t],
                "user_entry_kept": after_un is not None and "user-srv" in after_un,
                "apm_entry_gone": after_un is not None and "nb-hooked-mcp" not in after_un,
                "home_diff_after_uninstall": home_left}
    finally:
        saferm.rm(base)


def main():
    dest, bundle = sys.argv[1], sys.argv[2]; res = {}
    for lab, b in (a.split("=", 1) for a in sys.argv[3:]):
        for t in CFG:
            for route in ("bundle", "yml"):
                r = one(b, bundle, t, route); res[f"{lab}|{t}|{route}"] = r
                print(f"HW [{lab}] {t} {route}: install rc{r['install_rc']} home-writes={r['home_writes']} lock={r['lock_records']} "
                      f"receipts-naming-cfg={len(r['receipts_naming_cfg'])} | {r['uninstall_cmd']} rc{r['uninstall_rc']} "
                      f"apm-entry-gone={r['apm_entry_gone']} user-entry-kept={r['user_entry_kept']} restored-to-seed={r['cfg_restored_to_seed']} "
                      f"home-diff-after={r['home_diff_after_uninstall']}", flush=True)
                print(f"   uninstall out: {r['uninstall_out'][:6]}", flush=True)
    Path(dest).write_text(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
