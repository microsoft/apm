"""#7520 compile --watch save matrix (QL 18:58 bar). One build per invocation, policy-ON (block, allow: [copilot]).
Cells: trunc-{refused,allowed}-{0.05,0.01} x N runs (O_TRUNC open, gap, write), persistent invalid (one error per save,
silent idle >= 6 s), clean in-place (r+ write, no truncation), rename (atomic os.replace), empty edge (0 bytes, idle 12 s).
World under /tmp (NOT a git work tree of the harness) with this seat's owner marker.
Usage: s7520.py <out.json> <label> <apm-binary> [N]"""
import json, os, re, signal, subprocess, sys, tempfile, time
sys.path.insert(0, "/opt/ver")
import safe_rm

OUT, LABEL, BIN = sys.argv[1], sys.argv[2], sys.argv[3]
N = int(sys.argv[4]) if len(sys.argv) > 4 else 50
POLICY = "name: org\nversion: '1.0'\nenforcement: block\ncompilation:\n  target:\n    allow: [copilot]\n"
ERR = "Error during recompilation"
CHANGED = "File changed:"
OK_RX = re.compile(r"Recompiled to|Recompilation successful")
REFUSE_RX = re.compile(r"^\s*\[x\]")  # a refusal/failure line that is not the transient error


def classify(text):
    lines = [l for l in text.splitlines() if l.strip()]
    err = sum(ERR in l for l in lines)
    return {
        "error": err,
        "changed": sum(CHANGED in l for l in lines),
        "recompiled": sum(bool(OK_RX.search(l)) for l in lines),
        "x_other": sum(bool(REFUSE_RX.search(l)) and ERR not in l for l in lines),
        "failed": sum("Recompilation failed" in l for l in lines),
    }


class Watch:
    def __init__(self, proj, env, log):
        self.log = log
        self.sink = open(log, "w", encoding="utf-8")
        self.p = subprocess.Popen([BIN, "compile", "--watch"], cwd=proj, env=env, stdout=self.sink, stderr=subprocess.STDOUT)
        time.sleep(8)
        self.mark = len(self.text())

    def text(self):
        return open(self.log, encoding="utf-8", errors="replace").read()

    def take(self):
        t = self.text(); s = t[self.mark:]; self.mark = len(t); return s

    def settle(self, want_outcome, cap=6.0, quiet=1.5):
        t0 = time.time(); seen = None
        while time.time() - t0 < cap:
            s = self.text()[self.mark:]
            c = classify(s)
            if want_outcome and (c["recompiled"] or c["x_other"] or c["error"]) and seen is None:
                seen = time.time()
            if seen and time.time() - seen >= quiet:
                break
            time.sleep(0.1)
        return self.take()

    def stop(self):
        alive = self.p.poll() is None
        self.p.send_signal(signal.SIGINT)
        try:
            self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.p.kill(); self.p.wait()
        self.sink.close()
        return alive


def trunc_write(path, text, gap):
    fd = os.open(path, os.O_WRONLY | os.O_TRUNC)
    time.sleep(gap)
    os.write(fd, text.encode()); os.close(fd)


def inplace(path, text):
    old = os.path.getsize(path)
    if len(text) < old:
        text = text[:-1] + " " * (old - len(text)) + "\n"
    with open(path, "r+", encoding="ascii") as h:
        h.write(text)


def outputs(proj):
    import hashlib
    out = {}
    for root, dirs, files in os.walk(proj):
        dirs[:] = [d for d in dirs if d != ".git"]
        for f in files:
            fp = os.path.join(root, f); rel = os.path.relpath(fp, proj)
            if rel != "apm.yml":
                out[rel] = hashlib.sha256(open(fp, "rb").read()).hexdigest()[:12]
    return out


def changed_outputs(a, b):
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


ONESHOT_N = [0]
def oneshot(w, env, content):
    ONESHOT_N[0] += 1
    d = os.path.join(w, f"oneshot-{ONESHOT_N[0]}"); os.makedirs(os.path.join(d, ".apm/instructions"))
    open(os.path.join(d, ".apm/instructions/style.instructions.md"), "w").write(
        '---\ndescription: style\napplyTo: "**"\n---\nUse four spaces.\n')
    open(os.path.join(d, "apm.yml"), "w").write(content)
    subprocess.run(["git", "init", "-q"], cwd=d, env=env, check=True)
    r = subprocess.run([BIN, "compile"], cwd=d, env=env, capture_output=True, text=True, timeout=120)
    return {"rc": r.returncode, "x": [l.strip() for l in (r.stdout + r.stderr).splitlines() if "[x]" in l]}


