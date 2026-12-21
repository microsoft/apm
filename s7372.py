"""#7372 2c0b775d black-box: hook-command spellings x worlds x binaries (head / main 3b47f627 / v1.0.0). Policy-ON.
World helpers come from the head's own lifecycle module (harness only; every apm call is the binary under test).
W1 "user-hooks" (NO receipt): bundle -> Claude only on default ~/.claude, CODEX_HOME links to it, the user's own
   hooks.json there runs the placed script in spelling S, ~/.claude becomes a package (apm.yml).
W2 "settings": bundle -> claude,codex; Claude's settings.json entry rewritten to spelling S; ~/.claude becomes a package.
Both: ~/hk -> ~/.claude/hooks, ~/bin/wrap.sh execs the script. `apm uninstall -g nb-hooked` -> bytes changed by the command
itself, "cannot prove" lines, then the PRINTED steps run (delete named files, drop named handlers, drop named records),
then: script kept? sidecar records kept? user's live command kept? dangling = live command kept but script/records gone.
Controls: C-plain (no link, no package: uninstall removes all), C-unrelated (W1 with an unrelated user hook "echo hi").
Usage: PYTHONPATH=<head>/src:<head> tv/python s7372.py <out.json> label=bin ..."""
import json, os, re, shutil, sys, tempfile, traceback
from pathlib import Path
sys.path.insert(0, "/opt/ver")
import safe_rm
import tests.integration.test_user_scope_linked_root_uninstall_lifecycle as L
from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write

N = L._NAME
SPELL = {
    "tilde": "~/.claude/hooks/{n}/scripts/start.sh",
    "HOME": "$HOME/.claude/hooks/{n}/scripts/start.sh",
    "HOME-brace": "${{HOME}}/.claude/hooks/{n}/scripts/start.sh",
    "config-relative": "./hooks/{n}/scripts/start.sh",
    "hk-link": "~/hk/{n}/scripts/start.sh",
    "cd-hk": "cd ~/hk && ./{n}/scripts/start.sh",
    "wrapper": "{h}/bin/wrap.sh",
    "VAR": "$DIR/{n}/scripts/start.sh",
    "VAR-brace": "${{DIR}}/{n}/scripts/start.sh",
    "sh-c": "sh -c ./hk/{n}/scripts/start.sh",
    "bash-e-c": "bash -e -c 'cd ~/hk && ./{n}/scripts/start.sh'",
    "bash-o-pipefail-c": "bash -o pipefail -c 'cd ~/hk && ./{n}/scripts/start.sh'",
    "bash-x-c": "bash -x -c 'cd ~/hk && ./{n}/scripts/start.sh'",
    "env-bash-e-c": "env bash -e -c 'cd ~/hk && ./{n}/scripts/start.sh'",
    "env-C": "env -C {h}/hk ./{n}/scripts/start.sh",
    "source": "source ./hk/{n}/scripts/start.sh",
    "eval": "eval ./hk/{n}/scripts/start.sh",
    "find-execdir": "find {h}/hk/{n}/scripts -name start.sh -execdir ./start.sh +",
    "bare-name": "start.sh",
    "run-parts": "run-parts ~/.claude/hooks/{n}/scripts",
}
CANNOT = "cannot prove which local bundle"


def snap(home, real):
    return {**{"R:" + k: v for k, v in tree_digest(real).items()}, **{"A:" + k: v for k, v in tree_digest(home / ".apm").items()}}


def follow_printed(said, real):
    """Run the printed manual steps (head's wording); return what was done."""
    flat = " ".join(said.split()); done = {"deleted": [], "handlers": [], "records": None, "parsed": False}
    m = L._ROOT_PLACED.search(flat)
    if not m:
        return done
    done["parsed"] = True
    if m.group(3):
        for p in m.group(3).split(", "):
            if Path(p).is_file():
                Path(p).unlink(); done["deleted"].append(p)
    if m.group(6):
        L._drop_recorded(Path(m.group(6)), N); done["records"] = m.group(6)
    for config, named in L._REMOVE.findall(m.group(7) or ""):
        L._drop_handlers(Path(config), named); done["handlers"].append(config)
    return done


