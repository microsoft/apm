"""#7186 EXIT GATE: native-vs-loose parity matrix (VER 23:46). Usage: parity7186.py CAND[,MAIN]
Bundle: a packed Claude plugin (2 skills, a PreToolUse hook with a script, an MCP stdio server).
Matrix: commands x scope {project,-g} x entry {declared,cli} x route {native,loose}.
Route levers in #7186: native = target claude; loose = skills: ["*"] on the apm.yml dependency, the documented
loose route (claude_plugins/admission._LOOSE_ROUTE_HINT); CLI has no loose lever (--skill '*' is ignored for a
bundle, F6), so a CLI-installed native bundle is compared with the declared loose twin. At -g a Claude-format plugin has NO loose route: it parks
by design (admission.has_loose_route), so -g x loose cells check the documented park, not a native twin.
Oracles per cell: I1 lock matches deployed tree; I2 repeat is a byte no-op; I3 frozen agrees with audit (project);
I4 ASCII output; I5 dry == real (install); I6 printed hints run VERBATIM converge (-g carried at user scope);
I7 write set within the declared roots; I8 no traceback; I9 non-mutating commands write nothing.
Verdict FAIL: an oracle breaks, or native != loose (same scope+entry) in rc or documented outcome."""
import json, os, re, sys, time
sys.path.insert(0, "/opt/ver")
from cells import *  # World, bin_for, snapshot, diff, printed_commands, hint_argv, has_tb, non_ascii, invariants

NAME = "producer"
PKG = "_local/producer-1.0.0"  # the name deps list shows; uninstall/approve take it
_REMEDY = re.compile(r"(?i)\b(?:run|use|try|then)\s+'(apm [^']+)'")


VERDICT_RX = __import__("re").compile(r"^\.apm/(verdicts/[^/]+\.json|verdict\.key)$")
PASS_PRE = []  # QL 16:23 rows: native ok, loose twin == main
GPOLICY = []  # (binary, outcome, enforcement) per -g world


def remedies(out):
    """Remedy-context commands only (run/use/try/then 'apm ...'), in order; descriptive mentions are not hints."""
    return [m.group(1) for m in _REMEDY.finditer(out)]
MUTATING = {"install", "update", "approve", "approve --all", "uninstall-name", "uninstall-path"}
ROOTS_P = (".apm-local", ".claude", ".agents", ".github", ".gitignore", ".mcp.json", "apm_modules", "apm.yml", "apm.lock.yaml")
ROOTS_G = (".apm", ".apm-local", ".claude", ".agents", ".claude.json", ".copilot", ".config", ".gitignore")


def producer(w, b):
    p = w.root / "producer"
    w.write("apm.yml", "name: producer\nversion: 1.0.0\nlicense: MIT\ntargets: [claude]\ndependencies:\n  apm: []\n  mcp:\n"
            "    - name: echo-srv\n      registry: false\n      transport: stdio\n      command: echo\n", p)
    for i in range(2):
        w.write(f".apm/skills/s{i}/SKILL.md", f"---\nname: s{i}\ndescription: s{i}\n---\nskill {i}\n", p)
    w.write(".apm/hooks/guard.json", json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "${PLUGIN_ROOT}/scripts/check.sh", "timeout": 5}]}]}}) + "\n", p)
    w.write("scripts/check.sh", "#!/bin/sh\nexit 0\n", p)
    os.chmod(p / "scripts/check.sh", 0o755)
    w.run(b, "install", cwd=p)
    w.run(b, "pack", "-o", str(w.root / "dist"), cwd=p)
    return w.root / "dist/producer-1.0.0"


