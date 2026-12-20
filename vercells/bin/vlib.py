"""Shared harness: hermetic worlds, proxy, fake GitHub, apm runner."""
import contextlib, json, os, shutil, subprocess, sys, tempfile, time
import sys as _s, os as _o
_s.path.insert(0, _o.path.dirname(_o.path.abspath(__file__)))
import saferm
from pathlib import Path

BIN = Path(__file__).resolve().parent
CA = Path("/opt/vercells/art/ca")
PY = sys.executable


class World:
    def __init__(self, tag="w"):
        self.root = Path(saferm.new(f"vercell-{tag}-"))
        self.home = self.root / "home"; self.home.mkdir()
        self.project = self.root / "proj"; self.project.mkdir()
        self.svc = self.root / "svc"; self.svc.mkdir()
        self.procs = []
        self.proxy_port = None
        self.fake_ports = {}
        self.extra_env = {}

    # ---- env -------------------------------------------------------------
    def env(self, proxy=True):
        e = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.home),
            "APM_HOME": str(self.root / "apmhome"),
            "APM_CACHE_DIR": str(self.root / "apmcache"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "never",
            "LANG": "C.UTF-8",
            "TERM": "dumb",
            "NO_COLOR": "1",
            "COLUMNS": "400",
            "SSL_CERT_FILE": str(CA / "bundle.pem"),
            "REQUESTS_CA_BUNDLE": str(CA / "bundle.pem"),
            "GIT_SSL_CAINFO": str(CA / "bundle.pem"),
        }
        if proxy and self.proxy_port is not None:
            url = f"http://127.0.0.1:{self.proxy_port}"
            e.update(HTTPS_PROXY=url, https_proxy=url, HTTP_PROXY=url, http_proxy=url,
                     NO_PROXY="", no_proxy="")
        e.update(self.extra_env)
        return e

    # ---- services --------------------------------------------------------
    def start_fake(self, servers):
        cfg = self.svc / "fake.json"; cfg.write_text(json.dumps({"servers": servers}))
        pf = self.svc / "fake.ports"
        pf.unlink(missing_ok=True)
        self.procs.append(subprocess.Popen([PY, str(BIN / "fakegh.py"), str(cfg), str(self.svc / "fake.log"), str(pf)],
                                           stdout=subprocess.DEVNULL, stderr=open(self.svc / "fake.err", "w")))
        _wait_file(pf)
        self.fake_ports = json.loads(pf.read_text())
        return self.fake_ports

    def start_proxy(self, default="refuse", rules=None):
        cfg = self.svc / "proxy.json"; cfg.write_text(json.dumps({"default": default, "rules": rules or {}}))
        pf = self.svc / "proxy.port"
        pf.unlink(missing_ok=True)
        self.procs.append(subprocess.Popen([PY, str(BIN / "proxy.py"), str(cfg), str(self.svc / "proxy.log"), str(pf)],
                                           stdout=subprocess.DEVNULL, stderr=open(self.svc / "proxy.err", "w")))
        _wait_file(pf)
        self.proxy_port = int(pf.read_text())

    def closed_port_proxy(self):
        import socket
        s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
        self.proxy_port = p

    def set_proxy_rules(self, default, rules=None):
        (self.svc / "proxy.json").write_text(json.dumps({"default": default, "rules": rules or {}}))
        # proxy reads config once: restart it
        self.procs[-1].terminate(); self.procs[-1].wait()
        self.procs.pop()
        self.start_proxy(default, rules)

    def connects(self):
        p = self.svc / "proxy.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def fake_requests(self):
        p = self.svc / "fake.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def mark(self):
        return len(self.connects()), len(self.fake_requests())

    def since(self, mark):
        return self.connects()[mark[0]:], self.fake_requests()[mark[1]:]

    # ---- apm -------------------------------------------------------------
    def apm(self, binary, args, timeout=180, cwd=None, proxy=True):
        t0 = time.monotonic()
        try:
            p = subprocess.run([binary, *args], cwd=cwd or self.project, env=self.env(proxy),
                               capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
            rc, out = p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired as ex:
            rc, out = "TIMEOUT", (ex.stdout or b"").decode() if isinstance(ex.stdout, bytes) else (ex.stdout or "")
        return rc, out, time.monotonic() - t0

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.project, env=self.env(proxy=False), check=True,
                       capture_output=True)

    def git_init(self, remote):
        self.git("init", "-q", "-b", "main")
        self.git("remote", "add", "origin", remote)

    def prewarm_update_check(self, binary):
        """One real update-check contact, then the daily stamp suppresses it."""
        m = self.mark()
        self.apm(binary, ["config"], timeout=60)
        stamp = self.home / ".cache" / "apm" / "last_version_check"
        stamp.parent.mkdir(parents=True, exist_ok=True)
        if not stamp.exists():
            stamp.touch()
        return self.since(m)[0]

    def close(self):
        for p in self.procs:
            with contextlib.suppress(Exception):
                p.terminate(); p.wait(5)
        if os.environ.get("VER_KEEP") != "1":
            saferm.rm(self.root)


def _wait_file(p, timeout=10):
    t = time.time()
    while time.time() - t < timeout:
        if p.exists() and p.read_text().strip():
            return
        time.sleep(0.05)
    raise RuntimeError(f"service did not start: {p}")


@contextlib.contextmanager
def world(tag="w"):
    w = World(tag)
    try:
        yield w
    finally:
        w.close()


def count(connects, target=None, prefix=None):
    return sum(1 for c in connects if (target is None or c["target"] == target)
               and (prefix is None or c["target"].startswith(prefix)))


def summarize(connects):
    d = {}
    for c in connects:
        d[c["target"]] = d.get(c["target"], 0) + 1
    return d
