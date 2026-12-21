"""#7460 (#7435 part A): a single-FILE dep under an SSH preference prints an HTTPS-file-API remedy naming the repository route.
Cells: github/ado x flag/env (project) + github/ado -g (user scope) + no-preference control. Each failing remedy printed as
'apm install ...' is run VERBATIM in the same cwd/env; record rc, SSH, and HTTPS file-API requests (TLS-MITM, by path).
Usage: ssh7460.py <out.json> label=binary ..."""
import json, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
from sshworld import World
GH_VF = "acme/tools/prompts/hello.prompt.md"
ADO_VF = "dev.azure.com/acmeorg/proj/_git/tools/prompts/hello.prompt.md"
FILE_API = re.compile(r"/contents/|raw\.githubusercontent\.com|/_apis/git/repositories/[^/]+/items|/raw/|codeload")
PRINTED = re.compile(r"'(apm install [^']+)'")
ADO_HOSTS = ("dev.azure.com", "acmeorg.visualstudio.com")
CELLS = [("gh-flag", ["install", "--ssh", GH_VF], {}, False), ("gh-env", ["install", GH_VF], {"APM_GIT_PROTOCOL": "ssh"}, False),
         ("ado-flag", ["install", "--ssh", ADO_VF], {}, False), ("ado-env", ["install", ADO_VF], {"APM_GIT_PROTOCOL": "ssh"}, False),
         ("gh-user-g", ["install", "-g", "--ssh", GH_VF], {}, True), ("ado-user-g", ["install", "-g", "--ssh", ADO_VF], {}, True),
         ("gh-nopref", ["install", GH_VF], {}, False),
         ("gh-pkg-ctl", ["install", "--ssh", "acme/tools"], {}, False),
         ("ado-pkg-ctl", ["install", "--ssh", "dev.azure.com/acmeorg/proj/_git/tools"], {}, False),
         ("gh-flag-secret", ["install", "--ssh", GH_VF], {"GITHUB_TOKEN": "ghp_VERSECRET" + "1" * 32, "GITHUB_APM_PAT": "ghp_VERSECRET" + "2" * 32}, False),
         ("ado-flag-secret", ["install", "--ssh", ADO_VF], {"ADO_APM_PAT": "VERSECRETADO".ljust(52, "3")}, False)]
SECRETS = ("ghp_VERSECRET" + "1" * 32, "ghp_VERSECRET" + "2" * 32, "VERSECRETADO".ljust(52, "3"))

def fin(w, b, r):
    r["file_api"] = [h for h in r["https"] if h.startswith("REQ") and FILE_API.search(h)]
    r["dep_https"] = [h for h in r["https"] if h.startswith("REQ") and "releases/latest" not in h]
    r["ado_https"] = [h for h in r["https"] if h.split()[0] in ("CONNECT", "REQ") and any(a in h for a in ADO_HOSTS)]
    r["norm_stdout"] = w.norm(r["stdout"], b); r["norm_stderr"] = w.norm(r["stderr"], b)
    r["secret_leak"] = [t[:16] for t in SECRETS if t in r["stdout"] + r["stderr"]]
    r["stderr_sha"] = __import__("hashlib").sha256(re.sub(r"/tmp/tmp[a-z0-9_]{8}", "/tmp/<TMP>", r["norm_stderr"]).encode()).hexdigest()[:16]
    r["stdout_sha"] = __import__("hashlib").sha256(re.sub(r"/tmp/tmp[a-z0-9_]{8}", "/tmp/<TMP>", r["norm_stdout"]).encode()).hexdigest()[:16]
    r["remedy_lines"] = [l.strip() for l in (r["norm_stdout"] + "\n" + r["norm_stderr"]).splitlines() if "file API" in l or "apm install" in l]
    return r

def cells(w, b):
    out = []
    for name, argv, extra, user in CELLS:
        p = w.project(name)
        cwd = (w.root / "cells" / name / "home") if user else p
        env = w.env(name, extra)
        cwd.mkdir(parents=True, exist_ok=True)
        r = fin(w, b, w.run(b, argv, cwd, env, name)); r["role"] = "first"
        printed = [m for m in PRINTED.findall(r["stdout"] + r["stderr"])]
        r["printed"] = printed; out.append(r)
        for i, cmd in enumerate(printed):
            r2 = fin(w, b, w.run(b, shlex.split(cmd)[1:], cwd, env, f"{name}-remedy{i}")); r2["role"] = "remedy-verbatim"; r2["remedy"] = cmd
            root = (w.root / "cells" / name / "home" / ".apm") if user else p
            lock = root / "apm.lock.yaml"
            r2["lock"] = re.findall(r"repo_url: *'?([^'\n]+)", lock.read_text()) if lock.exists() else None
            r2["deployed_prompt"] = sorted(str(x.relative_to(w.root)) for x in (w.root / "cells" / name / "home").rglob("hello.prompt.md")) + \
                sorted(str(x.relative_to(w.root)) for x in p.rglob("hello.prompt.md") if "apm_modules" not in x.parts)
            out.append(r2)
    return out

if __name__ == "__main__":
    res = {"builds": {}}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7460", mitm=True)
        try:
            res["commit"] = w.commit
            res["builds"][lab] = {"binary": b, "version": subprocess.run([b, "--version"], capture_output=True, text=True).stdout.strip().splitlines()[-1],
                                  "world": str(w.root), "cells": cells(w, b)}
        finally:
            w.close()
            import safe_rm; safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