def setup(w, b, scope, entry, route):
    """Consumer before install; returns (root, cwd, gflag, install-args, bundle)."""
    bundle = producer(w, b)
    loose = route == "loose"
    if scope == "project":
        dep = "- path: ../dist/producer-1.0.0\n      skills: ['*']" if loose else "- ../dist/producer-1.0.0"
        if entry == "declared":
            w.write("apm.yml", f"name: cons\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    {dep}\n")
            args = ("install",)
        else:
            w.write("apm.yml", "name: cons\nversion: 1.0.0\ntargets: [claude]\n")
            args = ("install", str(bundle)) + (("--skill", "*") if loose else ())
        return w.proj, w.proj, (), args, bundle
    home = w.root / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    if entry == "declared":
        dep = f"- path: {bundle}\n      skills: ['*']" if loose else f"- {bundle}"
        w.write(".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    {dep}\n", home)
        args = ("install", "-g")
    else:
        args = ("install", "-g", "--target", "claude", str(bundle)) + (("--skill", "*") if loose else ())
    # STANDING RULE (QL 15:39): a -g world is policy-ON only via `apm config set policy-source <file>` + `apm policy status -g`
    pol = w.root / "org-policy.yml"
    pol.write_text("name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n")
    w.own()
    w.run(b, "config", "set", "policy-source", str(pol), cwd=home)
    st = w.run(b, "policy", "status", "-g", cwd=home)
    row = {l.split("|")[1].strip(): l.split("|")[2].strip() for l in st.out.splitlines() if l.count("|") >= 3 and l.split("|")[1].strip() in ("Outcome", "Source", "Enforcement")}
    GPOLICY.append((b, row.get("Outcome"), row.get("Enforcement")))
    if row.get("Outcome") != "found" or row.get("Enforcement") != "block":
        raise RuntimeError(f"-g world is not policy-ON: {row}")
    return home, home, ("-g",), args, bundle


def outcome(root, w, b, g):
    files = [p for p in root.rglob("*") if p.is_file() and not any(x in p.parts for x in ("apm_modules", ".cache", "producer", "dist"))
             or (p.is_file() and ".agents" in p.parts)]
    skills = sorted({p.parent.name for p in files if p.name == "SKILL.md" and p.parent.name in ("s0", "s1")})
    def has(rx, names):
        for p in files:
            if p.name in names:
                try:
                    if re.search(rx, p.read_text(errors="replace")):
                        return True
                except OSError:
                    pass
        return False
    hook = has(r"check\.sh", ("hooks.json", "settings.json", "apm-hooks.json", "settings.local.json"))
    mcp = has(r"echo-srv", (".mcp.json", ".claude.json", "mcp.json", "settings.json"))
    lk = root / (".apm/apm.lock.yaml" if g else "apm.lock.yaml")
    row = lk.exists() and NAME in lk.read_text()
    dl = w.run(b, "deps", "list", *g, cwd=root).out
    listed = NAME in dl
    trow = next((l for l in dl.splitlines() if "producer" in l and "|" in l), "")
    cols = [c.strip() for c in trow.strip().strip("|").split("|")] if trow else []
    targets = cols[-1] if cols else "-"
    return {"skills": ",".join(skills) or "-", "hook": hook, "mcp": mcp, "listed": listed, "lock-row": row, "targets": targets}


def write_set_ok(before, after, roots):
    bad = [k.split(":")[0] for k in diff(before, after) if not k.split(":")[0].split("/")[0] in roots]
    return not bad, bad[:3]


def _pkgcount(out):
    m = re.search(r"(?:would install|Would remove|Installed|Removed|removed) (\d+)", out)
    return int(m.group(1)) if m else None


