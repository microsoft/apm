"""#7479 3d87d558 non-key widening matrix (VER 13:56 + L2): {github, gitlab, ADO Server} x {hostkey-unknown, hostkey-changed, refused}
x {validation (CLI arg), download (apm.yml), update-preflight (--update)} under strict --ssh. Headline "SSH connection for <host> failed:
<cause>", ssh-keyscan step naming the host + fingerprint check (run literally; world-mapped append -> same command converges over SSH),
0 ssh-add/PAT/token/gh auth/GCM/"To fix", 0 :443 (GitLab/ADO-Server update-preflight HTTPS probe = KNOWN #7454). Controls:
--allow-protocol-fallback and no --ssh (== main), strict SSH not-found (github/gitlab), #7486 KF at 404 and 401, ADO az-bearer HTTPS.
Policy ON, S142 realistic upstream (default 404). Usage: s7479m.py <out.json> label=bin ..."""
import hashlib, json, os, re, shlex, subprocess, sys
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm
HOSTS = {"github": ("acme/tools", "github.com", {}), "gitlab": ("gitlab.com/acme/tools", "gitlab.com", {}),
         "adosrv": ("ado.corp.test/acmeorg/proj/_git/tools", "ado.corp.test", {"APM_ADO_HOSTS": "ado.corp.test"})}
ADO = "dev.azure.com/acmeorg/proj/_git/tools"
BAD = re.compile(r"To fix|export [A-Z_]*(TOKEN|PAT)|GITHUB_TOKEN|GITHUB_APM_PAT|GH_TOKEN|GITLAB_APM_PAT|GITLAB_TOKEN|ADO_APM_PAT|"
                 r"Personal Access Token|\bPAT\b|credential helper|Credential Manager|gh auth|az login|No token available|az cli|ssh-add", re.I)
NF = {"github": "ERROR: Repository not found.\nfatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n",
      "gitlab": "remote: \nremote: ERROR: The project you were looking for could not be found or you don't have permission to view it.\nremote: \nfatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n"}
AZ_OK = '#!/bin/sh\ncase "$*" in\n *get-access-token*) echo \'{"accessToken": "eyJ0eXAiOiJKV1QiLCJhbGciOiJub25lIn0.eyJ0aWQiOiJ0ZW5hbnQiLCJvaWQiOiJ1c2VyIiwiYXVkIjoiNDk5YjgxNTQtZTE5Ny00MGM2LWFjMTktOGFmMDcyMWFhNjNhIn0.c2lnbmF0dXJlLXBhZGRpbmctdmVy", "expiresOn": "2099-01-01 00:00:00.000000", "expires_on": 4070908800, "tenant": "tenant", "tokenType": "Bearer"}\' ;;\n *"account show"*) echo \'{"tenantId": "tenant", "user": {"name": "ver@test"}}\' ;;\n *) echo \'{}\' ;;\nesac\nexit 0\n'

def forms(spec):
    return {"validation": ([], ["install", "--ssh", "--policy", "{pol}", spec]), "download": ([spec], ["install", "--ssh", "--policy", "{pol}"]),
            "update-preflight": ([spec], ["install", "--ssh", "--update", "--policy", "{pol}"])}

def mask(s):
    s = re.sub(r"/tmp/tmp[a-z0-9_]{8}", "/tmp/<TMP>", s)
    return re.sub(r"(port |:)\d{4,5}\b", r"\1<PORT>", s)

def cell(w, b, name, deps, argv, mode=None, extra_env=None, key="good", stderr_flag=None, status=None):
    p = w.project(name, deps); env = w.env(name, {**({"VER_SSH_MODE": mode} if mode else {}), **(extra_env or {})})
    w.run(b, ["config", "set", "prefer-ssh", "false"], p, env, name + "-pre")
    flag = w.sshd_dir / "mode_stderr"; old = sshworld._Proxy.status_code
    if stderr_flag: flag.write_text(stderr_flag)
    if status: sshworld._Proxy.status_code = status
    try:
        av = [a.format(pol=w.policy) for a in argv]
        r = w.run(b, av, p, env, name, key=key)
    finally:
        flag.unlink(missing_ok=True); sshworld._Proxy.status_code = old
    out = mask(w.norm(r["stdout"], b)); err = mask(w.norm(r["stderr"], b)); t = out + "\n" + err
    lines = [l.strip() for l in t.splitlines() if l.strip()]
    https = [h for h in r["https"] if "releases/latest" not in h]
    return {"cell": name, "argv": "apm " + " ".join(av).replace(w.policy, "<p>"), "rc": r["rc"], "stdout": out, "stderr": err, "project": str(p),
            "headline": [l for l in lines if "SSH connection for" in l or "SSH authentication failed" in l or l.startswith("SSH failed")],
            "no_https_sentence": [l for l in lines if re.search(r"no HTTPS request was made", l, re.I)],
            "keyscan": [l for l in lines if "ssh-keyscan" in l], "fingerprint": [l for l in lines if re.search(r"fingerprint", l, re.I)],
            "bad": [l[:200] for l in lines if BAD.search(l)], "notfound": [l[:220] for l in lines if re.search(r"not found|not accessible|does not exist|could not be found", l, re.I)],
            "git_err": [l[:180] for l in lines if re.search(r"Host key verification failed|REMOTE HOST IDENTIFICATION|Connection refused|Repository not found|could not be found", l)][:3],
            "connect_443": [h for h in https if h.startswith("CONNECT")], "https": https, "ssh_server": len(r["ssh_server"]), "ssh_ports": sorted({str(x.get("port")) for x in r["ssh_client"] if x.get("port")}),
            "non_ascii": any(ord(c) > 126 for c in t), "dup_lines": sorted({l for l in lines if lines.count(l) > 1 and len(l) > 20}),
            "sig": hashlib.sha256((str(r["rc"]) + out + "\0" + err + "\0" + json.dumps(https)).encode()).hexdigest()[:16]}

