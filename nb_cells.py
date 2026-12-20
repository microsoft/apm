"""B2 target (5) native-bundle cells. usage: nb_cells.py <world_dir> <OLD apm> <RC apm> <cells csv>"""
import json, os, re, shlex, shutil, signal, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nb_lib import *
W = Path(sys.argv[1]); OLD = Path(sys.argv[2]); RC = Path(sys.argv[3]); CELLS = sys.argv[4].split(",")
# A launcher started in the background (`cmd &` in a non-interactive shell) leaves SIGINT IGNORED, every child inherits it,
# and the CLI then never sees Ctrl-C: timed-SIGINT cells would pass vacuously. Restore the default for every child.
signal.signal(signal.SIGINT, signal.SIG_DFL)
set_grave(W / ".graveyard")
w = World(W); E = w.env
def last(o, n=1): return [l.strip() for l in o.splitlines() if l.strip()][-n:]
def grepl(o, *pats): return [l.strip() for l in o.splitlines() if any(p in l for p in pats)]
def say(*a): print(*a, flush=True)
BAD = ("Traceback", "Error:", "[x]")
LAND = {}
def landed(key, rc): LAND.setdefault(key, []).append(rc not in (0, None))
def land_line(cell, key):
    v = LAND.get(key, []); n = sum(v)
    say(f"{cell} {key}: timed SIGINT landed at {n}/{len(v)} point(s)" + ("" if n or not v else f"\n{cell}-VERDICT {key}: INVALID (timed SIGINT never landed; QL 18:53)"))
    return n > 0 or not v

_bundles = {}
def bundle(producer, shape, archive):
    key = (str(producer), shape, archive)
    if key not in _bundles:
        root = W / ("prod-old" if producer == OLD else "prod-rc"); root.mkdir(exist_ok=True)
        src = root / f"src-{shape}"
        if not src.exists(): source(root, shape)
        _bundles[key] = pack(producer, src, E, archive)
    return _bundles[key]
def rel(p: Path, b: Path) -> str: return os.path.relpath(b, p)

def declare(p: Path, typed: str):
    t = (p / "apm.yml").read_text()
    t += f"dependencies:\n  apm:\n    - {typed}\n" if "dependencies:" not in t else ""
    (p / "apm.yml").write_text(t)

def n1():
    for shape in SHAPES:
        for archive in (False, True):
            refs = {}
            for route in ("explicit", "declared"):
                b = bundle(RC, shape, archive); name = f"nb-{shape}"
                p = w.project(f"n1-{shape}-{'zip' if archive else 'dir'}-{route}"); typed = rel(p, b)
                yml0 = (p / "apm.yml").read_text()
                if route == "explicit": rc, o = run(RC, p, E, "install", typed)
                else: declare(p, typed); commit(p, "declare"); yml0 = (p / "apm.yml").read_text(); rc, o = run(RC, p, E, "install")
                f = native_facts(p, name); us = user_state(p) == expected_user_state()
                yml_delta = [l for l in (p / "apm.yml").read_text().splitlines() if l not in yml0.splitlines()]
                m1 = manifest(p); rf, of = run(RC, p, E, "install", "--frozen"); ra, oa = run(RC, p, E, "audit", "--ci")
                m2 = manifest(p); rr, orr = run(RC, p, E, "install"); m3 = manifest(p)
                tag = f"N1 {shape}/{'zip' if archive else 'dir'}/{route}"
                say(f"{tag} | install rc={rc} last={last(o)} | native claude={f['claude_enabled']} copilot={f['copilot_enabled']} copy={f['copy']} copy_manifest={f['copy_manifest_json']} lock_native_plugin={f['lock_native_plugin']}"
                    f" | loose={f['loose']} loose_mcp={f['loose_mcp']} unresolved={f['unresolved']} | apm.yml +{yml_delta} | user_ok={us}"
                    f" | frozen rc={rf} audit rc={ra} audit_last={last(oa)} bytes_after_frozen_audit={'same' if m2 == m1 else delta(m1, m2)} | rerun rc={rr} last={last(orr)} byte_noop={m3 == m2}")
                for l in grepl(o + of + oa + orr, *BAD): say("    BAD:", l[:220])
                for l in grepl(o, "[!]"): say("    warn:", l[:220])
                refs[route] = sorted(k for k in m3 if not k.startswith("apm_modules"))
            say(f"N1 {shape}/{'zip' if archive else 'dir'} explicit==declared file set: {refs['explicit'] == refs['declared']}", "" if refs['explicit'] == refs['declared'] else delta(dict.fromkeys(refs['explicit'], 1), dict.fromkeys(refs['declared'], 1)))


def norm(t: str) -> str:
    return re.sub(r"apm-[pu]-[0-9a-f]+", "apm-X", t)

def residue(p: Path) -> dict:
    m = {k: v for k, v in manifest(p).items() if not k.startswith("apm_modules") and k != ".apm-local/installation"}
    for k in list(m):
        f = p / k
        if f.is_file() and k.endswith((".json", ".yaml", ".yml")): m[k] = norm(f.read_text()).replace("twin-", "").replace("/dist/", "/").replace("dist", "")
    return m

def twin_of(b: Path) -> Path:
    """The same plugin as a plain local plugin folder: no bundle lock, no root plugin.json."""
    t = b.parent.parent / f"twin-{b.name}"
    if t.exists(): clear(t)
    shutil.copytree(b, t)
    for x in ("apm.lock.yaml", "plugin.json"): clear(t / x)
    return t

def n2():
    """Uninstall by PATH and by PLUGIN NAME on the native route; residue == the native plugin-folder twin (hooked)."""
    ref = {}
    for form in ("path", "name"):
        for shape in ("hooked",) + tuple(x for x in SHAPES if x != "hooked"):
            b = bundle(RC, shape, False); name = f"nb-{shape}"; out = {}
            kinds = (("bundle", b), ("twin", twin_of(b))) if shape == "hooked" else (("bundle", b),)
            for kind, target in kinds:
                p = w.project(f"n2-{form}-{shape}-{kind}"); seed = manifest(p); typed = rel(p, target)
                rc1, o1 = run(RC, p, E, "install", typed); f1 = native_facts(p, name)
                arg = typed if form == "path" else name
                pre = manifest(p); rc2, o2 = run(RC, p, E, "uninstall", arg); f2 = native_facts(p, name); post = manifest(p)
                if form == "name":
                    ok = rc2 == 1 and pre == post and ("Invalid package format" in o2 or "is not installed:" in o2)  # ruled: rc 1, no changes; wording now "<name> is not installed: ..."
                    say(f"N2-ruled name/{shape}/{kind}: {'PASS' if ok else 'FAIL'} (QL 03:06: path is the key, no alias -> rc 1, no changes) rc={rc2} unchanged={pre == post}")
                r = {k.replace(name, "nb-X"): (v.replace(name, "nb-X") if isinstance(v, str) else v) for k, v in residue(p).items()}
                lock = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
                say(f"N2 {form}/{shape}/{kind} | install rc={rc1} native={bool(f1['claude_enabled'])} | `apm uninstall {arg if form == 'name' else '<path>'}` rc={rc2} last={last(o2)} | after: claude_enabled={f2['claude_enabled']} copilot_enabled={f2['copilot_enabled']} copy={f2['copy']} loose={f2['loose']} loose_mcp={f2['loose_mcp']}"
                    f" | user_ok={user_state(p) == expected_user_state()} | apm.yml dep gone={name not in (p / 'apm.yml').read_text()} | residue vs seed {delta(seed, manifest(p))} | lock mentions name={name in lock}")
                for l in grepl(o1 + o2, *BAD): say("    BAD:", l[:220])
                if kind == "twin": ref[form] = r
                else: out[shape] = r
            for sh, r in out.items():
                if form != "path": continue
                same = r == ref[form]
                say(f"N2-ruled path/{sh}: {'PASS' if same else 'FAIL'} residue == hooked native twin: {same}", "" if same else delta(ref[form], r))

def upgrade_project(tag, shape, archive=False, edit=None):
    b = bundle(OLD, shape, archive); p = w.project(tag); typed = rel(p, b)
    rc0, o0 = run(OLD, p, E, "install", typed)
    if edit: (p / edit).write_text((p / edit).read_text() + "user edit\n")
    commit(p, "v1.0.0 install")
    return p, typed, rc0, o0

def switch_lines(o: str) -> list:
    """The ruled audit hint: one [i] line telling the user to run `apm install` to switch a bundle to native."""
    return [l.strip() for l in o.splitlines() if l.strip().startswith("[i]") and "apm install" in l and "native" in l]

def n7_verdict(ra, oa, changed, expect_switch: bool) -> str:
    sw = switch_lines(oa); drift = [l for l in oa.splitlines() if re.search(r"drift detected: \d+ file", l)]
    ok = ra == 0 and not drift and not changed and (len(sw) == 1 if expect_switch else len(sw) == 0)
    return f"N7-ruled {'PASS' if ok else 'FAIL'} (rc={ra} drift_lines={len(drift)} switch_lines={len(sw)} expect={'1' if expect_switch else '0'} bytes_changed={changed}) switch={sw[:1]}"

def n3():
    for shape in SHAPES:
        for archive in ((False, True) if shape == "hooked" else (False,)):
            tag = f"n3-{shape}-{'zip' if archive else 'dir'}"; name = f"nb-{shape}"
            p, typed, rc0, o0 = upgrade_project(tag, shape, archive); f0 = native_facts(p, name); base = manifest(p)
            ra, oa = run(RC, p, E, "audit", "--ci"); after_audit = manifest(p)
            say(f"N7 {shape}/{'zip' if archive else 'dir'} | 1.0.0 install rc={rc0} loose={len(f0['loose'])} loose_mcp={f0['loose_mcp']} | RC audit --ci rc={ra} last={last(oa)} bytes_changed={delta(base, after_audit) if after_audit != base else 'none'} | {n7_verdict(ra, oa, after_audit != base, False)}")
            for l in grepl(oa, "[x]", "[!]", "drift"): say("    audit:", l[:220])
            rc1, o1 = run(RC, p, E, "install", typed); f1 = native_facts(p, name); m1 = manifest(p)
            rc2, o2 = run(RC, p, E, "install", typed); m2 = manifest(p)
            rf, of = run(RC, p, E, "install", "--frozen"); rb, ob = run(RC, p, E, "audit", "--ci")
            say(f"N3 {shape}/{'zip' if archive else 'dir'} | RC install rc={rc1} | native claude={f1['claude_enabled']} copilot={f1['copilot_enabled']} copy={f1['copy']} | loose_left={f1['loose']} loose_mcp_left={f1['loose_mcp']} unresolved={f1['unresolved']}"
                f" | retire={grepl(o1, 'Retired', 'Kept', 'loose install')} | user_ok={user_state(p) == expected_user_state()} | 2nd rc={rc2} byte_noop={m2 == m1} loose_line_2nd={grepl(o2, 'loose install')} | frozen rc={rf} audit rc={rb}")
            for l in grepl(o1 + o2 + of + ob, *BAD): say("    BAD:", l[:220])
            for l in grepl(o1, "[!]"): say("    warn:", l[:220])

def n3b():
    """QL: an explicitly installed UNDECLARED 1.0.0 bundle converges when `apm install <bundle>` is re-run."""
    for shape in SHAPES:
        name = f"nb-{shape}"; p, typed, rc0, o0 = upgrade_project(f"n3b-{shape}", shape); base = manifest(p)
        ra, oa = run(RC, p, E, "install"); fa = native_facts(p, name); ma = manifest(p); rau, oau = run(RC, p, E, "audit", "--ci")
        say(f"N3b(a) {shape} plain RC `apm install` | rc={ra} no_changes={'No changes' in oa} last={last(oa)} | native={fa['claude_enabled']} loose_kept={len(fa['loose'])} bytes_changed={delta(base, ma) if ma != base else 'none'} | audit --ci rc={rau} last={last(oau)}")
        rb, ob = run(RC, p, E, "install", typed); fb = native_facts(p, name); rb2, ob2 = run(RC, p, E, "install", typed); m2 = manifest(p); rb3, ob3 = run(RC, p, E, "install", typed)
        say(f"N3b(b) {shape} RC `apm install <bundle>` | rc={rb} | native claude={fb['claude_enabled']} copilot={fb['copilot_enabled']} | loose_left={fb['loose']} loose_mcp_left={fb['loose_mcp']} unresolved={fb['unresolved']} | retire={grepl(ob, 'Retired', 'Kept')} | user_ok={user_state(p) == expected_user_state()} | rerun byte_noop={manifest(p) == m2}")
        for l in grepl(oa + oau + ob + ob2, *BAD): say("    BAD:", l[:220])

def n3c():
    """QL: a bundle DECLARED in apm.yml under 1.0.0 converges on a plain RC `apm install`."""
    for shape in SHAPES:
        for archive in (False,):  # 1.0.0 cannot declare an archive path (new in 1.0.1)
            name = f"nb-{shape}"; b = bundle(OLD, shape, archive); p = w.project(f"n3c-{shape}-{'zip' if archive else 'dir'}"); typed = rel(p, b)
            declare(p, typed); commit(p, "declare")
            rc0, o0 = run(OLD, p, E, "install"); f0 = native_facts(p, name); commit(p, "v1.0.0 install"); base = manifest(p)
            rao, oao = run(OLD, p, E, "audit", "--ci"); ra, oa = run(RC, p, E, "audit", "--ci"); mau = manifest(p)
            say(f"N7c {shape} declared 1.0.0 tree | v1.0.0 audit --ci rc={rao} {last(oao)} | RC audit --ci rc={ra} {last(oa)} | audit wrote bytes={mau != base} | {n7_verdict(ra, oa, mau != base, shape != 'hooked')}")
            for l in grepl(oa, "drift", "Run ", "apm install", "remed", "fix", "Diffing", "Replay"): say("    RC audit:", l[:300])
            ed = ".claude/skills/t/SKILL.md"
            if (p / ed).is_file():
                (p / ed).write_text((p / ed).read_text() + "real drift\n")
                reo, oeo = run(OLD, p, E, "audit", "--ci"); rer, oer = run(RC, p, E, "audit", "--ci")
                named = lambda o: any(ed in l or "skills/t/SKILL.md" in l for l in o.splitlines() if "drift" in l.lower() or ed in l)
                dl = [l for l in oer.splitlines() if re.search(r'drift detected: \d+ file', l)]; only = bool(dl) and re.search(r"drift detected: 1 file", dl[0]) is not None and "t/SKILL.md" in dl[0]
                say(f"N7c {shape} real-drift leg (edited {ed}) | v1.0.0 audit rc={reo} names_file={named(oeo)} | RC audit rc={rer} names_file={named(oer)} exactly_that_file={only} | {'PASS' if rer == 1 and only else 'CHECK'} | {[x[:200] for x in dl[:1]]}")
                subprocess.run(["git", "checkout", "-q", "--", ed], cwd=p)
            else:
                say(f"N7c {shape} real-drift leg: no loose {ed} on the 1.0.0 tree (native on 1.0.0); edit-leg uses the plugin copy")
                pc = next(iter(sorted((p / ".agents/plugins").rglob("SKILL.md"))), None)
                if pc:
                    pc.write_text(pc.read_text() + "real drift\n"); rel_pc = pc.relative_to(p).as_posix()
                    reo, oeo = run(OLD, p, E, "audit", "--ci"); rer, oer = run(RC, p, E, "audit", "--ci")
                    say(f"N7c {shape} real-drift leg (edited {rel_pc}) | v1.0.0 audit rc={reo} names={rel_pc in oeo or pc.name in oeo} | RC audit rc={rer} names={rel_pc in oer} | {grepl(oer, 'drift')[:2]}")
                    subprocess.run(["git", "checkout", "-q", "--", rel_pc], cwd=p)
            r1, o1 = run(RC, p, E, "install"); f1 = native_facts(p, name); m1 = manifest(p)
            for l in grepl(o1, "native", "Retired", "Removed", "Kept", "[!]"): say("    RC install:", l[:240])
            r2, o2 = run(RC, p, E, "install"); m2 = manifest(p); rf, of = run(RC, p, E, "install", "--frozen"); rb, ob = run(RC, p, E, "audit", "--ci")
            tag = f"N3c {shape}/{'zip' if archive else 'dir'}"
            say(f"{tag} | 1.0.0 declared install rc={rc0} native={bool(f0['claude_enabled'])} loose={len(f0['loose'])} loose_mcp={f0['loose_mcp']} | RC audit --ci on 1.0.0 tree rc={ra} {last(oa)}"
                f" | RC plain install rc={r1} last={last(o1)} | native claude={f1['claude_enabled']} copilot={f1['copilot_enabled']} copy={f1['copy']} | loose_left={f1['loose']} loose_mcp_left={f1['loose_mcp']} unresolved={f1['unresolved']}"
                f" | retire={grepl(o1, 'Retired', 'Kept')} | user_ok={user_state(p) == expected_user_state()} | 2nd rc={r2} byte_noop={m2 == m1} | frozen rc={rf} audit rc={rb}")
            for l in grepl(oa + o1 + o2 + of + ob, *BAD): say("    BAD:", l[:220])

def n5():
    for shape in ("hooked", "plain"):
        edit = ".claude/skills/t/SKILL.md"; name = f"nb-{shape}"
        p, typed, rc0, o0 = upgrade_project(f"n5-{shape}", shape, edit=edit); edited = (p / edit).read_bytes()
        rc1, o1 = run(RC, p, E, "install", typed); f1 = native_facts(p, name)
        kept = (p / edit).is_file() and (p / edit).read_bytes() == edited
        rc2, o2 = run(RC, p, E, "install", typed)
        say(f"N5 {shape} | RC install rc={rc1} | edited file kept byte-identical={kept} | named={grepl(o1, 'SKILL.md', 'Kept', 'kept', 'edited')} | native={f1['claude_enabled']} loose_left={f1['loose']} | 2nd rc={rc2} named again={grepl(o2, 'Kept', 'kept', 'edited')} | user_ok={user_state(p) == expected_user_state()}")
        for l in grepl(o1, "[!]", "[i] Retired", "Kept"): say("    out:", l[:240])

def snap(d: Path) -> Path:
    s = d.parent / (d.name + ".snap"); clear(s); shutil.copytree(d, s, symlinks=True, ignore=shutil.ignore_patterns("*.lock")); return s
def restore(d: Path, s: Path):
    clear(d); shutil.copytree(s, d, symlinks=True, ignore=shutil.ignore_patterns("*.lock"))

def home_state():
    """HOME/.claude facts; known_marketplaces.json lastUpdated is a timestamp, so it is dropped."""
    out = {}
    for k, v in manifest(w.home / ".claude").items():
        f = w.home / ".claude" / k
        if f.is_file() and k.endswith(".json"):
            out[k] = re.sub(r'"lastUpdated": "[^"]*"', '"lastUpdated": "T"', f.read_text())
        else: out[k] = v
    return out