def run_cell(w, b, ctx, name, args, mutating, dry_args=None, i3_with=None, follow_hints=True):
    root, cwd, g = ctx["root"], ctx["cwd"], ctx["g"]
    roots = ROOTS_G if g else ROOTS_P
    dry = None
    if dry_args is not None:
        sd = snapshot(root, (".cache",))
        dry = w.run(b, *dry_args, cwd=cwd, timeout=300)
        dry_wrote = diff(sd, snapshot(root, (".cache",)))
    s0 = snapshot(root, (".cache",))
    d0 = snapshot(w.root / "dist")
    r = w.run(b, *args, cwd=cwd, timeout=300)
    s1 = snapshot(root, (".cache",))
    o = {}
    o["I4-ascii"] = not non_ascii(r.out)
    o["I8-no-tb"] = not has_tb(r.out)
    ws_ok, bad = write_set_ok(s0, s1, roots)
    o["I7-write-set"] = ws_ok and not diff(d0, snapshot(w.root / "dist"))
    if bad:
        o["I7:" + ",".join(bad)[:50]] = False
    if not mutating:
        o["I9-no-write"] = not diff(s0, s1)
    if dry is not None:  # the dry-run writes nothing and plans what the real run does (rc + package count)
        o["I5-dry==real"] = not dry_wrote and dry.rc == r.rc and _pkgcount(dry.out) == _pkgcount(r.out)
    rems = remedies(r.out)
    if i3_with:  # I3 (only when frozen refused with a remedy): audit's remedy text identical to frozen's
        o["I3-remedy==frozen"] = bool(rems) and sorted(set(rems)) == sorted(set(i3_with))
    ctx["last_remedies"] = rems
    templates = [c for c in rems if "<" in c]
    runnable, last, hint_runs = ([c for c in rems if "<" not in c] if follow_hints else []), None, []
    for c in runnable:
        if c == last or c == "apm compile":
            continue
        last = c
        x = w.run(b, *hint_argv(c), cwd=cwd, timeout=300)
        hint_runs.append((c, x.rc))
    hint = (";".join(f"'{c}'->{rc}" for c, rc in hint_runs) + (f" templates={templates}" if templates else "")
            + ("" if follow_hints or not rems else f" (held for I3: {rems})")) or "-"
    if hint_runs:
        conv = all(rc == 0 for _, rc in hint_runs)
        if g:
            conv = conv and all("-g" in hint_argv(c) for c, _ in hint_runs if c.startswith("apm install"))
        o["I6-hints"] = conv
    if mutating and r.rc == 0 and not g:
        probs = invariants(w, b, args if name == "install" else (), frozen=True)
        o["I1-I3"] = not probs
        if probs:
            o["I1-I3:" + probs[0][:60]] = False
    if mutating and r.rc == 0 and g and name == "install":
        s2 = snapshot(root, (".cache",))
        r2 = w.run(b, *args, cwd=cwd)
        # QL 16:47: the by-design verified-state record (~/.apm/verdicts/<hash>.json, ~/.apm/verdict.key; #4977) is excluded, nothing else
        i2 = [d for d in diff(s2, snapshot(root, (".cache",))) if not VERDICT_RX.match(d.split(":", 1)[0])]
        o["I2-repeat-noop"] = r2.rc == 0 and not i2
        if i2:
            o["I2:" + i2[0][:60]] = False
    out = outcome(root, w, b, g)
    out["refused"] = r.rc != 0
    first = next((l.strip() for l in r.out.splitlines() if "[x]" in l), "")
    return r.rc, out, o, hint, first.replace(str(w.root), "<W>")[:120]


