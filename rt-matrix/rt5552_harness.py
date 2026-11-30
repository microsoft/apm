"""Red-team harness for #5552 (throttle -> resolved_commit). Hermetic: no real network.

Real CLI (python -m apm_cli.cli) in an IsolatedApmEnvironment. HTTP is faulted at
requests.Session.send (sitecustomize), backed by the fixture git repos. Git remotes for
github.com are rewritten by the repo's credential shim to a loopback dumb-HTTP server.
Unmapped github.com remotes fail closed: GIT_ALLOW_PROTOCOL excludes https and a dead
proxy is set. Token markers are fake strings; any appearance in a request is a finding.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))

import tests.utils.git_credential_shim as _gcs  # noqa: E402
from tests.utils.git_credential_shim import GitCredentialShimFactory  # noqa: E402

# Let the shim rewrite remotes of every host listed in APM_RT_GIT_HOSTS (default github.com only).
_gcs._GIT_SHIM = _gcs._GIT_SHIM.replace(
    'if parsed.hostname != "github.com":',
    'if (parsed.hostname or "").lower() not in json.loads(os.environ.get("APM_RT_GIT_HOSTS", \'["github.com"]\')):',
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402
from tests.utils.local_git_http_server import LocalGitHttpServerFactory  # noqa: E402
from tests.utils.local_git_repository import LocalGitRepositoryFactory  # noqa: E402

ENV_TOKEN = "rtENVTOKEN0000000000000000000000000000001"
GH_TOKEN = "rtGHTOKEN00000000000000000000000000000002"
FILL_TOKEN = "rtFILLTOKEN000000000000000000000000000003"
SERVER_PASSWORD = GH_TOKEN  # server accepts the gh credential for private repos

FAULT = r'''
import json as _rtjson, os as _rtos, subprocess as _rtsp, base64 as _rtb64
from urllib.parse import urlparse as _rtparse, parse_qs as _rtqs

def _rt_git(bare, *args):
    r = _rtsp.run([_rtos.environ["APM_TEST_REAL_GIT"], "--git-dir", bare, *args],
                  capture_output=True)
    return r.returncode, r.stdout

def _rt_send(self, request, **kwargs):
    import requests
    cfg = _rtjson.loads(_rtos.environ["APM_RT_CFG"])
    p = _rtparse(request.url)
    host = p.hostname
    auth = request.headers.get("Authorization")
    resp = requests.Response(); resp.request = request; resp.url = request.url
    resp.status_code = 404; resp._content = b'{"message":"Not Found"}'
    segs = [s for s in p.path.split("/") if s]
    mode = "n/a"
    if host in cfg.get("api_v3_hosts", []) and segs[:2] == ["api", "v3"]:
        segs = segs[2:]
    if host in cfg.get("gitlab_hosts", []) and segs[:3] == ["api", "v4", "projects"] and len(segs) >= 6:
        from urllib.parse import unquote as _rtunq
        key = _rtunq(segs[3]); bare = cfg["bare"].get(key)
        gmode = cfg.get("gitlab_mode", "ok"); mode = "gitlab-" + gmode
        if bare and segs[4:6] == ["repository", "commits"] and len(segs) >= 7:
            if gmode == "500":
                resp.status_code = 500; resp._content = b'{"message":"500 Internal Server Error"}'
            elif gmode == "429":
                resp.status_code = 429; resp.headers["Retry-After"] = "1"; resp._content = b'{"message":"429 Too Many Requests"}'
            else:
                rc, out = _rt_git(bare, "rev-parse", _rtunq(segs[6]) + "^{commit}")
                if rc == 0:
                    resp.status_code = 200; resp._content = _rtjson.dumps({"id": out.decode().strip()}).encode()
        elif bare and segs[4:6] == ["repository", "files"] and len(segs) >= 8 and segs[-1] == "raw":
            ref = _rtqs(p.query).get("ref", ["HEAD"])[0]
            rc, out = _rt_git(bare, "show", ref + ":" + _rtunq(segs[6]))
            if rc == 0:
                resp.status_code = 200; resp._content = out
        segs = []
    if host == "raw.githubusercontent.com" and len(segs) >= 4:
        key = segs[0] + "/" + segs[1]; ref = segs[2]; path = "/".join(segs[3:])
        bare = cfg["bare"].get(key)
        rmode = cfg.get("raw_mode", "ok")
        mode = "raw-" + rmode
        if bare and rmode == "ok":
            rc, out = _rt_git(bare, "show", ref + ":" + path)
            if rc == 0:
                resp.status_code = 200; resp._content = out
    elif (host == "api.github.com" or host in cfg.get("api_v3_hosts", [])) and len(segs) >= 3 and segs[0] == "repos":
        key = segs[1] + "/" + segs[2]
        bare = cfg["bare"].get(key)
        mode = cfg["modes"].get(key, cfg.get("default_mode", "ok"))
        kind = segs[3] if len(segs) > 3 else ""
        if cfg.get("port_modes", {}).get(str(p.port)):
            mode = cfg["port_modes"][str(p.port)]
        if cfg.get("path_modes", {}).get(kind):
            mode = cfg["path_modes"][kind]
        if auth and cfg.get("auth_ok", True):
            mode = "ok"
        if mode == "ok" and bare:
            rest = segs[3:]
            if rest[:1] == ["commits"] and len(rest) >= 2:
                rc, out = _rt_git(bare, "rev-parse", "/".join(rest[1:]) + "^{commit}")
                if rc == 0:
                    resp.status_code = 200; resp._content = out.strip()
            elif rest[:1] == ["contents"]:
                ref = _rtqs(p.query).get("ref", ["HEAD"])[0]
                rc, out = _rt_git(bare, "show", ref + ":" + "/".join(rest[1:]))
                if rc == 0:
                    resp.status_code = 200
                    if "raw" in (request.headers.get("Accept") or ""):
                        resp._content = out
                    else:
                        resp._content = _rtjson.dumps({"type": "file", "encoding": "base64",
                            "content": _rtb64.b64encode(out).decode()}).encode()
            elif not rest:
                resp.status_code = 200
                resp._content = _rtjson.dumps({"default_branch": "main", "private": False,
                    "full_name": key}).encode()
        elif mode == "403rem0":
            resp.status_code = 403
            resp.headers["X-RateLimit-Remaining"] = "0"
            resp.headers["X-RateLimit-Reset"] = "4102444800"
            resp._content = b'{"message":"API rate limit exceeded for 127.0.0.1."}'
        elif mode == "429long":
            resp.status_code = 429; resp.headers["Retry-After"] = "3600"
            resp._content = b'{"message":"Too Many Requests"}'
        elif mode == "429":
            resp.status_code = 429; resp.headers["Retry-After"] = "1"
            resp._content = b'{"message":"Too Many Requests"}'
        elif mode == "403sec":
            resp.status_code = 403
            resp._content = b'{"message":"You have exceeded a secondary rate limit. Please wait a few minutes before you try again."}'
        elif mode in ("403api", "403abuse"):
            resp.status_code = 403
            resp._content = (b'{"message":"API rate limit exceeded for 203.0.113.9."}' if mode == "403api"
                else b'{"message":"You have triggered an abuse detection mechanism. Please wait a few minutes before you try again."}')
        elif mode == "403retry":
            resp.status_code = 403; resp.headers["Retry-After"] = "1"
            resp._content = b'{"message":"forbidden"}'
        elif mode == "404":
            resp.status_code = 404
        elif mode in ("403integration", "403saml"):
            resp.status_code = 403
            resp._content = (b'{"message":"Resource not accessible by integration"}' if mode == "403integration"
                else b'{"message":"Resource protected by organization SAML enforcement. You must grant your Personal Access token access to this organization."}')
        elif mode == "500":
            resp.status_code = 500; resp._content = b'{"message":"Server Error"}'
        elif mode == "garbage200":
            resp.status_code = 200; resp._content = b"<html>maintenance</html>"
        elif mode == "short200":
            resp.status_code = 200; resp._content = b"c19141011d69"
    with open(_rtos.environ["APM_RT_HTTP_LOG"], "a", encoding="utf-8") as fh:
        fh.write(_rtjson.dumps({"host": host, "port": p.port, "path": p.path,
            "status": mode if mode in ("reset", "unreachable", "timeout") else resp.status_code,
            "mode": mode, "auth": auth}) + "\n")
    if mode == "reset":
        raise requests.exceptions.ConnectionError("('Connection aborted.', ConnectionResetError(54, 'Connection reset by peer'))")
    if mode == "timeout":
        raise requests.exceptions.ReadTimeout("HTTPSConnectionPool(host='api.github.com', port=443): Read timed out. (read timeout=10)")
    if mode == "unreachable":
        raise requests.exceptions.ConnectionError("HTTPSConnectionPool(host='api.github.com', port=443): Max retries exceeded (Caused by NewConnectionError('Failed to establish a new connection: [Errno 61] Connection refused'))")
    return resp

if _rtos.environ.get("APM_RT_CFG"):
    import requests as _rtrequests
    _rtrequests.sessions.Session.send = _rt_send
'''


@dataclass
class Repo:
    name: str  # owner/repo
    files: dict[str, bytes]
    tag: str | None = "v1.0.0"
    private: bool = False
    mapped: bool = True  # False -> git remote unreachable (fails closed)
    default_branch: str = "main"


@dataclass
class Result:
    rc: int
    out: str
    http: list[dict]
    shim: list[dict]
    server: list
    lock_text: str | None
    lock: dict | None
    shas: dict[str, dict[str, str]]
    root: Path
    runs: list = field(default_factory=list)

    def rows(self) -> list[dict]:
        return list((self.lock or {}).get("dependencies") or [])

    def remote_null_rows(self) -> list[dict]:
        """Rows of remote deps without resolved_commit (local-path deps carry none by nature)."""
        return [r for r in self.rows() if r.get("repo_url") and not r.get("resolved_commit")
                and r.get("source") != "local" and not r.get("local_path")
                and not str(r.get("repo_url")).startswith("_local")]

    def api_auth(self) -> list[dict]:
        return [e for e in self.http if e["auth"]]

    def cred_events(self) -> list[dict]:
        return [e for e in self.shim if e["event"] in ("gh", "credential-fill")]

    def git_auth(self) -> list[dict]:
        return [e for e in self.shim if e["event"] == "git" and (e.get("auth_config_present") or any(r.get("authenticated_url") for r in e.get("remotes", [])))]

    def leaked(self) -> list[str]:
        blob = self.out
        return [t for t in (ENV_TOKEN, GH_TOKEN, FILL_TOKEN) if t in blob]


class Scenario:
    def __init__(self, root: Path, repos: list[Repo]):
        self.root = root
        self.git = shutil.which("git")
        self.iso = IsolatedApmEnvironment.create(root / "s", base_env=dict(os.environ))
        base_env = self.iso.subprocess_env()
        self.base_env = base_env
        fac = LocalGitRepositoryFactory(self.iso.repository_root, env=base_env)
        self.fac = fac
        self.repos = repos
        self.objs = {}
        self.shas: dict[str, dict[str, str]] = {}
        for r in repos:
            src = self.iso.package_root / r.name.replace("/", "__")
            for path, data in r.files.items():
                t = src / path
                t.parent.mkdir(parents=True, exist_ok=True)
                t.write_bytes(data)
            obj = fac.create(r.name.replace("/", "__"), source_tree=src)
            c = fac.commit(obj, message="v1")
            shas = {"v1": c.sha}
            if r.tag:
                fac.tag(obj, r.tag, c)
            self.objs[r.name] = obj
            self.shas[r.name] = shas
        guard = self.iso.root / "network_guard/sitecustomize.py"
        guard.write_text(guard.read_text(encoding="utf-8") + FAULT, encoding="utf-8")
        self.http_log = self.iso.root / "http.jsonl"
        self.consumer = self.iso.work_root / "consumer"
        self.consumer.mkdir()

    def gitconfig(self, text: str) -> None:
        """Append to the isolated global git config (GIT_CONFIG_GLOBAL)."""
        with open(self.iso.root / "gitconfig", "a", encoding="utf-8") as fh:
            fh.write(text)

    def advance(self, name: str, files: dict[str, bytes]) -> str:
        obj = self.objs[name]
        for path, data in files.items():
            t = obj.worktree / path
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_bytes(data)
        c = self.fac.commit(obj, message="v2")
        self.shas[name]["v2"] = c.sha
        return c.sha

    def manifest(self, deps: list, extra: str = "") -> None:
        lines = ["name: consumer", "version: 1.0.0", "target: copilot", "dependencies:", "  apm:"]
        for d in deps:
            if isinstance(d, str):
                lines.append(f"    - {d}")
            else:
                lines.append("    - " + json.dumps(d))
        (self.consumer / "apm.yml").write_text("\n".join(lines) + "\n" + extra, encoding="utf-8")

    def run(self, args: list[str], *, modes: dict | None = None, default_mode: str = "ok",
            tokens: bool = False, env_extra: dict | None = None, auth_ok: bool = True,
            raw_mode: str = "ok", timeout: int = 240, path_modes: dict | None = None,
            api_v3_hosts: tuple = (), insteadof_to_server: tuple = (),
            git_hosts: tuple = ("github.com",), gitlab_hosts: tuple = (), gitlab_mode: str = "ok",
            port_modes: dict | None = None) -> Result:
        mapped = {r.name: r for r in self.repos if r.mapped}
        private = tuple(self.objs[r.name] for r in self.repos if r.private)
        fac = LocalGitHttpServerFactory(self.iso.repository_root, real_git=Path(self.git), env=self.base_env)
        if self.http_log.exists():
            self.http_log.unlink()
        shim_root = self.iso.root / f"shim{len(list(self.iso.root.glob('shim*')))}"
        with fac.start(tuple(self.objs.values()), private_repositories=private, password=SERVER_PASSWORD) as server:
            shim = GitCredentialShimFactory(shim_root).create(
                base_env=self.base_env,
                real_git=Path(self.git),
                remote_map={n: server.remote_url(self.objs[n]) for n in mapped},
                credential=FILL_TOKEN if tokens else "",
                gh_credential=GH_TOKEN if tokens else None,
            )
            for prefix, repo_name in insteadof_to_server:
                # Another origin (the loopback server) replaces the dependency's URL inside git itself.
                self.gitconfig(f'[url "{server.remote_url(self.objs[repo_name])}"]\n\tinsteadOf = {prefix}\n')
            cfg = {
                "bare": {n: str(o.origin) for n, o in self.objs.items()},
                "modes": modes or {},
                "default_mode": default_mode,
                "auth_ok": auth_ok,
                "raw_mode": raw_mode,
                "path_modes": path_modes or {},
                "api_v3_hosts": list(api_v3_hosts),
                "gitlab_hosts": list(gitlab_hosts), "gitlab_mode": gitlab_mode,
                "port_modes": port_modes or {},
            }
            env = {
                **shim.environment,
                "APM_RT_CFG": json.dumps(cfg),
                "APM_RT_HTTP_LOG": str(self.http_log),
                "APM_TEST_LOOPBACK_PORTS": str(urlparse(server.proxy_url).port),
                "GIT_ALLOW_PROTOCOL": "file:http",
                "HTTPS_PROXY": "http://127.0.0.1:9",
                "https_proxy": "http://127.0.0.1:9",
                "NO_PROXY": "127.0.0.1,localhost",
                "no_proxy": "127.0.0.1,localhost",
                "APM_E2E_TESTS": "1",
                "NO_COLOR": "1",
                "COLUMNS": "200",
            }
            for ci_var in ("CI", "GITHUB_ACTIONS", "TF_BUILD", "BUILDKITE", "GITLAB_CI"):
                env.pop(ci_var, None)  # a CI runner would switch install to implicit --frozen
            env["APM_RT_GIT_HOSTS"] = json.dumps(list(git_hosts))
            if tokens:
                env["GITHUB_APM_PAT"] = ENV_TOKEN
            env.update(env_extra or {})
            cp = subprocess.run(
                [sys.executable, "-m", "apm_cli.cli", *args],
                cwd=self.consumer, env=env, capture_output=True, text=True, timeout=timeout,
            )
            observations = list(server.observations)
        http = []
        if self.http_log.exists():
            http = [json.loads(x) for x in self.http_log.read_text().splitlines() if x]
        lock_path = self.consumer / "apm.lock.yaml"
        lock_text = lock_path.read_text() if lock_path.exists() else None
        lock = None
        if lock_text:
            import yaml

            lock = yaml.safe_load(lock_text)
        return Result(cp.returncode, cp.stdout + cp.stderr, http, list(shim.events()), observations,
                      lock_text, lock, self.shas, self.root)