def converge(w, b, host, mode, form, printed):
    spec, hn, henv = HOSTS[host]; deps, argv = forms(spec)[form]; name = f"conv-{host}-{mode}-{form}"
    res = {"cell": name, "printed": printed}
    if mode.startswith("hostkey-") and printed:
        cmd = re.search(r"ssh-keyscan [^\s'`\",;)]+", printed[0])
        lit = shlex.split(cmd.group(0)) if cmd else None
        if lit:
            l = subprocess.run(["timeout", "15", *lit], capture_output=True, text=True)
            res.update(literal=" ".join(lit), literal_rc=l.returncode, literal_keys=[x.split()[1] for x in l.stdout.splitlines() if x and not x.startswith("#")])
        kh = w.sshd_dir / f"kh_{mode.split('-', 1)[1]}"; before = kh.read_text()
        scan = subprocess.run(["ssh-keyscan", "-T", "5", "-p", str(w.port), "127.0.0.1"], capture_output=True, text=True).stdout
        kh.write_text(before + scan)
        try:
            r = cell(w, b, name, deps, argv, mode=mode, extra_env=henv)
        finally:
            kh.write_text(before)
    else:  # refused: converge once sshd is reachable again
        r = cell(w, b, name, deps, argv, mode=None, extra_env=henv)
    lock = (open(r["project"] + "/apm.lock.yaml").read() if os.path.exists(r["project"] + "/apm.lock.yaml") else "")
    res.update(rc=r["rc"], ssh_server=r["ssh_server"], connect_443=r["connect_443"], locked=bool(re.search(r"resolved_commit", lock)),
               err=[l for l in (r["stdout"] + r["stderr"]).splitlines() if "[x]" in l][:2])
    return res

def run_all(w, b, lab):
    out, conv = [], []
    for host, (spec, hn, henv) in HOSTS.items():
        for mode in ("hostkey-unknown", "hostkey-changed", "refused"):
            for form, (deps, argv) in forms(spec).items():
                c = cell(w, b, f"{host}-{mode}-{form}", deps, argv, mode=mode, extra_env=henv); c.update(host=host, mode=mode, form=form, role="matrix"); out.append(c)
                if lab == "head":
                    conv.append(converge(w, b, host, mode, form, c["keyscan"]))
        for nm, argv in ((f"{host}-ctl-fallback", ["install", "--ssh", "--allow-protocol-fallback", "--policy", "{pol}", spec]),
                         (f"{host}-ctl-nossh", ["install", "--policy", "{pol}", spec])):
            c = cell(w, b, nm, None, argv, mode="refused", extra_env=henv); c.update(host=host, role="control"); out.append(c)
        if host in NF:
            for form in ("validation", "download"):
                deps, argv = forms(spec)[form]
                c = cell(w, b, f"{host}-notfound-{form}", deps, argv, extra_env=henv, stderr_flag=NF[host]); c.update(host=host, role="notfound"); out.append(c)
    for st in (404, 401):
        c = cell(w, b, f"kf7486-github-cliarg-{st}", None, ["install", "--ssh", "--policy", "{pol}", "acme/tools"], status=st); c.update(role="kf7486"); out.append(c)
    az = w.root / f"az-ok-{lab}"; az.mkdir(); (az / "az").write_text(AZ_OK); (az / "az").chmod(0o755)
    saved = w.az_dir; w.az_dir = str(az)
    try:
        for form, deps, argv in (("validation", None, ["install", "--policy", "{pol}", ADO]), ("download", [ADO], ["install", "--policy", "{pol}"])):
            c = cell(w, b, f"ado-bearer-{form}", deps, argv); c.update(role="ado-bearer"); out.append(c)
    finally:
        w.az_dir = saved
    return out, conv

if __name__ == "__main__":
    res = {"builds": {}}
    for s in sys.argv[2:]:
        lab, b = s.split("=", 1); w = World(lab + "-7479m")
        try:
            cells, conv = run_all(w, b, lab); res["builds"][lab] = {"binary": b, "cells": cells, "converge": conv}
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    json.dump(res, open(sys.argv[1], "w"), indent=1); print("wrote", sys.argv[1])
