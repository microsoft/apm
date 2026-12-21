"""Black-box SSH/HTTPS recording world (S140) for transport cells (#7430, #7435).

A real non-root sshd on 127.0.0.1 (key auth, ForceCommand logs every remote command and
serves git upload-pack from a local origin), a GIT_SSH_COMMAND client wrapper that logs the
target APM asked for (git@host) and connects to that sshd, a recording HTTPS proxy that
refuses every request (CONNECT host:port is logged), strace connect() logging of every
socket the apm process tree opens, and GIT_TRACE. World dirs are mktemp + owner marker.
"""
import http.server, json, os, re, shlex, socket, socketserver, subprocess, sys, tempfile, threading, time
from pathlib import Path

sys.path.insert(0, "/opt/ver")
import safe_rm  # noqa: E402

os.umask(0o022)
GIT = "/usr/local/bin/git"
SSHD = "/usr/sbin/sshd"


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class _Proxy(http.server.BaseHTTPRequestHandler):
    rec = []
    rec_t = []
    req_headers = []
    overrides = []  # [(host, path_prefix, code, body_bytes)]: per-request answer; else status_code
    status_code = 404  # S142 default (realistic); 502 only via VER_MITM_STATUS=502
    lock = threading.Lock()

    def _log(self, m):
        with self.lock:
            _Proxy.rec_t.append(time.time()) or self.rec.append(f"{m} {self.path}")
        self.send_error(502, "recorded refusal")

    ctx = None  # ssl.SSLContext when MITM is on

    def do_CONNECT(self):
        if self.ctx is None:
            return self._log("CONNECT")
        with self.lock:
            _Proxy.rec_t.append(time.time()) or self.rec.append(f"CONNECT {self.path}")
        host = self.path.rsplit(":", 1)[0]
        self.send_response(200, "Connection established"); self.end_headers(); self.wfile.flush()
        try:
            tls = self.ctx.wrap_socket(self.connection, server_side=True)
        except Exception as e:  # client refused our CA: only host:port is known
            with self.lock:
                _Proxy.rec_t.append(time.time()) or self.rec.append(f"TLS-REJECT {self.path} {type(e).__name__}")
            self.close_connection = True; return
        f = tls.makefile("rb")
        try:
            line = f.readline().decode("latin-1").strip()
            hdrs = {}; raw_h = []
            while True:
                h = f.readline().decode("latin-1")
                if h in ("\r\n", "\n", ""): break
                k, _, v = h.partition(":"); hdrs[k.strip().lower()] = v.strip(); raw_h.append((k.strip(), v.strip()))
            with self.lock:
                _Proxy.req_headers.append({"host": host, "line": line, "headers": raw_h, "status": _Proxy.status_code})
            n = int(hdrs.get("content-length", "0") or 0)
            if n: f.read(n)
            parts = line.split(" ")
            with self.lock:
                _Proxy.rec_t.append(time.time()) or self.rec.append(f"REQ {parts[0] if parts else '?'} https://{host}{parts[1] if len(parts) > 1 else ''}" + (f" [auth={hdrs['authorization'].split()[0]}]" if hdrs.get("authorization") else ""))
            code, body = _Proxy.status_code, b""
            pth = parts[1] if len(parts) > 1 else ""
            for ov in _Proxy.overrides:  # (host, path_prefix, code, body[, auth_scheme_required])
                oh, op, oc, ob = ov[:4]; need = ov[4] if len(ov) > 4 else None
                if need is not None and not hdrs.get("authorization", "").lower().startswith(need.lower()):
                    continue
                if oh == host and pth.startswith(op):
                    code, body = oc, ob; break
            reason = {200: "OK", 502: "Bad Gateway", 404: "Not Found", 401: "Unauthorized", 403: "Forbidden"}.get(code, "X")
            ctype = "Content-Type: application/json\r\n" if body else ""
            tls.sendall(f"HTTP/1.1 {code} {reason}\r\n{ctype}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            with self.lock:
                if _Proxy.req_headers and _Proxy.req_headers[-1]["host"] == host: _Proxy.req_headers[-1]["status"] = code
        except Exception as e:
            with self.lock:
                _Proxy.rec_t.append(time.time()) or self.rec.append(f"TLS-ERR {self.path} {type(e).__name__}")
        finally:
            try: tls.close()
            except Exception: pass
        self.close_connection = True
    def do_GET(self): self._log("GET")
    def do_POST(self): self._log("POST")
    def do_HEAD(self): self._log("HEAD")
    def log_message(self, *a): return


class _TS(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


SRV = r'''#!/usr/bin/python3
import json, os, shlex, subprocess, sys, time
W = %(w)r
cmd = os.environ.get("SSH_ORIGINAL_COMMAND", "")
with open(W + "/sshd/server.jsonl", "a") as f:
    f.write(json.dumps({"cmd": cmd, "conn": os.environ.get("SSH_CONNECTION", ""), "t": time.time()}) + "\n")
t = shlex.split(cmd)
if not t or t[0] not in ("git-upload-pack", "git"):
    sys.stderr.write("refused: %%s\n" %% cmd); sys.exit(128)
if os.path.exists(W + "/sshd/mode_stderr"):
    sys.stderr.write(open(W + "/sshd/mode_stderr").read()); sys.exit(128)
if os.path.exists(W + "/sshd/mode_tf401019"):
    sys.stderr.write("remote: TF401019: The Git repository with name or identifier tools does not exist or you do not have permissions for the operation you are attempting.\n")
    sys.stderr.write("fatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n")
    sys.exit(128)
sys.exit(subprocess.run([%(git)r, "upload-pack", W + "/origin/tools.git"]).returncode)
'''

CLI = r'''#!/usr/bin/python3
import json, os, sys, time
W = %(w)r
a = sys.argv[1:]
rec = {"argv": a, "t": time.time(), "key": os.environ.get("VER_SSH_KEY", "good")}
key = W + "/sshd/" + ("bad_key" if rec["key"] == "bad" else "good_key")
auth = [] if rec["key"] == "agent" else ["-i", key, "-o", "IdentitiesOnly=yes"]  # agent: only keys in SSH_AUTH_SOCK
rec["agent_sock"] = os.environ.get("SSH_AUTH_SOCK", "")
base = ["ssh", "-F", "/dev/null", *auth, "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR"]
if "-G" in a:
    rec["kind"] = "G"
    with open(W + "/sshd/client.jsonl", "a") as f: f.write(json.dumps(rec) + "\n")
    os.execvp("ssh", ["ssh", *a])
opts, i = [], 0
pre = a[:-2]
while i < len(pre):
    if pre[i] == "-p": rec["port"] = pre[i + 1]; i += 2; continue
    opts.append(pre[i]); i += 1
rec["target"], rec["cmd"] = a[-2], a[-1]
with open(W + "/sshd/client.jsonl", "a") as f: f.write(json.dumps(rec) + "\n")
mode = os.environ.get("VER_SSH_MODE", "")  # hostkey-unknown | hostkey-changed | refused
port = %(port)r
if mode.startswith("hostkey-"):
    base = [("StrictHostKeyChecking=yes" if x == "StrictHostKeyChecking=no" else
             (("UserKnownHostsFile=" + W + "/sshd/kh_" + mode.split("-", 1)[1]) if x == "UserKnownHostsFile=/dev/null" else x)) for x in base]
if mode == "hostkey-home":  # #7479 L2 legs: the user's own $HOME/.ssh/known_hosts, keyed by the user-facing [host]:port
    _h = rec["target"].split("@")[-1]; _p = rec.get("port")
    _alias = ("[" + _h + "]:" + _p) if _p and _p != "22" else _h
    base = [("UserKnownHostsFile=" + os.environ["HOME"] + "/.ssh/known_hosts") if x.startswith("UserKnownHostsFile=") else x for x in base] + ["-o", "HostKeyAlias=" + _alias]
    rec["alias"] = _alias
    with open(W + "/sshd/client.jsonl", "a") as f: f.write(json.dumps({"alias": _alias, "t": time.time()}) + "\n")
if mode == "refused":
    port = %(closed)r
if mode == "denied-publickey-password":  # the ssh client's own text when auth methods are exhausted
    sys.stderr.write(f"{rec['target']}: Permission denied (publickey,password).\r\n"); sys.exit(255)
if mode == "hang":  # G5: the SSH transport never answers; the caller's timeout must fire
    time.sleep(int(os.environ.get("VER_SSH_HANG", "45"))); sys.exit(255)
with open(W + "/sshd/client.jsonl", "a") as f: f.write(json.dumps({"mode": mode, "port_used": port, "t": time.time()}) + "\n")
os.execvp("ssh", [*base, *opts, "-p", port, "-l", %(user)r, "127.0.0.1", a[-1]])
'''

POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"


class World:
    def __init__(self, tag, mitm=True):
        # S142 (QL ruling, 21 Dec): the DEFAULT upstream is realistic -- a TLS-MITM answering 404 (a private/missing repo);
        # VER_MITM_STATUS=401 is the other realistic variant and VER_MITM_STATUS=502 the named "refusing" variant.
        _Proxy.status_code = int(os.environ.get("VER_MITM_STATUS", "404"))
        _Proxy.overrides = []
        mitm = True
        self.mitm = mitm
        self.upstream_status = _Proxy.status_code
        self.root = Path(tempfile.mkdtemp(prefix=f"ver-ssh-{tag}-", dir="/tmp"))
        (self.root / safe_rm.MARK).write_text(safe_rm.OWNER_ID + "\n")
        self.user = os.environ.get("USER") or subprocess.check_output(["id", "-un"], text=True).strip()
        self.sshd_dir = self.root / "sshd"; self.sshd_dir.mkdir()
        self._origin(); self._az(); self._sshd(); self._ca(); self._proxy()
        (self.root / "org-policy.yml").write_text(POLICY)
        self.policy = str(self.root / "org-policy.yml")

    def _git(self, *a, cwd=None):
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(self.root), "GIT_CONFIG_NOSYSTEM": "1",
               "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
               "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"}
        return subprocess.run([GIT, *a], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()

    def _origin(self):
        wt = self.root / "origin" / "wt"; wt.mkdir(parents=True)
        (wt / "apm.yml").write_text("name: tools\nversion: 1.0.0\ndescription: ssh transport fixture\nauthor: VER\n")
        sk = wt / "skills" / "ado-ssh-skill"; sk.mkdir(parents=True)
        (sk / "SKILL.md").write_text("---\nname: ado-ssh-skill\ndescription: ADO SSH skill\n---\nHello.\n")
        pr = wt / ".apm" / "prompts"; pr.mkdir(parents=True)
        (pr / "hello.prompt.md").write_text("---\ndescription: hello prompt\n---\nSay hello.\n")
        (wt / "prompts").mkdir(); (wt / "prompts" / "hello.prompt.md").write_text("---\ndescription: hello prompt\n---\nSay hello.\n")
        self._git("init", "-q", "-b", "main", cwd=wt); self._git("add", "-A", cwd=wt)
        self._git("commit", "-q", "-m", "seed", cwd=wt); self._git("tag", "v1.0.0", cwd=wt)
        self.commit = self._git("rev-parse", "HEAD", cwd=wt)
        self._git("clone", "-q", "--bare", str(wt), str(self.root / "origin" / "tools.git"))

    def _az(self):
        d = self.root / "az-shim"; d.mkdir()
        (d / "az").write_text("#!/bin/sh\necho \"ERROR: Please run 'az login' to setup account.\" >&2\nexit 1\n")
        (d / "az").chmod(0o755); self.az_dir = str(d)

    def _sshd(self):
        s = self.sshd_dir
        for k in ("host_key", "good_key", "bad_key"):
            subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(s / k)], check=True)
        (s / "authorized_keys").write_text((s / "good_key.pub").read_text())
        self.port = free_port()
        self.closed_port = free_port()  # nothing listens here: "Connection refused"
        (s / "srv.py").write_text(SRV % {"w": str(self.root), "git": GIT}); (s / "srv.py").chmod(0o755)
        (s / "cli.py").write_text(CLI % {"w": str(self.root), "port": str(self.port), "user": self.user, "closed": str(self.closed_port)})
        (s / "kh_unknown").write_text("")
        (s / "kh_changed").write_text(f"[127.0.0.1]:{self.port} " + " ".join((s / "bad_key.pub").read_text().split()[:2]) + "\n"); (s / "cli.py").chmod(0o755)
        (s / "sshd_config").write_text(
            f"Port {self.port}\nListenAddress 127.0.0.1\nHostKey {s}/host_key\nPidFile {s}/sshd.pid\n"
            f"AuthorizedKeysFile {s}/authorized_keys\nStrictModes no\nUsePAM no\nPasswordAuthentication no\n"
            f"KbdInteractiveAuthentication no\nPubkeyAuthentication yes\nForceCommand {s}/srv.py\n"
            f"AcceptEnv GIT_PROTOCOL\nLogLevel VERBOSE\nAllowUsers {self.user}\n")
        self.sshd = subprocess.Popen([SSHD, "-D", "-f", str(s / "sshd_config"), "-E", str(s / "sshd.log")])
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close(); break
            except OSError: time.sleep(0.1)
        else:
            raise RuntimeError("sshd did not start: " + (s / "sshd.log").read_text()[-500:])

    MITM_HOSTS = ("api.github.com", "github.com", "raw.githubusercontent.com", "codeload.github.com",
                  "objects.githubusercontent.com", "dev.azure.com", "acmeorg.visualstudio.com", "gitlab.com")

    def _ca(self):
        _Proxy.ctx = None
        if not self.mitm:
            return
        import ssl
        d = self.root / "ca"; d.mkdir()
        run = lambda *a: subprocess.run(["openssl", *a], check=True, capture_output=True, cwd=d)
        run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
            "-subj", "/CN=VER test CA", "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")
        san = ",".join(f"DNS:{h}" for h in self.MITM_HOSTS)
        (d / "leaf.ext").write_text(f"subjectAltName={san}\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n")
        run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "leaf.key", "-out", "leaf.csr", "-subj", "/CN=ver-mitm")
        run("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "leaf.pem",
            "-days", "2", "-extfile", "leaf.ext")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(d / "leaf.pem", d / "leaf.key")
        _Proxy.ctx = ctx; self.ca_pem = str(d / "ca.pem")

    def _proxy(self):
        _Proxy.rec = []
        self.proxy = _TS(("127.0.0.1", 0), _Proxy)
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.pport = self.proxy.server_address[1]

    def close(self):
        self.proxy.shutdown(); self.proxy.server_close()
        self.sshd.terminate(); self.sshd.wait(10)

    def project(self, name, deps=None):
        p = self.root / "work" / name; (p / ".github").mkdir(parents=True)
        y = f"name: {name}\nversion: 1.0.0\ntargets:\n  - copilot\n"
        if deps:
            y += "dependencies:\n  apm:\n" + "".join(f"    - {d}\n" for d in deps)
        (p / "apm.yml").write_text(y)
        return p

    def env(self, cell, extra=None):
        c = self.root / "cells" / cell
        for d in ("home", "tmp", "cache"):
            (c / d).mkdir(parents=True, exist_ok=True)
        purl = f"http://127.0.0.1:{self.pport}"
        e = {"PATH": f"{self.az_dir}:/usr/local/bin:/usr/bin:/bin", "HOME": str(c / "home"), "LANG": "C.UTF-8",
             "USER": self.user, "TMPDIR": str(c / "tmp"), "APM_CACHE_DIR": str(c / "cache"),
             "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_VARIANT": "ssh",
             "GIT_SSH_COMMAND": f"/usr/bin/python3 {self.sshd_dir}/cli.py", "GIT_ALLOW_PROTOCOL": "file:https:ssh",
             "HTTPS_PROXY": purl, "https_proxy": purl, "HTTP_PROXY": purl, "http_proxy": purl, "ALL_PROXY": purl,
             "APM_TEST_LOOPBACK_PORTS": str(self.pport), "APM_PROGRESS": "never", "APM_DISABLE_UPDATE_CHECK": "1",
             "GIT_TRACE": str(c / "git_trace.log")}
        if self.mitm:
            for k in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO"):
                e[k] = self.ca_pem
        e.update(extra or {})
        return e

    def run(self, binary, argv, cwd, env, cell, key="good", timeout=300):
        """Run apm under strace; return a record of the command and every request it made."""
        for f in ("client.jsonl", "server.jsonl"):
            (self.sshd_dir / f).unlink(missing_ok=True)
        _Proxy.rec.clear(); _Proxy.rec_t.clear(); _Proxy.req_headers.clear()
        st = self.root / "cells" / cell / "strace.log"
        st.parent.mkdir(parents=True, exist_ok=True)
        sl0 = (self.sshd_dir / "sshd.log").stat().st_size if (self.sshd_dir / "sshd.log").exists() else 0
        env = {**env, "VER_SSH_KEY": key}
        Path(env["GIT_TRACE"]).unlink(missing_ok=True)
        t0 = time.time()
        p = subprocess.run(["strace", "-f", "-qq", "-e", "trace=connect", "-o", str(st), binary, *argv],
                           cwd=cwd, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout)
        rd = lambda f: [json.loads(x) for x in (self.sshd_dir / f).read_text().splitlines() if x.strip()] \
            if (self.sshd_dir / f).exists() else []
        sshd_log = (self.sshd_dir / "sshd.log").read_text()[sl0:] if (self.sshd_dir / "sshd.log").exists() else ""
        conns = []
        for ln in st.read_text().splitlines() if st.exists() else []:
            mp = re.search(r"sin6?_port=htons\((\d+)\)", ln)
            mi = re.search(r'inet_addr\("([^"]+)"\)|inet_pton\(AF_INET6?, "([^"]+)"', ln)
            if mp and "AF_INET" in ln:
                port, ip = int(mp.group(1)), (mi.group(1) or mi.group(2)) if mi else "?"
                lab = ("proxy" if port == self.pport else "sshd" if port == self.port else "dns" if port == 53 else "DIRECT")
                conns.append(f"{lab}:{ip}:{port}")
        trace = Path(env["GIT_TRACE"]).read_text() if Path(env["GIT_TRACE"]).exists() else ""
        rem_https = sorted(set(m for ln in trace.splitlines() if "trace: exec: git-remote-http" in ln for m in re.findall(r"(https?://\S+)", ln)))
        return {"cell": cell, "argv": ["apm", *argv], "rc": p.returncode, "stdout": p.stdout, "stderr": p.stderr,
                "secs": round(time.time() - t0, 1),
                "ssh_client": [{k: r.get(k) for k in ("target", "cmd", "port", "key", "kind", "t")} for r in rd("client.jsonl")],
                "ssh_server_t": [(r["t"], r["cmd"]) for r in rd("server.jsonl")],
                "ssh_server": [r["cmd"] for r in rd("server.jsonl")],
                "sshd_auth": re.findall(r"(Accepted publickey[^\n]*|Connection closed by authenticating[^\n]*|Failed publickey[^\n]*)", sshd_log),
                "https": list(_Proxy.rec), "https_t": list(_Proxy.rec_t), "req_headers": list(_Proxy.req_headers), "connects": conns, "git_remote_https": rem_https}

    def norm(self, s, binary):
        s = s.replace(str(self.root), "<W>").replace(binary, "<apm>")
        s = re.sub(r"\b\d+(\.\d+)?s\b", "<T>s", s)
        s = re.sub(r"\b\d+(\.\d+)? ?ms\b", "<T>ms", s)
        return s