def track(b, scope, entry, route, by="name"):
    rows = []
    with World("par") as w:
        root, cwd, g, iargs, bundle = setup(w, b, scope, entry, route)
        ctx = {"root": root, "cwd": cwd, "g": g}
        if by == "path":
            r0 = w.run(b, *iargs, cwd=cwd)
            rows.append(("uninstall-path",) + run_cell(w, b, ctx, "uninstall-path", ("uninstall", *g, str(bundle)), True,
                                                       dry_args=("uninstall", *g, "--dry-run", str(bundle))))
            return rows
        rows.append(("install --dry-run",) + run_cell(w, b, ctx, "install --dry-run", (*iargs, "--dry-run"), False))
        rows.append(("install",) + run_cell(w, b, ctx, "install", iargs, True, dry_args=(*iargs, "--dry-run")))
        rows.append(("install --frozen",) + run_cell(w, b, ctx, "install --frozen", ("install", *g, "--frozen"), False))
        rows.append(("update",) + run_cell(w, b, ctx, "update", ("update", *g, "-y") if not g else ("update", "-g", "-y"), True))
        # identical re-pack (only packed_at differs): the honest-refusal path (#7375), I3 and the -g remedy
        time.sleep(1.1)
        w.rm_in(w.root / "dist")
        w.run(b, "pack", "-o", str(w.root / "dist"), cwd=w.root / "producer")
        rows.append(("install --frozen (re-pack)",) + run_cell(w, b, ctx, "frozen-repack", ("install", *g, "--frozen"), False,
                                                               follow_hints=False))
        fr_rem = ctx.get("last_remedies", [])
        if not g:
            rows.append(("audit --ci (re-pack)",) + run_cell(w, b, ctx, "audit-repack", ("audit", "--ci"), False, i3_with=fr_rem,
                                                         follow_hints=False))
        rem = next((c for c in fr_rem if "<" not in c and c.startswith("apm install")), None)
        if rem:  # the frozen remedy, VERBATIM, same cwd: must converge (and carry -g at user scope)
            rc_, out_, o_, hint_, first_ = run_cell(w, b, ctx, "remedy-repack", tuple(hint_argv(rem)), True)
            if g:
                o_["remedy-carries-g"] = "-g" in hint_argv(rem)
            fr2 = w.run(b, "install", *g, "--frozen", cwd=cwd)
            o_["converged(frozen rc0)"] = rc_ == 0 and fr2.rc == 0
            rows.append((f"remedy '{rem}' (re-pack)", rc_, out_, o_, hint_, first_))
        rows.append(("deps list",) + run_cell(w, b, ctx, "deps list", ("deps", "list", *g), False))
        if not g:
            rows.append(("audit --ci",) + run_cell(w, b, ctx, "audit --ci", ("audit", "--ci"), False))
        rows.append(("approve --pending",) + run_cell(w, b, ctx, "approve --pending", ("approve", *g, "--pending"), False))
        rows.append(("approve",) + run_cell(w, b, ctx, "approve", ("approve", *g, PKG), True))
        rows.append(("approve --all",) + run_cell(w, b, ctx, "approve --all", ("approve", *g, "--all"), True))
        # the name the native route DISPLAYS ("N native plugin(s) activated from .agents/plugins: producer")
        shown = re.findall(r"native plugin\(s\) activated from [^:]+: (\S+)", w.run(b, "deps", "list", *g, cwd=cwd).out)
        man = root / (".apm/apm.yml" if g else "apm.yml")
        man_text = man.read_text() if man.exists() else None  # S140 16:06: restore the declared line before the reinstall
        rc_, out_, o_, hint_, first_ = run_cell(w, b, ctx, "uninstall-plugin-name", ("uninstall", *g, NAME), True)
        if shown:  # native-only oracle: a name the tool displays for the plugin must be one uninstall accepts
            o_["displayed-name-uninstallable"] = rc_ == 0
        rows.append((f"uninstall-plugin-name '{NAME}'", rc_, out_, o_, hint_, first_))
        if rc_ == 0:  # it removed the package: restore the manifest, reinstall, so uninstall-name targets an INSTALLED package
            if man_text is not None:
                man.write_text(man_text)
            w.run(b, *iargs, cwd=cwd)
        rows.append(("uninstall-name",) + run_cell(w, b, ctx, "uninstall-name", ("uninstall", *g, PKG), True,
                                                   dry_args=("uninstall", *g, "--dry-run", PKG)))
    return rows


def matrix(lab):
    b = bin_for(lab)
    res = {}
    for scope in ("project", "-g"):
        for entry in ("declared", "cli"):
            for route in ("native", "loose"):
                for cmd, rc, out, o, hint, first in track(b, scope, entry, route) + track(b, scope, entry, route, by="path"):
                    res[(cmd, scope, entry, route)] = (rc, out, o, hint, first)
    return res


def reasons(res, key):
    """Failing oracles + native-vs-loose twin differences of one cell (project twins only)."""
    if key not in res:
        return None
    cmd, scope, entry, route = key
    rc, out, o, hint, first = res[key]
    why = [k for k, v in o.items() if v is False]
    if route == "native" and scope == "project":
        # CLI has no loose lever in #7186 (F6: --skill '*' is ignored for a bundle), so a CLI-installed native bundle's
        # twin is the documented loose route: the apm.yml skills: ['*'] dependency (declared entry).
        twin = res.get((cmd, scope, "declared" if entry == "cli" else entry, "loose"))
        if twin and not (entry == "cli" and cmd == "uninstall-path"):  # path spelling differs across entries
            if twin[0] != rc:
                why.append(f"rc!=loose({twin[0]})")
            # targets is excluded: deps list attribution follows the skills: selection itself (F4, pre-existing on main)
            diffk = [k for k in ("skills", "hook", "mcp", "listed", "lock-row", "refused") if out.get(k) != twin[1].get(k)]
            if diffk:
                why.append("outcome!=loose:" + ",".join(f"{k}={out[k]}/{twin[1][k]}" for k in diffk))
    return why


