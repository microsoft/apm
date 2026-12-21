"""Focused main/head probe: compile --watch, policy-ON; save apm.yml as EMPTY then as invalid YAML; print the full log."""
import os, signal, subprocess, sys, tempfile, time
sys.path.insert(0, "/opt/ver"); import safe_rm
BIN = sys.argv[1]
w = tempfile.mkdtemp(prefix="ver-p7520-", dir="/tmp"); open(os.path.join(w, safe_rm.MARK), "w").write(safe_rm.OWNER_ID + "\n")
try:
    p = os.path.join(w, "p"); h = os.path.join(w, "h"); os.makedirs(p + "/.apm/instructions"); os.makedirs(h + "/.apm")
    open(p + "/.apm/instructions/s.instructions.md", "w").write('---\ndescription: s\napplyTo: "**"\n---\nx\n')
    open(p + "/apm.yml", "w").write("name: proj\nversion: 1.0.0\ntargets: [copilot]\n")
    open(w + "/pol.yml", "w").write("name: org\nversion: '1.0'\nenforcement: block\ncompilation:\n  target:\n    allow: [copilot]\n")
    env = {"HOME": h, "APM_HOME": h + "/.apm", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "COLUMNS": "400", "PYTHONUNBUFFERED": "1", "APM_POLICY_SOURCE": w + "/pol.yml"}
    subprocess.run(["git", "init", "-q"], cwd=p, env=env)
    log = open(w + "/log", "w"); pr = subprocess.Popen([BIN, "compile", "--watch"], cwd=p, env=env, stdout=log, stderr=subprocess.STDOUT)
    time.sleep(8); mark = os.path.getsize(w + "/log")
    def step(name, content, idle):
        global mark
        fd = os.open(p + "/apm.yml", os.O_WRONLY | os.O_TRUNC); os.write(fd, content.encode()); os.close(fd)
        time.sleep(idle); t = open(w + "/log").read(); s = t[mark:]; mark = len(t)
        print(f"--- {name} (size {len(content)}, {idle}s) ---")
        print("\n".join(l for l in s.splitlines() if l.strip() and not l.startswith(("|", "+", "Optimizing", "Placement", "Generated"))))
    print("--- startup ---"); print("\n".join(l for l in open(w + "/log").read()[:mark].splitlines() if "olicy" in l or "[x]" in l or "[!]" in l or "Watching" in l or "Compil" in l))
    step("EMPTY", "", 12)
    step("valid again", "name: proj\nversion: 1.0.0\ntargets: [copilot]\n", 4)
    step("invalid YAML", "name: [x\n", 8)
    step("non-mapping", "- a\n- b\n", 8)
    pr.send_signal(signal.SIGINT); pr.wait(timeout=30)
finally:
    safe_rm.rm(safe_rm.OWNER_ID, w)