def err_lines(text):
    return [l.strip() for l in text.splitlines() if ERR in l]


def manifest(i, refused):
    return f"name: proj\nversion: 1.0.0\ndescription: r{i}\ntargets: [{'copilot, claude' if refused else 'copilot'}]\n"


def world():
    w = tempfile.mkdtemp(prefix="ver-w7520-", dir="/tmp")
    open(os.path.join(w, safe_rm.MARK), "w").write(safe_rm.OWNER_ID + "\n")
    home = os.path.join(w, "home"); proj = os.path.join(w, "proj")
    os.makedirs(os.path.join(home, ".apm")); os.makedirs(os.path.join(proj, ".apm/instructions"))
    open(os.path.join(w, "org-policy.yml"), "w").write(POLICY)
    open(os.path.join(proj, "apm.yml"), "w").write(manifest(0, False))
    open(os.path.join(proj, ".apm/instructions/style.instructions.md"), "w").write(
        '---\ndescription: style\napplyTo: "**"\n---\nUse four spaces.\n')
    env = {"HOME": home, "APM_HOME": os.path.join(home, ".apm"), "XDG_CONFIG_HOME": os.path.join(home, ".config"),
           "XDG_CACHE_HOME": os.path.join(w, "xdg-cache"), "XDG_DATA_HOME": os.path.join(w, "xdg-data"),
           "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8", "COLUMNS": "400", "PYTHONUNBUFFERED": "1",
           "APM_POLICY_SOURCE": os.path.join(w, "org-policy.yml"), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q"], cwd=proj, env=env, check=True)
    return w, proj, env


def run_matrix(res, w, proj, env, refused, gap):
    name = f"trunc-{'refused' if refused else 'allowed'}-{gap}"
    wt = Watch(proj, env, os.path.join(w, name + ".log"))
    runs = []
    for i in range(1, N + 1):
        trunc_write(os.path.join(proj, "apm.yml"), manifest(i, refused), gap)
        c = classify(wt.settle(True)); runs.append(c)
        time.sleep(0.3)
    tail = classify(wt.settle(False, cap=3.0))
    alive = wt.stop()
    agg = {k: sum(r[k] for r in runs) for k in runs[0]}
    mx = {k: max(r[k] for r in runs) for k in runs[0]}
    shapes = {}
    for r in runs:
        key = f"E{r['error']}/F{r['changed']}/R{r['recompiled']}/X{r['x_other']}"
        shapes[key] = shapes.get(key, 0) + 1
    res[name] = {"runs": N, "sum": agg, "max": mx, "per_run_shapes": shapes, "trailing": tail, "alive": alive}
    print(f"{LABEL} {name}: shapes={shapes} max={mx} trailing={tail} alive={alive}", flush=True)


def main():
    res = {"label": LABEL, "bin": BIN, "N": N}
    w, proj, env = world()
    try:
        for refused in ((True, False) if not os.environ.get("VER_SKIP_MATRIX") else ()):
            for gap in (0.05, 0.01):
                # reset to allowed so every refused run is an edit adding claude to a clean state's successor
                open(os.path.join(proj, "apm.yml"), "w").write(manifest(0, False)); time.sleep(1.5)
                run_matrix(res, w, proj, env, refused, gap)
        ap = os.path.join(proj, "apm.yml")
        # persistent invalid: three distinct invalid saves, each then idle 6 s
        open(ap, "w").write(manifest(0, False)); time.sleep(1.5)
        wt = Watch(proj, env, os.path.join(w, "invalid.log")); inv = []
        for i in range(3):
            content = [f"name: [proj-{i}\n", "- a\n- b\n", f"name: [p{i}\n"][i]
            o0 = outputs(proj)
            trunc_write(ap, content, 0.01)
            time.sleep(1.5); t1 = wt.take(); first = classify(t1); time.sleep(6.0); t2 = wt.take(); idle = classify(t2)
            inv.append({"content": content, "save": first, "idle6s": idle, "errors": err_lines(t1 + t2),
                        "outputs_changed": changed_outputs(o0, outputs(proj)), "oneshot": oneshot(w, env, content)})
        res["persistent-invalid"] = {"saves": inv, "alive": wt.stop()}
        for x in inv:
            print(f"{LABEL} persistent-invalid {x['content']!r}: save={x['save']} idle6s={x['idle6s']} errors={x['errors']} outputs_changed={x['outputs_changed']} oneshot={x['oneshot']}", flush=True)
        # clean in-place
        open(ap, "w").write(manifest(0, False)); time.sleep(1.5)
        wt = Watch(proj, env, os.path.join(w, "inplace.log")); ip = []
        for i in range(1, 6):
            inplace(ap, manifest(100 + i, False)); ip.append(classify(wt.settle(True)))
        res["inplace"] = {"runs": ip, "alive": wt.stop()}
        print(f"{LABEL} inplace: {ip}", flush=True)
        # rename (atomic replace)
        wt = Watch(proj, env, os.path.join(w, "rename.log")); rn = []
        for i in range(1, 6):
            tmp = ap + ".tmp"; open(tmp, "w").write(manifest(200 + i, i % 2 == 0)); os.replace(tmp, ap)
            rn.append(classify(wt.settle(True)))
        res["rename"] = {"runs": rn, "alive": wt.stop()}
        print(f"{LABEL} rename: {rn}", flush=True)
        # empty edge: 0 bytes, leave it, watch >= 12 s
        open(ap, "w").write(manifest(0, False)); time.sleep(1.5)
        wt = Watch(proj, env, os.path.join(w, "empty.log"))
        e0 = outputs(proj)
        trunc_write(ap, "", 0.0)
        marks = []
        for t in (1, 3, 6, 12):
            time.sleep(t - (marks[-1][0] if marks else 0))
            marks.append((t, classify(wt.text()[wt.mark:])))
        txt = wt.take()
        res["empty-edge"] = {"errors": err_lines(txt), "outputs_changed": changed_outputs(e0, outputs(proj)),
                             "oneshot": oneshot(w, env, ""), "timeline": marks, "text": [l.strip()[:300] for l in txt.splitlines() if l.strip()], "alive": wt.stop()}
        ee = res["empty-edge"]
        print(f"{LABEL} empty-edge: timeline={marks} errors={ee['errors']} outputs_changed={ee['outputs_changed']} oneshot={ee['oneshot']}", flush=True)
        # SIGINT with the deferred re-check timer live: empty save, interrupt inside the 1 s window
        sig = []
        for k in range(3):
            open(ap, "w").write(manifest(300 + k, False)); time.sleep(1.5)
            log = os.path.join(w, f"sigint-{k}.log"); sink = open(log, "w")
            p = subprocess.Popen([BIN, "compile", "--watch"], cwd=proj, env=env, stdout=sink, stderr=subprocess.STDOUT)
            time.sleep(8); m = os.path.getsize(log)
            trunc_write(ap, "", 0.0); time.sleep(0.3)
            t0 = time.time(); p.send_signal(signal.SIGINT)
            try:
                rc = p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill(); rc = "HUNG"
            dt = round(time.time() - t0, 2); sink.close()
            after = open(log, errors="replace").read()[m:]
            kids = subprocess.run(["pgrep", "-f", f"{BIN} compile --watch"], capture_output=True, text=True).stdout.split()
            open(ap, "w").write(manifest(310 + k, False))
            r = subprocess.run([BIN, "compile"], cwd=proj, env=env, capture_output=True, text=True, timeout=60)
            sig.append({"rc": rc, "exit_s": dt, "traceback": "Traceback" in after, "lines_after_sigint": [l.strip()[:200] for l in after.splitlines() if l.strip()],
                        "leftover_procs": kids, "next_compile_rc": r.returncode})
        res["sigint"] = sig
        print(f"{LABEL} sigint: {sig}", flush=True)
        # sample texts for the record
        res["sample"] = {n: [l.strip()[:300] for l in open(os.path.join(w, n + '.log')).read().splitlines() if l.strip()][:60]
                         for n in ("trunc-refused-0.05", "trunc-allowed-0.05", "rename", "invalid", "empty") if os.path.exists(os.path.join(w, n + '.log'))}
    finally:
        json.dump(res, open(OUT, "w"), indent=1)
        safe_rm.rm(safe_rm.OWNER_ID, w)


main()