def main():
    labs = sys.argv[1].split(",")
    t0 = time.time()
    cand = matrix(labs[0])
    ref = matrix(labs[1]) if len(labs) > 1 else {}
    print("cmd\tscope\tentry\troute\trc\toutcome\toracles\thint-run\tverdict\tmain-rc\tfirst-refusal")
    n_fail = n_pre = 0
    for key in sorted(cand, key=lambda k: (k[1] != "project", k[2], k[0], k[3])):
        cmd, scope, entry, route = key
        rc, out, o, hint, first = cand[key]
        why = reasons(cand, key)
        main_why = reasons(ref, key) or []
        new = [x for x in why if x not in main_why]          # main shows the identical failure -> pre-existing
        pre = [x for x in why if x in main_why]
        twin_only = [x for x in why if x.startswith(("rc!=loose", "outcome!=loose"))]
        own = [x for x in why if x not in twin_only]
        tkey = (cmd, scope, "declared" if entry == "cli" else entry, "loose")
        TK = ("skills", "hook", "mcp", "listed", "lock-row", "refused")
        loose_eq_main = (tkey in cand and tkey in ref and cand[tkey][0] == ref[tkey][0]
                         and all(cand[tkey][1].get(k) == ref[tkey][1].get(k) for k in TK))
        if route == "native" and twin_only and not own and rc == 0 and loose_eq_main:
            # QL 16:23: native outcome correct AND the loose twin's result == main -> PASS-PRE (not FAIL), printed separately
            verdict = "PASS-PRE native ok; loose twin == main (" + "; ".join(twin_only) + ")"
            PASS_PRE.append(f"{cmd} | {scope} | {entry} | native rc={rc} | loose rc={cand[tkey][0]} == main loose rc={ref[tkey][0]}")
        elif route == "loose" and scope == "-g":
            verdict = "N/A" + (" (oracles: " + "; ".join(why) + ")" if why else " loose@-g parks by design")
        elif route == "loose" and entry == "cli":
            verdict = "N/A no CLI loose lever (F6: --skill '*' not persisted for a bundle; installs native)" + (" (oracles: " + "; ".join(why) + ")" if why else "")
        elif new:
            verdict = "FAIL " + "; ".join(new) + (f" | PRE: {'; '.join(pre)}" if pre else "")
            n_fail += 1
        elif pre:
            verdict = "FAIL-PRE " + "; ".join(pre)
            n_pre += 1
        else:
            verdict = "PASS"
        mrc = ref.get(key, ("-",))[0] if ref else "-"
        outs = " ".join(f"{k}={v}" for k, v in out.items())
        ors = " ".join(f"{k}={'ok' if v else 'X'}" for k, v in o.items())
        print(f"{cmd}\t{scope}\t{entry}\t{route}\t{rc}\t{outs}\t{ors}\t{hint}\t{verdict[:220]}\t{mrc}\t{first}", flush=True)
    print(f"# cells={len(cand)} FAIL={n_fail} FAIL-PRE={n_pre} wall={time.time() - t0:.0f}s labs={labs}", flush=True)
    print(f"# PASS-PRE (QL 16:23: native ok AND loose twin == main) rows={len(PASS_PRE)}", flush=True)
    for x in PASS_PRE:
        print(f"#   PASS-PRE {x}", flush=True)
    print(f"# -g policy (QL 15:39 rule): worlds={len(GPOLICY)} all found/block={all(o == 'found' and e == 'block' for _, o, e in GPOLICY)} sample={GPOLICY[:1]}", flush=True)


if __name__ == "__main__":
    main()
