"""#7402 c27c5e1b (fork; refused private raw policy URL names its remedy) vs main 3b47f627 vs v1.0.0. Policy-ON.
A local TLS policy server on 127.0.0.1 (leaf signed by the sshworld CA, trusted via SSL_CERT_FILE) serves /private (401 unless
Basic <URL credential>) and /public (200). ~/.netrc holds a DIFFERENT credential for 127.0.0.1: it must never arrive.
Every Authorization header the server receives is decoded and classified. Forge source (owner/repo) is served by the sshworld MITM.
Usage: s7402.py <out.json> label=bin ...   (VER_7402_EXPLORE=1: one exploratory pass, prints raw outputs)"""
import base64, hashlib, http.server, json, os, re, socketserver, ssl, subprocess, sys, threading
sys.path.insert(0, "/opt/ver")
import sshworld
from sshworld import World
import safe_rm

URLUSER, URLTOK = "apmuser", "urltok7402SECRETvalue"
NUSER, NSEC = "netrcuser", "netrc7402SECRETvalue"
POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - acme/forbidden\n"
SECRETS = [URLTOK, NSEC, base64.b64encode(f"{URLUSER}:{URLTOK}".encode()).decode(), base64.b64encode(f"{NUSER}:{NSEC}".encode()).decode()]
LOG = []
SKIP = re.compile(r"(^|/)(\.cache|cache|tmp|git_trace\.log|strace\.log|\.local/state/gh)(/|$)|\.apm/verdicts/[^/]+\.json$|\.apm/verdict\.key$")


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        a = self.headers.get("Authorization", "")
        dec = ""
        if a.lower().startswith("basic "):
            try:
                dec = base64.b64decode(a.split()[1]).decode()
            except Exception:
                dec = "?"
        cls = "none" if not a else "URL-credential" if dec == f"{URLUSER}:{URLTOK}" else "NETRC" if (NUSER in dec or NSEC in dec) else "OTHER:" + a.split()[0]
        LOG.append({"label": os.environ.get("VER_LAB", "?"), "cell": os.environ.get("VER_CELL", "?"), "path": self.path, "auth": cls})
        code = 200 if self.path.startswith("/public/") or (self.path.startswith("/private/") and cls == "URL-credential") else (401 if self.path.startswith("/private/") else 404)
        body = POLICY.encode() if code == 200 else b"unauthorized\n"
        self.send_response(code)
        if code == 401:
            self.send_header("WWW-Authenticate", 'Basic realm="policy"')
        self.send_header("Content-Type", "text/plain"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        return


class TS(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def tls_server(w):
    d = w.root / "ca"
    run = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True, cwd=d)
    (d / "pol.ext").write_text("subjectAltName=IP:127.0.0.1,DNS:localhost\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "pol.key", "-out", "pol.csr", "-subj", "/CN=127.0.0.1")
    run("x509", "-req", "-in", "pol.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "pol.pem", "-days", "2", "-extfile", "pol.ext")
    srv = TS(("127.0.0.1", 0), H, bind_and_activate=False)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(d / "pol.pem", d / "pol.key")
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.server_bind(); srv.server_activate()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


WROOT = [None]


def tree(*roots):
    out = {}
    for p in sorted(x for r in roots for x in r.rglob("*")):
        rel = str(p.relative_to(WROOT[0]))
        if p.is_file() and not SKIP.search(rel):
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()[:12]
    return out


def leg(w, b, lab, name, argv, env_x=None, cwd=None, pre=None, dep=None):
    env = w.env(name, {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost", **(env_x or {})})
    home = sshworld.Path(env["HOME"])
    (home / ".netrc").write_text(f"machine 127.0.0.1\n  login {NUSER}\n  password {NSEC}\nmachine localhost\n  login {NUSER}\n  password {NSEC}\n")
    os.chmod(home / ".netrc", 0o600)
    p = cwd or (w.root / "work" / name)
    p.mkdir(parents=True, exist_ok=True)
    if dep and not (p / "apm.yml").exists():
        (p / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\ntargets:\n  - copilot\ndependencies:\n  apm:\n    - {dep}\n")
        (p / ".github").mkdir(exist_ok=True)
    os.environ["VER_LAB"], os.environ["VER_CELL"] = lab, name
    steps = []
    for st in (pre or []) + [argv]:
        n0 = len(LOG)
        r = w.run(b, st, p, env, name + f"-{len(steps)}")
        t = w.norm(r["stdout"] + "\n" + r["stderr"], b)
        steps.append({"argv": "apm " + " ".join(st), "rc": r["rc"], "text": t, "server": LOG[n0:],
                      "mitm": [h for h in r["https"] if "releases/latest" not in h and not h.startswith("CONNECT api.github.com")],
                      "leak_in_output": [s for s in SECRETS if s in r["stdout"] + r["stderr"]], "non_ascii": any(ord(c) > 126 for c in t)})
    return {"cell": name, "steps": steps, "home": home, "env": env, "proj": p}


def local_pkg(w):
    pk = w.root / "pkgs" / "localpkg"
    if not pk.exists():
        (pk / ".apm" / "skills" / "lp-skill").mkdir(parents=True)
        (pk / "apm.yml").write_text("name: localpkg\nversion: 1.0.0\n")
        (pk / ".apm" / "skills" / "lp-skill" / "SKILL.md").write_text("---\nname: lp-skill\ndescription: lp\n---\nlp\n")
    return str(pk)


def cells(w, b, lab, port):
    base = f"https://127.0.0.1:{port}"
    PRIV, PUB = f"{base}/private/apm-policy.yml", f"{base}/public/apm-policy.yml"
    CRED = f"https://{URLUSER}:{URLTOK}@127.0.0.1:{port}/private/apm-policy.yml"
    lp = local_pkg(w); out = []
    forge = json.dumps({"type": "file", "name": "apm-policy.yml", "path": "apm-policy.yml", "encoding": "base64",
                        "content": base64.b64encode(POLICY.encode()).decode()}).encode()
    sshworld._Proxy.overrides = [("api.github.com", "/repos/acme/policy/contents/apm-policy.yml", 200, forge),
                                 ("raw.githubusercontent.com", "/acme/policy/", 200, POLICY.encode())]
    # (a) APM_POLICY_SOURCE: project scope (the variable does not apply to -g; a0 records that fact)
    out.append(leg(w, b, lab, "a0-env-raw-private-under-g", ["install", "-g", lp], {"APM_POLICY_SOURCE": PRIV}))
    out.append(leg(w, b, lab, "a1-env-raw-private", ["install"], {"APM_POLICY_SOURCE": PRIV}, dep=lp))
    a2 = leg(w, b, lab, "a2-env-raw-credentialed", ["install"], {"APM_POLICY_SOURCE": CRED}, dep=lp)
    roots = (w.root / "work" / "a2-env-raw-credentialed", w.root / "cells" / "a2-env-raw-credentialed" / "home")
    before = tree(*roots)
    rep = leg(w, b, lab, "a2-env-raw-credentialed", ["install", "-v"], {"APM_POLICY_SOURCE": CRED}, dep=lp)
    after = tree(*roots)
    a2["I2_changed"] = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
    a2["steps"] += rep["steps"]; out.append(a2)
    out.append(leg(w, b, lab, "a3-env-credentialed-deny", ["install", "acme/forbidden"], {"APM_POLICY_SOURCE": CRED}, dep=lp))
    # (b) config policy-source (user scope)
    out.append(leg(w, b, lab, "b1-config-raw-private", ["install", "-g", lp], pre=[["config", "set", "policy-source", PRIV], ["policy", "status", "-g"]]))
    b2 = leg(w, b, lab, "b2-config-raw-credentialed", ["install", "-g", "acme/forbidden"],
             pre=[["config", "set", "policy-source", CRED], ["policy", "status", "-g"], ["install", "-g", lp], ["install", "-g", "-v", lp]])
    out.append(b2)
    out.append(leg(w, b, lab, "b3-config-readback", ["config"], pre=[["config", "set", "policy-source", CRED], ["config", "get", "policy-source"]]))
    # (c) policy status --policy-source
    out.append(leg(w, b, lab, "c1-status-flag-raw-private", ["policy", "status", "--policy-source", PRIV]))
    out.append(leg(w, b, lab, "c2-status-flag-forge", ["policy", "status", "--policy-source", "acme/policy"]))
    # controls
    out.append(leg(w, b, lab, "ctl-env-raw-public", ["install"], {"APM_POLICY_SOURCE": PUB}, dep=lp))
    out.append(leg(w, b, lab, "ctl-status-flag-raw-public", ["policy", "status", "--policy-source", PUB]))
    for c in out:
        c.pop("home"); c.pop("env"); c["proj"] = str(c["proj"])
    return out


if __name__ == "__main__":
    res = {}
    for spec in sys.argv[2:]:
        lab, b = spec.split("=", 1); w = World(lab + "-7402"); WROOT[0] = w.root
        try:
            srv, port = tls_server(w)
            res[lab] = cells(w, b, lab, port)
            srv.shutdown()
        finally:
            w.close(); safe_rm.rm(safe_rm.OWNER_ID, str(w.root))
    res["server_log"] = LOG
    json.dump(res, open(sys.argv[1], "w"), indent=1)
    labs = [k for k in res if k != "server_log"]
    for i, c in enumerate(res[labs[0]]):
        print("#####", c["cell"])
        for lab in labs:
            x = res[lab][i]
            for st in x["steps"]:
                last = [l.strip() for l in st["text"].splitlines() if l.strip().startswith(("[x]", "[!]", "[+]", "[*]", "|"))][-3:]
                print(f"  {lab:5} rc={st['rc']} {st['argv'][:70]:70} server={[(s['path'][:9], s['auth']) for s in st['server']]} mitm={len(st['mitm'])} leak={st['leak_in_output']} nonascii={st['non_ascii']}")
                for l in last: print("        |", l[:330])
            if "I2_changed" in x: print(f"        I2 changed: {x['I2_changed']}")
    print("NETRC sent anywhere:", [s for s in LOG if s["auth"] == "NETRC"])