def sigint_series(tag, p, argv, delays, rerun_argv):
    def mf(q): return {k: v for k, v in manifest(q).items() if k != ".apm-local/installation"}  # per-install random record (QL/VER 19:26)
    ps, hs = snap(p), snap(w.home)
    rc, o = run(RC, p, E, *argv); ref = mf(p); refh = home_state()
    say(f"N4 {tag} reference rc={rc} last={last(o)}")
    for d in delays:
        restore(p, ps); restore(w.home, hs)
        pr = subprocess.Popen([str(RC), *argv], cwd=p, env=E, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(d); pr.send_signal(signal.SIGINT)
        try: out, _ = pr.communicate(timeout=120)
        except subprocess.TimeoutExpired: pr.kill(); out = "HUNG"
        landed(f"N4 {tag}", pr.returncode)
        mid = mf(p); state = "none" if mid == mf(ps) else ("full" if mid == ref else "PARTIAL " + str(delta(ref, mid))[:300])
        us = user_state(p) == expected_user_state()
        r2, o2 = run(RC, p, E, *rerun_argv); a2 = mf(p); r3, o3 = run(RC, p, E, *rerun_argv); a3 = mf(p)
        conv = a2 == ref and home_state() == refh
        say(f"N4 {tag} d={d} sigint_rc={pr.returncode} last={last(out)} state={state} user_ok={us} | rerun rc={r2} converged={conv} idempotent={a2 == a3}" + ("" if conv else f" diff={delta(ref, a2)}"))
        for l in grepl(out + o2, *BAD): say("    BAD:", l[:220])
    land_line("N4", f"N4 {tag}")
    restore(p, ps); restore(w.home, hs)

def n4():
    b = bundle(RC, "hooked", False); p = w.project("n4-n1"); typed = rel(p, b)
    sigint_series("mid-N1 hooked/dir explicit", p, ["install", typed], (0.4, 0.7, 1.0, 1.3, 1.6, 2.0, 2.5), ["install", typed])
    p, typed, rc0, o0 = upgrade_project("n4-n3", "hooked")
    sigint_series("mid-N3 hooked/dir", p, ["install", typed], (0.4, 0.7, 1.0, 1.3, 1.6, 2.0, 2.5), ["install", typed])

def approve_targets(o: str) -> list:
    """Every concrete `apm approve [-g] <x>` the CLI prints (quoted key or bare path), not placeholders or flags."""
    out = []
    for m in re.finditer(r"apm approve (?:-g )?(?:'([^']+)'|([^\s'|<]+))", o):
        t = m.group(1) or m.group(2)
        if t and not t.startswith("-") and t not in out: out.append(t)
    return out

def strays(*roots):
    return sorted(str(x.relative_to(r)) for r in roots for x in r.rglob("apm-atomic-*"))

def sweep(tag, binary, p, argv, delays, rerun_bin):
    ps, hs = snap(p), snap(w.home); base = manifest(p)
    rc, o = run(rerun_bin, p, E, *argv); ref = manifest(p)
    for d in delays:
        restore(p, ps); restore(w.home, hs)
        pr = subprocess.Popen([str(binary), *argv], cwd=p, env=E, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(d); pr.send_signal(signal.SIGINT)
        try: out, _ = pr.communicate(timeout=120)
        except subprocess.TimeoutExpired: pr.kill(); out = "HUNG"
        landed(f"N4X {tag}", pr.returncode)
        mid = manifest(p); s0 = strays(p, w.home)
        cls = "none" if mid == base else ("full" if mid == ref else "PARTIAL")
        r2, o2 = run(rerun_bin, p, E, *argv); a2 = manifest(p); s1 = strays(p, w.home)
        say(f"N4X {tag} d={d:.2f} rc={pr.returncode} last={last(out)} state={cls} strays_after_sigint={s0} | rerun rc={r2} converged={a2 == ref} strays_after_rerun={s1}" + (f" | partial_vs_base={delta(base, mid)}" if cls == "PARTIAL" else ""))
    land_line("N4X", f"N4X {tag}")
    restore(p, ps); restore(w.home, hs)

def n4x():
    ds = [round(0.45 + 0.05 * i, 2) for i in range(10)]
    p, typed, rc0, o0 = upgrade_project("n4x-n3", "hooked")
    sweep("RC mid-N3 hooked", RC, p, ["install", typed], ds + ds, RC)
    b = bundle(OLD, "hooked", False); q = w.project("n4x-old"); typed = rel(q, b)
    sweep("v1.0.0 mid-install hooked", OLD, q, ["install", typed], ds + ds, OLD)


def _scope_state(ww, root, user):
    """Normalized durable state of the scope: random installation ids and catalog timestamps dropped."""
    m = {}
    skip_dirs = ("Library", ".cache") if user else (".git",)
    for k, v in manifest(root, skip=skip_dirs).items():
        if k.endswith(".apm-local/installation") or "/apm_modules/" in "/" + k or k.startswith("apm_modules") or "/cache/" in "/" + k: continue
        if k.endswith(".apm-lifecycle.lock") or k.startswith((".apm/deployment-receipts", ".apm/previous")): continue  # inode/birth-time bound; restore by copy changes them
        f = root / k
        if f.is_file() and k.endswith(".json"):
            m[k] = re.sub(r'"lastUpdated": "[^"]*"', '"lastUpdated": "T"', f.read_text(errors="replace"))
        else: m[k] = v
    if not user:
        for k, v in home_claude(ww).items(): m["~/.claude/" + k] = v
    return m

def home_claude(ww):
    out = {}
    for k, v in manifest(ww.home / ".claude").items():
        f = ww.home / ".claude" / k
        out[k] = re.sub(r'"lastUpdated": "[^"]*"', '"lastUpdated": "T"', f.read_text(errors="replace")) if f.is_file() and k.endswith(".json") else v
    return out

def _registered_once(root, name):
    s = root / ".claude/settings.json"; en = [k for k, v in enabled(s).items() if k.startswith(name + "@") and v] if s.is_file() else []
    cats = list(root.rglob(".claude-plugin/marketplace.json"))
    entries = sum(1 for c in cats if "plugins/" not in str(c.relative_to(root)).split(".claude-plugin")[0][-8:] or True
                  for e in (json.loads(c.read_text()).get("plugins") or []) if e.get("name") == name)
    return len(en), entries

def n4b():
    """QL N4b: SIGINT sweep (20 points) across a FRESH native `apm install <bundle>`; project and -g; hooked + mcp."""
    st0, stp, npts = (float(x) for x in os.environ.get("N4B_DS", "0.30,0.115,20").split(","))
    ds = [round(st0 + stp * i, 3) for i in range(int(npts))]
    for scope in [x for x in ("project", "user") if x in os.environ.get("N4B_SCOPES", "project,user")]:
        for shape in ("hooked", "mcp"):
            ww = World(W / f"n4b-{scope}-{shape}"); e = ww.env; name = f"nb-{shape}"
            src = source(ww.root, shape); b = pack(RC, src, e, False)
            if scope == "project":
                root = ww.project("proj"); cwd = root; argv = ["install", rel(root, b)]
            else:
                write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"); root = ww.home; cwd = ww.root; argv = ["install", "-g", str(b)]
            seed_root = snap(root); seed_home = snap(ww.home) if scope == "project" else None
            def reset_all():
                restore(root, seed_root)
                if seed_home: restore(ww.home, seed_home)
            base = _scope_state(ww, root, scope == "user")
            rc, o = run(RC, cwd, e, *argv); ref = _scope_state(ww, root, scope == "user"); regs = _registered_once(root, name)
            acwd = ww.home / ".apm" if scope == "user" else root
            ra, oa = run(RC, acwd, e, "audit", "--ci")
            say(f"N4b {scope}/{shape} reference rc={rc} registered(enabled,catalog)={regs} audit rc={ra}")
            for d in ds:
                reset_all()
                pr = subprocess.Popen([str(RC), *argv], cwd=cwd, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                time.sleep(d); pr.send_signal(signal.SIGINT)
                try: out, _ = pr.communicate(timeout=120)
                except subprocess.TimeoutExpired: pr.kill(); out = "HUNG"
                landed(f"N4b {scope}/{shape}", pr.returncode)
                torn = _scope_state(ww, root, scope == "user")
                cls = "none" if torn == base else ("full" if torn == ref else "PARTIAL")
                ra, oa = run(RC, acwd, e, "audit", "--ci")
                truthful = (ra == 0) if cls in ("none", "full") else (ra != 0)
                sa = strays(root, ww.root)
                r2, o2 = run(RC, cwd, e, *argv); after = _scope_state(ww, root, scope == "user"); regs2 = _registered_once(root, name)
                conv = after == ref and regs2 == regs; s2 = [x for x in strays(root, ww.root) if "apm-atomic-" not in x]; sa2 = strays(root, ww.root)
                bad = cls == "PARTIAL" and ra == 0
                say(f"N4b {scope}/{shape} d={d:.2f} sigint_rc={pr.returncode} last={last(out)} torn={cls} | audit rc={ra} truthful={truthful}"
                    f"{' AUDIT-LIES' if bad else ''} | rerun rc={r2} converged={conv} registered={regs2} strays_after_sigint={sa} atomic_strays_after_rerun={sa2} non_atomic_strays_after_rerun={s2}"
                    + (f" | torn_vs_base={ {k: v[:6] for k, v in delta(base, torn).items() if v} }" if cls == "PARTIAL" else "")
                    + ("" if conv else f" | rerun_vs_ref={ {k: v[:6] for k, v in delta(ref, after).items() if v} }"))
                if cls == "PARTIAL": say("    audit:", " / ".join(grepl(oa, "[x]", "drift detected:", "missing", "incomplete"))[:300])
                for l in grepl(out + o2, "Traceback"): say("    BAD:", l[:200])
            land_line("N4b", f"N4b {scope}/{shape}")
            reset_all(); clear(seed_root)
            if seed_home: clear(seed_home)

def lock_x(p: Path, name: str) -> dict:
    """The lock row of *name*: content_hash, native fingerprint, deployed_file_hashes (text parse)."""
    t = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
    dep = t.split("\ndeployments:")[0]; blocks = re.split(r"\n- repo_url: ", dep)
    blk = next((b for b in blocks if re.search(rf"\n  name: {re.escape(name)}\n", b)), "")
    ch = re.search(r"\n  content_hash: (\S+)", blk); fp = re.search(r"\n    fingerprint: (\S+)", blk)
    fh = dict(re.findall(r"\n    (\.[^:]+): (sha256:\S+)", blk.split("\n  source:")[0]))
    return {"content_hash": ch.group(1) if ch else None, "fingerprint": fp.group(1) if fp else None, "file_hashes": fh}

def deps_names(binary, p: Path, name: str) -> dict:
    rc, o = run(binary, p, E, "deps", "list")
    row = next((l for l in o.splitlines() if f"_local/{name}-" in l), "")
    cells = [c.strip() for c in row.strip("|").split("|")] if row else []
    return {"rc": rc, "row": bool(row), "instructions": cells[4] if len(cells) > 4 else None,
            "native_line": any("native plugin" in l and name in l for l in o.splitlines())}

def d1(p: Path) -> dict:
    """D1 instruction renderings: .claude/rules + .github/instructions, relpath -> sha256."""
    return {k: v for k, v in manifest(p).items() if k.startswith((".claude/rules/", ".github/instructions/")) and v != "D"}

def lock_row(p: Path, name: str) -> str:
    """Raw lock text that belongs to *name*: its dependencies block + deployments owned by it."""
    t = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
    dep, _, dpl = t.partition("\ndeployments:")
    blk = next((b for b in re.split(r"\n- repo_url: ", dep) if re.search(rf"\n  name: {re.escape(name)}\n", b)), "")
    lp = re.search(r"\n  local_path: (\S+)", blk); owner = lp.group(1) if lp else "\0"
    mine = [d for d in re.split(r"\n- kind: ", dpl) if f"active_owner: {owner}" in d]
    return blk + "\n--deployments--\n" + "\n".join(mine)

def xstate(p: Path, name: str, slot: str) -> dict:
    return {"modules": manifest(p / "apm_modules/_local" / slot) if (p / "apm_modules/_local" / slot).exists() else {},
            "plugin": manifest(p / ".agents/plugins" / name) if (p / ".agents/plugins" / name).exists() else {},
            "d1": d1(p), "lock": lock_row(p, name)}

def xmsgs(o: str) -> list:
    return [re.sub(r"apm_drift_\w+", "apm_drift_X", re.sub(r"\d+\.\d+s", "Ns", l.strip())) for l in o.splitlines() if l.strip().startswith(("[x]", "[!]", "|")) and ("[x]" in l or "[!]" in l)]

def n11():
    """QL 07:00 ruling (A): an unrelated uninstall leaves a CHANGED native survivor alone; the next plain
    install converges it. Native X (inst) + unrelated Y; X rebuilt in place CHANGED; `apm uninstall <Y>`.
    PASS (RC): (1) uninstall rc 0, X registered; (2) X modules copy, plugin copy, D1, lock row byte-identical
    to just before the uninstall; (3) frozen + audit same rc + messages as before; (4) plain install
    converges: D1 == fresh CHANGED, lock == fresh install of the same CHANGED bundle, frozen/audit rc 0,
    rerun byte no-op; user intact. FAIL = any half-state. v1.0.0 = control (OBSERVED).
    N11nn: the same sequence with a NON-native (copilot-only) local bundle: RC == main 970ee2ed byte for byte."""
    name = "nb-inst"; slot = "nb-inst-1.0.0"
    def build(root, body, t):
        src = source(root, "inst", body)
        write(src / ".apm/skills/t/SKILL.md", f"---\nname: t\ndescription: inst second\n---\nSecond {t}.\n")
        return src
    for bl, binary in (("RC", RC), ("v1.0.0", OLD)):
        fresh = {}
        for ver, body in (("ORIGINAL", "Use tabs. ORIGINAL\n"), ("CHANGED", "Use spaces. CHANGED\n")):
            src = build(W / f"n11-{bl}-ref-src-{ver}", body, ver); b = pack(binary, src, E, False)
            r = w.project(f"n11-{bl}-ref-{ver}"); rr, orr = run(binary, r, E, "install", rel(r, b)); fresh[ver] = d1(r)
            say(f"N11 {bl} reference fresh {ver} rc={rr} native={bool(native_facts(r, name)['claude_enabled'])} d1={sorted(fresh[ver])}")
        for route in ("explicit", "declared"):
            sx = build(W / f"n11-{bl}-x-{route}", "Use tabs. ORIGINAL\n", "ORIGINAL"); bx = pack(binary, sx, E, False)
            sy = W / f"n11-{bl}-y"; by = (sy / "src-plain" / "dist").exists() and next((sy / "src-plain" / "dist").iterdir()) or pack(binary, source(sy, "plain"), E, False)
            p = w.project(f"n11-{bl}-{route}"); tx, ty = rel(p, bx), rel(p, by)
            if route == "declared":
                (p / "apm.yml").write_text((p / "apm.yml").read_text() + f"dependencies:\n  apm:\n    - {tx}\n    - {ty}\n"); commit(p, "declare X+Y")
                r1, o1 = run(binary, p, E, "install")
            else:
                ra_, oa_ = run(binary, p, E, "install", tx); rb_, ob_ = run(binary, p, E, "install", ty); r1, o1 = (ra_, rb_), oa_ + ob_
            f1 = native_facts(p, name)
            say(f"N11 {bl} {route} install X+Y rc={r1} | X native={bool(f1['claude_enabled'])} d1==fresh ORIGINAL={d1(p) == fresh['ORIGINAL']}")
            for l in grepl(o1, *BAD): say("    BAD:", l[:220])
            sx = build(W / f"n11-{bl}-x-{route}", "Use spaces. CHANGED\n", "CHANGED"); bx2 = pack(binary, sx, E, False); assert bx2 == bx, (bx2, bx)
            m0 = manifest(p); rf0, of0 = run(binary, p, E, "install", "--frozen"); ra0, oa0 = run(binary, p, E, "audit", "--ci")
            s0 = xstate(p, name, slot); m0b = manifest(p)
            say(f"N11 {bl} {route} before uninstall (X CHANGED on disk): frozen rc={rf0} {xmsgs(of0)[:2]} | audit rc={ra0} {xmsgs(oa0)[:2]} | checks wrote bytes={m0 != m0b}")
            r2, o2 = run(binary, p, E, "uninstall", ty); f2 = native_facts(p, name); s1 = xstate(p, name, slot); yml = (p / "apm.yml").read_text()
            rf1, of1 = run(binary, p, E, "install", "--frozen"); ra1, oa1 = run(binary, p, E, "audit", "--ci")
            c1 = r2 == 0 and bool(f2["claude_enabled"]) and ty not in yml and tx in yml
            c2 = s1 == s0
            c3 = rf1 == rf0 and ra1 == ra0 and xmsgs(of1) == xmsgs(of0) and xmsgs(oa1) == xmsgs(oa0)
            say(f"N11 {bl} {route} `apm uninstall <Y>` rc={r2} last={last(o2, 2)} | (1) X registered={bool(f2['claude_enabled'])} Y gone={ty not in yml} -> {c1}"
                f" | (2) unchanged: modules={s1['modules'] == s0['modules']} plugin={s1['plugin'] == s0['plugin']} d1={s1['d1'] == s0['d1']} lock_row={s1['lock'] == s0['lock']} (d1_after={sorted(s1['d1'])}) -> {c2}"
                f" | (3) frozen rc {rf0}->{rf1} audit rc {ra0}->{ra1} same msgs={xmsgs(of1) == xmsgs(of0) and xmsgs(oa1) == xmsgs(oa0)} -> {c3}")
            if not c3: say("    msgs before:", xmsgs(of0)[:3], xmsgs(oa0)[:3]); say("    msgs after :", xmsgs(of1)[:3], xmsgs(oa1)[:3])
            for l in grepl(o2, *BAD): say("    BAD:", l[:220])
            rn, on = run(binary, p, E, "install"); f3 = native_facts(p, name); d3 = d1(p); lx = lock_x(p, name)
            rq = w.project(f"n11-{bl}-{route}-refC"); rqc, oqc = run(binary, rq, E, "install", rel(rq, bx)); lq = lock_x(rq, name)
            rf2, of2 = run(binary, p, E, "install", "--frozen"); ra2, oa2 = run(binary, p, E, "audit", "--ci"); m3 = manifest(p)
            rr2, orr2 = run(binary, p, E, "install"); m4 = manifest(p); dl = deps_names(binary, p, name)
            c4 = rn == 0 and d3 == fresh["CHANGED"] and lx == lq and lx["content_hash"] is not None and rf2 == 0 and ra2 == 0 and m4 == m3 and bool(f3["claude_enabled"])
            say(f"N11 {bl} {route} then plain `apm install` rc={rn} last={last(on)} | (4) D1==fresh CHANGED={d3 == fresh['CHANGED']} lock==fresh same CHANGED bundle={lx == lq} X registered={bool(f3['claude_enabled'])} | frozen rc={rf2} audit rc={ra2} | rerun rc={rr2} byte_noop={m4 == m3} | deps list {dl} -> {c4}")
            for l in grepl(on + of2 + oa2 + orr2, *BAD): say("    BAD:", l[:220])
            us = user_state(p) == expected_user_state(); ok = c1 and c2 and c3 and c4 and us
            tagv = "" if bl == "RC" else " [control: OBSERVED]"
            say(f"N11-VERDICT {bl} {route}: {'PASS' if ok else 'FAIL'}{tagv} [QL 07:00 (A)] (1)={c1} (2)={c2} (3)={c3} (4)={c4} user_ok={us}")
        sa = build(W / f"n11s-{bl}-a", "Use tabs. ORIGINAL\n", "ORIGINAL"); ba = pack(binary, sa, E, False)
        sb = build(W / f"n11s-{bl}-b", "Use spaces. CHANGED\n", "CHANGED"); bb = pack(binary, sb, E, False)
        p = w.project(f"n11s-{bl}"); ta, tb = rel(p, ba), rel(p, bb)
        r1, o1 = run(binary, p, E, "install", ta); r2, o2 = run(binary, p, E, "install", tb); yml = (p / "apm.yml").read_text(); pre = manifest(p)
        r3, o3 = run(binary, p, E, "uninstall", ta); post = manifest(p)
        say(f"N11-side {bl} install A rc={r1}, install B (same slot) rc={r2} | apm.yml has A={ta in yml} B={tb in yml} | `apm uninstall <A path>` rc={r3} unchanged={pre == post} msg={grepl(o3, '[x]', '[!]')[:2]}")
    n11nn()

def n11nn():
    """QL 07:00: NON-native survivor: RC == main 970ee2ed byte for byte (main's #4446 restage), every step.
    Legs: explicit copilot-only bundle (loose on both); declared copilot-only bundle (RC goes native at install
    under D6=B -> reported, not comparable); declared local SOURCE package dir (non-bundle) in [claude, copilot].
    .apm-local/installation (per-project install record) is excluded from the byte compare."""
    main = os.environ.get("NB_MAIN_APM")
    if not main: say("N11nn SKIPPED: NB_MAIN_APM not set"); return
    base = W / "n11nn"; bdir = base / "bundles"
    def tree(p): return {k: v for k, v in manifest(p).items() if k != ".apm-local/installation"}
    for leg, targets, kind in (("explicit-bundle", "copilot", "bundle"), ("declared-bundle", "copilot", "bundle"), ("declared-srcdir", "claude, copilot", "srcdir")):
        sx = source(bdir / leg / "x", "inst", "Use tabs. ORIGINAL\n"); sy = source(bdir / leg / "y", "plain")
        bx, by = (pack(RC, sx, E, False), pack(RC, sy, E, False)) if kind == "bundle" else (sx, sy)
        ps = {}
        for bl in ("RC", "main"):
            p = base / leg / bl / "proj"; p.parent.mkdir(parents=True, exist_ok=True)
            q = w.project(f"n11nn-{leg}-{bl}"); shutil.move(str(q), str(p))
            (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("targets: [claude, copilot]", f"targets: [{targets}]")); w.trust_dialog(p); commit(p, "targets")
            ps[bl] = p
        steps = {bl: [] for bl in ps}
        def step(label, *args):
            for bl, p in ps.items():
                rc, o = run(RC if bl == "RC" else Path(main), p, E, *args)
                tp = tree(p); sanc = {k for k in tp if leg.startswith("declared") and (k.startswith((".github/instructions", ".claude/rules")) or re.match(r"apm_modules/_local/[^/]+/\.apm/instructions", k))}
                steps[bl].append((label, rc, [re.sub(r"\d+\.\d+s", "Ns", l) for l in last(o, 2)], tp, lock_norm(p, sanc)))  # sanctioned rows dropped on BOTH sides
        if leg.startswith("declared"):
            for p in ps.values():
                (p / "apm.yml").write_text((p / "apm.yml").read_text() + f"dependencies:\n  apm:\n    - {rel(p, bx)}\n    - {rel(p, by)}\n"); commit(p, "declare")
            step("install", "install")
        else:
            step("install X", "install", rel(ps["RC"], bx)); step("install Y", "install", rel(ps["RC"], by))
        rc_native = bool(native_facts(ps["RC"], "nb-inst")["copilot_enabled"] or native_facts(ps["RC"], "nb-inst")["claude_enabled"])
        sx = source(bdir / leg / "x", "inst", "Use spaces. CHANGED\n")
        if kind == "bundle": bx2 = pack(RC, sx, E, False); assert bx2 == bx
        step("uninstall Y", "uninstall", rel(ps["RC"], by)); step("frozen", "install", "--frozen"); step("audit", "audit", "--ci")
        step("plain install", "install"); step("frozen2", "install", "--frozen"); step("audit2", "audit", "--ci")
        oks = []
        for (lab, rc_r, o_r, m_r, l_r), (_, rc_m, o_m, m_m, l_m) in zip(steps["RC"], steps["main"]):
            dd = delta({k: v for k, v in m_m.items() if k != "apm.lock.yaml"}, {k: v for k, v in m_r.items() if k != "apm.lock.yaml"})
            if json.dumps(l_r, sort_keys=True, default=str) != json.dumps(l_m, sort_keys=True, default=str): dd["changed"] = dd["changed"] + ["apm.lock.yaml (beyond sanctioned rows)"]
            ok2 = lambda k: leg.startswith("declared") and (k == ".gitattributes" or k.startswith(".github/instructions") or k.startswith(".claude/rules") or re.match(r"apm_modules/_local/[^/]+/\.apm/instructions", k))
            other = {k: [x for x in v if not ok2(x)] for k, v in dd.items()}
            same = not any(other.values()); oks.append(same and rc_r == rc_m)
            say(f"N11nn {leg} {lab}: rc RC={rc_r} main={rc_m} | tree == main (sanctioned #2 on the declared route)={same} | out RC={o_r[-1:]} main={o_m[-1:]}" + ("" if same else f" | other delta main->RC {other}"))
        if rc_native:
            say(f"N11nn-VERDICT {leg}: N/A (RC registers X natively at install under D6=B; not a non-native survivor) all_steps_equal={all(oks)}")
        else:
            say(f"N11nn-VERDICT {leg}: {'PASS' if all(oks) else 'FAIL'} (non-native survivor: RC == main 970ee2ed, same rc + byte-equal tree after every step)")

def claude_lines(o: str) -> list:
    """Output lines naming claude as a harness (ignores the claude-plugin format token and .claude-plugin paths)."""
    return [l.strip()[:200] for l in o.splitlines() if re.search(r"(?<![.\w-])claude(?![\w-])", l, re.I)]

def lock_norm(p: Path, allowed: set):
    """Structural lock compare: drop per-run noise (packed_at), project ids, and rows for *allowed* paths."""
    import yaml
    f = p / "apm.lock.yaml"
    if not f.exists(): return None
    def scrub(x):
        if isinstance(x, dict): return {k: scrub(v) for k, v in x.items() if k != "packed_at"}
        if isinstance(x, list): return [scrub(v) for v in x]
        if isinstance(x, str): return re.sub(r"apm-[pu]-[0-9a-f]+", "apm-X", x)
        return x
    d = scrub(yaml.safe_load(f.read_text()) or {})
    for dep in d.get("dependencies") or []:
        if "deployed_files" in dep:
            dep["deployed_files"] = [x for x in dep["deployed_files"] if x not in allowed]
            if not dep["deployed_files"]: del dep["deployed_files"]
        if "deployed_file_hashes" in dep:
            dep["deployed_file_hashes"] = {k: v for k, v in dep["deployed_file_hashes"].items() if k not in allowed}
            if not dep["deployed_file_hashes"]: del dep["deployed_file_hashes"]
    if "deployments" in d:
        d["deployments"] = [x for x in d["deployments"] or [] if x.get("value") not in allowed]
        if not d["deployments"]: del d["deployments"]
    return d

def cmp_main(pr: Path, pm: Path, route: str, team: set) -> tuple:
    """RC vs main byte compare with QL 07:57 sanctioned delta #2: on the DECLARED route the RC may add the bundle's
    instruction files for TEAM targets (.github/instructions for copilot; .claude/rules only if claude is a team target)
    plus their lock rows. Returns (ok, allowed_extra, other_delta, lock_ok)."""
    tr, tm = tree_norm(pr), tree_norm(pm); tr.pop("apm.lock.yaml", None); tm.pop("apm.lock.yaml", None)
    dl = delta(tm, tr); allowed = set()
    if route == "declared":
        for k in dl["added"]:
            if ("copilot" in team and (k == ".github/instructions" or k.startswith(".github/instructions/"))) or \
               ("claude" in team and (k == ".claude/rules" or k.startswith(".claude/rules/"))) or \
               re.fullmatch(r"apm_modules/_local/[^/]+/\.apm/instructions(/[^/]+\.instructions\.md)?", k): allowed.add(k)
    d3 = [x for x in os.environ.get("NB_DELTA3", "apm_modules/.local-bundle-pending.json").split(",") if x]  # QL 08:32 delta #3 (f0c6: local_bundle_pending.py:20)
    for k in dl["added"] + dl["changed"]:
        if any(k == x or k.startswith(x.rstrip("/") + "/") for x in d3): allowed.add(k)
    if any(not k.startswith("apm_modules") for k in allowed) and ".gitattributes" in dl["added"] + dl["changed"]: allowed.add(".gitattributes")  # marks the sanctioned files as generated
    other = {"added": [k for k in dl["added"] if k not in allowed], "removed": dl["removed"], "changed": [k for k in dl["changed"] if k not in allowed]}
    lock_ok = lock_norm(pr, allowed) == lock_norm(pm, set())
    ok = not other["added"] and not other["removed"] and not other["changed"] and lock_ok
    return ok, sorted(allowed), other, lock_ok

def instr_bytes(p: Path) -> dict:
    return {k: v for k, v in manifest(p).items() if (k.startswith(".github/instructions/") or k.startswith(".claude/rules/")) and v != "D"}

def tree_norm(p: Path) -> dict:
    """relpath -> sha of content with per-project ids normalized; skips .git, apm.yml, the install record."""
    import hashlib
    out = {}
    for f in sorted(p.rglob("*")):
        r = f.relative_to(p).as_posix()
        if r.split("/")[0] == ".git" or r in ("apm.yml", ".apm-local/installation"): continue
        if f.is_symlink(): out[r] = "L:" + os.readlink(f); continue
        if f.is_dir(): out[r] = "D"; continue
        b = f.read_bytes()
        if f.name == "apm.lock.yaml": b = re.sub(rb"(?m)^\s*packed_at:.*\n", b"", b)  # f0c6: per-run noise
        try: b = re.sub(r"apm-[pu]-[0-9a-f]+", "apm-X", b.decode()).encode()
        except UnicodeDecodeError: pass
        out[r] = hashlib.sha256(b).hexdigest()[:16]
    return out

def yml_deps(p: Path) -> list:
    return sorted(re.findall(r"^\s*- (\S+)\s*$", (p / "apm.yml").read_text(), re.M))

ALLOW_6823 = os.environ.get("NB_ALLOW_6823", "1") == "1"  # QL 07:24 ruling: ACCEPTED (record 7881794698)

def allowed_claude_line(l: str, native: bool, personal: bool) -> bool:
    """QL 07:17 allowances for RC-only claude lines in a [copilot]-only project."""
    if not personal: return False
    if native and re.search(r"Not deploying \S+ to your claude: it is a native plugin", l): return True
    if native and "claude -p runs" in l and "installed as a native plugin" in l: return True
    if not native and "${CLAUDE_PLUGIN_ROOT}" in l and ("Skipped MCP server" in l or "Skipped packed bundle file" in l): return True
    return False

def n13():
    """QL 07:18 (i) ruling: loose when claude isn't targeted. Two worlds (personal ~/.claude; NO claude anywhere).
    [copilot]-only: RC == main 970ee2ed PER ROUTE byte for byte (tree/lock + apm.yml text), all shapes (hooked's
    explicit-loose/declared-native split is main's, OBSERVED); no .claude/* beyond main; claude-naming lines per
    QL 07:17 (main's OBSERVED; RC-only FAIL unless allowed; none allowed without a personal claude).
    [claude,copilot]: explicit == declared and native, all shapes.
    Upgrade leg: v1.0.0 [copilot]-only + declared hooked bundle, then RC plain install rc 0, no route change, audit rc 0."""
    main = os.environ.get("NB_MAIN_APM")
    if not main: say("N13 SKIPPED: NB_MAIN_APM not set"); return
    w2 = World(W / "n13-noclaude-world"); clear(w2.home / ".claude")
    inst = W / "n13-inst/src-inst/dist/nb-inst-1.0.0"
    def mk(ww, personal, name, targets):
        p = ww.project(name)
        (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("targets: [claude, copilot]", f"targets: [{targets}]"))
        if not personal:
            clear(p / ".claude"); clear(ww.home / ".claude.json"); clear(ww.home / ".claude")
        commit(p, "targets"); return p
    def go(binary, ww, p, b, route):
        typed = rel(p, b)
        if route == "explicit": rc, o = run(binary, p, ww.env, "install", typed)
        else: declare(p, typed); commit(p, "declare"); rc, o = run(binary, p, ww.env, "install")
        return rc, o
    for wname, ww, personal in (("personal-claude", w, True), ("no-claude", w2, False)):
        for shape in SHAPES + ("inst",):
            name = f"nb-{shape}"
            b = bundle(RC, shape, False) if shape != "inst" else (inst if inst.exists() else pack(RC, source(W / "n13-inst", "inst", "Use tabs.\n"), E, False))
            tag = f"N13 [{wname}] {shape}"
            # [copilot]-only: RC == main per route
            fails = []; extra_all = set(); rc_claude = set(); main_claude = set()
            for route in ("explicit", "declared"):
                out = {}
                for bl, binary in (("RC", RC), ("main", Path(main))):
                    p = mk(ww, personal, f"n13c-{wname}-{shape}-{bl}-{route}", "copilot")
                    rc, o = go(binary, ww, p, b, route); f = native_facts(p, name); tn = tree_norm(p)
                    out[bl] = {"p": p, "o": o, "rc": rc, "tree": tn, "yml": (p / "apm.yml").read_text(), "native": bool(f["copilot_enabled"] or f["claude_enabled"]), "lines": claude_lines(o), "bad": grepl(o, *BAD)}
                    (rc_claude if bl == "RC" else main_claude).update(k for k in tn if k == ".claude" or k.startswith(".claude/"))
                r, m = out["RC"], out["main"]
                okc, allowed2, other2, lock_ok2 = cmp_main(r["p"], m["p"], route, {"copilot"})
                if allowed2: say(f"    {tag} [copilot] {route}: sanctioned delta #2 (QL 07:57: instructions for team targets) RC-only {allowed2} lock_ok={lock_ok2}")
                if route == "explicit":
                    pr = r["p"]; o = r["o"]
                    srv = re.findall(r"Skipped MCP server '([^']+)'", o); fil = re.findall(r"Skipped packed bundle file (\S+?):", o)
                    mcp = (json.loads((pr / ".mcp.json").read_text()).get("mcpServers") or {}) if (pr / ".mcp.json").is_file() else {}
                    once = all(srv.count(x) == 1 for x in srv) and all(fil.count(x) == 1 for x in fil)
                    deployed = [q.relative_to(pr).as_posix() for q in pr.rglob("*") if q.is_file() and not ({".git", "apm_modules"} & set(q.relative_to(pr).parts))]
                    absent = all(x not in mcp for x in srv) and all(not any(d.endswith("/" + "/".join(x.split("/")[-2:])) for d in deployed) for x in fil)
                    lit = sorted(str(q.relative_to(pr)) for q in pr.rglob("*") if q.is_file() and not ({".git", "apm_modules"} & set(q.relative_to(pr).parts)) and "${CLAUDE_PLUGIN_ROOT}" in q.read_text(errors="replace"))
                    ok6823 = once and absent and not lit
                    say(f"    {tag} [copilot] explicit #6823 asserts: skipped servers={srv} files={fil} warning once each={once} skipped absent={absent} literal ${{CLAUDE_PLUGIN_ROOT}} in tree={lit} -> {ok6823}")
                    if not ok6823: fails.append("explicit: #6823 skip asserts")
                same = okc and r["yml"] == m["yml"] and r["rc"] == m["rc"]
                say(f"{tag} [copilot] {route}: rc RC={r['rc']} main={m['rc']} | native RC={r['native']} main={m['native']} | RC==main tree+lock (sanctioned #2 applied)={okc} lock={lock_ok2} apm.yml={r['yml'] == m['yml']}"
                    + ("" if okc else f" | other delta main->RC {other2}"))
                if not same:
                    dl = delta(m["tree"], r["tree"]); paths = set(dl["added"]) | set(dl["removed"]) | set(dl["changed"])
                    skipped_skill = {x for x in dl["removed"] if x.endswith("SKILL.md") or re.match(r"\.(agents|claude)/skills/s(/|$)", x)}
                    skip6823 = (r["rc"] == m["rc"] and r["yml"] == m["yml"] and any("${CLAUDE_PLUGIN_ROOT}" in l for l in r["lines"])
                                and not dl["added"] and paths <= ({".mcp.json", "apm.lock.yaml", ".gitattributes"} | skipped_skill))
                    if skip6823 and ALLOW_6823: say(f"    {tag} [copilot] {route}: RC != main only by the #6823 ${{CLAUDE_PLUGIN_ROOT}} skip delta {sorted(paths)}: ALLOWED (QL ruling)")
                    elif skip6823: fails.append(f"{route}: #6823 skip delta (pending ruling) {sorted(paths)}")
                    else: fails.append(f"{route}: RC != main")
                for l in r["bad"]: say(f"    BAD RC ({route}):", l[:200])
                for l in r["lines"]:
                    if l in m["lines"]: kind = "also on main: OBSERVED"
                    elif allowed_claude_line(l, r["native"], personal): kind = "RC-only: ALLOWED (QL 07:17)"
                    elif ALLOW_6823 and not r["native"] and "${CLAUDE_PLUGIN_ROOT}" in l and ("Skipped MCP server" in l or "Skipped packed bundle file" in l or "Skipped skill" in l): kind = "RC-only: ALLOWED (#6823 skip warning, QL ruling)"
                    else: kind = "RC-only: FAIL"; fails.append(f"{route}: claude line")
                    say(f"    {tag} [copilot] RC {route} names claude [{kind}]: {l}")
                for l in m["lines"]:
                    if l not in r["lines"]: say(f"    {tag} [copilot] main {route} names claude [main-only, OBSERVED]: {l}")
                if shape == "hooked" and route == "declared" and m["native"]: say(f"    {tag} [copilot] hooked explicit-loose/declared-native split is main's: OBSERVED (pre-existing)")
            extra = sorted(rc_claude - main_claude)
            if extra: fails.append(f".claude/* beyond main {extra}")
            say(f"{tag} [copilot] .claude/* written by RC beyond main={extra}")
            # [claude,copilot]: explicit == declared, native
            cc = {}
            for route in ("explicit", "declared"):
                p = mk(ww, personal, f"n13cc-{wname}-{shape}-{route}", "claude, copilot")
                rc, o = go(RC, ww, p, b, route); f = native_facts(p, name)
                cc[route] = {"rc": rc, "tree": tree_norm(p), "deps": yml_deps(p), "native": bool(f["claude_enabled"]) and bool(f["copilot_enabled"])}
                for l in grepl(o, *BAD): say(f"    BAD RC [claude,copilot] ({route}):", l[:200])
            ok_cc = all(v["rc"] == 0 and v["native"] for v in cc.values()) and cc["explicit"]["tree"] == cc["declared"]["tree"] and cc["explicit"]["deps"] == cc["declared"]["deps"]
            say(f"{tag} [claude,copilot] explicit rc={cc['explicit']['rc']} native={cc['explicit']['native']} | declared rc={cc['declared']['rc']} native={cc['declared']['native']} | explicit==declared tree+lock={cc['explicit']['tree'] == cc['declared']['tree']} deps={cc['explicit']['deps'] == cc['declared']['deps']}"
                + ("" if cc["explicit"]["tree"] == cc["declared"]["tree"] else f" | delta {delta(cc['explicit']['tree'], cc['declared']['tree'])}"))
            if not ok_cc: fails.append("[claude,copilot] explicit != declared or not native")
            say(f"N13-VERDICT [{wname}] {shape}: {'PASS' if not fails else 'FAIL'} (QL 07:18) {fails}")
        # upgrade leg: v1.0.0 [copilot]-only declared hooked -> RC plain install
        bo = bundle(OLD, "hooked", False); p = mk(ww, personal, f"n13u-{wname}", "copilot")
        r0, o0 = go(OLD, ww, p, bo, "declared"); f0 = native_facts(p, "nb-hooked"); m0 = tree_norm(p)
        r1, o1 = run(RC, p, ww.env, "install"); f1 = native_facts(p, "nb-hooked"); m1 = tree_norm(p)
        ra, oa = run(RC, p, ww.env, "audit", "--ci")
        n0 = bool(f0["copilot_enabled"] or f0["claude_enabled"]); n1 = bool(f1["copilot_enabled"] or f1["claude_enabled"])
        ok = r0 == 0 and r1 == 0 and n0 == n1 and bool(f0["loose"]) == bool(f1["loose"]) and ra == 0
        say(f"N13-upgrade [{wname}] v1.0.0 declared hooked [copilot] rc={r0} native={n0} loose={len(f0['loose'])} | RC plain install rc={r1} last={last(o1)} native={n1} loose={len(f1['loose'])} bytes_changed={delta(m0, m1) if m1 != m0 else 'none'} | audit --ci rc={ra} {last(oa)}")
        for l in grepl(o1 + oa, *BAD): say("    BAD:", l[:200])
        say(f"N13-upgrade-VERDICT [{wname}]: {'PASS' if ok else 'FAIL'} (rc 0, no route change, audit rc 0)")

def n14():
    """QL 07:31 (via PGM): executables gate ON (allow {}), [claude, copilot] project, held native-eligible bundles
    (hooked, mcp, fm), BOTH routes. (a) the held install == main 970ee2ed byte-equal (tree/lock + apm.yml text):
    non-hook parts deployed, hooks/MCP parked as on main. (b) `approve --all` + install converges to NATIVE
    (claude+copilot), loose copy retired (no loose skill/hook/MCP left), no duplicates, audit rc 0, rerun byte no-op."""
    main = os.environ.get("NB_MAIN_APM")
    if not main: say("N14 SKIPPED: NB_MAIN_APM not set"); return
    HELD = []
    for shape in ("plain", "hooked", "mcp", "fm", "hookinst"):
        name = f"nb-{shape}"; b = bundle(RC, shape, False)
        for route in ("explicit", "declared"):
            tag = f"N14 {shape}/{route}"; out = {}
            for bl, binary in (("RC", RC), ("main", Path(main))):
                p = w.project(f"n14-{shape}-{route}-{bl}", gate=True); typed = rel(p, b)
                if route == "explicit": rc, o = run(binary, p, E, "install", typed)
                else: declare(p, typed); commit(p, "declare"); rc, o = run(binary, p, E, "install")
                out[bl] = {"p": p, "rc": rc, "o": o, "tree": tree_norm(p), "yml": (p / "apm.yml").read_text(), "f": native_facts(p, name)}
            r, m = out["RC"], out["main"]
            okc, allowed2, other2, lock_ok2 = cmp_main(r["p"], m["p"], route, {"claude", "copilot"}); i0 = instr_bytes(r["p"])
            same = r["rc"] == m["rc"] and okc and r["yml"] == m["yml"]
            if shape == "plain":  # QL 18:29 sanctioned: nothing to park, so the plain bundle goes native at install (not == main's loose)
                same = r["rc"] == 0 and bool(r["f"]["claude_enabled"]) and bool(r["f"]["copilot_enabled"]) and not r["f"]["loose"] and not r["f"]["loose_mcp"] and typed in r["yml"]
                say(f"    {tag} (a) sanctioned: plain bundle native at install under the gate (claude={bool(r['f']['claude_enabled'])} copilot={bool(r['f']['copilot_enabled'])} loose={len(r['f']['loose'])} declared in apm.yml={typed in r['yml']}) -> {same}")
            if shape == "hookinst" and route == "declared":  # QL 18:40: held WHOLE before approval
                held_whole = not r["f"]["loose"] and not r["f"]["claude_enabled"] and not r["f"]["copilot_enabled"] and not r["f"]["loose_mcp"] and not i0
                say(f"    {tag} (a) sanctioned: gated bundle held whole before approval (nothing deployed)={held_whole}"); same = same and held_whole
            if allowed2: say(f"    {tag} (a) sanctioned delta #2 (QL 07:57) RC-only {allowed2}")
            say(f"{tag} (a) held install rc RC={r['rc']} main={m['rc']} | RC==main tree+lock (sanctioned #2 applied)={okc} lock={lock_ok2} apm.yml={r['yml'] == m['yml']} | RC native={bool(r['f']['claude_enabled'])} loose={len(r['f']['loose'])} loose_mcp={r['f']['loose_mcp']} | main native={bool(m['f']['claude_enabled'])} loose={len(m['f']['loose'])} loose_mcp={m['f']['loose_mcp']}"
                + ("" if okc else f" | other delta main->RC {other2}"))
            rh, oh = run(RC, r["p"], E, "audit", "--ci"); held_audit = rh == 0; HELD.append((f"{shape}/{route}", rh, [l[:160] for l in grepl(oh, '| [x]')]))
            say(f"    {tag} (a) held state (before approval): RC audit --ci rc={rh} {last(oh)} failing={[l[:160] for l in grepl(oh, '| [x]')]} (QL 08:06: must be 0)")
            say(f"    {tag} (a) parked lines RC={grepl(r['o'], 'Parked', 'parked', 'skipped (not approved')[:3]} | main={grepl(m['o'], 'Parked', 'parked', 'skipped (not approved')[:3]}")
            def conv(p, binary, args, label):
                ri, oi = run(binary, p, E, *args); f = native_facts(p, name)
                rau, oau = run(binary, p, E, "audit", "--ci"); m1 = manifest(p); rr, orr = run(binary, p, E, *args); m2 = manifest(p)
                cs = json.loads((p / ".claude/settings.json").read_text()) if (p / ".claude/settings.json").is_file() else {}
                hooks = [h.get("command", "") for es in (cs.get("hooks") or {}).values() for e in es for h in e.get("hooks", [])]
                skills = [x for x in f["loose"] if x.endswith("SKILL.md")]
                loose_x = [x for x in f["loose"] if not (shape == "hookinst" and x.startswith((".claude/rules", ".github/instructions")))]  # QL 18:40: instructions land loose (no native rule slot)
                ok = ri == 0 and bool(f["claude_enabled"]) and bool(f["copilot_enabled"]) and not loose_x and not f["loose_mcp"] and len(hooks) == len(set(hooks)) and rau == 0 and m1 == m2
                say(f"{tag} (b) RC `apm {label}` rc={ri} last={last(oi)} | native claude={f['claude_enabled']} copilot={f['copilot_enabled']} | loose_left={f['loose']} loose_mcp_left={f['loose_mcp']} | hooks={hooks} dup={len(hooks) != len(set(hooks))} | apm.yml dep={name in (p / 'apm.yml').read_text()} | audit rc={rau} {last(oau)} | rerun rc={rr} byte_noop={m1 == m2} -> {ok}")
                for l in grepl(oi + oau + orr, *BAD): say("    BAD (RC):", l[:200])
                return ok
            for bl in ("RC", "main"):
                binary = RC if bl == "RC" else Path(main); p = out[bl]["p"]
                ra, oa = run(binary, p, E, "approve", "--all"); say(f"{tag} (b) {bl} approve --all rc={ra} {last(oa)}")
            if route == "declared":
                rm_, om_ = run(Path(main), out["main"]["p"], E, "install"); fm_ = native_facts(out["main"]["p"], name)
                say(f"{tag} (b) main plain install [control] rc={rm_} native={bool(fm_['claude_enabled'])} loose={len(fm_['loose'])}")
                ok_b = conv(out["RC"]["p"], RC, ["install"], "install")
            else:
                pr, pm = out["RC"]["p"], out["main"]["p"]
                r1, o1 = run(RC, pr, E, "install"); m1_, o1m = run(Path(main), pm, E, "install")
                okp, _, otherp, lockp = cmp_main(pr, pm, "explicit", {"claude", "copilot"}); yr, ym = (pr / "apm.yml").read_text(), (pm / "apm.yml").read_text()
                ra1, oa1 = run(RC, pr, E, "audit", "--ci")
                plain_ok = r1 == m1_ == 0 and okp and yr == ym and ra1 == 0
                say(f"{tag} (b) plain `apm install` after approve: rc RC={r1} main={m1_} | RC==main tree+lock={okp} lock={lockp} apm.yml={yr == ym} | RC audit rc={ra1} {last(oa1)} -> {plain_ok}" + ("" if okp else f" | other delta main->RC {otherp}"))
                if shape == "plain": ok_b = conv(pr, RC, ["install", rel(pr, b)], "install <bundle> (re-run)") and r1 == 0 and ra1 == 0  # sanctioned native != main's loose
                else:  # QL 18:29 sanctioned: explicit route lists nothing for approve --all; re-run stays loose, nothing executable live
                    ri2, oi2 = run(RC, pr, E, "install", rel(pr, b)); f2 = native_facts(pr, name); ra2, oa2 = run(RC, pr, E, "audit", "--ci")
                    mm1 = manifest(pr); rr2, _ = run(RC, pr, E, "install", rel(pr, b)); mm2 = manifest(pr); hk2 = hook_cmds(pr / ".claude/settings.json")
                    stays = ri2 == 0 and not f2["claude_enabled"] and not f2["copilot_enabled"] and not hk2 and not f2["loose_mcp"] and ra2 == 0 and mm1 == mm2
                    say(f"{tag} (b) sanctioned explicit: re-run `apm install <bundle>` rc={ri2} stays loose (native={bool(f2['claude_enabled'] or f2['copilot_enabled'])}) hooks live={hk2} loose_mcp={f2['loose_mcp']} audit rc={ra2} rerun byte_noop={mm1 == mm2} -> {stays}")
                    ok_b = stays and plain_ok
            i1 = instr_bytes(r["p"]); instr_ok = i1 == i0
            if shape == "hookinst" and route == "declared":  # QL 18:40: instructions appear after approval, not before
                instr_ok = not i0 and set(i1) == {".claude/rules/py.md", ".github/instructions/py.instructions.md"}
            say(f"{tag} (b) instruction bytes unchanged by approve + install (QL 07:57)={instr_ok} ({sorted(i0)})" + ("" if instr_ok else f" | {delta(i0, i1)}"))
            ok = same and ok_b and r["rc"] == 0 and instr_ok and held_audit
            say(f"N14-VERDICT {shape}/{route}: {'PASS' if ok else 'FAIL'} (QL 07:34/07:57 + 18:29/18:40 sanctioned: (a) held state={same}; (b) converge={ok_b}; instructions={instr_ok}; held audit rc 0={held_audit})")
    bad = [h for h in HELD if h[1] != 0]
    say(f"N14-HELD-AUDIT (BINDING, QL 08:17 / PGM: v0705 'audit --ci keeps passing'): {'PASS' if not bad else 'FAIL'} rc0={[h[0] for h in HELD if h[1] == 0]} rc!=0={[(h[0], h[1], h[2]) for h in bad]}")

def n3g():
    """PGM/f0c6 07:44: upgrade a GATED (executables: {}) 1.0.0 loose bundle in a [claude, copilot] project.
    A: 1.0.0 install -> RC `approve <1.0.0 content key>` -> RC `apm install <bundle>`  (f0c6's sequence)
    B: 1.0.0 install + 1.0.0 approve + 1.0.0 install (live loose) -> RC `apm install <bundle>`
    C: 1.0.0 install -> RC `approve --pending` key(s) -> RC `apm install <bundle>`
    PASS = converged: native registered (claude+copilot), nothing parked, loose retired, no dup hooks, audit rc 0, rerun no-op."""
    for shape, archive in (("hooked", False), ("hooked", True), ("fm", False)):
        name = f"nb-{shape}"; b = bundle(OLD, shape, archive); kind = "zip" if archive else "dir"
        for var in ("A", "B", "C"):
            tag = f"N3G {shape}/{kind} {var}"; p = w.project(f"n3g-{shape}-{kind}-{var}", gate=True); typed = rel(p, b)
            r0, o0 = run(OLD, p, E, "install", typed); rp, op = run(OLD, p, E, "approve", "--pending"); k0 = approve_targets(op) or approve_targets(o0)
            say(f"{tag} 1.0.0 install rc={r0} parked={grepl(o0, 'not approved', 'Parked', 'Skipped packed bundle hooks')[:1]} | 1.0.0 content keys={[k[-40:] for k in k0]}")
            rh, oh = run(RC, p, E, "audit", "--ci"); held_audit = rh == 0
            say(f"    {tag} held state (before approval): RC audit --ci rc={rh} {last(oh)} failing={[l[:160] for l in grepl(oh, '| [x]')]} (QL 08:06: must be 0)")
            if var == "B":
                for k in k0: ra, oa = run(OLD, p, E, "approve", k); say(f"    {tag} 1.0.0 approve rc={ra} {last(oa)}")
                rb, ob = run(OLD, p, E, "install", typed); fb = native_facts(p, name); say(f"    {tag} 1.0.0 re-install rc={rb} loose={len(fb['loose'])} (live under 1.0.0)")
            elif var == "A":
                for k in k0: ra, oa = run(RC, p, E, "approve", k); say(f"    {tag} RC approve <1.0.0 content key> rc={ra} {last(oa)}")
            else:
                rp2, op2 = run(RC, p, E, "approve", "--pending"); k1 = approve_targets(op2)
                say(f"    {tag} RC approve --pending keys={k1} | {last(op2, 2)}")
                for k in k1: ra, oa = run(RC, p, E, "approve", k); say(f"    {tag} RC approve {k[-40:]} rc={ra} {last(oa)}")
            ri, oi = run(RC, p, E, "install", typed); f = native_facts(p, name)
            cs = json.loads((p / ".claude/settings.json").read_text()) if (p / ".claude/settings.json").is_file() else {}
            hooks = [h.get("command", "") for es in (cs.get("hooks") or {}).values() for e in es for h in e.get("hooks", [])]
            parked_again = grepl(oi, "parked pending approval", "Parked native plugin", "Parked skill", "not approved")
            rau, oau = run(RC, p, E, "audit", "--ci"); m1 = manifest(p); rr, orr = run(RC, p, E, "install", typed); m2 = manifest(p)
            native = bool(f["claude_enabled"]) and bool(f["copilot_enabled"])
            ok = ri == 0 and native and not parked_again and not f["loose"] and not f["loose_mcp"] and len(hooks) == len(set(hooks)) and rau == 0 and m1 == m2 and held_audit
            say(f"{tag} RC `apm install <bundle>` rc={ri} last={last(oi)} | native claude={f['claude_enabled']} copilot={f['copilot_enabled']} | parked again={parked_again[:2]} | loose_left={len(f['loose'])} loose_mcp={f['loose_mcp']} | hooks={hooks} | apm.yml dep={name in (p / 'apm.yml').read_text()} | audit rc={rau} {last(oau)} | rerun byte_noop={m1 == m2}")
            for l in grepl(oi + oau, *BAD): say("    BAD:", l[:200])
            say(f"N3G-VERDICT {shape}/{kind} {var}: {'PASS' if ok else 'FAIL'} (gated 1.0.0 loose: held audit rc 0; approve + install converges native, nothing parked, loose retired, no dups, audit 0, no-op)")
    # negative legs (PGM 07:46; QL 08:03 bar): an approval missing the MCP class -> (1) MCP not live, plugin not registered;
    # (2) tree/lock/apm.yml == MAIN's result for the same command in the same held state (sanctioned #2 allowed). HOME cache excluded.
    # QL 08:06: RC `audit --ci` rc 0 in the held state.
    main = os.environ.get("NB_MAIN_APM")
    b = bundle(OLD, "hooked", False); name = "nb-hooked"
    for var in ("NEG-old", "NEG-rc"):
        tag = f"N3G hooked/dir {var}"; res = {}
        for bl, binary in (("RC", RC),) + ((("main", Path(main)),) if main else ()):
            p = w.project(f"n3g-hooked-dir-{var}-{bl}", gate=True); typed = rel(p, b)
            r0, o0 = run(OLD, p, E, "install", typed); rp, op = run(OLD, p, E, "approve", "--pending"); k0 = approve_targets(op) or approve_targets(o0)
            if var == "NEG-old":
                for k in k0: run(OLD, p, E, "approve", k)
                y = (p / "apm.yml").read_text(); y2 = re.sub(r"\n\s+mcp: true", "", y); (p / "apm.yml").write_text(y2)
                rb, ob = run(OLD, p, E, "install", typed); note = f"1.0.0 approval hooks only (mcp removed={y != y2}) + 1.0.0 install rc={rb}"
            else:
                ref = w.project(f"n3g-hooked-dir-{var}-{bl}-ref", gate=True); run(RC, ref, E, "install", rel(ref, b)); ra2, oa2 = run(RC, ref, E, "approve", rel(ref, b))
                blk = re.search(r"\nexecutables:\n  allow:\n(    \S+:\n      hooks:\n(?:        \S+: sha256:\S+\n)+)", (ref / "apm.yml").read_text())
                y = (p / "apm.yml").read_text(); y2 = y.replace("executables: {}\n", "executables:\n  allow:\n" + blk.group(1)) if blk else y
                (p / "apm.yml").write_text(y2); note = f"RC-format hooks-only pin minted in a sibling (approve rc={ra2}) copied={y != y2}"
            ri, oi = run(binary, p, E, "install", typed); f1 = native_facts(p, name)
            mcp1 = sorted((json.loads((p / ".mcp.json").read_text()).get("mcpServers") or {})) if (p / ".mcp.json").is_file() else []
            ra, oa = run(binary, p, E, "audit", "--ci")
            res[bl] = {"p": p, "rc": ri, "o": oi, "typed": typed, "f": f1, "mcp_live": "nb-hooked-mcp" in mcp1, "note": note, "last": last(oi), "audit": (ra, last(oa))}
        r = res["RC"]
        c1 = not r["f"]["claude_enabled"] and not r["f"]["copilot_enabled"] and not r["mcp_live"]
        ca = r["audit"][0] == 0
        if main:
            m = res["main"]; okc, allowed2, other2, lock_ok2 = cmp_main(r["p"], m["p"], "explicit", {"claude", "copilot"})
            yml_eq = (r["p"] / "apm.yml").read_text() == (m["p"] / "apm.yml").read_text()
            c2 = okc and yml_eq and r["rc"] == m["rc"]
            say(f"{tag} [{r['note']}] RC `apm install <bundle>` rc={r['rc']} last={r['last']} | (1) MCP live={r['mcp_live']} registered={bool(r['f']['claude_enabled'])} -> {c1}"
                f" | (2) RC==main (main rc={m['rc']} mcp live={m['mcp_live']} loose={len(m['f']['loose'])}) tree={okc} lock={lock_ok2} apm.yml={yml_eq}" + ("" if okc else f" | other delta main->RC {other2}")
                + f" | held audit --ci RC rc={r['audit'][0]} {r['audit'][1]} main rc={m['audit'][0]}")
        else:
            c2 = False; say(f"{tag} main control missing")
        # QL 08:32 (f0c6 design (2)): the held output names a NEW pending key listing hooks + mcp; approving it + re-run converges natively
        pr = r["p"]; keys = approve_targets(r["o"]); pend = [l for l in r["o"].splitlines() if re.search(r"hook", l, re.I) and re.search(r"mcp", l, re.I)]
        rp3, op3 = run(RC, pr, E, "approve", "--pending"); pend += [l for l in op3.splitlines() if re.search(r"hook", l, re.I) and re.search(r"mcp", l, re.I)]
        keys = keys or approve_targets(op3)
        c3 = bool(keys) and bool(pend)
        for k in keys: rk, ok_ = run(RC, pr, E, "approve", k); say(f"    {tag} RC approve <printed key {k[-48:]}> rc={rk} {last(ok_)}")
        rn, on = run(RC, pr, E, "install", r["typed"]); fn = native_facts(pr, name); ran, oan = run(RC, pr, E, "audit", "--ci")
        c4 = rn == 0 and bool(fn["claude_enabled"]) and bool(fn["copilot_enabled"]) and not fn["loose"] and not fn["loose_mcp"] and ran == 0 and not grepl(on, "parked pending approval", "Parked native plugin")
        say(f"{tag} (3) new pending key printed={bool(keys)} listing hooks+mcp={bool(pend)} {[l.strip()[:120] for l in pend[:2]]} -> {c3} | (4) approve it + re-run `apm install <bundle>` rc={rn} native claude={fn['claude_enabled']} copilot={fn['copilot_enabled']} loose_left={len(fn['loose'])} audit rc={ran} -> {c4}")
        say(f"N3G-VERDICT hooked/dir {var}: {'PASS' if c1 and c2 and ca and c3 and c4 else 'FAIL'} (QL 08:03/08:06/08:32: (1) unapproved class not live + not registered={c1}; (2) == main held result={c2}; held audit rc 0={ca}; (3) new pending key hooks+mcp={c3}; (4) approve + re-run converges native={c4})")

def _bins():
    main = os.environ.get("NB_MAIN_APM")
    return (() if os.environ.get("NB_SKIP_V1") else (("v1.0.0", OLD),)) + ((("main", Path(main)),) if main else ()) + (("RC", RC),)

def printed_hints(o: str) -> list:
    """Every concrete `apm ...` command the CLI prints inside quotes/backticks (no placeholders)."""
    out = []
    for m in re.finditer(r"[`'\"](apm [a-z][^`'\"\n]*)[`'\"]", o):
        h = m.group(1).strip().rstrip(".")
        if "<" in h or "..." in h or h in out: continue
        if h in ("apm uninstall", "apm approve", "apm policy explain", "apm pack"): continue  # a verb named in prose, not a runnable hint
        out.append(h)
    return out

def run_hints(binary, p, o, guards, tag):
    """Execute every printed hint once; guards (bundle source dirs) must stay byte-identical. Returns (ok, notes)."""
    import shlex
    g0 = {str(g): manifest(g) for g in guards}; notes = []; ok = True
    for h in printed_hints(o):
        argv = shlex.split(h)[1:]
        if argv and argv[0] in ("policy", "approve") and "explain" not in argv: pass
        r, oh = run(binary, p, E, *argv)  # VER hint rule: verbatim argv, nothing added
        g1 = {str(g): manifest(g) for g in guards}
        intact = g1 == g0
        # stated outcome: rc 0; an `uninstall <path>` hint leaves that path out of apm.yml
        tgt = [x for x in argv[1:] if not x.startswith("-")] if argv[:1] == ["uninstall"] else []
        reached = r == 0 and all(t not in (p / "apm.yml").read_text() for t in tgt)
        ok = ok and intact and reached
        notes.append(f"`{h}` rc={r} outcome reached={reached} bundle sources intact={intact} {[l.strip()[:120] for l in oh.splitlines() if l.strip()][-1:]}")
    say(f"    {tag} printed hints executed: {notes if notes else 'none printed'}")
    return ok, notes

def d9_7243():
    """VER 08:36 (CEO D9, #7243): `apm uninstall <A path>` of a local bundle replaced by B in the same slot names the
    replaced bundle and its CURRENT path (not "no hooks deployed"); no changes. RED on v1.0.0/main, GREEN on the PR head."""
    def build(root, body):
        src = source(root, "inst", body); return pack(OLD, src, E, False)
    ba = build(W / "d9a-a", "Use tabs. A\n"); bb = build(W / "d9a-b", "Use spaces. B\n")
    for tg, bl, binary in [(t, x[0], x[1]) for t in ("[claude, copilot]", "[claude]", "[copilot]") for x in _bins()]:
        p = w.project(f"d9-7243-{bl}-{tg.strip('[]').replace(', ', '-')}"); ta, tb = rel(p, ba), rel(p, bb)
        if tg != "[claude, copilot]": (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("targets: [claude, copilot]", f"targets: {tg}")); commit(p, "t")
        bl = f"{bl} {tg}"
        r1, o1 = run(binary, p, E, "install", ta); r2, o2 = run(binary, p, E, "install", tb); pre = manifest(p)
        r3, o3 = run(binary, p, E, "uninstall", ta); post = manifest(p)
        msg = grepl(o3, "[x]", "[!]", "[i]")
        names_b = tb in o3
        legacy = "no hooks deployed" in o3
        hok, hn = run_hints(binary, p, o3, [ba, bb], f"D9-7243 {bl}")
        ok = names_b and "nb-inst" in o3 and not legacy and pre == post and hok
        say(f"D9-7243 {bl} install A rc={r1}, B (same slot) rc={r2} | `apm uninstall <A>` rc={r3} unchanged={pre == post} | names B path={names_b} names nb-inst={'nb-inst' in o3} legacy 'no hooks deployed'={legacy} | msg={msg[:3]}")
        say(f"D9-7243-VERDICT {bl}: {'PASS' if ok else 'FAIL'}{'' if bl.startswith('RC') else ' [control: expected RED]'}")

def d9_7229():
    """VER 08:36 / QL 08:37 ruling (#7229), user scope, targets [copilot], hooked local bundle.
    (a) absolute COPILOT_HOME OUTSIDE HOME: install -g rc 0, atomic, writes only in the allowed roots (resolved COPILOT_HOME,
        ~/.agents/skills, ~/.apm); uninstall -g removes them.
    (b) relative COPILOT_HOME: refusal == main (rc + message), nothing written.
    (c) COPILOT_HOME/hooks symlinked outside: refused BEFORE any write (nothing inside/outside/HOME).
    (d) ~/.agents/skills symlinked to a folder (main ALLOWS): RC == main (rc + outcome).
    (e) after the atomic refusal (c), uninstall -g finds nothing to remove and says so truthfully (no changes, no removal claim).
    RED on v1.0.0/main expected for (a)/(c); GREEN on the #7229 PR head."""
    b = bundle(OLD, "hooked", False); R = {}
    NOISE = (".git", "Library", ".apm", ".apm-local", ".cache")
    def snap(root, skip=NOISE): return manifest(root, skip=skip) if root.exists() else {}
    def world(base, tag):
        ww = World(base / tag); write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [copilot]\n"); return ww
    for bl, binary in _bins():
        base = W / f"d9-7229-{bl}"; clear(base); out = {}
        # (a)
        ww = world(base, "w"); ch = base / "elsewhere/copilot-profile"; ch.mkdir(parents=True); e = dict(ww.env, COPILOT_HOME=str(ch))
        h0, c0 = snap(ww.home), manifest(ch)
        r1, o1 = run(binary, ww.root, e, "install", "-g", str(b)); h1, c1 = snap(ww.home), manifest(ch)
        dh = delta(h0, h1); home_extra = [k for k in dh["added"] + dh["changed"] + dh["removed"] if not (k == ".agents" or k.startswith(".agents/skills") or k == ".agents/skills")]
        wrote_ch = sorted(k for k in c1 if k not in c0)
        r2, o2 = run(binary, ww.root, e, "uninstall", "-g", str(b)); c2, h2 = manifest(ch), snap(ww.home)
        res_ch = delta(c0, c2); res_h = delta(h0, h2)
        # parity: the same install/uninstall with the DEFAULT ~/.copilot; residue must match (relative to the copilot root)
        wd = world(base, "w-default"); dch = wd.home / ".copilot"; dch.mkdir(parents=True, exist_ok=True); hd0, cd0 = snap(wd.home, skip=NOISE + (".copilot",)), manifest(dch)
        rdi, odi = run(binary, wd.root, wd.env, "install", "-g", str(b)); rdu, odu = run(binary, wd.root, wd.env, "uninstall", "-g", str(b))
        res_dch = delta(cd0, manifest(dch)); res_dh = delta(hd0, snap(wd.home, skip=NOISE + (".copilot",)))
        parity_u = res_ch == res_dch and res_h == res_dh
        say(f"    (a) uninstall residue: COPILOT_HOME={res_ch} HOME={res_h} | default ~/.copilot: install rc={rdi} uninstall rc={rdu} residue copilot={res_dch} HOME={res_dh} | residue parity={parity_u}")
        ok_a = r1 == 0 and bool(wrote_ch) and not home_extra and r2 == 0 and (c2 == c0 and h2 == h0 or parity_u)
        say(f"D9-7229 {bl} (a) absolute COPILOT_HOME outside HOME: install -g rc={r1} last={last(o1)} | wrote under COPILOT_HOME={wrote_ch[:5]} | HOME writes outside allowed roots={home_extra} | uninstall -g rc={r2} last={last(o2)} | COPILOT_HOME restored={c2 == c0} HOME restored={h2 == h0} -> {ok_a}")
        if r1 != 0: say(f"    (a) partial writes after rc {r1}: COPILOT_HOME={wrote_ch[:4]} HOME={[k for k in dh['added'] if '/' in k][:4]}")
        # (b)
        ww2 = world(base, "w-rel"); e2 = dict(ww2.env, COPILOT_HOME="rel/copilot-profile"); hr0, rr0 = snap(ww2.home), manifest(ww2.root, skip=(".git", "home"))
        r3, o3 = run(binary, ww2.root, e2, "install", "-g", str(b)); hr1, rr1 = snap(ww2.home), manifest(ww2.root, skip=(".git", "home"))
        out["rel"] = (r3, [re.sub(r"\d+\.\d+s", "Ns", l) for l in grepl(o3, "[x]", "[!]")]); clean_b = hr1 == hr0 and rr1 == rr0
        say(f"D9-7229 {bl} (b) relative COPILOT_HOME: rc={r3} nothing written={clean_b} | {out['rel'][1][:2]}")
        # (c1) QL 08:57 option A (#5578 link policy): COPILOT_HOME/hooks -> a USER-OWNED dir succeeds all-or-nothing, == the same layout under ~/.copilot
        c1 = {}
        for lay in ("copilot_home", "dot_copilot"):
            wl = world(base, f"w-c1-{lay}"); tgt = base / f"c1-user-owned-{lay}"; tgt.mkdir()
            root = (base / "elsewhere" / f"copilot-c1") if lay == "copilot_home" else (wl.home / ".copilot")
            root.mkdir(parents=True, exist_ok=True); os.symlink(tgt, root / "hooks")
            el = dict(wl.env, COPILOT_HOME=str(root)) if lay == "copilot_home" else dict(wl.env)
            t0, rt0, hl0 = manifest(tgt), manifest(root), snap(wl.home)
            rcl, ocl = run(binary, wl.root, el, "install", "-g", str(b)); t1, rt1 = manifest(tgt), manifest(root)
            atomic = rcl == 0 or (t1 == t0 and rt1 == rt0 and snap(wl.home) == hl0)
            c1[lay] = (rcl, sorted(t1), atomic, [l[:140] for l in grepl(ocl, "[x]")[:1]])
            say(f"D9-7229 {bl} (c1) {lay}: hooks -> user-owned dir: install -g rc={rcl} files in link target={sorted(t1)[:4]} atomic={atomic} {c1[lay][3]}")
        ok_c1 = c1["copilot_home"][0] == 0 and c1["copilot_home"][2] and c1["copilot_home"][:2] == c1["dot_copilot"][:2]
        say(f"D9-7229 {bl} (c1) parity COPILOT_HOME vs ~/.copilot: {c1['copilot_home'][:2] == c1['dot_copilot'][:2]} -> {ok_c1}")
        # (c2) COPILOT_HOME/hooks -> into ~/.apm, or into the bundle source: refused BEFORE any write, every root unchanged; (e) uninstall truthful
        ok_c2 = True; ok_e = True
        for into in ("apm_home", "bundle_src"):
            w3 = world(base, f"w-c2-{into}"); ch3 = base / "elsewhere" / f"copilot-c2-{into}"; ch3.mkdir(parents=True)
            if into == "apm_home": tgt = w3.home / ".apm/hookstore"; tgt.mkdir(parents=True)
            else:
                bs = base / f"c2-bundle-{into}"; shutil.copytree(b, bs, symlinks=True); tgt = bs; bb = bs
            os.symlink(tgt, ch3 / "hooks"); e3 = dict(w3.env, COPILOT_HOME=str(ch3)); arg = str(bb if into == "bundle_src" else b)
            roots = lambda: ({k: v for k, v in manifest(w3.home, skip=(".git", "Library", ".apm-local", ".cache")).items() if k != ".apm/.apm-lifecycle.lock"}, manifest(ch3), manifest(tgt))
            s0 = roots(); r4, o4 = run(binary, w3.root, e3, "install", "-g", arg); s1 = roots()
            named = any(x in o4 for x in (str(ch3), "hooks", str(tgt)))
            ok = r4 != 0 and named and s1 == s0
            say(f"D9-7229 {bl} (c2) hooks -> {into}: install -g rc={r4} path named={named} every root unchanged={s1 == s0} | {[l[:150] for l in grepl(o4, '[x]')[:1]]}"
                + ("" if s1 == s0 else f" | deltas home={delta(s0[0], s1[0])} copilot_home={delta(s0[1], s1[1])} link_target={delta(s0[2], s1[2])}"))
            r5, o5 = run(binary, w3.root, e3, "uninstall", "-g", arg); s2 = roots(); claims = bool(grepl(o5, "Uninstall complete", "removed 1", "Removed"))
            ok_u = s2 == s1 and not claims
            say(f"D9-7229 {bl} (e) uninstall -g after the (c2:{into}) refusal: rc={r5} no changes={s2 == s1} claims removal={claims} | {last(o5)} -> {ok_u}")
            if into == "apm_home": ok_c2 = ok_c2 and ok; ok_e = ok_e and ok_u  # QL 10:31: bundle_src is judged by parity with main
        # parity probe: the same link into the bundle source under the DEFAULT ~/.copilot (what does main's policy do there?)
        wp = world(base, "w-c2p"); dcp = wp.home / ".copilot"; dcp.mkdir(parents=True, exist_ok=True); bsp = base / "c2p-bundle"; shutil.copytree(b, bsp, symlinks=True)
        os.symlink(bsp, dcp / "hooks"); sp0 = manifest(bsp); rpp, opp = run(binary, wp.root, wp.env, "install", "-g", str(bsp)); sp1 = manifest(bsp)
        out["c2p"] = (rpp, sorted(delta(sp0, sp1)["added"]))
        say(f"D9-7229 {bl} (c2-parity) DEFAULT ~/.copilot/hooks -> bundle source: install -g rc={rpp} wrote into bundle source={out['c2p'][1][:4]} | {[l[:150] for l in grepl(opp, '[x]')[:1]]}")
        ok_c = ok_c1 and ok_c2
        # (d) ~/.agents/skills symlinked to a folder, COPILOT_HOME unset
        ww4 = world(base, "w-skl"); sk = base / "skills-target"; sk.mkdir(); (ww4.home / ".agents").mkdir(parents=True, exist_ok=True); os.symlink(sk, ww4.home / ".agents/skills")
        r6, o6 = run(binary, ww4.root, ww4.env, "install", "-g", str(b)); out["skl"] = (r6, sorted(manifest(sk)), [re.sub(r"\d+\.\d+s", "Ns", l) for l in grepl(o6, "[x]")])
        say(f"D9-7229 {bl} (d) ~/.agents/skills symlinked: install -g rc={r6} files in symlink target={out['skl'][1][:4]} | {out['skl'][2][:1]}")
        R[bl] = {"a": ok_a, "b_clean": clean_b, "c": ok_c, "c1": ok_c1, "c2": ok_c2, "e": ok_e, **out}
    # VER 10:56 ADOPT legs on the RC (main as control): leftovers from v1.0.0's non-atomic failure with an outside COPILOT_HOME
    def leftover_world(tag, gate=False):
        base = W / f"d9-7229-adopt-{tag}"; clear(base)
        ww = world(base, "w"); ch = base / "elsewhere/copilot-profile"; ch.mkdir(parents=True)
        e = dict(ww.env, COPILOT_HOME=str(ch)); r0, o0 = run(OLD, ww.root, e, "install", "-g", str(b))
        if gate: write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [copilot]\nexecutables: {}\n")  # gate ON after the leftover exists
        return ww, ch, e, r0, sorted(manifest(ch))
    AD = {}; OUTA = {}
    for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
        # ADOPT-1: byte-identical leftover adopted; second install a no-op
        ww, ch, e, r0, left = leftover_world(f"1-{bl}")
        r1, o1 = run(binary, ww.root, e, "install", "-g", str(b)); s1 = (manifest(ch), snap(ww.home)); r2, o2 = run(binary, ww.root, e, "install", "-g", str(b)); s2 = (manifest(ch), snap(ww.home))
        a1 = r1 == 0 and r2 == 0 and s1 == s2
        say(f"D9-7229 {bl} ADOPT-1 v1.0.0 leftover={left[:3]} (v1.0.0 rc={r0}) | install -g rc={r1} {[l[:120] for l in grepl(o1, '[x]', '[!]', 'adopt', 'Adopt')][:2]} | second install rc={r2} no-op={s1 == s2} -> {a1}")
        # ADOPT-2: leftover NOT byte-identical: untouched and named
        ww, ch, e, r0, left = leftover_world(f"2-{bl}")
        hj = next(iter(sorted(ch.rglob("*.json"))), None)
        if hj is None: say(f"D9-7229 {bl} ADOPT-2: INVALID (no leftover json)"); a2 = False
        else:
            hj.write_text(hj.read_text() + "\n"); tb = hj.read_bytes(); r3, o3 = run(binary, ww.root, e, "install", "-g", str(b))
            named = hj.name in o3 or str(hj) in o3; a2 = hj.read_bytes() == tb and named
            say(f"D9-7229 {bl} ADOPT-2 edited leftover {hj.relative_to(ch)}: install -g rc={r3} untouched={hj.read_bytes() == tb} named={named} {[l[:140] for l in grepl(o3, '[x]', '[!]')][:2]} -> {a2}")
        # ADOPT-3: gated + unapproved leftover: untouched, not registered/run
        ww, ch, e, r0, left = leftover_world(f"3-{bl}", gate=True); before = {k: (ch / k).read_bytes() for k in manifest(ch) if (ch / k).is_file()}
        r4, o4 = run(binary, ww.root, e, "install", "-g", str(b)); after = {k: (ch / k).read_bytes() for k in manifest(ch) if (ch / k).is_file()}
        lockt = (ww.home / ".apm/apm.lock.yaml").read_text() if (ww.home / ".apm/apm.lock.yaml").exists() else ""
        recorded = any(k in lockt for k in before)
        a3 = before and all(after.get(k) == v for k, v in before.items()) and not recorded and bool(grepl(o4, "parked", "Parked", "not approved", "skipped"))
        say(f"D9-7229 {bl} ADOPT-3 gated leftover={sorted(before)[:2]}: install -g rc={r4} leftover untouched={all(after.get(k) == v for k, v in before.items())} recorded as deployed={recorded} parked={grepl(o4, 'parked', 'Parked', 'not approved', 'skipped')[:1]} -> {bool(a3)}")
        # ADOPT-5: hardlinked (nlink 2) leftover under a relocated COPILOT_HOME is NOT adopted (untouched + named)
        ww, ch, e, r0, left = leftover_world(f"5-{bl}"); hj = next(iter(sorted(ch.rglob("*.json"))), None); a5 = False
        if hj is not None:
            os.link(hj, ww.root / "hardlink-twin.json"); st0 = os.stat(hj); tb5 = hj.read_bytes()
            r5, o5 = run(binary, ww.root, e, "install", "-g", str(b)); st1 = os.stat(hj)
            named5 = hj.name in o5 or str(hj) in o5
            a5 = st1.st_ino == st0.st_ino and st1.st_nlink == 2 and hj.read_bytes() == tb5 and named5
            say(f"D9-7229 {bl} ADOPT-5 hardlinked leftover nlink={st0.st_nlink}: install -g rc={r5} untouched (inode, nlink, bytes)={st1.st_ino == st0.st_ino and st1.st_nlink == 2 and hj.read_bytes() == tb5} named={named5} {[l[:140] for l in grepl(o5, '[x]', '[!]') if 'hooks' in l][:1]} -> {a5}")
        AD[bl] = (a1, a2, bool(a3), a5)
        # ADOPT-4 (project scope, == main) and ADOPT-6 (default ~/.copilot, == main): record, compare after the loop
        def proj4():
            clear(W / "d9a4"); w4 = World(W / "d9a4")  # fresh HOME each time, identical path
            q = w4.project("p"); (q / "apm.yml").write_text((q / "apm.yml").read_text().replace("targets: [claude, copilot]", "targets: [copilot]")); commit(q, "t"); return w4, q
        w4, p4 = proj4(); run(binary, p4, w4.env, "install", rel(p4, b))  # reference at the SAME path
        src4 = {f_.name: f_.read_bytes() for f_ in sorted((p4 / ".github/hooks").glob("*.json"))} if (p4 / ".github/hooks").is_dir() else {}
        w4, p4 = proj4()
        for nm, by in src4.items(): (p4 / ".github/hooks").mkdir(parents=True, exist_ok=True); (p4 / ".github/hooks" / nm).write_bytes(by)  # untracked, byte-identical
        r6, o6 = run(binary, p4, w4.env, "install", rel(p4, b)); t6, l6 = tree_norm(p4), lock_norm(p4, set())
        r7, o7 = run(binary, p4, w4.env, "uninstall", rel(p4, b)); left7 = all((p4 / ".github/hooks" / nm).exists() for nm in src4)
        OUTA.setdefault("A4", {})[bl] = (r6, [re.sub(r"\d+\.\d+s", "Ns", l.strip()) for l in o6.splitlines() if l.strip().startswith(("[!]", "[x]"))], t6, l6, left7, sorted(src4))
        clear(W / "d9a6"); w6 = world(W / "d9a6", "w"); run(binary, w6.root, w6.env, "install", "-g", str(b))  # reference at the SAME path
        src6 = {f_.name: f_.read_bytes() for f_ in sorted((w6.home / ".copilot/hooks").glob("*.json"))} if (w6.home / ".copilot/hooks").is_dir() else {}
        clear(W / "d9a6"); w6 = world(W / "d9a6", "w")
        for nm, by in src6.items(): (w6.home / ".copilot/hooks").mkdir(parents=True, exist_ok=True); (w6.home / ".copilot/hooks" / nm).write_bytes(by)
        r8, o8 = run(binary, w6.root, w6.env, "install", "-g", str(b))
        OUTA.setdefault("A6", {})[bl] = (r8, [re.sub(r"\d+\.\d+s", "Ns", l.strip()).replace(str(w6.root), "<W>") for l in o8.splitlines() if l.strip().startswith(("[!]", "[x]"))],
                                        {k: v for k, v in manifest(w6.home, skip=(".git", "Library", ".cache", ".apm-local")).items() if not k.startswith(".apm/deployment-receipts") and k != ".apm/.apm-lifecycle.lock"}, sorted(src6))
        # CODEX leg (VER 12:15): relocated CODEX_HOME outside HOME, `apm install -g --target codex <hooked bundle>`, dry-run AND real, == main
        cx = {}
        for mode in ("dry", "real"):
            clear(W / "d9cx"); wcx = World(W / "d9cx"); write(wcx.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [codex]\n")
            chx = W / "d9cx" / "elsewhere" / "codex-home"; chx.mkdir(parents=True); ecx = dict(wcx.env, CODEX_HOME=str(chx))
            args = ["install", "-g", "--target", "codex", str(b)] + (["--dry-run"] if mode == "dry" else [])
            rcx, ocx = run(binary, wcx.root, ecx, *args)
            cx[mode] = (rcx, [re.sub(r"\d+\.\d+s", "Ns", l.strip()).replace(str(W / "d9cx"), "<W>") for l in ocx.splitlines() if l.strip().startswith(("[!]", "[x]", "[*]", "[i]", "|--"))],
                        sorted(manifest(chx)), sorted(k for k in manifest(wcx.home, skip=(".git", "Library", ".cache", ".apm-local")) if not k.startswith((".apm/deployment-receipts", ".apm/.apm-lifecycle")) ))
        OUTA.setdefault("CX", {})[bl] = cx
        say(f"D9-7229 {bl} CODEX_HOME outside HOME: dry rc={cx['dry'][0]} wrote CODEX_HOME={cx['dry'][2][:3]} | real rc={cx['real'][0]} wrote CODEX_HOME={cx['real'][2][:4]} {[l[:120] for l in cx['real'][1] if l.startswith('[x]')][:1]}")
        say(f"D9-7229 {bl} ADOPT-4 project leftover={sorted(src4)} install rc={r6} | uninstall leaves it={left7} | ADOPT-6 ~/.copilot leftover={sorted(src6)} install -g rc={r8} {[l[:120] for l in grepl(o8, '[!]', '[x]') if 'hooks' in l][:1]}")
    # QL 20:29 (#6823 sanctioned): RC skips a ${CLAUDE_PLUGIN_ROOT} MCP server with exactly ONE named line and writes no MCP config for it,
    # where main writes it (an unresolved-variable warning; codex: rc 1 after a partial write). Everything else stays == main.
    # A main line RC no longer prints is LOST (I7) and fails unless QL sanctions it (LOST_OK).
    SKIP_RE = r"Skipped MCP server '[^']+' from .*\$\{CLAUDE_PLUGIN_ROOT\}"
    # QL 20:31 sanctions: CODEX 'scripts/start.sh' (now deployed with the codex hooks; asserted present) and ADOPT-6 copilot
    # '.claude-plugin/plugin.json' (the native route's manifest, not a primitive; every primitive main deployed must survive).
    LOST_CX = (r"Skipped packed bundle path 'scripts/start\.sh' for target codex",)
    LOST_A6 = (r"Skipped packed bundle path '\.claude-plugin/plugin\.json' for target copilot",)
    def sanc(xl_, yl_, LOST_OK=()):
        sk = [l for l in xl_ if re.search(SKIP_RE, l)]
        xr = [l for l in xl_ if l not in sk]; yr = [l for l in yl_ if "CLAUDE_PLUGIN_ROOT" not in l and "nb-hooked-mcp" not in l]
        lost = [l for l in yr if l not in xr and not any(re.search(q, l) for q in LOST_OK)]; extra = [l for l in xr if l not in yr]
        return len(sk) == 1, lost, extra
    a4 = a6 = False
    if "main" in OUTA.get("A4", {}):
        x, y = OUTA["A4"]["RC"], OUTA["A4"]["main"]; one, lost, extra = sanc(x[1], y[1]); dd = delta(y[2], x[2])
        tree_ok = not dd["added"] and not dd["removed"] and set(dd["changed"]) <= {".mcp.json", "apm.lock.yaml"}
        a4 = x[0] == y[0] and one and not lost and not extra and tree_ok and x[4] and y[4]
        say(f"D9-7229 ADOPT-4 project-scope leftover (#6823 oracle): rc RC==main={x[0] == y[0]} one named MCP skip line={one} lost main lines={lost[:2]} extra RC lines={extra[:2]} | tree delta main->RC only .mcp.json/lock={tree_ok} {dd if not tree_ok else ''} | uninstall leaves the file RC={x[4]} main={y[4]} -> {a4}")
        x, y = OUTA["A6"]["RC"], OUTA["A6"]["main"]; one, lost, extra = sanc(x[1], y[1], LOST_A6); dd = delta(y[2], x[2])
        home_ok = not dd["added"] and set(dd["removed"]) <= {".copilot/mcp-config.json"} and set(dd["changed"]) <= {".apm/apm.lock.yaml"}
        a6 = x[0] == y[0] and one and not lost and not extra and home_ok
        say(f"D9-7229 ADOPT-6 default ~/.copilot leftover (#6823 oracle): rc RC==main={x[0] == y[0]} one named MCP skip line={one} lost main lines={lost[:2]} extra RC lines={extra[:2]} | HOME delta only no mcp-config + lock={home_ok} {dd if not home_ok else ''} -> {a6}")
    acx = False
    if "main" in OUTA.get("CX", {}):
        x, y = OUTA["CX"]["RC"], OUTA["CX"]["main"]; parts = []
        for md in ("dry", "real"):
            xs = [l for l in x[md][1] if l.startswith(("[!]", "[x]"))]
            one, lost, extra = sanc(xs, [l for l in y[md][1] if l.startswith(("[!]", "[x]")) and "installation failed" not in l and "Cannot write MCP server" not in l and not l.startswith("[x] Install failed")], LOST_CX)  # main real fails by design (#6823)
            script = md == "dry" or any(k.endswith("start.sh") for k in x[md][2])
            ok_md = x[md][0] == 0 and one and script and not lost and not extra and not any(l.startswith("[x]") for l in x[md][1]) and x[md][2] == y[md][2] and set(x[md][3]) - set(y[md][3]) <= {".apm/apm.lock.yaml"} and not (set(y[md][3]) - set(x[md][3]))
            parts.append(ok_md)
            say(f"    D9-7229 CODEX {md} (#6823 oracle): RC rc={x[md][0]} (main {y[md][0]}) one named MCP skip line={one} lost main lines={lost[:2]} extra RC lines={extra[:2]} | start.sh deployed={script} | CODEX_HOME RC==main={x[md][2] == y[md][2]} | HOME RC-only={sorted(set(x[md][3]) - set(y[md][3]))[:3]} main-only={sorted(set(y[md][3]) - set(x[md][3]))[:3]} -> {ok_md}")
        acx = all(parts)
        say(f"D9-7229 CODEX_HOME leg (dry-run + real, #6823 oracle): {acx}")
    AD["RC"] = AD.get("RC", ()) + (a4, a6, acx)
    r, m = R["RC"], R.get("main")
    fault = r["b_clean"] and r["c2"]  # every refusal path writes nothing anywhere
    say(f"D9-7229 RC FAULT (every refusal writes nothing: relative + refused link)={fault} | ADOPT RC={AD.get('RC')} main={AD.get('main')}")
    ok_b = m is not None and r["rel"] == m["rel"] and r["b_clean"]
    ok_d = m is not None and r["skl"] == m["skl"]
    for bl in R:
        if bl != "RC": say(f"D9-7229-VERDICT {bl}: [control] (a)={R[bl]['a']} (c1)={R[bl]['c1']} (c2)={R[bl]['c2']} (e)={R[bl]['e']} (expected RED on (a))")
    if m is not None: say(f"D9-7229 (c2-parity) bundle-source link under default ~/.copilot: RC={r.get('c2p')} main={m.get('c2p')} equal={r.get('c2p') == m.get('c2p')}")
    c2p_eq = m is not None and r.get("c2p") == m.get("c2p")
    ok = r["a"] and ok_b and r["c"] and ok_d and r["e"] and fault and all(AD.get("RC", (False,))) and c2p_eq
    say(f"D9-7229-VERDICT RC: {'PASS' if ok else 'FAIL'} (QL 08:37/08:57: (a) absolute outside HOME atomic + allowed roots + uninstall removes all or == default ~/.copilot residue={r['a']}; (b) relative == main={ok_b}; (c1) user-owned link succeeds atomically == ~/.copilot={r['c1']}; (c2 ~/.apm) refused before any write={r['c2']}; (c2 bundle source) parity with main={c2p_eq}; FAULT={fault}; ADOPT-1/2/3/5/4/6 + CODEX={AD.get('RC')}; (d) skills symlink == main={ok_d}; (e) truthful uninstall after refusal={r['e']})")

def _hint_lines(o): return [l.strip() for l in o.splitlines() if "Start a new session" in l or "reload-plugins" in l or "native plugin(s) deployed" in l]

def d9_7204():
    """VER 09:00 (absorbed, #7204): with "<plugin>@<mkt>": false in .claude/settings.json, the install reload hint does NOT name
    Claude, and the false is kept. hooked bundle, declared route, [claude, copilot] (native on v1.0.0, main and RC)."""
    b = bundle(OLD, "hooked", False); name = "nb-hooked"
    for bl, binary in _bins():
        tag = f"d9-7204-{bl}"; p = w.project(tag); declare(p, rel(p, b)); commit(p, "declare")
        run(binary, p, E, "install"); keys = [k for k in enabled(p / ".claude/settings.json") if k.startswith(name + "@")]
        if not keys: say(f"D9-7204 {bl}: INVALID (no native claude registration to learn the marketplace name)"); continue
        key = keys[0]; p = w.project(tag)  # same path -> same marketplace name
        cs = json.loads((p / ".claude/settings.json").read_text()); cs.setdefault("enabledPlugins", {})[key] = False
        (p / ".claude/settings.json").write_text(json.dumps(cs, indent=2) + "\n"); declare(p, rel(p, b)); commit(p, "user turned the plugin off")
        rc, o = run(binary, p, E, "install"); after = json.loads((p / ".claude/settings.json").read_text())
        kept = (after.get("enabledPlugins") or {}).get(key) is False
        hints = _hint_lines(o); names_claude = [h for h in hints if "claude" in h.lower()]
        ok = rc == 0 and kept and not names_claude
        say(f"D9-7204 {bl} install rc={rc} | {key}=false kept={kept} | hint lines={hints[:3]} | hint names Claude={bool(names_claude)}")
        say(f"D9-7204-VERDICT {bl}: {'PASS' if ok else 'FAIL'}{'' if bl == 'RC' else ' [control: expected RED]'}")

def d9_7224():
    """VER 09:00 (absorbed, #7224): native plugin with targets [claude, copilot]: the summary says "Start a new session" at most
    once (one reload hint per tool, no repeated phrase). hooked bundle, declared route. RED on main only (#7199)."""
    b = bundle(OLD, "hooked", False)
    for bl, binary in _bins():
        p = w.project(f"d9-7224-{bl}"); declare(p, rel(p, b)); commit(p, "declare"); rc, o = run(binary, p, E, "install")
        n_phrase = o.count("Start a new session"); hints = _hint_lines(o)
        ok = rc == 0 and n_phrase <= 1
        say(f"D9-7224 {bl} install rc={rc} | 'Start a new session' x{n_phrase} | {hints[:3]}")
        say(f"D9-7224-VERDICT {bl}: {'PASS' if ok else 'FAIL'}{'' if bl == 'RC' else ' [control: RED expected on main only]'}")

def d9_7230():
    """#7230 / PR #7247 under QL (A): the single-file setting is offered ONLY when a policy resolves; `compile --check` == main.
    Legs: (base) policy resolves (APM_POLICY_SOURCE = local allow policy): after --single-agents, audit --ci names
    'compilation: {strategy: single-file}', not 'apm compile'; with the setting audit rc 0. (stale-nested) same + a nested-drift
    line. (nopolicy) no resolvable policy: setting NOT offered, audit output + rc == main. (check) `apm compile --check` rc +
    output == main in the single-file world."""
    b = bundle(OLD, "plain", False)
    pol = W / "d9-7230-allow-policy.yml"; write(pol, 'name: allow\nversion: "1.0"\nenforcement: block\n')
    def flat(o): return " ".join(x.strip(" |") for x in o.split())
    def norm(o): return [re.sub(r"\d+\.\d+s|\(\d+\.\dKB\)|/\S*/run-[^/]+/[^/ ]+", "X", l.rstrip()) for l in o.splitlines() if l.strip()]
    def world_(tag, binary, env):
        p = w.project(tag); (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("targets: [claude, copilot]", "targets: [codex]"))
        write(p / "src/api/app.py", "x = 1\n")
        for nm, ap in (("root", "**"), ("api", "src/api/**")):
            write(p / f".apm/instructions/{nm}.instructions.md", f"---\ndescription: {nm}\napplyTo: '{ap}'\n---\n\nRule {nm}.\n")
        declare(p, rel(p, b)); commit(p, "codex + instructions"); ri, oi = run(binary, p, env, "install"); return p, ri
    OUT = {}
    for bl, binary in _bins():
        ep = dict(E, APM_POLICY_SOURCE=str(pol))
        # base (policy)
        p, ri = world_(f"d9-7230-{bl}", binary, ep)
        rc0, o0 = run(binary, p, ep, "compile", "--single-agents"); ra, oa = run(binary, p, ep, "audit", "--ci"); f = flat(oa)
        names = "compilation: {strategy: single-file}" in f; says_compile = "apm compile" in f
        y = (p / "apm.yml").read_text(); (p / "apm.yml").write_text(y + "compilation:\n  strategy: single-file\n"); ra2, oa2 = run(binary, p, ep, "audit", "--ci")
        ok_base = ri == 0 and rc0 == 0 and ra == 1 and names and not says_compile and ra2 == 0
        say(f"D9-7230 {bl} (base, policy resolves) audit rc={ra} names setting={names} says 'apm compile'={says_compile} policy named={'allow' in oa or str(pol) in oa} | with setting audit rc={ra2} -> {ok_base}")
        # stale-nested (policy)
        q, _ = world_(f"d9-7230n-{bl}", binary, ep)
        rd, od = run(binary, q, ep, "compile"); nested0 = (q / "src/api/AGENTS.md").exists()
        f2 = q / ".apm/instructions/api.instructions.md"; f2.write_text(f2.read_text() + "More api.\n")
        rs, os_ = run(binary, q, ep, "compile", "--single-agents"); rn, on = run(binary, q, ep, "audit", "--ci"); fn = flat(on)
        nested_line = [l.strip()[:120] for l in on.splitlines() if "src/api/AGENTS.md" in l]
        ok_n = nested0 and rn == 1 and "compilation: {strategy: single-file}" in fn and bool(nested_line)
        say(f"D9-7230 {bl} (stale-nested, policy) audit rc={rn} names setting={'compilation: {strategy: single-file}' in fn} nested-drift line={nested_line[:1]} -> {ok_n}")
        # nopolicy (no APM_POLICY_SOURCE, no git remote org)
        r_, _ = world_(f"d9-7230np-{bl}", binary, E); run(binary, r_, E, "compile", "--single-agents"); rnp, onp = run(binary, r_, E, "audit", "--ci")
        OUT[(bl, "nopolicy")] = (rnp, norm(onp)); offered = "compilation: {strategy: single-file}" in flat(onp)
        say(f"D9-7230 {bl} (nopolicy) audit rc={rnp} setting offered={offered}")
        # distributed (QL 10:47): a RESOLVED policy that ENFORCES the distributed strategy: audit --ci must NOT suggest the
        # single-file setting; the printed remedy, run exactly, leads to audit --ci rc 0
        dpol = W / "d9-7230-distributed-policy.yml"; write(dpol, 'name: distributed\nversion: "1.0"\nenforcement: block\ncompilation:\n  strategy:\n    enforce: distributed\n')
        ed = dict(E, APM_POLICY_SOURCE=str(dpol)); dq, _ = world_(f"d9-7230d-{bl}", binary, ed)
        run(binary, dq, ed, "compile", "--single-agents"); rdd, odd = run(binary, dq, ed, "audit", "--ci"); fdd = flat(odd)
        sugg = "single-file" in fdd and "compilation" in fdd
        rem = re.findall(r"Run '(apm [^']+)'", odd)
        rr_, or_ = run(binary, dq, ed, *shlex.split(rem[0])[1:]) if rem else (None, "")
        rda, oda = run(binary, dq, ed, "audit", "--ci")
        ok_d = rdd == 1 and not sugg and bool(rem) and rr_ == 0 and rda == 0
        say(f"D9-7230 {bl} (distributed policy) audit rc={rdd} suggests single-file={sugg} printed remedy={rem[:1]} -> ran rc={rr_} | audit after rc={rda} {last(oda)} -> {ok_d}")
        OUT[(bl, "dist")] = ok_d
        # check (single-file world): compile --check
        c_, _ = world_(f"d9-7230ck-{bl}", binary, E); run(binary, c_, E, "compile", "--single-agents"); rck, ock = run(binary, c_, E, "compile", "--check")
        OUT[(bl, "check")] = (rck, norm(ock)); OUT[(bl, "offered")] = offered
        say(f"D9-7230 {bl} (check) compile --check rc={rck} {last(ock, 2)}")
        OUT[(bl, "ok")] = ok_base and ok_n
    for bl, _b in _bins():
        if bl == "RC": continue
        say(f"D9-7230-VERDICT {bl}: {'PASS' if OUT[(bl, 'ok')] else 'FAIL'} [control: expected RED on base/stale-nested]")
    if ("main", "nopolicy") in OUT:
        np_eq = OUT[("RC", "offered")]  # QL 10:47: with no resolved policy, offering the setting IS the #7230 fix
        ck_eq = OUT[("RC", "check")] == OUT[("main", "check")]
        if not ck_eq: say(f"    check RC vs main: {OUT[('RC', 'check')]} vs {OUT[('main', 'check')]}")
        say(f"D9-7230-VERDICT RC: {'PASS' if OUT[('RC', 'ok')] and np_eq and ck_eq and OUT[('RC', 'dist')] else 'FAIL'} (base+stale-nested with policy={OUT[('RC', 'ok')]}; nopolicy offers the setting={np_eq}; distributed policy: no single-file + remedy converges={OUT[('RC', 'dist')]}; compile --check == main={ck_eq})")

def d9_7234():
    """VER 09:00 (#7234, PR #7247): after `apm install -g`, `apm audit --ci` in ~ gives no `apm init` hint.
    QL 09:10 control: a NON-home folder with .apm/ and no apm.yml keeps main's advice (rc + [x] rows == main)."""
    b = bundle(OLD, "plain", False); ctl = {}
    for bl, binary in _bins():
        ww = World(W / f"d9-7234-{bl}"); write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
        r1, o1 = run(binary, ww.root, ww.env, "install", "-g", str(b)); ra, oa = run(binary, ww.home, ww.env, "audit", "--ci")
        init = [l.strip()[:160] for l in oa.splitlines() if "apm init" in l]
        nh = ww.root / "not-home"; write(nh / ".apm/instructions/x.instructions.md", "---\napplyTo: '**'\ndescription: x\n---\nx\n")
        rc_n, o_n = run(binary, nh, ww.env, "audit", "--ci")
        ctl[bl] = (rc_n, [re.sub(r"\s+", " ", l.strip()) for l in o_n.splitlines() if "[x]" in l or "apm init" in l])
        ok = r1 == 0 and not init
        say(f"D9-7234 {bl} install -g rc={r1} | audit --ci in ~ rc={ra} | apm init hint={init[:1]} | {last(oa, 1)} | non-home .apm/ folder: audit rc={rc_n} rows={ctl[bl][1][:2]}")
        say(f"D9-7234-VERDICT {bl}: {'PASS' if ok else 'FAIL'}{'' if bl == 'RC' else ' [control: expected RED]'} (home leg)")
    if "main" in ctl:
        same = ctl["RC"] == ctl["main"]
        say(f"D9-7234-VERDICT RC non-home control == main: {'PASS' if same else 'FAIL'}" + ("" if same else f" | RC={ctl['RC']} main={ctl['main']}"))

def p7151():
    """VER 09:00 (absorbed, #7151 prune): local A->C and B->C; drop A from apm.yml and `apm prune`: C kept and its
    declaring_parent re-pointed to B (never a removed row); frozen == audit; P1 a second prune is a 0-byte change;
    SIGINT at several points during prune, then a rerun converges to the clean result."""
    import yaml
    def setup(tag, alias=False):
        p = w.project(tag)
        for x, dep in (("a", "../c-alias" if alias else "../c"), ("b", "../c"), ("c", None)):
            write(p / f"vendor/{x}/apm.yml", f"name: p{x}\nversion: 1.0.0\n" + (f"dependencies:\n  apm:\n    - {dep}\n" if dep else ""))
            write(p / f"vendor/{x}/.apm/instructions/{x}.instructions.md", f'---\napplyTo: "**/*.{x}"\ndescription: {x}\n---\nrule {x}\n')
        if alias: os.symlink("c", p / "vendor/c-alias")
        (p / "apm.yml").write_text((p / "apm.yml").read_text() + "dependencies:\n  apm:\n    - ./vendor/a\n    - ./vendor/b\n"); commit(p, "a b c")
        return p
    def rows(p):
        d = yaml.safe_load((p / "apm.lock.yaml").read_text()) if (p / "apm.lock.yaml").exists() else {}
        return d.get("dependencies") or []
    for (bl, binary), alias in [(x, a) for a in (False, True) for x in _bins()]:
        bl = bl + ("/alias" if alias else ""); p = setup(f"p7151-{bl.replace('/', '-')}", alias); ri, oi = run(binary, p, E, "install")
        c0 = [r for r in rows(p) if "vendor/c" in str(r.get("local_path", "")) or str(r.get("repo_url", "")).endswith("/c")]
        (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("    - ./vendor/a\n", "")); commit(p, "drop a")
        rp, op = run(binary, p, E, "prune"); rs = rows(p)
        keys = {str(r.get("local_path")) for r in rs} | {str(r.get("repo_url")) for r in rs}
        c1 = [r for r in rs if "vendor/c" in str(r.get("local_path", "")) or str(r.get("repo_url", "")).endswith("/c")]
        a_gone = not any("vendor/a" in str(r.get("local_path", "")) for r in rs)
        dp = c1[0].get("declaring_parent") if c1 else "MISSING"
        dp_ok = bool(c1) and (dp is None or (str(dp) in keys and "a" not in os.path.basename(str(dp).rstrip("/")) and "b" in os.path.basename(str(dp).rstrip("/"))))
        rf, of = run(binary, p, E, "install", "--frozen"); ra, oa = run(binary, p, E, "audit", "--ci")
        m1 = manifest(p); rp2, op2 = run(binary, p, E, "prune"); m2 = manifest(p)
        # SIGINT sweep (VER 09:27 STRICT): one fixed path; clean-prune reference built there; per point a fresh world at the same
        # path, SIGINT during prune, then a PLAIN rerun `apm prune` must converge with no manual step: rc 0, lock + apm_modules
        # bytes == clean prune, frozen == audit rc 0. A refusal at any point is RED.
        qtag = f"p7151-{bl.replace('/', '-')}-sig"
        def drop_a(q): (q / "apm.yml").write_text((q / "apm.yml").read_text().replace("    - ./vendor/a\n", "")); commit(q, "drop a")
        def st(q): return (yaml.safe_load((q / "apm.lock.yaml").read_text()) if (q / "apm.lock.yaml").exists() else None), (manifest(q / "apm_modules") if (q / "apm_modules").exists() else {})
        q = setup(qtag, alias); run(binary, q, E, "install"); drop_a(q); run(binary, q, E, "prune"); ref_l, ref_m = st(q); conv = []
        for d in (() if os.environ.get("NB_P7151_MODE") in ("fault", "p1", "unrestored") else (0.7, 0.8, 0.8, 0.8, 0.8, 0.8, 0.9) if alias else (0.15, 0.3, 0.5, 0.8)):
            q = setup(qtag, alias); run(binary, q, E, "install"); drop_a(q)
            pr = subprocess.Popen([str(binary), "prune"], cwd=q, env=E, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            time.sleep(d); pr.send_signal(signal.SIGINT)
            try: pr.communicate(timeout=60)
            except subprocess.TimeoutExpired: pr.kill(); pr.communicate()
            landed(f"P7151 {bl}", pr.returncode)
            rr, orr = run(binary, q, E, "prune"); lq, mq = st(q)
            rfq, ofq = run(binary, q, E, "install", "--frozen"); raq, oaq = run(binary, q, E, "audit", "--ci")
            same_l = json.dumps(lq, sort_keys=True, default=str) == json.dumps(ref_l, sort_keys=True, default=str); same_m = mq == ref_m
            good = rr == 0 and same_l and same_m and rfq == raq == 0; conv.append(good)
            if not good:
                rows_q = {str(r.get("repo_url")): r for r in (lq or {}).get("dependencies") or []}; rows_r = {str(r.get("repo_url")): r for r in (ref_l or {}).get("dependencies") or []}
                say(f"    P7151 {bl} SIGINT d={d} NOT CONVERGED: rerun prune rc={rr} {[l.strip()[:200] for l in grepl(orr, '[x]')][:1]} | lock==clean {same_l} (rows only in rerun={sorted(set(rows_q) - set(rows_r))}, only in clean={sorted(set(rows_r) - set(rows_q))}) | apm_modules==clean {same_m}{'' if same_m else ' ' + str(delta(ref_m, mq))} | frozen rc={rfq} audit rc={raq}")
        # SEAM-PINNED (VER 12:57): venv builds only. Interrupt right AFTER each published write of the prune (pub:N),
        # then a PLAIN rerun prune must converge exactly like the timed points.
        if os.environ.get("NB_P7151_MODE") in (None, "", "seam") and binary != OLD:
            seam = str(Path(__file__).parent / "seam"); q = setup(qtag, alias); run(binary, q, E, "install"); drop_a(q)
            logf = W / f"pin-{qtag}.log"; clear(logf)
            run(binary, q, dict(E, PYTHONPATH=seam, B2_INTERRUPT="log", B2_INTERRUPT_LOG=str(logf)), "prune")
            npub = sum(1 for l in (logf.read_text().splitlines() if logf.exists() else []) if l.startswith("pub"))
            pins = []
            for n in range(1, min(npub, 14) + 1):
                q = setup(qtag, alias); run(binary, q, E, "install"); drop_a(q)
                ri_, oi_ = run(binary, q, dict(E, PYTHONPATH=seam, B2_INTERRUPT=f"pub:{n}"), "prune")
                rr, orr = run(binary, q, E, "prune"); lq, mq = st(q)
                rfq, ofq = run(binary, q, E, "install", "--frozen"); raq, oaq = run(binary, q, E, "audit", "--ci")
                good = rr == 0 and json.dumps(lq, sort_keys=True, default=str) == json.dumps(ref_l, sort_keys=True, default=str) and mq == ref_m and rfq == raq == 0
                pins.append(good)
                if not good: say(f"    P7151 {bl} SEAM pub:{n} NOT CONVERGED: interrupted rc={ri_} | rerun prune rc={rr} {[l.strip()[:200] for l in grepl(orr, '[x]')][:1]} | apm_modules==clean {mq == ref_m} | frozen rc={rfq} audit rc={raq}")
            say(f"    P7151 {bl} SEAM-PINNED prune interrupts: {npub} publish points, pinned {len(pins)}: {sum(pins)}/{len(pins)} plain-rerun converge")
            if bl.startswith("RC"): conv.append(bool(pins) and all(pins))
        # FAULT leg (VER 09:43, deterministic): lock made immutable (chflags uchg) so prune's lock rewrite fails after any delete;
        # then clear the flag and a PLAIN rerun `apm prune` must converge (clean bytes, frozen == audit rc 0).
        if os.environ.get("NB_P7151_MODE") == "p1": q = None
        else:
          q = setup(qtag, alias); run(binary, q, E, "install"); drop_a(q); fl0, fm0 = st(q)
          def deployed(q): return {k: v for k, v in manifest(q).items() if not k.startswith("apm_modules") and k != ".apm-local/installation"}
          dp0 = deployed(q)
          subprocess.run(["chflags", "uchg", str(q / "apm.lock.yaml")], check=True)
          rfa, ofa = run(binary, q, E, "prune"); fl1, fm1 = st(q); dp1 = deployed(q)
          subprocess.run(["chflags", "nouchg", str(q / "apm.lock.yaml")], check=True)
          deleted = sorted(set(fm0) - set(fm1)); refused_clean = rfa != 0 and fm1 == fm0 and fl1 == fl0
          rr2, orr2 = run(binary, q, E, "prune"); fl2, fm2 = st(q)
          rf2, of2 = run(binary, q, E, "install", "--frozen"); ra2, oa2 = run(binary, q, E, "audit", "--ci")
          same2 = json.dumps(fl2, sort_keys=True, default=str) == json.dumps(ref_l, sort_keys=True, default=str) and fm2 == ref_m
          untouched = dp1 == dp0  # QL 10:17: lock + every deployed file byte-UNCHANGED on the failed prune (apm_modules may be partly pruned)
          fault_ok = untouched and rr2 == 0 and same2 and rf2 == ra2 == 0
          shape = rr2 != 0 and "Cannot prune" in orr2
          say(f"    P7151 {bl} FAULT (immutable lock): faulted prune rc={rfa} {[l.strip()[:160] for l in grepl(ofa, '[x]', 'Error', 'error')][:1]} | apm_modules deleted before the lock write failed={deleted[:3]} | refused before any delete={refused_clean} | LOCK + deployed files unchanged on the failed prune={untouched}{'' if untouched else ' ' + str(delta(dp0, dp1))}"
              f" | flag cleared, plain rerun prune rc={rr2} {[l.strip()[:160] for l in grepl(orr2, '[x]')][:1]} | KI shape reproduced={shape} | bytes == clean={same2} frozen rc={rf2} audit rc={ra2} -> {fault_ok}")
          conv.append(fault_ok)
        # UNRESTORED leg (VER 12:32, #7263 _exit_unrestored): lock immutable AND the deployed dir of a pruned file locked
        # (real chflags uchg, timed by the seam right before the restore copies into it). Expect rc 1, every unrestored
        # file named with where its copy is kept, other deployed files restored; then execute the printed remedy
        # (copy back from the retained copy) and a plain prune must converge. venv builds only (frozen v1.0.0 has no seam).
        if os.environ.get("NB_P7151_MODE") in (None, "", "fault", "unrestored") and binary != OLD:
          seam = str(Path(__file__).parent / "seam")
          q = setup(qtag, alias); run(binary, q, E, "install"); drop_a(q); fl0, fm0 = st(q)
          def deployed(q): return {k: v for k, v in manifest(q).items() if not k.startswith("apm_modules") and k != ".apm-local/installation"}
          dp0 = deployed(q); nrd = q / ".github/instructions"; logf = W / f"nr-{qtag}.log"; clear(logf)
          subprocess.run(["chflags", "uchg", str(q / "apm.lock.yaml")], check=True)
          ru, ou = run(binary, q, dict(E, PYTHONPATH=seam, B2_NORESTORE_DIR=str(nrd), B2_INTERRUPT="log", B2_INTERRUPT_LOG=str(logf)), "prune")
          fired = logf.exists() and "norestore" in logf.read_text()
          subprocess.run(["chflags", "nouchg", str(nrd)], check=False); subprocess.run(["chflags", "nouchg", str(q / "apm.lock.yaml")], check=True)
          fl1, fm1 = st(q); dp1 = deployed(q); dd = delta(dp0, dp1)
          lines = [re.sub(str(q), "<P>", l.strip())[:240] for l in ou.splitlines() if l.strip()]
          gone = [k for k in dp0 if k not in dp1]
          named = all(any(os.path.basename(g) in l for l in lines) for g in gone)
          copies = re.findall(r"its copy is (\S+?)[,;)]?(?:\s|$)", ou)
          lock_same = fl1 == fl0
          others_ok = all(dp1.get(k) == v for k, v in dp0.items() if k not in gone)
          ok_u = ru == 1 and fired and bool(gone) and named and lock_same and others_ok and "Traceback" not in ou
          say(f"    P7151 {bl} UNRESTORED (lock immutable + {nrd.relative_to(q)} locked at restore): seam fired={fired} rc={ru} | lock unchanged={lock_same} | deployed not restored={gone} named in output={named} | other deployed files byte-equal={others_ok} | copies named={copies[:3]} | traceback={'Traceback' in ou}")
          for l in lines[-12:]: say(f"      | {l}")
          # printed remedy: copy back from the retained pre-command copies, then retry
          for g, c in zip(gone, copies):
              if Path(c).is_file(): (q / g).parent.mkdir(parents=True, exist_ok=True); shutil.copy2(c, q / g)
          dp2 = deployed(q); restored = all(dp2.get(k) == v for k, v in dp0.items())
          rr3, orr3 = run(binary, q, E, "prune"); fl3, fm3 = st(q)
          rf3, of3 = run(binary, q, E, "install", "--frozen"); ra3, oa3 = run(binary, q, E, "audit", "--ci")
          same3 = json.dumps(fl3, sort_keys=True, default=str) == json.dumps(ref_l, sort_keys=True, default=str) and fm3 == ref_m
          ok_r = restored and rr3 == 0 and same3 and rf3 == ra3 == 0
          say(f"    P7151 {bl} UNRESTORED remedy (copy back from the named copy, then plain prune): deployed bytes == pre-command={restored} | prune rc={rr3} {[l.strip()[:160] for l in grepl(orr3, '[x]')][:1]} | bytes == clean={same3} frozen rc={rf3} audit rc={ra3} -> {ok_u and ok_r}")
          if bl.startswith("RC"):
              if not fired and not gone and lock_same and others_ok:
                  say(f"    P7151 {bl} UNRESTORED: restore path NOT REACHABLE here (the failed prune left every deployed file intact, nothing to restore) -> not counted")
              else: conv.append(ok_u and ok_r)
        clear(W / qtag)
        if m1 != m2: say(f"    P7151 {bl} P1 second prune changed bytes: {delta(m1, m2)}")
        rep = []
        for k in range(0 if os.environ.get("NB_P7151_MODE") in ("fault", "unrestored") else 10 if alias else 3):
            q = setup(qtag + "-rep", alias); run(binary, q, E, "install"); drop_a(q); run(binary, q, E, "prune")
            a1 = manifest(q); rq, oq = run(binary, q, E, "prune"); a2 = manifest(q)
            rep.append(a1 == a2)
            if a1 != a2: say(f"    P7151 {bl} P1 repeat {k + 1}: second prune changed bytes {delta(a1, a2)} (lock changed={'apm.lock.yaml' in delta(a1, a2)['changed']})")
        clear(W / (qtag + "-rep"))
        say(f"    P7151 {bl} P1 repeat (QL 10:16: prune; prune again = 0 bytes, lock included) x{len(rep)}: {sum(rep)}/{len(rep)} byte-equal")
        m1, m2 = (m1, m2) if all(rep) else (m1, None)
        ok = ri == 0 and rp == 0 and a_gone and dp_ok and rf == ra and rp2 == 0 and m1 == m2 and all(conv)
        say(f"P7151 {bl} install rc={ri} c.declaring_parent before={c0[0].get('declaring_parent') if c0 else None} | prune rc={rp} a removed={a_gone} c kept={bool(c1)} c.declaring_parent after={dp} (names a surviving row, b)={dp_ok} | frozen rc={rf} audit rc={ra} equal={rf == ra} | 2nd prune rc={rp2} 0-byte={m1 == m2} {last(op2)} | SIGINT plain-rerun converges (bytes == clean, frozen == audit rc 0) per point={conv}")
        if land_line("P7151", f"P7151 {bl}"): say(f"P7151-VERDICT {bl}: {'PASS' if ok else 'FAIL'}{'' if bl.startswith('RC') else ' [control]'}")

def p7151r():
    """VER 09:24: reproduce the P7151 alias SIGINT shape (rerun prune rc 1 "Cannot prune ... apm_modules copy ... missing"),
    run the remedy EXACTLY as printed, then `apm prune` again: converges to clean-prune bytes (lock + apm_modules)? frozen == audit?"""
    import yaml
    def setup(path):
        if path.exists(): clear(path)
        p = w.project(path.name)
        for x, dep in (("a", "../c-alias"), ("b", "../c"), ("c", None)):
            write(p / f"vendor/{x}/apm.yml", f"name: p{x}\nversion: 1.0.0\n" + (f"dependencies:\n  apm:\n    - {dep}\n" if dep else ""))
            write(p / f"vendor/{x}/.apm/instructions/{x}.instructions.md", f'---\napplyTo: "**/*.{x}"\ndescription: {x}\n---\nrule {x}\n')
        os.symlink("c", p / "vendor/c-alias")
        (p / "apm.yml").write_text((p / "apm.yml").read_text() + "dependencies:\n  apm:\n    - ./vendor/a\n    - ./vendor/b\n"); commit(p, "a b c")
        return p
    def state(p):
        lock = (p / "apm.lock.yaml").read_text() if (p / "apm.lock.yaml").exists() else ""
        return yaml.safe_load(lock) or {}, {k: v for k, v in manifest(p / "apm_modules").items()} if (p / "apm_modules").exists() else {}
    for bl, binary in _bins():
        if bl == "RC": continue
        path = W / f"p7151r-{bl}"
        p = setup(path); run(binary, p, E, "install"); (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("    - ./vendor/a\n", "")); commit(p, "drop a")
        rp, op = run(binary, p, E, "prune"); ref_lock, ref_mod = state(p)
        hit = None
        for t in range(20):
            d = (0.8, 0.75, 0.85, 0.7, 0.9)[t % 5]
            p = setup(path); run(binary, p, E, "install"); (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("    - ./vendor/a\n", "")); commit(p, "drop a")
            pr = subprocess.Popen([str(binary), "prune"], cwd=p, env=E, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            time.sleep(d); pr.send_signal(signal.SIGINT)
            try: pr.communicate(timeout=60)
            except subprocess.TimeoutExpired: pr.kill(); pr.communicate()
            landed(f"P7151R {bl}", pr.returncode)
            rr, orr = run(binary, p, E, "prune")
            if rr != 0 and "Cannot prune" in orr: hit = (t, d, rr, orr); break
        if not land_line("P7151R", f"P7151R {bl}"): continue
        if not hit: say(f"P7151R {bl}: shape NOT reproduced in 20 tries (0.7-0.9s)"); continue
        t, d, rr, orr = hit
        say(f"P7151R {bl}: shape reproduced on try {t + 1} at d={d}s; rerun prune rc={rr}; full output:")
        for l in [x for x in orr.splitlines() if x.strip()]: say("    |", l[:300])
        rem = re.findall(r"[Rr]un '(apm [^']+)'", orr) or re.findall(r"`(apm [^`]+)`", orr) or re.findall(r"(?m)^\s*(apm (?:install|prune|update)[^\n]*)$", orr)
        if not rem:
            say(f"P7151R {bl}: NO remedy command printed in the refusal; trying none (refusal names no next step)"); continue
        cmd = rem[0].strip(); say(f"P7151R {bl}: executing the printed remedy exactly: `{cmd}`")
        r1, o1 = run(binary, p, E, *shlex.split(cmd)[1:]); say(f"    remedy rc={r1} last={last(o1, 2)}")
        r2, o2 = run(binary, p, E, "prune"); say(f"    then apm prune rc={r2} last={last(o2)}")
        lk, md = state(p)
        same_lock = json.dumps(lk, sort_keys=True, default=str) == json.dumps(ref_lock, sort_keys=True, default=str)
        same_mod = md == ref_mod
        rf, of = run(binary, p, E, "install", "--frozen"); ra, oa = run(binary, p, E, "audit", "--ci")
        say(f"P7151R {bl}: converged to clean-prune bytes: lock={same_lock} apm_modules={same_mod}" + ("" if same_mod else f" (apm_modules delta clean->now {delta(ref_mod, md)})") + ("" if same_lock else f" (lock rows now={[r.get('repo_url') for r in lk.get('dependencies') or []]} clean={[r.get('repo_url') for r in ref_lock.get('dependencies') or []]})")
            + f" | frozen rc={rf} audit rc={ra} equal={rf == ra} {last(oa)}")
        say(f"P7151R-VERDICT {bl}: {'RECOVERS' if r1 == 0 and r2 == 0 and same_lock and same_mod and rf == ra == 0 else 'DOES NOT RECOVER'} via the printed remedy `{cmd}`")

def n4s():
    """QL (zero-KI): user-scope hooked `apm install -g` interrupted -> plain rerun must converge (I2/I3), no apm-atomic-* left.
    Deterministic seam (files/seam/sitecustomize.py) on the venv builds (main, RC): log every publish (os.replace/rename) and
    staging create; then for each point a fresh world, KeyboardInterrupt right AFTER it, audit, rerun, second rerun.
    v1.0.0 (frozen binary, no sitecustomize): timing points 1.8, 1.95, 2.05, 2.2 s instead. Records lock-row deltas vs a clean install."""
    import yaml
    seam = str(Path(__file__).parent / "seam")
    shape = os.environ.get("N4S_SHAPE", "hooked")
    def mkworld(tag):
        base = W / f"n4s-{tag}"; clear(base); ww = World(base)
        write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"); return ww
    def state(ww): return _scope_state(ww, ww.home, True)
    def lockrows(ww):
        f = ww.home / ".apm/apm.lock.yaml"; d = yaml.safe_load(f.read_text()) if f.exists() else {}
        return {str(r.get("repo_url")): r for r in (d or {}).get("dependencies") or []}
    only = [x for x in os.environ.get("N4S_BINS", "").split(",") if x]
    for bl, binary in [x for x in _bins() if not only or x[0] in only]:
        frozen = bl == "v1.0.0"
        src = source(W / f"n4s-src-{bl}", shape); b = pack(binary, src, E, False)
        ref_w = mkworld(bl); rc, o = run(binary, ref_w.root, ref_w.env, "install", "-g", str(b)); ref = state(ref_w); ref_rows = lockrows(ref_w)
        points = []
        if frozen: points = [("time", d) for d in (1.8, 1.95, 2.05, 2.2)]
        else:
            lw = mkworld(bl); logf = W / f"n4s-{bl}.seam.log"; clear(logf); el = dict(lw.env, PYTHONPATH=seam, B2_INTERRUPT="log", B2_INTERRUPT_LOG=str(logf))
            run(binary, lw.root, el, "install", "-g", str(b))
            rows = [l.split("\t") for l in logf.read_text().splitlines()] if logf.exists() else []
            say(f"N4S {bl} write points in a clean install -g: {len([r for r in rows if r[0] == 'pub'])} publishes, {len([r for r in rows if r[0] == 'stage'])} staging creates")
            for k, n_, path in rows: say(f"    {k} #{n_}: {path.replace(str(lw.root), '<W>')}")
            points = [(k, int(n_)) for k, n_, _ in rows]
        res = []
        for kind, x in points:
            ww = mkworld(bl); e = dict(ww.env)  # SAME path as the reference (state embeds absolute HOME paths)
            if kind == "time":
                pr = subprocess.Popen([str(binary), "install", "-g", str(b)], cwd=ww.root, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                time.sleep(x); pr.send_signal(signal.SIGINT)
                try: out, _ = pr.communicate(timeout=120)
                except subprocess.TimeoutExpired: pr.kill(); out = "HUNG"
                ri = pr.returncode; landed(f"N4S {bl}", ri)
            else:
                ri, out = run(binary, ww.root, dict(e, PYTHONPATH=seam, B2_INTERRUPT=f"{kind}:{x}"), "install", "-g", str(b))
            torn = state(ww); sa = strays(ww.home, ww.root)
            r1, o1 = run(binary, ww.root, e, "install", "-g", str(b)); s1 = state(ww); rows1 = lockrows(ww); sb = strays(ww.home, ww.root)
            r2, o2 = run(binary, ww.root, e, "install", "-g", str(b)); s2 = state(ww)
            conv1, conv2 = s1 == ref, s2 == ref
            rowdiff = {k: "only-in-rerun" if k not in ref_rows else ("missing-in-rerun" if k not in rows1 else "differs") for k in set(ref_rows) | set(rows1)
                       if json.dumps(rows1.get(k), sort_keys=True, default=str) != json.dumps(ref_rows.get(k), sort_keys=True, default=str)}
            fields = {}
            for k in rowdiff:
                a_, b_ = ref_rows.get(k) or {}, rows1.get(k) or {}
                fields[k] = sorted(f for f in set(a_) | set(b_) if json.dumps(a_.get(f), sort_keys=True, default=str) != json.dumps(b_.get(f), sort_keys=True, default=str))
            res.append(conv1)
            say(f"N4S {bl} {kind}@{x}: interrupted rc={ri} {last(out)} | torn==clean={torn == ref} | apm-atomic after interrupt={sa} after rerun={sb}"
                f" | rerun rc={r1} converged={conv1}{'' if conv1 else ' delta=' + str({kk: vv[:5] for kk, vv in delta(ref, s1).items() if vv})} lock rows differing={rowdiff} fields={fields}"
                f" | 2nd rerun rc={r2} converged={conv2}")
            clear(ww.root)
        if land_line("N4S", f"N4S {bl}"): say(f"N4S-VERDICT {bl}: {'PASS' if all(res) else 'FAIL'} ({sum(res)}/{len(res)} points converge on one plain rerun)")

def reloc():
    """QL/VER 12:27: every relocatable user root (user_root_paths registry) relocated OUTSIDE HOME; hooked local bundle;
    `apm install -g --target <t>` dry-run + real; per target: refused or OK on main and the RC, atomicity, RC == main."""
    b = bundle(OLD, "hooked", False)
    TG = (("claude", "CLAUDE_CONFIG_DIR"), ("copilot", "COPILOT_HOME"), ("codex", "CODEX_HOME"), ("hermes", "HERMES_HOME"), ("opencode", "XDG_CONFIG_HOME"), ("pi", "PI_CODING_AGENT_DIR"))
    NOISE = (".git", "Library", ".cache", ".apm-local")
    R = {}
    for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
        for t, var in TG:
            for mode in ("dry", "real"):
                base = W / "reloc" / t; clear(base); ww = World(base)
                write(ww.home / ".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [{t}]\n")
                rr = base / "elsewhere" / f"{t}-root"; rr.mkdir(parents=True); e = dict(ww.env, **{var: str(rr)})
                h0 = {k for k in manifest(ww.home, skip=NOISE) if not k.startswith((".apm/deployment-receipts", ".apm/.apm-lifecycle"))}
                rc, o = run(binary, ww.root, e, "install", "-g", "--target", t, str(b), *(["--dry-run"] if mode == "dry" else []))
                h1 = {k for k in manifest(ww.home, skip=NOISE) if not k.startswith((".apm/deployment-receipts", ".apm/.apm-lifecycle", ".apm/apm.lock.yaml", ".apm/apm.yml"))}
                wrote_r = sorted(manifest(rr)); wrote_h = sorted(h1 - h0)
                xl = [re.sub(r"/\S*/reloc/" + t, "<W>", l.strip())[:220] for l in o.splitlines() if l.strip().startswith("[x]")]
                R[(bl, t, mode)] = (rc, xl, wrote_r, wrote_h)
                state = "REFUSED" if rc != 0 else "OK"
                atomic = "" if rc == 0 else f" atomic={not wrote_r and not wrote_h}"
                say(f"RELOC {bl} {t} ({var} outside HOME) {mode}: rc={rc} {state}{atomic} | wrote under relocated root={wrote_r[:4]} | HOME writes={wrote_h[:4]} | {xl[:1]}")
                clear(base)
    for t, var in TG:
        line = []
        for mode in ("dry", "real"):
            r, m = R.get(("RC", t, mode)), R.get(("main", t, mode))
            if r is None or m is None: continue
            line.append(f"{mode}: main={'REFUSED' if m[0] else 'OK'} RC={'REFUSED' if r[0] else 'OK'} same rc+[x]={(r[0], r[1]) == (m[0], m[1])}")
        say(f"RELOC-SUMMARY {t} ({var}): " + " | ".join(line))

def ismoke():
    """VER 12:57 (transaction.py moved): project-scope local bundle REINSTALL (v1 -> v2 contents), SIGINT at 3 points,
    then a plain rerun `apm install <bundle>` converges to the bytes of an uninterrupted reinstall; frozen == audit rc 0."""
    pts = [float(x) for x in os.environ.get("ISMOKE_DS", "0.1,0.2,0.3,0.4,0.8,1.3").split(",")]
    for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
        tag = f"ism-{bl}"
        # pack v1 and v2 ONCE; every world gets byte-identical copies (a re-pack changes packed_at and so the recorded bundle hash)
        pk = W / f"{tag}-packs"; clear(pk); pw = World(pk); src = source(pw.root, "hooked")
        b1x = pw.root / "b1"; shutil.copytree(pack(binary, src, pw.env, False), b1x)
        write(src / ".apm/skills/t/SKILL.md", "---\nname: t\ndescription: hooked second v2\n---\nSecond v2.\n")
        write(src / "scripts/start.sh", "#!/bin/sh\necho v2\n", 0o755); clear(src / "dist")
        b2x = pw.root / "b2"; shutil.copytree(pack(binary, src, pw.env, False), b2x)
        def mk():
            clear(W / tag); ww = World(W / tag); p = ww.project("proj")
            bb = ww.root / "bundle"; shutil.copytree(b1x, bb); r1, o1 = run(binary, p, ww.env, "install", rel(p, bb)); assert r1 == 0, o1
            clear(bb); shutil.copytree(b2x, bb); return ww, p, bb
        def state(ww, p): return {k: v for k, v in tree_norm(p).items() if not k.startswith(".apm-local")}, None  # packed_at normalised
        ww, p, bb = mk(); rr, orr = run(binary, p, ww.env, "install", rel(p, bb)); ref = state(ww, p)
        changed = rr == 0; res = []; landed_n = 0
        for d in pts:
            ww, p, bb = mk()
            pr = subprocess.Popen([str(binary), "install", rel(p, bb)], cwd=p, env=ww.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            time.sleep(d); pr.send_signal(signal.SIGINT)
            try: oi, _ = pr.communicate(timeout=60)
            except subprocess.TimeoutExpired: pr.kill(); oi, _ = pr.communicate()
            landed_n += pr.returncode != 0
            r2, o2 = run(binary, p, ww.env, "install", rel(p, bb)); now = state(ww, p)
            rf, of = run(binary, p, ww.env, "install", "--frozen"); ra, oa = run(binary, p, ww.env, "audit", "--ci")
            good = r2 == 0 and now[0] == ref[0] and rf == ra == 0
            res.append(good)
            say(f"    ISMOKE {bl} SIGINT d={d}: interrupted rc={pr.returncode} | rerun rc={r2} {[l.strip()[:160] for l in grepl(o2, '[x]')][:1]} | project bytes == clean reinstall={now[0] == ref[0]}{'' if now[0] == ref[0] else ' ' + str(delta(ref[0], now[0]))} | frozen rc={rf} audit rc={ra} -> {good}")
        clear(W / tag); clear(pk)
        say(f"ISMOKE-VERDICT {bl}: {('PASS' if changed and all(res) else 'FAIL') if landed_n else 'INVALID'} (clean reinstall rc={rr}; {sum(res)}/{len(res)} converge; timed SIGINT landed at {landed_n} point(s); none landed = INVALID, QL 18:53){'' if bl == 'RC' else ' [control]'}")

def ovl():
    """VER 13:23 (#7186 613dcc8b, finalize overlap line): user-scope Claude bundle converge. v1.0.0 `install -g <bundle>`
    (loose), then the build's `install -g <bundle>` (converge: native + loose retired), then two reruns. Every folder the
    'reads the same skill from more than one folder' line names must exist after that command; reruns are 0-byte.
    #7273 gate (VER 14:32): ONE install converges (rerun1 byte no-op incl ~/.apm/apm.lock.yaml) and no "Kept ... another
    local bundle's files" line when no other bundle exists; [claude, copilot] and [claude]-only."""
    PFX = "A harness reads the same skill from more than one folder: "
    b = bundle(OLD, "hooked", False)
    NOISE = (".git", "Library", ".cache", ".apm-local")
    for tg in ("[claude]", "[claude, copilot]"):
        for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
            base = W / f"ovl-{bl}"; clear(base); ww = World(base)
            write(ww.home / ".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: {tg}\n")
            r0, o0 = run(OLD, ww.root, ww.env, "install", "-g", str(b))
            def hs(): return {k: v for k, v in manifest(ww.home, skip=NOISE).items() if not k.startswith((".apm/.apm-lifecycle", ".apm/deployment-receipts"))}
            res = []
            for step in ("converge", "rerun1", "rerun2"):
                h0 = hs(); r, o = run(binary, ww.root, ww.env, "install", "-g", str(b)); h1 = hs()
                ol = [l.strip() for l in o.splitlines() if PFX in l]
                named = []
                for l in ol:
                    for grp in re.findall(r"\(([^)]*)\)", l.split(PFX, 1)[1]):
                        named += [x.strip() for x in grp.split(",") if x.strip()]
                def ex(x):
                    x = x.replace("~", str(ww.home), 1) if x.startswith("~") else x
                    return os.path.lexists(x)
                missing = [x for x in named if not ex(x)]
                dd = delta(h0, h1); zero = not (dd["added"] or dd["removed"] or dd["changed"])
                loose = sorted(k for k in h1 if k.startswith(".claude/skills/") or k.startswith(".agents/skills/"))
                kept = [l.strip()[:200] for l in o.splitlines() if "Kept" in l and "another local bundle" in l]
                res.append((r, missing, (zero if step != "converge" else True) and not kept))
                say(f"    OVL {bl} targets={tg} {step}: rc={r} | overlap lines={len(ol)} names={named[:4]} | named folders missing after the command={missing} | 0-byte={zero} | loose skill files left={loose[:3]} | false 'Kept ... another local bundle' lines={kept[:1]}" + ("" if zero or step == "converge" else f" | delta={ {k: v[:4] for k, v in dd.items() if v} }"))
                for l in ol: say(f"      | {l[:300]}")
            ok = r0 == 0 and all(r == 0 and not m and z for r, m, z in res)
            say(f"OVL-VERDICT {bl} targets={tg}: {'PASS' if ok else 'FAIL'} (v1.0.0 loose rc={r0}){'' if bl == 'RC' else ' [control]'}")
            clear(base)

def d9_7261():
    """VER 14:15 (#7277: #7243 + #7261): hooked local bundles A then B in the same slot (nb-hookonly: hooks + instructions, no MCP), then
    `apm uninstall <A path>`: B's hooks, scripts, sidecar and lock rows ALL survive byte-equal (nothing of B removed).
    Upgrade leg: v1.0.0 installs A, the build installs B over it, then the build's `apm uninstall <A>`: B intact.
    RED on main expected."""
    import yaml
    def build(root, body):
        src = source(root, "hookonly", body); return pack(OLD, src, E, False)
    ba = build(W / "d61-a", "echo A\n"); bb = build(W / "d61-b", "echo B\n")
    def rows(p):
        d = yaml.safe_load((p / "apm.lock.yaml").read_text()) if (p / "apm.lock.yaml").exists() else {}
        return json.dumps(d.get("dependencies"), sort_keys=True, default=str), json.dumps(d.get("local_deployed_files") or d.get("deployments"), sort_keys=True, default=str)
    for leg in ("same", "upgrade", "same/copilot", "upgrade/copilot"):
        for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
            p = w.project(f"d9-7261-{leg.replace('/', '-')}-{bl}"); ta, tb = rel(p, ba), rel(p, bb)
            if leg.endswith("/copilot"): (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("targets: [claude, copilot]", "targets: [copilot]")); commit(p, "copilot only")
            r1, o1 = run(OLD if leg.startswith("upgrade") else binary, p, E, "install", ta); r2, o2 = run(binary, p, E, "install", tb)
            pre = {k: v for k, v in manifest(p).items() if not k.startswith(".apm-local")}; lr0 = rows(p)
            hooksB = sorted(k for k in pre if ("hook" in k.lower() or k.endswith(".sh")) and not k.startswith("apm_modules"))
            bmark = sorted(k for k in pre if (p / k).is_file() and not k.startswith("apm_modules") and "echo B" in (p / k).read_text(errors="replace"))
            r3, o3 = run(binary, p, E, "uninstall", ta)
            post = {k: v for k, v in manifest(p).items() if not k.startswith(".apm-local")}; lr1 = rows(p)
            dd = delta(pre, post)
            b_intact = not dd["removed"] and not dd["changed"] and lr0 == lr1
            msg = [re.sub(r"\d+\.\d+s", "Ns", l)[:200] for l in grepl(o3, "[x]", "[!]", "[i]", "[+]")]
            hok, hn = run_hints(binary, p, o3, [ba, bb], f"D9-7261 {bl} {leg}")
            post_h = {k: v for k, v in manifest(p).items() if not k.startswith(".apm-local")}
            if any(h.startswith("apm uninstall") and tb.rstrip("/").split("/")[-1] in h for h in printed_hints(o3)):
                # the printed remedy uninstalls the bundle now in the slot: its stated outcome is B removed (hooks,
                # scripts gone), while the bundle SOURCE folders stay byte-identical (hok)
                b_after_hints = not any(k in post_h for k in bmark)
            else:
                b_after_hints = all(post_h.get(k) == v for k, v in post.items() if k in bmark or k in hooksB)
            legacy = "no hooks deployed" in o3
            say(f"D9-7261 {bl} {leg}: install A rc={r1}{' (v1.0.0)' if leg.startswith('upgrade') else ''}, B rc={r2} | B hook/script files={hooksB[:5]} B-marked script files={bmark[:3]} | `apm uninstall <A>` rc={r3} | B intact (no file removed/changed, lock rows equal)={b_intact} | removed={dd['removed'][:6]} changed={dd['changed'][:6]} lock rows equal={lr0 == lr1} | names B path={tb in o3} legacy 'no hooks deployed'={legacy} | msg={msg[:3]}" + ("" if r2 == 0 else f" | B install [x]={[l[:220] for l in grepl(o2, '[x]')][:2]}"))
            say(f"D9-7261 {bl} {leg}: after printed hints, stated outcome reached (B intact, or B removed when the hint uninstalls B)={b_after_hints} bundle sources intact={hok}")
            say(f"D9-7261-VERDICT {bl} {leg}: {'PASS' if r2 == 0 and b_intact and bmark and hok and b_after_hints else 'FAIL' if r2 == 0 else 'NO-B (B install refused)'}{'' if bl == 'RC' else ' [control: expected RED]'}")

def cuts():
    """VER (C2 cost cuts A/B/C on the claude target). Project scope, gate off, DECLARED packed bundle, targets [claude, t]
    for every hook-capable t (plus [claude] alone). Shapes: hookinst (instructions + hooks + MCP), hookonly (instructions +
    hooks), hooked (hooks + MCP, no instructions). Oracles: WITH instructions -> instruction artifacts deployed; WITHOUT ->
    no instruction artifact written; tree + lock (packed_at dropped) + normalized output byte-equal to the base build
    (NB_BASE_APM, e.g. 85589557) at the same path; second install a byte no-op."""
    import yaml
    base_apm = os.environ.get("NB_BASE_APM")
    tg = [t.strip() for t in os.environ.get("CUTS_TARGETS", "claude,antigravity,codex,copilot,cursor,gemini,kiro").split(",") if t.strip()]
    bins = ([("base", Path(base_apm))] if base_apm else []) + [("RC", RC)]
    MARK = ("py rule", "Use tabs.")
    def norm_out(o, root): return [re.sub(r"\d+\.\d+s", "Ns", l.replace(str(root), "<W>")).rstrip() for l in o.splitlines() if l.strip()]
    def lockn(p):
        f = p / "apm.lock.yaml"
        if not f.exists(): return None
        d = yaml.safe_load(f.read_text()); d.pop("generated_at", None)
        return json.dumps(d, sort_keys=True, default=str).replace(str(p), "<P>")
    R = {}; bad = []
    for shape in ("hookinst", "hookonly", "hooked"):
        bsrc = bundle(OLD, shape, False)
        for t in tg:
            targets = "[claude]" if t == "claude" else f"[claude, {t}]"
            for bl, binary in bins:
                root = W / "cuts"; clear(root); ww = World(root); e = ww.env
                bd = ww.root / "bdl"; shutil.copytree(bsrc, bd, symlinks=True)
                p = ww.project("proj"); (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("targets: [claude, copilot]", f"targets: {targets}") + "dependencies:\n  apm:\n    - ../bdl\n"); commit(p, "decl")
                r1, o1 = run(binary, p, e, "install")
                tree = {k: v for k, v in manifest(p).items() if not k.startswith((".git/", ".apm-local")) and k != "apm.lock.yaml"}
                ins = sorted(k for k in tree if not k.startswith(("apm_modules", ".agents/plugins")) and (p / k).is_file() and any(m in (p / k).read_text(errors="replace") for m in MARK) and k != "apm.yml")
                ins_plugin = sorted(k for k in tree if k.startswith(".agents/plugins") and (p / k).is_file() and any(m in (p / k).read_text(errors="replace") for m in MARK))
                r2, o2 = run(binary, p, e, "install"); tree2 = {k: v for k, v in manifest(p).items() if not k.startswith((".git/", ".apm-local")) and k != "apm.lock.yaml"}
                R[(shape, t, bl)] = (r1, tree, lockn(p), norm_out(o1, ww.root), ins, ins_plugin)
                noop = tree2 == tree
                expect_ins = shape != "hooked"
                ok_ins = bool(ins or ins_plugin) if expect_ins else not (ins or ins_plugin)
                say(f"    CUTS {bl} {shape} targets={targets}: install rc={r1} | instruction artifacts outside plugin={ins[:4]} in plugin={ins_plugin[:2]} -> {'deployed' if expect_ins else 'none expected'} ok={ok_ins} | rerun rc={r2} byte no-op={noop}")
                if bl == "RC" and not (r1 == 0 and ok_ins and noop): bad.append((shape, t, "oracle"))
            if base_apm:
                a, b = R[(shape, t, "RC")], R[(shape, t, "base")]
                eq = (a[0] == b[0], a[1] == b[1], a[2] == b[2], a[3] == b[3])
                dd = delta(b[1], a[1])
                od = [l for l in difflib_lines(b[3], a[3])][:4]
                say(f"CUTS {shape} {targets}: RC == base rc={eq[0]} tree={eq[1]} lock={eq[2]} output={eq[3]}" + ("" if eq[1] else f" | tree delta base->RC {dd}") + ("" if eq[3] else f" | output diff {od}"))
                if not all(eq[:3]): bad.append((shape, t, "!= base"))
    clear(W / "cuts")
    say(f"CUTS-VERDICT RC: {'PASS' if not bad else 'FAIL'} bad={bad[:8]}")

def difflib_lines(a, b):
    import difflib
    return [l for l in difflib.unified_diff(a, b, lineterm="", n=0) if l[:1] in "+-" and not l.startswith(("+++", "---"))]

def instr():
    """VER (C2 cut A gate). Project [claude, copilot], gate off, DECLARED packed bundle ../bdl (hooks + instructions).
    INSTR-REMOVED: install with instructions, repack the SAME path without instructions, reinstall: the old instruction
    files are cleaned, the lock no longer lists them, nothing else changes (outside the plugin copy / apm_modules / lock).
    INSTR-ADDED: the reverse; the instructions deploy. Second install a byte no-op. Per build (main, RC, base if set)."""
    import yaml
    MARK = ("py rule", "Use tabs.")
    def mkb(root, with_ins):
        src = source(root, "hookonly")
        if not with_ins: clear(src / ".apm/instructions")
        return pack(OLD, src, E, False)
    bw = mkb(W / "instr-w", True); bo = mkb(W / "instr-o", False)
    bins = [x for x in _bins() if x[0] != "v1.0.0"] + ([("base", Path(os.environ["NB_BASE_APM"]))] if os.environ.get("NB_BASE_APM") else [])
    def outside(p): return {k: v for k, v in manifest(p).items() if not k.startswith((".git/", ".apm-local", "apm_modules", ".agents/plugins")) and k != "apm.lock.yaml"}
    def insfiles(p): return sorted(k for k in outside(p) if (p / k).is_file() and k != "apm.yml" and any(m in (p / k).read_text(errors="replace") for m in MARK))
    def lockins(p):
        d = yaml.safe_load((p / "apm.lock.yaml").read_text()) if (p / "apm.lock.yaml").exists() else {}
        txt = json.dumps(d, default=str)
        return sorted(set(re.findall(r"[\w./-]*instructions[\w./-]*", txt)) | set(re.findall(r"[\w./-]*rules/[\w./-]*", txt)))
    for leg, first, second in (("REMOVED", bw, bo), ("ADDED", bo, bw)):
        for bl, binary in bins:
            root = W / f"instr-{leg}"; clear(root); ww = World(root); e = ww.env
            bd = ww.root / "bdl"; shutil.copytree(first, bd, symlinks=True)
            p = ww.project("proj"); (p / "apm.yml").write_text((p / "apm.yml").read_text() + "dependencies:\n  apm:\n    - ../bdl\n"); commit(p, "decl")
            r1, o1 = run(binary, p, e, "install"); i1, l1, t1 = insfiles(p), lockins(p), outside(p)
            clear(bd); shutil.copytree(second, bd, symlinks=True)
            r2, o2 = run(binary, p, e, "install"); i2, l2, t2 = insfiles(p), lockins(p), outside(p)
            r3, o3 = run(binary, p, e, "install"); t3 = outside(p)
            dd = delta(t1, t2)
            # parent dirs of the instruction files and the APM-written .gitattributes follow them in and out
            other = {k: [x for x in v if x not in i1 and x not in i2 and x != ".gitattributes" and not any(i.startswith(x + "/") for i in i1 + i2)] for k, v in dd.items()}
            other_ok = not any(other.values())
            if leg == "REMOVED": ok = r1 == r2 == 0 and bool(i1) and not i2 and not l2 and other_ok and t3 == t2
            else: ok = r1 == r2 == 0 and not i1 and bool(i2) and bool(l2) and other_ok and t3 == t2
            say(f"INSTR-{leg} {bl}: install#1 rc={r1} instruction files={i1[:4]} lock instruction refs={l1[:4]} | repack {'without' if leg == 'REMOVED' else 'with'} instructions, install#2 rc={r2} instruction files={i2[:4]} lock refs={l2[:4]} | other changes outside plugin/apm_modules/lock={ {k: v[:4] for k, v in other.items() if v} } | install#3 byte no-op={t3 == t2} -> {'PASS' if ok else 'FAIL'}{'' if bl == 'RC' else ' [control]'}")
            if not ok: say(f"      | install#2 output: {[re.sub(chr(92) + 'd+' + chr(92) + '.' + chr(92) + 'd+s', 'Ns', l.strip())[:160] for l in o2.splitlines() if l.strip()][-6:]}")
    for t in ("instr-REMOVED", "instr-ADDED", "instr-w", "instr-o"): clear(W / t)

def upg():
    """QL 14:13 (sanctioned delta #1 on upgrade). v1.0.0 `apm install <bundle>` (explicit) writes the literal
    ${CLAUDE_PLUGIN_ROOT} MCP entry; then the build runs the same command. Worlds: project [copilot]; project
    [claude, copilot] --target copilot; user -g [claude, copilot]. Shapes mcp, hooked. Asserts:
    (a) exactly ONE [!] line naming the skipped server; (b) I1: the server is in the lock iff it is in some MCP config
    (no orphan row), and no config keeps the literal; (c) I2: rerun byte-identical (project + HOME);
    (d) user ~/.claude.json follows the project rule (dropped/rewritten alike)."""
    import yaml
    NOISE = (".git", "Library", ".cache", ".apm-local")
    for shape in ("mcp", "hooked"):
        b = bundle(OLD, shape, False); srv = f"nb-{shape}-mcp"
        for world in ("proj [copilot]", "proj [claude, copilot] --target copilot", "user -g [claude, copilot]"):
            for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
                root = W / "upg"; clear(root); ww = World(root); e = ww.env
                bd = ww.root / "bdl"; shutil.copytree(b, bd, symlinks=True)
                if world.startswith("user"):
                    write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n"); cwd = ww.root; args = ["install", "-g", str(bd)]
                    cfgs = {"~/.claude.json": ww.home / ".claude.json", "~/.copilot/mcp-config.json": ww.home / ".copilot/mcp-config.json"}; lockf = ww.home / ".apm/apm.lock.yaml"; roots = (ww.home,)
                else:
                    p = ww.project("proj"); tg = "[copilot]" if "[copilot]" == world.split(" ", 1)[1] else "[claude, copilot]"
                    (p / "apm.yml").write_text((p / "apm.yml").read_text().replace("targets: [claude, copilot]", f"targets: {tg}")); commit(p, "t")
                    cwd = p; args = ["install", "../bdl"] + (["--target", "copilot"] if "--target" in world else [])
                    cfgs = {".mcp.json": p / ".mcp.json", ".vscode/mcp.json": p / ".vscode/mcp.json", "~/.claude.json": ww.home / ".claude.json", "~/.copilot/mcp-config.json": ww.home / ".copilot/mcp-config.json"}; lockf = p / "apm.lock.yaml"; roots = (p, ww.home)
                def entries():
                    out = {}
                    for k, f in cfgs.items():
                        if f.exists():
                            try: d = json.loads(f.read_text())
                            except ValueError: continue
                            for sec in ("mcpServers", "servers"):
                                if srv in (d.get(sec) or {}): out[k] = json.dumps(d[sec][srv])
                    return out
                r0, o0 = run(OLD, cwd, e, *args); e0 = entries()
                r1, o1 = run(binary, cwd, e, *args); e1 = entries()
                lk = lockf.read_text() if lockf.exists() else ""
                in_lock = srv in lk
                snap1 = {str(r): manifest(r, skip=NOISE) for r in roots}
                r2, o2 = run(binary, cwd, e, *args); snap2 = {str(r): manifest(r, skip=NOISE) for r in roots}
                warn = [l.strip()[:200] for l in o1.splitlines() if l.strip().startswith("[!]") and srv in l]
                literal = [k for k, v in e1.items() if "CLAUDE_PLUGIN_ROOT" in v]
                a_ = len(warn) == 1
                if world.startswith("user"):
                    # QL 14:18: no [!] owed; Claude keeps the server via the enabled native plugin's MCP, and the copilot
                    # entry's rewritten absolute path exists and runs.
                    en = [k for k, v in enabled(ww.home / ".claude/settings.json").items() if v is True and k.startswith(f"nb-{shape}@")]
                    pmcp = [str(f.relative_to(ww.home)) for f in (ww.home / ".agents/plugins").rglob(".mcp.json") if srv in f.read_text(errors="replace")] if (ww.home / ".agents/plugins").exists() else []
                    cop = json.loads(e1.get("~/.copilot/mcp-config.json", "null") or "null") or {}
                    cargs = [a for a in cop.get("args", []) if a.startswith("/")]
                    runs = bool(cargs) and all(os.path.isfile(a) for a in cargs) and (shutil.which("node") is None or subprocess.run([shutil.which("node"), *cargs], capture_output=True, timeout=20).returncode == 0)
                    a_ = bool(en) and bool(pmcp) and runs and not warn
                    say(f"    UPG {bl} {shape} user: claude plugin enabled={en} plugin .mcp.json declares {srv}={pmcp[:2]} | copilot abs args={cargs} exist+run={runs} | [!] lines={len(warn)}")
                b_ = (in_lock == bool(e1)) and not literal
                rec = {k: [x for x in sum(delta(snap1[k], snap2[k]).values(), []) if ".apm/deployment-receipts" in x] for k in snap1}
                strip = lambda m: {x: y for x, y in m.items() if not x.startswith(".apm/deployment-receipts")}
                c_ = all(strip(snap1[k]) == strip(snap2[k]) for k in snap1)
                if any(rec.values()): say(f"    UPG {bl} {shape} {world}: receipt-only lag on rerun (tolerated, f0c6 #7273 paired item): {[v[:1] for v in rec.values() if v]}")
                d_ = "n/a"
                if world.startswith("user") or "~/.claude.json" in e0:
                    d_ = ("~/.claude.json" in e1) == (".mcp.json" in e1 if ".mcp.json" in cfgs else ("~/.claude.json" in e1))
                dd = {k: delta(snap1[k], snap2[k]) for k in snap1 if snap1[k] != snap2[k]}
                say(f"UPG {bl} {shape} {world}: v1.0.0 rc={r0} entries={ {k: v[:90] for k, v in e0.items()} } -> rc={r1} entries={ {k: v[:110] for k, v in e1.items()} } | (a) [!] lines naming {srv}={len(warn)} {warn[:2]} | (b) I1 in lock={in_lock} configs={sorted(e1)} literal kept={literal} | (c) rerun rc={r2} byte-identical={c_}{'' if c_ else ' ' + str({k: {x: y[:3] for x, y in v.items() if y} for k, v in dd.items()})} | (d)={d_} -> {'PASS' if a_ and b_ and c_ and d_ in (True, 'n/a') else 'FAIL'}{'' if bl == 'RC' else ' [control]'}")
    clear(W / "upg")

def n3gg():
    """VER/QL gate for C2's next #7186 sha (N3G fm find). Shapes fm + hooked, scopes project AND -g, gate ON
    (executables {}), [claude, copilot]. v1.0.0 `apm install <bundle>` (held) -> build `approve <printed key>` ->
    build `apm install <bundle>`. PASS: audit --ci rc 0; `install --frozen` rc agrees with audit (I3); every printed
    hint executed reaches a state where audit --ci is still rc 0 (or fixes it); rerun byte no-op (I2)."""
    import shlex
    for shape in ("fm", "hooked"):
        b = bundle(OLD, shape, False)
        for scope in ("project", "user"):
            for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
                root = W / f"n3gg-{shape}-{scope}-{bl}"; clear(root); ww = World(root); e = ww.env
                if scope == "project":
                    r = ww.project("proj", gate=True); cwd = r; fl = []; typed = rel(r, b)
                else:
                    r = ww.home; write(r / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\nexecutables: {}\n"); cwd = ww.root; fl = ["-g"]; typed = str(b)
                r0, o0 = run(OLD, cwd, e, "install", *fl, typed); rp, op = run(OLD, cwd, e, "approve", *fl, "--pending"); keys = approve_targets(op) or approve_targets(o0)
                for k in keys: run(binary, cwd, e, "approve", *fl, k)
                ri, oi = run(binary, cwd, e, "install", *fl, typed)
                ra, oa = run(binary, cwd, e, "audit", "--ci") if scope == "project" else (None, "")  # `apm audit` has no -g (user scope)
                def st0(): return {k: v for k, v in manifest(r, skip=(".git", "Library", ".cache", ".apm-local")).items() if not k.startswith(".apm/.apm-lifecycle")}
                fz0 = st0(); rf, of = run(binary, cwd, e, "install", *fl, "--frozen"); fz1 = st0(); fwrote = {k: v[:3] for k, v in delta(fz0, fz1).items() if v}
                drift = [l.strip()[:150] for l in oa.splitlines() if "drift detected:" in l or "unintegrated:" in l][:3]
                hints = printed_hints(oi + oa + of); notes = []; hint_ok = True
                late = []
                for h in hints:
                    # VER hint rule (#7324): the executed argv is the printed command verbatim (shell quoting removed, nothing added)
                    argv = shlex.split(h)[1:]
                    if argv[:1] == ["approve"] or argv[:2] == ["policy", "explain"]: late.append((h, argv)); continue
                    rh, oh = run(binary, cwd, e, *argv); rfh, ofh = run(binary, cwd, e, "install", *fl, "--frozen")
                    rah = run(binary, cwd, e, "audit", "--ci")[0] if scope == "project" else None
                    hint_ok = hint_ok and rh == 0 and rfh == 0 and rah in (0, None)
                    notes.append(f"`{' '.join(['apm'] + argv)}` rc={rh} -> frozen rc={rfh} audit rc={rah}")
                def st(): return manifest(r, skip=(".git", "Library", ".cache", ".apm-local"))
                m1 = st(); rr, orr = run(binary, cwd, e, "install", *fl, typed); m2 = st()
                dd = delta(m1, m2); rec = [k for k in dd["added"] + dd["removed"] + dd["changed"] if k.startswith(".apm/deployment-receipts")]
                other = {k: [x for x in v if not x.startswith(".apm/deployment-receipts")] for k, v in dd.items()}; noop = not any(other.values())
                en = [k for k, v in enabled((r / ".claude/settings.json")).items() if v]
                # reference: a FRESH install of the same bundle by this build (approved), same scope; the converged upgrade must
                # deploy no skill file beyond it (user [claude, copilot]: Claude native + Copilot loose is the designed shape)
                SK = tuple(f"{d}/{sk}/" for d in (".claude/skills", ".agents/skills", ".github/skills", ".copilot/skills") for sk in ("s", "t"))
                fw = World(root / "fresh"); fe = fw.env
                if scope == "project": fr = fw.project("proj", gate=True); fcwd = fr; ftyped = rel(fr, b)
                else: fr = fw.home; write(fr / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\nexecutables: {}\n"); fcwd = fw.root; ftyped = str(b)
                _, fo = run(binary, fcwd, fe, "install", *fl, ftyped); _, fop = run(binary, fcwd, fe, "approve", *fl, "--pending")
                for k in approve_targets(fop) or approve_targets(fo): run(binary, fcwd, fe, "approve", *fl, k)
                run(binary, fcwd, fe, "install", *fl, ftyped)
                fresh = {k for k in manifest(fr, skip=(".git", "Library", ".cache", ".apm-local")) if k.startswith(SK)}
                loose = sorted(k for k in st() if k.startswith(SK) and k not in fresh)
                beside = bool(en) and bool(loose)
                # QL 20:15: the printed remedies are their own row; at user scope a project command (#7365 class) is FAIL-PRE, bound to #7365
                rem_ok = hint_ok; ok = r0 == 0 and ri == 0 and ra in (0, None) and rf == 0 and not fwrote and (rem_ok or scope == "user") and noop and not beside
                say(f"N3GG {bl} {shape} {scope}: v1.0.0 rc={r0} keys={[k[-30:] for k in keys]} | install rc={ri} native claude={bool(en)} | audit --ci rc={ra} {drift} | install --frozen rc={rf} wrote={fwrote or 'nothing'} {[l.strip()[:120] for l in of.splitlines() if l.strip().startswith(('[x]', '- '))][:2]} | skill files beyond a fresh install={loose[:3] if beside else []} | hints={notes} | rerun no-op (receipts excluded)={noop}{'' if noop else ' ' + str({k: v[:4] for k, v in other.items() if v})}")
                if rec: say(f"    N3GG {bl} {shape} {scope}: receipt-only lag on rerun (tolerated, f0c6 #7273 paired item): {rec[:2]}")
                # approve / policy explain hints run LAST (after the no-op and fresh-install assertions), verbatim, same world
                for h, argv in late:
                    rh, oh = run(binary, cwd, e, *argv)
                    if argv[:1] == ["approve"]:
                        rp_, op_ = run(binary, cwd, e, "approve", *fl, "--pending"); still = approve_targets(op_)
                        good = rh == 0 and not still; what = f"pending after={[k[-30:] for k in still]}"
                    else:
                        good = rh == 0 and bool(re.search(r"rule|executables|allow|deny", oh, re.I)); what = f"names a rule={bool(re.search(r'rule|executables|allow|deny', oh, re.I))}"
                    hint_ok = hint_ok and good; ok = ok and good
                    say(f"    N3GG {bl} {shape} {scope}: printed hint `{h}` executed verbatim rc={rh} {what} -> {good}")
                if notes: say(f"N3GG-HINT-VERDICT {bl} {shape} {scope}: {'PASS' if rem_ok else 'FAIL'}{'' if bl == 'RC' else ' [control]'} (printed remedies run verbatim: {notes}){' [user scope: bound to #7365]' if scope == 'user' else ''}")
                say(f"N3GG-VERDICT {bl} {shape} {scope}: {'PASS' if ok else 'FAIL'}{'' if bl == 'RC' else ' [control]'}")
                clear(root)

def apall():
    """QL 20:31 (#7371 target): `approve --all` approves EXACTLY the set `approve --pending` lists, bundle keys included,
    pinned to their content. World: gate on (executables {}), hooked packed bundle, project (explicit + declared routes)
    and -g. PASS = --pending lists >= 1 bundle key K; `approve --all` rc 0; --pending afterwards lists nothing; the next
    install rc 0 with the bundle's hooks live. INVALID when --pending lists no key (the precondition)."""
    b = bundle(OLD, "hooked", False)
    def live(root):
        en = [k for s_ in root.rglob("settings.json") if "apm_modules" not in str(s_) and "plugins/" not in str(s_) for k, v in enabled(s_).items() if v is True and k.startswith("nb-hooked")]
        hk = [str(f.relative_to(root)) for f in root.rglob("*.json") if f.is_file() and not f.is_symlink() and not any(x in str(f.relative_to(root)) for x in ("apm_modules", "plugins/", ".git/", ".apm/", "bdl")) and "start.sh" in f.read_text(errors="replace")]
        return bool(en or hk)
    for scope, route in (("project", "explicit"), ("user", "explicit")):  # the declared route lists definitions, not bundle keys (precondition unmet)
        for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
            root = W / f"apall-{scope}-{route}-{bl}"; clear(root); ww = World(root); e = ww.env
            if scope == "project":
                r = ww.project("proj", gate=True); cwd = r; fl = []; bd = ww.root / "bdl"; shutil.copytree(b, bd, symlinks=True)
                if route == "declared": declare(r, rel(r, bd)); commit(r, "bdl"); argv = ["install"]
                else: argv = ["install", rel(r, bd)]
            else:
                r = ww.home; write(r / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\nexecutables: {}\n"); cwd = ww.root; fl = ["-g"]
                bd = ww.root / "bdl"; shutil.copytree(b, bd, symlinks=True); argv = ["install", "-g", str(bd)]
            ri, oi = run(binary, cwd, e, *argv); _, op = run(binary, cwd, e, "approve", *fl, "--pending"); K = approve_targets(op)
            tag = f"APALL {bl} {scope}/{route}"
            if not K:
                say(f"{tag}: install rc={ri} | --pending lists no key {last(op, 2)}")
                say(f"APALL-VERDICT {bl} {scope}/{route}: INVALID (precondition: --pending lists no bundle key){'' if bl == 'RC' else ' [control]'}"); clear(root); continue
            ra, oa = run(binary, cwd, e, "approve", *fl, "--all"); _, op2 = run(binary, cwd, e, "approve", *fl, "--pending"); K2 = approve_targets(op2)
            rr, orr = run(binary, cwd, e, *argv); lv = live(r)
            ok = ra == 0 and not K2 and rr == 0 and lv
            say(f"{tag}: install rc={ri} | --pending K={[k[-40:] for k in K]} | approve --all rc={ra} {last(oa, 2)} | --pending after={[k[-40:] for k in K2]} | reinstall rc={rr} live={lv} {last(orr, 1)}")
            say(f"APALL-VERDICT {bl} {scope}/{route}: {'PASS' if ok else 'FAIL'}{'' if bl == 'RC' else ' [control]'} (K listed={len(K)}; --all approved exactly K={ra == 0 and not K2}; then live={lv})")
            clear(root)

def codexh():
    """VER 22:1x (#7186 push-1): CODEX_HOME on the NATIVE route, `apm install -g --target claude,codex <hooked bundle>`,
    [claude, codex]. Refused homes (HOME itself, a folder holding HOME, a folder above it, a relative path): the dry run
    refuses exactly as the install does (same rc, same first [x]) and NOTHING is written anywhere in the world. A plain
    folder outside HOME is accepted (dry rc 0 writes nothing; install rc 0 writes under it). Bar: RC == main per case."""
    b = bundle(OLD, "hooked", False); out = {}
    CASES = [(r_, c_) for r_ in ("named", "declared") for c_ in ("home", "holding", "above", "relative", "plain")]  # L1 22:4x: the declared -g route too
    for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
        for route, case in CASES:
            base = W / f"cxh-{bl}-{route}-{case}"; clear(base); ww = World(base / "w"); bd = ww.root / "bdl"; shutil.copytree(b, bd, symlinks=True)
            write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n" + (f"dependencies:\n  apm:\n    - {bd}\n" if route == "declared" else ""))
            ch = {"home": str(ww.home), "holding": str(ww.home.parent), "above": str(base), "relative": "codex-rel", "plain": str(ww.root / "elsewhere" / "codex-home")}[case]
            if case == "plain": Path(ch).mkdir(parents=True)
            e = dict(ww.env, CODEX_HOME=ch); argv = ["install", "-g", "--target", "claude,codex"] + ([str(bd)] if route == "named" else [])
            def snap(): return {k: v for k, v in manifest(base, skip=(".git",)).items() if not re.search(r"(^|/)(\.cache|Library|\.apm-local)(/|$)", k) and not k.endswith(".apm-lifecycle.lock")}  # update-check cache + per-install record = harness noise
            s0 = snap(); rd, od = run(binary, ww.root, e, *argv, "--dry-run"); s1 = snap(); ri, oi = run(binary, ww.root, e, *argv); s2 = snap()
            fx = lambda o: next((re.sub(r"/\S+", "<P>", l.strip()) for l in o.splitlines() if l.strip().startswith("[x] ")), "")
            wrote_ch = sorted(k for k in delta(s1, s2)["added"] if case == "plain" and k.startswith("w/elsewhere/codex-home"))
            raw = [l.strip()[:160] for l in (od + oi).splitlines() if re.search(r"Errno|Traceback", l)]
            wf = [l.strip() for l in od.splitlines() if "Would fail:" in l]
            out[(bl, route, case)] = (rd, ri, fx(od), fx(oi), s0 == s1, s1 == s2, bool(wrote_ch), raw, wf)
            dd1 = {k: v[:6] for k, v in delta(s0, s1).items() if v}; dd2 = {k: v[:8] for k, v in delta(s1, s2).items() if v}
            say(f"CODEXH {bl} {route}/{case}: dry delta={dd1} | install delta={dd2}")
            say(f"CODEXH {bl} {route}/{case}: dry rc={rd} first[x]={fx(od)[:120]!r} dry wrote nothing={s0 == s1} | install rc={ri} first[x]={fx(oi)[:120]!r} install wrote nothing={s1 == s2} wrote under CODEX_HOME={bool(wrote_ch)} | raw errno/traceback={raw[:1]}")
            clear(base)
    for route, case in CASES:
        r = out.get(("RC", route, case)); m = out.get(("main", route, case))
        if r is None: continue
        rd, ri, xd, xi, dn, inw, wch, raw, wf = r
        cz = xi[4:].removeprefix("Error installing dependencies: ") if xi else ""
        if case == "home": say(f"CODEXH-VERDICT RC {route}/home: OBSERVED (not in VER's refuse list) dry rc={rd} install rc={ri} first[x]={xi[:80]!r}"); continue
        # QL 20:16 dry-run bar: (i) dry rc 1 with the install's first [x], or (ii) dry rc 0 with exactly one "[!] Would fail: <cause>"
        own = (rd == 0 and dn and ri == 0 and wch) if case == "plain" else (ri == 1 and dn and inw and ((rd == 1 and xd == xi != "") or (rd == 0 and len(wf) == 1 and bool(cz) and cz[:60] in re.sub(r"/\S+", "<P>", wf[0]))))
        par = m is not None and ((m[0], m[1], m[2], m[3]) == (rd, ri, xd, xi) or (case == "plain" and m[1] == 1 and "CLAUDE_PLUGIN_ROOT" in m[3] and ri == 0))  # #6823: main fails writing the ${CLAUDE_PLUGIN_ROOT} server; RC skips it by design
        ok = own and par and not raw
        say(f"CODEXH-VERDICT RC {route}/{case}: {'PASS' if ok else 'FAIL'} ({'accepted: dry 0 writes nothing, install 0 writes under CODEX_HOME' if case == 'plain' else 'refused alike (i) same rc 1 + [x] or (ii) dry 0 + one Would fail, nothing written'}={own}; dry rc={rd} install rc={ri} Would fail lines={len(wf)}; RC == main (rc + first [x])={par}{'' if m is None else f' main=({m[0]},{m[1]})'}; no raw errno={not raw})")

def b5h():
    """VER 22:4x (B5 org deny wording on the bundle_admission route): an org policy executables.deny_all, hooked packed
    bundle, project (declared, APM_POLICY_SOURCE) and -g (`apm config set policy-source`). PASS = nothing executable live,
    no 'apm approve' text anywhere, and every printed hint run VERBATIM exits 0, writes nothing and names the deny."""
    b = bundle(OLD, "hooked", False)
    for scope in ("project", "user"):
        for bl, binary in [x for x in _bins() if x[0] != "v1.0.0"]:
            base = W / f"b5h-{bl}-{scope}"; clear(base); ww = World(base); e = dict(ww.env); bd = ww.root / "bdl"; shutil.copytree(b, bd, symlinks=True)
            pol = ww.root / "policy.yml"; write(pol, 'name: org\nversion: "1.0"\nenforcement: block\nexecutables:\n  deny_all: true\n')
            if scope == "user":
                write(ww.home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
                run(binary, ww.root, e, "config", "set", "policy-source", str(pol)); cwd = ww.root; root = ww.home; argv = ["install", "-g", str(bd)]
            else:
                e["APM_POLICY_SOURCE"] = str(pol); p = ww.project("proj"); declare(p, "../bdl"); commit(p, "bdl"); cwd = p; root = p; argv = ["install"]
            ri, oi = run(binary, cwd, e, *argv)
            hints = printed_hints(oi); approve = [l.strip()[:160] for l in oi.splitlines() if "apm approve" in l]
            hk = [str(f.relative_to(root)) for f in root.rglob("*.json") if f.is_file() and not f.is_symlink() and not any(x in str(f.relative_to(root)) for x in ("apm_modules", "plugins/", ".git/", ".apm/", "bdl")) and "start.sh" in f.read_text(errors="replace")]
            res = []
            for h in hints:
                m0 = manifest(root, skip=(".git", "Library", ".cache", ".apm-local")); rh, oh = run(binary, cwd, e, *shlex.split(h)[1:]); m1 = manifest(root, skip=(".git", "Library", ".cache", ".apm-local"))
                good = rh == 0 and m0 == m1 and bool(re.search(r"deny|denied|executables", oh, re.I)); res.append(good)
                say(f"    B5H {bl} {scope}: hint `{h}` verbatim rc={rh} wrote nothing={m0 == m1} names the deny={bool(re.search(r'deny|denied|executables', oh, re.I))} | {last(oh, 2)}")
            named = bool(re.search(r"org|policy", " ".join(l for l in oi.splitlines() if "denied" in l.lower()), re.I))
            ok = not hk and not approve and named and all(res)  # B5: names the policy, never `apm approve`; a printed hint is optional but must work
            say(f"B5H {bl} {scope}: install rc={ri} hooks live={hk[:2]} 'apm approve' lines={approve[:2]} hints={hints} | {[l.strip()[:150] for l in oi.splitlines() if 'deny' in l.lower() or 'denied' in l.lower()][:2]}")
            say(f"B5H-VERDICT {bl} {scope}: {'PASS' if ok else 'FAIL'}{'' if bl == 'RC' else ' [control]'} (nothing live={not hk}; no 'apm approve'={not approve}; a deny line names the org policy={named}; hints printed={len(hints)}; every hint verbatim rc 0, writes nothing, names the deny={all(res)})")
            clear(base)

_CONF = Path(__file__).parent / "nb_cells_conf.py"  # local-only cells, kept off the public branch
if _CONF.is_file(): exec(compile(_CONF.read_text(), str(_CONF), "exec"), globals())

for c in CELLS: globals()[c.lower()]()