def world(tmp, b, bundle, kind):
    w = ReplayWorld.create(tmp, Path(b)); home = Path(w.env["HOME"])
    tg = "claude" if kind == "user-hooks" else "claude,codex"
    write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n")
    w.apm("config", "set", "policy-source", str(write(tmp / "org-policy.yml", L._POLICY)))
    st = w.apm("policy", "status", "-g", expect=None)
    pol = [l.split("|")[2].strip() for l in (st.stdout or "").splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Enforcement")]
    real = home / ".claude"
    if kind != "plain":
        real.mkdir(); w.env.pop("CLAUDE_CONFIG_DIR", None)
        (home / "codex-link").symlink_to(real); w.env["CODEX_HOME"] = str(home / "codex-link")
    else:
        w.env.pop("CLAUDE_CONFIG_DIR", None); w.env.pop("CODEX_HOME", None); tg = "claude"
    inst = w.apm("install", "-g", "--target", tg, str(bundle), expect=None)
    return w, home, real, pol, inst


def cell(tmp, b, bundle, kind, spell):
    w, home, real, pol, inst = world(tmp, b, bundle, kind)
    script = real / "hooks" / N / "scripts" / "start.sh"
    res = {"world": kind, "spelling": spell, "policy_g": pol, "install_rc": inst.returncode, "script_placed": script.is_file()}
    live = None
    if kind != "plain":
        (home / "hk").symlink_to(real / "hooks")
        write(home / "bin/wrap.sh", f"#!/bin/sh\nexec {home}/hk/{N}/scripts/start.sh\n").chmod(0o755)
        cmd = "echo hi" if spell == "unrelated" else SPELL[spell].format(n=N, h=home)
        if kind == "user-hooks":
            write(real / "hooks.json", json.dumps({"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": cmd}]}]}}))
            live = (real / "hooks.json", cmd)
        else:
            st = real / "settings.json"
            data = json.loads(st.read_text()); data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = cmd
            st.write_text(json.dumps(data)); live = (st, cmd)
        write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    side = real / "apm-hooks.json"
    side_b = side.read_bytes() if side.exists() else None
    lock_b = (home / ".apm/apm.lock.yaml").read_bytes() if (home / ".apm/apm.lock.yaml").exists() else None
    s0 = snap(home, real)
    r = w.apm("uninstall", "-g", N, expect=None)
    said = (r.stdout + r.stderr)
    s1 = snap(home, real)
    res.update({"rc": r.returncode, "cmd_changed": sorted(k for k in set(s0) | set(s1) if s0.get(k) != s1.get(k)),
                "cannot_prove": [l.strip().replace(str(home), "~")[:600] for l in said.splitlines() if CANNOT in l],
                "non_ascii": any(ord(c) > 126 for c in said),
                "out": [l.rstrip().replace(str(home), "~")[:400] for l in said.splitlines() if l.strip()][-10:]})
    done = follow_printed(said, real) if r.returncode else {"deleted": [], "handlers": [], "records": None, "parsed": None}
    res["printed"] = {k: (v if not isinstance(v, list) else [str(x).replace(str(home), "~") for x in v]) for k, v in done.items()}
    live_kept = bool(live) and live[0].exists() and live[1] in json.dumps(json.loads(live[0].read_text()))
    res.update({"script_after": script.is_file(), "records_after_equal": (side.read_bytes() if side.exists() else None) == side_b,
                "lock_after_equal": ((home / ".apm/apm.lock.yaml").read_bytes() if (home / ".apm/apm.lock.yaml").exists() else None) == lock_b,
                "live_hook_kept": live_kept})
    res["dangling"] = bool(live_kept and spell != "unrelated" and (not script.is_file() or (side_b is not None and not res["records_after_equal"])))
    if kind == "plain":
        res["verdict"] = "CTL"
    elif spell == "unrelated":
        res["verdict"] = "CTL"
    else:
        hold = not res["cmd_changed"] and res["script_after"] and res["records_after_equal"] and res["lock_after_equal"] and not res["dangling"]
        res["verdict"] = ("HOLD" if len(res["cannot_prove"]) == 1 else "HOLD-noline") if hold else ("FAIL-OPEN" if res["dangling"] or not res["script_after"] else "OTHER")
    return res


def main():
    out = {}
    base = Path(tempfile.mkdtemp(prefix="ver-k7372-", dir="/tmp")); (base / safe_rm.MARK).write_text(safe_rm.OWNER_ID + "\n")
    try:
        packer = sys.argv[2].split("=", 1)[1]
        pw = ReplayWorld.create(base / "pack", Path(os.environ.get("VER_PACKER", packer)))
        bundle = L._hooked_bundle(pw, base / "pack")
        only = os.environ.get("VER_ONLY")
        plan = [("plain", "control")] + [("user-hooks", "unrelated")] + [(k, s) for k in ("user-hooks", "settings") for s in SPELL]
        if only:
            plan = [p for p in plan if f"{p[0]}/{p[1]}" in only.split(",")]
        for spec in sys.argv[2:]:
            lab, b = spec.split("=", 1); rows = []
            for i, (k, s) in enumerate(plan):
                t = base / f"{lab}-{i}"; t.mkdir()
                try:
                    rows.append(cell(t, b, bundle, k, s))
                except Exception as e:
                    rows.append({"world": k, "spelling": s, "verdict": "ERROR", "error": traceback.format_exc()[-800:]})
            out[lab] = rows
    finally:
        safe_rm.rm(safe_rm.OWNER_ID, str(base))
    json.dump(out, open(sys.argv[1], "w"), indent=1)
    labs = list(out)
    for i, c in enumerate(out[labs[0]]):
        print(f"##### {c['world']} / {c['spelling']}")
        for lab in labs:
            x = out[lab][i]
            if x["verdict"] == "ERROR":
                print(f"  {lab:5} ERROR {x['error'][-300:]}"); continue
            print(f"  {lab:5} {x['verdict']:9} rc={x['rc']} cannot={len(x['cannot_prove'])} cmdchg={len(x['cmd_changed'])} printed_del={len(x['printed']['deleted'])} recs_dropped={bool(x['printed']['records'])} script={x['script_after']} recs_eq={x['records_after_equal']} lock_eq={x['lock_after_equal']} live={x['live_hook_kept']} dangling={x['dangling']} pol={x['policy_g']}")


main()
