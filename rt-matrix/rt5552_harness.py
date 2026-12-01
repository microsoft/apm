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

_gcs._GIT_SHIM = _gcs._GIT_SHIM.replace(
    "        handle.write(json.dumps(event, sort_keys=True) + \"\\n\")",
    "        import time as _t; event[\"ts\"] = _t.time(); handle.write(json.dumps(event, sort_keys=True) + \"\\n\")",
)
_gcs._GH_SHIM = _gcs._GH_SHIM.replace(
    "\"command\": sys.argv[1:],", "\"command\": sys.argv[1:], \"ts\": __import__(\"time\").time(),")

# Record the git subcommand behind global options (-C dir, -c k=v) so network commands are identifiable.
_gcs._GIT_SHIM = _gcs._GIT_SHIM.replace(
    '"command": args[0] if args else "",',
    '"command": args[0] if args else "", "argv_urls": [a for a in args if "://" in a or a.startswith("git@")], "subcommand": next((a for i, a in enumerate(args) if not a.startswith("-") '
    'and (i == 0 or args[i - 1] not in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"))), ""),',
)
assert '"subcommand"' in _gcs._GIT_SHIM
# Record which URL scope each active extraheader is bound to, so a header is attributed to its real host.
_gcs._GIT_SHIM = _gcs._GIT_SHIM.replace(
    '"auth_config_present": any(',
    '"auth_scopes": [k for k, v in entries if "extraheader" in k.lower() and _is_active_credential_header(v)], '
    '"auth_config_present": any(',
)
assert '"auth_scopes"' in _gcs._GIT_SHIM
# Record the prompt-suppression env each git child sees (#5643 R160b: askpass + SSH_ASKPASS_REQUIRE=never).
_gcs._GIT_SHIM = _gcs._GIT_SHIM.replace(
    '"auth_config_present": any(',
    '"prompt_env": {k: os.environ.get(k) for k in ("GIT_ASKPASS", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", '
    '"GIT_TERMINAL_PROMPT", "GCM_INTERACTIVE", "GIT_NO_LAZY_FETCH", "GIT_ALLOW_PROTOCOL")}, "auth_config_present": any(',
)
assert '"prompt_env"' in _gcs._GIT_SHIM
# Whether a git child runs inside the persistent cache (lazy-fetch capable in a partial bare): argv or cwd.
_gcs._GIT_SHIM = _gcs._GIT_SHIM.replace(
    '"auth_config_present": any(',
    '"in_cache": any(("db_v1" in a or "checkouts_v1" in a) for a in args) or ("db_v1" in os.getcwd() or '
    '"checkouts_v1" in os.getcwd()), "auth_config_present": any(',
)
assert '"in_cache"' in _gcs._GIT_SHIM
_NET_GIT = ("ls-remote", "clone", "fetch", "pull", "push", "submodule")


def _git_net(e) -> bool:
    return e["event"] == "git" and (e.get("subcommand") or e.get("command")) in _NET_GIT


# Let the shim rewrite remotes of every host listed in APM_RT_GIT_HOSTS (default github.com only).
_gcs._GIT_SHIM = _gcs._GIT_SHIM.replace(
    'if parsed.hostname != "github.com":',
    'if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in json.loads(os.environ.get("APM_RT_GIT_HOSTS", \'["github.com"]\')):',
)
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402
from tests.utils.local_git_http_server import LocalGitHttpServerFactory  # noqa: E402
from tests.utils.local_git_repository import LocalGitRepositoryFactory  # noqa: E402

ENV_TOKEN = "rtENVTOKEN0000000000000000000000000000001"
GH_TOKEN = "rtGHTOKEN00000000000000000000000000000002"
FILL_TOKEN = "rtFILLTOKEN000000000000000000000000000003"
SERVER_PASSWORD = GH_TOKEN  # server accepts the gh credential for private repos

SPY = r'''
# ---- RT credential-resolution spy (#5679): logs every resolver/token-manager source call when APM_RT_SPY_LOG is set
import os as _spos, json as _spjson
if _spos.environ.get("APM_RT_SPY_LOG"):
    try:
        import apm_cli.core.token_manager as _sptm
        import apm_cli.core.auth as _spau

        def _splog(fn, **kw):
            with open(_spos.environ["APM_RT_SPY_LOG"], "a") as _fh:
                _fh.write(_spjson.dumps({"fn": fn, **{k: (str(v) if v is not None else None) for k, v in kw.items()}}) + "\n")

        def _spwrap(cls, name, argnames):
            import inspect as _spi
            raw = _spi.getattr_static(cls, name, None)
            if raw is None:
                return
            static = isinstance(raw, staticmethod)
            orig = raw.__func__ if static else getattr(cls, name)
            if static:
                # A staticmethod: no self; wrap and re-bind as a staticmethod (an instance wrapper breaks the call).
                def ws(*a, **k):
                    info = {n: (a[i] if i < len(a) else k.get(n)) for i, n in enumerate(argnames)}
                    try:
                        return orig(*a, **k)
                    finally:
                        _splog(cls.__name__ + "." + name, **info)
                setattr(cls, name, staticmethod(ws))
                return
            def w(self, *a, **k):
                info = {n: (a[i] if i < len(a) else k.get(n)) for i, n in enumerate(argnames)}
                import sys as _sps
                f, callers = _sps._getframe(1), []
                while f is not None and len(callers) < int(_spos.environ.get("APM_RT_SPY_DEPTH", "4")):
                    if "apm_cli" in f.f_code.co_filename:
                        callers.append(f.f_code.co_filename.split("apm_cli/")[-1] + ":" + f.f_code.co_name)
                    f = f.f_back
                info["callers"] = " < ".join(callers)
                cache = getattr(self, "_cache", None)
                before = len(cache) if isinstance(cache, dict) else None
                try:
                    return orig(self, *a, **k)
                finally:
                    if before is not None:
                        info["miss"] = len(cache) > before  # a real resolution filled the cache
                    _splog(cls.__name__ + "." + name, **info)
            setattr(cls, name, w)

        _spwrap(_spau.AuthResolver, "resolve", ["host", "org", "port", "host_type", "path", "remote_url"])
        _spwrap(_spau.AuthResolver, "resolve_for_remote", ["host", "remote_url", "org", "port", "host_type"])
        _spwrap(_sptm.GitHubTokenManager, "get_token_for_purpose", ["purpose"])
        _spwrap(_sptm.GitHubTokenManager, "resolve_credential_from_git", ["host"])
        _spwrap(_sptm.GitHubTokenManager, "resolve_git_helper_credential", ["host"])
        _spwrap(_sptm.GitHubTokenManager, "resolve_credential_from_gh_cli", ["host"])
        _spwrap(_sptm.GitHubTokenManager, "get_token_with_credential_fallback", ["purpose", "host"])
    except Exception as _spe:  # the spy never breaks the product
        with open(_spos.environ["APM_RT_SPY_LOG"], "a") as _fh:
            _fh.write(_spjson.dumps({"fn": "SPY_INSTALL_FAILED", "err": repr(_spe)}) + "\n")
'''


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
    # Regent 18:00 auth-bearing set: Authorization (Bearer/Basic/token), PRIVATE-TOKEN, JOB-TOKEN, Deploy-Token,
    # and userinfo embedded in the URL.
    _rtkinds = [h for h in ("Authorization", "PRIVATE-TOKEN", "JOB-TOKEN", "Deploy-Token") if request.headers.get(h)]
    if p.username or p.password:
        _rtkinds.append("url-userinfo")
    auth = ";".join(f"{h}" for h in _rtkinds) or None
    resp = requests.Response(); resp.request = request; resp.url = request.url
    resp.status_code = 404; resp._content = b'{"message":"Not Found"}'
    segs = [s for s in p.path.split("/") if s]
    mode = "n/a"
    pl = cfg.get("probe_listing")
    if pl and p.path.endswith("/info/refs"):
        # The in-process anonymous listing probe (#5643 ListingProbe): answered with the configured status.
        import io as _rtio
        body = b""
        if int(pl["status"]) == 200:
            # A real smart-HTTP v0 advertisement of the repository (refs included), as GitHub serves it.
            _segs = [x for x in p.path.split("/") if x]
            _key = "/".join(_segs[:2]).removesuffix(".git") if len(_segs) >= 2 else ""
            _bare = cfg["bare"].get(_key)
            if _bare:
                _r = _rtsp.run([_rtos.environ["APM_TEST_REAL_GIT"], "upload-pack", "--stateless-rpc",
                                "--advertise-refs", _bare], capture_output=True)
                body = b"001e# service=git-upload-pack\n0000" + _r.stdout
            else:
                body = b"001e# service=git-upload-pack\n0000"

        class _RtRaw(_rtio.BytesIO):
            def read1(self, n=-1, decode_content=False):  # urllib3-style signature
                return _rtio.BytesIO.read1(self, n)

            def read(self, n=-1, decode_content=False, **_k):
                return _rtio.BytesIO.read(self, n)

            def stream(self, n=65536, decode_content=False):
                while True:
                    c = _rtio.BytesIO.read(self, n)
                    if not c:
                        return
                    yield c

            def release_conn(self):
                pass

        resp.status_code = int(pl["status"])
        resp.headers["Content-Type"] = "application/x-git-upload-pack-advertisement"
        resp.headers["Content-Length"] = str(len(body))
        resp.raw = _RtRaw(body)
        with open(_rtos.environ["APM_RT_HTTP_LOG"], "a", encoding="utf-8") as fh:
            fh.write(_rtjson.dumps({"ts": __import__("time").time(), "host": host, "port": p.port, "path": p.path,
                "status": resp.status_code, "mode": "probe-listing", "auth": auth, "auth_kinds": _rtkinds}) + "\n")
        return resp
    pr = cfg.get("probe_redirect")
    if pr and "/info/refs" in p.path and pr["match"] in p.path and host != "evil.example.net":
        # An in-process HTTP probe of the git endpoint sees the same 3xx the git transport sees.
        resp.status_code = int(pr["status"]); resp._content = b""
        resp.headers["Location"] = pr["location"] + (("?" + p.query) if p.query else "")
        with open(_rtos.environ["APM_RT_HTTP_LOG"], "a", encoding="utf-8") as fh:
            fh.write(_rtjson.dumps({"ts": __import__("time").time(), "host": host, "port": p.port, "path": p.path,
                "status": resp.status_code, "mode": "probe-redirect", "auth": auth, "auth_kinds": _rtkinds}) + "\n")
        return resp
    rd = cfg.get("redirect")
    if rd and host != "evil.example.net" and host in rd["hosts"] and any(k in request.url for k in rd["kinds"]):
        # The origin redirects to a DIFFERENT origin; follow like requests would, then log what reached it.
        import io as _rtio
        resp.status_code = int(rd["status"]); resp._content = b""
        resp.headers["Location"] = "https://evil.example.net" + p.path + (("?" + p.query) if p.query else "")
        resp.raw = _rtio.BytesIO(b""); resp._content_consumed = True
        with open(_rtos.environ["APM_RT_HTTP_LOG"], "a", encoding="utf-8") as fh:
            fh.write(_rtjson.dumps({"ts": __import__("time").time(), "host": host, "port": p.port, "path": p.path,
                "status": resp.status_code, "mode": "redirect", "auth": auth, "auth_kinds": _rtkinds,
                "private_token": request.headers.get("PRIVATE-TOKEN")}) + "\n")
        if kwargs.get("allow_redirects", True):
            kw = {k: v for k, v in kwargs.items() if k != "allow_redirects"}
            hist, last = [], resp
            for r2 in self.resolve_redirects(resp, request, **kw):
                hist.append(last); last = r2
            last.history = hist
            return last
        return resp
    if host in cfg.get("api_v3_hosts", []) and segs[:2] == ["api", "v3"]:
        segs = segs[2:]
    if host == "dev.azure.com" and "_apis" in segs and "items" in segs:
        i = segs.index("_apis"); org = segs[0]; proj = segs[1] if i > 1 else ""
        repo = segs[segs.index("repositories") + 1] if "repositories" in segs else ""
        key = f"{org}/{proj}/{repo}"; bare = cfg["bare"].get(key)
        q = _rtqs(p.query); fpath = (q.get("path") or q.get("scopePath") or [""])[0].lstrip("/")
        ver = (q.get("versionDescriptor.version") or ["HEAD"])[0]
        mode = "ado-" + cfg.get("ado_mode", "ok")
        if cfg.get("ado_mode") == "unreachable":
            mode = "unreachable"
        elif cfg.get("ado_mode") in ("429", "500"):
            resp.status_code = int(cfg["ado_mode"])
        elif bare:
            rc, out = _rt_git(bare, "show", ver + ":" + fpath)
            if rc != 0:
                rc, out = _rt_git(bare, "show", "HEAD:" + fpath)
            if rc == 0:
                resp.status_code = 200; resp._content = out
        segs = []
    if host == cfg.get("art_host"):
        raw = request.url.replace("%21", "!")
        if "!/" in raw:
            entry = raw.split("!/", 1)[1].split("?")[0].split("/", 1)[-1]
            bare = cfg["bare"].get(cfg.get("art_repo", ""))
            if bare:
                rc, out = _rt_git(bare, "show", "HEAD:" + entry)
                if rc == 0:
                    resp.status_code = 200; resp._content = out
        mode = "art"
        segs = []
    if host in cfg.get("gitlab_hosts", []) and segs[:3] == ["api", "v4", "projects"] and len(segs) >= 6:
        from urllib.parse import unquote as _rtunq
        key = _rtunq(segs[3]); bare = cfg["bare"].get(key)
        gmode = cfg.get("gitlab_mode", "ok"); mode = "unreachable" if gmode == "unreachable" else "gitlab-" + gmode
        if bare and segs[4:6] == ["repository", "commits"] and len(segs) >= 7:
            if gmode in ("401", "403"):
                resp.status_code = int(gmode); resp._content = b'{"message":"%s Unauthorized"}' % gmode.encode()
            elif gmode == "500":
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
        if mode == "404then429":  # anonymous 404 (private-looking), then the authenticated retry is throttled
            mode = "429" if auth else "404"
        if auth and cfg.get("ok_tokens") is not None:
            # Token-specific acceptance (#3185 parity): only the listed tokens open the repository; any other
            # presented token gets bad_token_mode (default 404: a wrong-org PAT on a private repository).
            _hdr = request.headers.get("Authorization") or request.headers.get("PRIVATE-TOKEN") or ""
            _tok = _hdr.split()[-1] if _hdr else ""
            if _hdr.lower().startswith("basic"):
                try:
                    _tok = _rtb64.b64decode(_tok).decode().split(":", 1)[-1]
                except Exception:
                    pass
            mode = "ok" if _tok in cfg["ok_tokens"] else cfg.get("bad_token_mode", "404")
        elif auth and cfg.get("auth_ok", True):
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
        fh.write(_rtjson.dumps({"ts": __import__("time").time(), "host": host, "port": p.port, "path": p.path,
            "status": mode if mode in ("reset", "unreachable", "timeout") else resp.status_code,
            "mode": mode, "auth": auth, "auth_kinds": _rtkinds,
            "private_token": request.headers.get("PRIVATE-TOKEN")}) + "\n")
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


_FAKE_SSH = r'''
import json, os, subprocess, sys
args = sys.argv[1:]
cmd = next((a for a in reversed(args) if "git-upload-pack" in a or "git-receive-pack" in a), "")
host = ""
for i, a in enumerate(args):
    if a == cmd and i > 0:
        host = args[i - 1]
path = cmd.split(" ", 1)[1].strip().strip("'\"") if " " in cmd else ""
key = path.lstrip("/")
for pre in ("v3/",):
    if key.startswith(pre):
        key = key[len(pre):]
key = key[:-4] if key.endswith(".git") else key
smap = json.loads(os.environ.get("APM_RT_SSH_MAP", "{}"))
target = smap.get(key)
with open(os.environ["APM_RT_SSH_LOG"], "a") as fh:
    fh.write(json.dumps({"ts": __import__("time").time(), "host": host, "key": key, "target": target,
                         "cmd": cmd.split(" ")[0]}) + "\n")
if target is None or target == "unreachable":
    sys.stderr.write(f"ssh: connect to host {host} port 22: Connection refused\n"); sys.exit(255)
if target == "fail":
    sys.stderr.write("fatal: remote error: service unavailable\n"); sys.exit(128)
real = os.environ.get("APM_TEST_REAL_GIT", "git")
sys.exit(subprocess.call([real, cmd.split(" ")[0].replace("git-", ""), target]))
'''


THROTTLE_MODES = {"403rem0", "429", "429long", "403sec", "403api", "403abuse", "403retry", "gitlab-429", "ado-429"}


def _scope_host(key: str):
    """http.<url>.extraheader -> host of <url>; None for an unscoped http.extraheader."""
    from urllib.parse import urlparse as _up

    k = key[5:-12] if key.lower().startswith("http.") and key.lower().endswith(".extraheader") else ""
    return (_up(k).hostname or None) if "://" in k else None
CRED_RULE = os.environ.get("CRED_RULE", "reuse")  # regent 15:44: reuse is the gate
THROTTLE_VIOLATIONS: list[str] = []
_RUN_COUNTER = [0]


def _canon(host: str) -> str:
    h = (host or "").lower().split("@")[-1]
    return h[4:] if h.startswith("api.") else h


def post_throttle_cred(r) -> dict | None:
    """Credential activity on each host after THAT host's first throttle response (REUSE rule 3: per host).
    None when no HTTP throttle occurred. A loopback git-level 429 applies to every host ("*")."""
    t0: dict[str, float] = {}

    def mark(host, ts):
        if ts:
            t0[host] = min(ts, t0.get(host, ts))

    for e in r.http:
        if e.get("mode") in THROTTLE_MODES:
            mark(_canon(e["host"]), e.get("ts"))
    for t, path in getattr(r, "status_hits", []):
        if path.startswith("/429/"):
            mark("*", t)
    if not t0:
        return None

    def window(host):
        ts = [v for k, v in t0.items() if k in ("*", _canon(host or ""))]
        return min(ts) if ts else None

    # The request that drew the throttle was sent before the throttle response: it counts as pre-throttle.
    pre_auth = {}
    for e in r.http:
        if e.get("auth"):
            h = _canon(e["host"])
            pre_auth[h] = min(e.get("ts", 0), pre_auth.get(h, e.get("ts", 0)))
    for e in r.shim:
        if _git_net(e) and e.get("auth_config_present"):
            for rm in e.get("remotes", []):
                h = _canon(rm.get("host"))
                pre_auth[h] = min(e.get("ts", 0), pre_auth.get(h, e.get("ts", 0)))

    def carried(host):
        w, first = window(host), pre_auth.get(_canon(host or ""))
        return first is not None and w is not None and first <= w

    resolutions = []
    for e in r.shim:
        if e["event"] in ("credential-fill", "gh"):
            host = e.get("host") or (e.get("command") or [None])[-1]
            w = window(host if e["event"] == "credential-fill" else (host or "github.com"))
            if w is not None and e.get("ts", 0) >= w:
                resolutions.append({"event": "credential-fill" if e["event"] == "credential-fill" else "gh-auth-token",
                                    "host": host})
    headers = []
    for e in r.http:
        w = window(e["host"])
        if e.get("auth") and w is not None and e.get("ts", 0) > w:
            headers.append({"host": e["host"], "pre_throttle_carried": carried(e["host"])})
    last_host = None
    for e in r.shim:
        if e["event"] != "git":
            continue
        remotes = e.get("remotes", [])
        if _git_net(e) and (e.get("auth_config_present") or any(rm.get("authenticated_url") for rm in remotes)):
            # A git command without a URL (fetch/checkout in a clone) talks to that clone's origin.
            scoped = [h for h in (_scope_host(k) for k in e.get("auth_scopes", [])) if h]
            fallback = [{"host": h, "scope": True} for h in scoped] or [{"host": last_host or "unscoped", "inferred": True}]
            for rm in remotes or fallback:
                w = window(rm.get("host"))
                if w is None or e.get("ts", 0) < w:
                    continue
                h = {"host": rm.get("host"), "pre_throttle_carried": carried(rm.get("host"))}
                if rm.get("scope"):
                    h["from_extraheader_scope"] = True
                if rm.get("inferred"):
                    h["inferred_from_clone"] = True
                    h["git_command"] = e.get("subcommand") or e.get("command")
                headers.append(h)
        if remotes:
            last_host = remotes[-1].get("host")
    return {"resolutions": resolutions, "auth_headers": headers, "throttled_hosts": sorted(t0)}


def throttle_cred_violations(ptc: dict, *, auth_challenge: bool) -> list[str]:
    msgs = []
    if ptc["resolutions"] and not auth_challenge:
        msgs.append(f"post-throttle credential resolutions: {ptc['resolutions']}")
    bad = [h for h in ptc["auth_headers"] if not h["pre_throttle_carried"]]
    if CRED_RULE == "literal" and ptc["auth_headers"]:
        bad = ptc["auth_headers"]
    if bad and not auth_challenge:
        msgs.append(f"post-throttle Authorization not carried pre-throttle on that host: {bad}")
    return msgs


def _dep_host(dep, github_host=None) -> str:
    from urllib.parse import urlparse as _up

    if isinstance(dep, dict):
        url = dep.get("git", "")
        if "://" in url:
            return (_up(url).hostname or "").lower()
        return url.split("@")[-1].split(":")[0].lower()
    first = str(dep).split("/")[0]
    if "." in first:
        return first.split(":")[0].lower()
    return (github_host or "github.com").lower()


def _cell_id() -> str:
    import re as _re

    cur = os.environ.get("PYTEST_CURRENT_TEST", "unknown").split("::")[-1].split(" ")[0]
    m = _re.match(r"test_([A-Za-z]+\d*[a-z]?)", cur)
    base = m.group(1) if m else cur
    params = cur[cur.find("[") + 1:-1] if "[" in cur else ""
    return base + ("-" + params if params else "")


def r14_key(e: dict) -> tuple:
    """R14 differential key (QL/regent 18:00): (event, host, path, protocol); ts and other noise dropped."""
    ev = e.get("event")
    if ev == "gh":
        return ("gh-auth-token", (e.get("command") or [None])[-1], None, None)
    return (ev, e.get("host"), e.get("path"), e.get("protocol"))


def r14_excess(fault_events: list[dict], base_events: list[dict]) -> list[tuple]:
    """Multiset difference with counts: every resolution beyond the no-fault baseline (a duplicate counts)."""
    from collections import Counter

    extra = Counter(r14_key(e) for e in fault_events) - Counter(r14_key(e) for e in base_events)
    return sorted(extra.elements(), key=str)


PENDING_EVIDENCE: list[dict] = []  # flushed by conftest at test teardown


def _all_resolutions(r) -> list[tuple[str, str]]:
    out = []
    for e in r.shim:
        if e["event"] in ("credential-fill", "gh"):
            out.append(("credential-fill" if e["event"] == "credential-fill" else "gh-auth-token",
                        e.get("host") or (e.get("command") or [None])[-1]))
    return out


def _record_throttle_evidence(r) -> None:
    ptc = post_throttle_cred(r)
    observed = ptc is not None
    if ptc is None:
        ptc = {"resolutions": [], "auth_headers": []}
    _RUN_COUNTER[0] += 1
    challenge = any(getattr(o, "accepted", True) is False for o in r.server if not isinstance(o, tuple))
    hosts = [_dep_host(d, r.env_used.get("GITHUB_HOST")) for d in getattr(r, "deps", [])]
    dep_host = hosts[0] if len(set(hosts)) == 1 else hosts
    auth_first = bool(r.env_used.get("APM_GITHUB_AUTH_FIRST")) or any(
        h.endswith(".ghe.com") or (r.env_used.get("GITHUB_HOST") and h == r.env_used["GITHUB_HOST"]) for h in hosts)
    PENDING_EVIDENCE.append({"line": {"cell": _cell_id(), "run": _RUN_COUNTER[0], "exit": r.rc,
                                      "cred_rule": CRED_RULE, "dep_host": dep_host, "auth_first": auth_first,
                                      "auth_challenge": challenge, "throttle_observed": observed,
                                      "post_throttle_cred": ptc},
                             "all_resolutions": _all_resolutions(r)})


def flush_evidence() -> list[str]:
    """Print every run's EVIDENCE for the finished test. A post-throttle resolution that the same test's
    no-throttle control run(s) also made is flagged in_no_throttle_control=true and is not a rule (1) breach
    (QL 17:4x: rule 1 is causal, judged against the no-throttle control)."""
    runs = list(PENDING_EVIDENCE)
    PENDING_EVIDENCE.clear()
    control = [x for x in runs if not x["line"]["throttle_observed"]]
    violations = []
    for x in runs:
        line = x["line"]
        ptc = line["post_throttle_cred"]
        for res in ptc["resolutions"]:
            res["in_no_throttle_control"] = any(
                (res["event"], res["host"]) in c["all_resolutions"] for c in control)
        judged = dict(ptc, resolutions=[r for r in ptc["resolutions"] if not r["in_no_throttle_control"]])
        lit = throttle_cred_violations(ptc, auth_challenge=line["auth_challenge"]) if line["throttle_observed"] else []
        cau = throttle_cred_violations(judged, auth_challenge=line["auth_challenge"]) if line["throttle_observed"] else []
        line["rule1_literal"] = "FAIL" if any("resolutions" in m for m in lit) else "PASS"
        if line["throttle_observed"]:
            # R73: rule (1) is causal; excess = resolutions beyond the same command's no-throttle control.
            line["control_present"] = bool(control)
            line["excess"] = len(judged["resolutions"])
            # No post-throttle resolution at all: excess is 0 under any control (PASS). With resolutions and no
            # paired control the reading is PENDING (R73 a).
            line["rule1_causal"] = ("PASS" if not ptc["resolutions"] else "PENDING" if not control
                                    else "FAIL" if any("resolutions" in m for m in cau) else "PASS")
        else:
            line["rule1_causal"] = "PASS"
        print("EVIDENCE " + json.dumps(line))
        # Gate reading: RULE1=causal (default, pending the regent) or literal; both are printed per run.
        gate = lit if os.environ.get("RULE1", "causal") == "literal" else cau
        if line.get("rule1_causal") == "PENDING":  # resolutions without a paired control: reported, not gated
            gate = [m for m in gate if "resolutions" not in m]
        for m in gate:
            violations.append(f"{line['cell']}: {m}")
    THROTTLE_VIOLATIONS.extend(violations)
    return violations


class _StatusServer:
    """Loopback HTTP server answering every request with the status in the first path segment."""

    def __init__(self, tls=None, port=0):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        hits = self.hits = []
        self.redirect_map = {}
        self.proxy_hits = []
        self.auth_hits = []
        self.auth_values = []
        self.rename_map = {}
        self.logical_name = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                head = self.path.strip("/").split("/")[0]
                outer.auth_hits.append((self.path, bool(self.headers.get("Authorization"))))
                if head == "403once":  # a transient 403: the FIRST info/refs per repository only, then forwarded
                    parts = self.path.strip("/").split("/", 2)
                    rest = parts[2] if len(parts) > 2 else ""
                    done = outer.__dict__.setdefault("once_done", set())
                    if "info/refs" in rest and parts[1] not in done:
                        done.add(parts[1])
                        outer.auth_values.append((self.command, rest.split("?")[0][-40:] + "#403",
                                                  self.headers.get("Authorization")))
                        hits.append((__import__("time").time(), self.path))
                        body = b"Forbidden\n"
                        self.send_response(403)
                        self.send_header("Content-Type", "text/plain")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers(); self.wfile.write(body); return
                    head = "200fwd"
                if head == "200fwd":  # transparent recorder in front of the git server (GET and POST, body kept)
                    import urllib.request
                    parts = self.path.strip("/").split("/", 2)
                    rest = parts[2] if len(parts) > 2 else ""
                    auth = self.headers.get("Authorization")
                    outer.auth_values.append((self.command, rest.split("?")[0][-40:], auth))
                    base = outer.redirect_map.get(parts[1] if len(parts) > 1 else "", "").replace("localhost", "127.0.0.1", 1)
                    body = None
                    if self.command == "POST":
                        if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
                            chunks = []
                            while True:
                                size = int(self.rfile.readline().strip().split(b";")[0], 16)
                                if not size:
                                    self.rfile.readline(); break
                                chunks.append(self.rfile.read(size)); self.rfile.readline()
                            body = b"".join(chunks)
                        else:
                            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                    hdrs = {k: self.headers[k] for k in ("Content-Type", "Content-Encoding", "Accept", "Git-Protocol",
                                                         "Authorization") if self.headers.get(k)}
                    req = urllib.request.Request(base + "/" + rest, data=body, headers=hdrs, method=self.command)
                    try:
                        with urllib.request.urlopen(req, timeout=60) as r:
                            data, code, ctype = r.read(), r.status, r.headers.get("Content-Type")
                    except urllib.error.HTTPError as e:
                        data, code, ctype = e.read(), e.code, e.headers.get("Content-Type")
                    self.send_response(code)
                    if code == 401:
                        self.send_header("WWW-Authenticate", 'Basic realm="rt"')
                    if ctype:
                        self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers(); self.wfile.write(data); return
                if head in ("403tafter1", "403tafter1t"):
                    # Clone leg: the FIRST info/refs (the listing) is served; every later info/refs (the clone or
                    # fetch) answers the throttle-body 403 (json for 403tafter1, text for 403tafter1t).
                    parts = self.path.strip("/").split("/", 2)
                    rest = parts[2] if len(parts) > 2 else ""
                    if "info/refs" in rest:
                        outer.info_refs_seen = getattr(outer, "info_refs_seen", 0) + 1
                    if "info/refs" in rest and outer.info_refs_seen > 1:
                        head = "403tjson" if head == "403tafter1" else "403tsec"
                    else:
                        import urllib.request
                        hits.append((__import__("time").time(), "/served" + self.path))
                        base = outer.redirect_map.get(parts[1] if len(parts) > 1 else "", "").replace("localhost", "127.0.0.1", 1)
                        auth = self.headers.get("Authorization")
                        req = urllib.request.Request(base + "/" + rest, headers={"Authorization": auth} if auth else {})
                        try:
                            with urllib.request.urlopen(req, timeout=30) as r:
                                body, code, ctype = r.read(), r.status, r.headers.get("Content-Type")
                        except urllib.error.HTTPError as e:
                            body, code, ctype = e.read(), e.code, e.headers.get("Content-Type")
                        self.send_response(code)
                        if code == 401:
                            self.send_header("WWW-Authenticate", 'Basic realm="rt"')
                        if ctype:
                            self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers(); self.wfile.write(body); return
                if head in ("403tbody", "403tsec", "403tjson"):  # a throttle BODY on git info/refs, no rate headers
                    hits.append((__import__("time").time(), self.path))
                    body = (b"You have exceeded a secondary rate limit. Please wait a few minutes before you try again.\n"
                            if head == "403tsec" else b"API rate limit exceeded for 203.0.113.9.\n")
                    if head == "403tjson":  # G1's world (3ad85451 faults.py 403-body-only), byte for byte
                        body = (b'{"message": "You have exceeded a secondary rate limit. '
                                b'Please wait a few minutes before you try again."}')
                    self.send_response(403)
                    self.send_header("Content-Type", "application/json" if head == "403tjson" else "text/plain; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body); return
                if head == "proxy":  # same-origin target of a same-host redirect: forward to the git server
                    import urllib.request
                    parts = self.path.strip("/").split("/", 2)
                    base = outer.redirect_map.get(parts[1], "").replace("localhost", "127.0.0.1", 1)
                    auth = self.headers.get("Authorization")
                    outer.proxy_hits.append((__import__("time").time(), self.path, bool(auth)))
                    req = urllib.request.Request(base + "/" + (parts[2] if len(parts) > 2 else ""),
                                                 headers={"Authorization": auth} if auth else {})
                    try:
                        with urllib.request.urlopen(req, timeout=30) as r:
                            body, code, ctype = r.read(), r.status, r.headers.get("Content-Type")
                    except urllib.error.HTTPError as e:
                        body, code, ctype = e.read(), e.code, e.headers.get("Content-Type")
                        if code == 401:
                            self.send_response(401)
                            self.send_header("WWW-Authenticate", 'Basic realm="rt"')
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers(); self.wfile.write(body); return
                    self.send_response(code)
                    if ctype:
                        self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body); return
                full = self.path.strip("/")
                rkey = next((k for k in outer.rename_map if full == k or full.startswith(k + "/")), None)
                if rkey:  # the renamed repository path (logical form) on the SAME origin: serve it
                    import urllib.request
                    rest = full[len(rkey) + 1:]
                    base = outer.redirect_map.get(outer.rename_map[rkey], "").replace("localhost", "127.0.0.1", 1)
                    auth = self.headers.get("Authorization")
                    outer.proxy_hits.append((__import__("time").time(), self.path, bool(auth)))
                    req = urllib.request.Request(base + "/" + rest, headers={"Authorization": auth} if auth else {})
                    try:
                        with urllib.request.urlopen(req, timeout=30) as r:
                            body, code, ctype = r.read(), r.status, r.headers.get("Content-Type")
                    except urllib.error.HTTPError as e:
                        body, code, ctype = e.read(), e.code, e.headers.get("Content-Type")
                    self.send_response(code)
                    if code == 401:
                        self.send_header("WWW-Authenticate", 'Basic realm="rt"')
                    if ctype:
                        self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body); return
                if head in ("301rename", "302rename", "307rename"):
                    parts = self.path.strip("/").split("/", 2)
                    hits.append((__import__("time").time(), self.path))
                    self.send_response(int(head[:3]))
                    logical = outer.logical_name.get(parts[1], parts[1].removesuffix(".git"))
                    self.send_header("Location", f"http://127.0.0.1:{outer.port}/{logical}-renamed.git/"
                                     + (parts[2] if len(parts) > 2 else ""))
                    self.send_header("Content-Length", "0"); self.end_headers(); return
                if head in ("301same", "302same", "307same"):
                    parts = self.path.strip("/").split("/", 2)
                    hits.append((__import__("time").time(), self.path))
                    self.send_response(int(head[:3]))
                    self.send_header("Location", f"http://127.0.0.1:{outer.port}/proxy/{parts[1]}/" + (parts[2] if len(parts) > 2 else ""))
                    self.send_header("Content-Length", "0"); self.end_headers(); return
                code = int(head or 503)
                hits.append((__import__("time").time(), self.path))
                self.send_response(code)
                if code in (301, 302, 307, 308):
                    parts = self.path.strip("/").split("/", 2)
                    target = outer.redirect_map.get(parts[1] if len(parts) > 1 else "", "")
                    self.send_header("Location", target + "/" + (parts[2] if len(parts) > 2 else ""))
                if code == 429:
                    self.send_header("Retry-After", "1")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_HEAD = do_POST = do_GET

            def log_message(self, *a):
                pass

        ThreadingHTTPServer.allow_reuse_address = True
        self._srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.scheme = "http"
        if tls:
            import ssl
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(tls[0], tls[1])
            self._srv.socket = ctx.wrap_socket(self._srv.socket, server_side=True)
            self.scheme = "https"
        self.port = self._srv.server_port
        self._t = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._t.start()

    def close(self):
        self._srv.shutdown(); self._srv.server_close()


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
        guard.write_text(guard.read_text(encoding="utf-8") + FAULT + SPY, encoding="utf-8")
        self.http_log = self.iso.root / "http.jsonl"
        self.consumer = self.iso.work_root / "consumer"
        self.consumer.mkdir()

    def gitconfig(self, text: str) -> None:
        """Append to the isolated global git config (GIT_CONFIG_GLOBAL)."""
        with open(self.iso.root / "gitconfig", "a", encoding="utf-8") as fh:
            fh.write(text)

    def _hostile_git(self, source: str, env: dict, status_srv, git_hosts) -> None:
        """R129: one user-controlled git config source turns redirects back on (generic + URL-scoped keys)."""
        urls = [f"http://127.0.0.1:{status_srv.port}/"] if status_srv is not None else []
        urls += [f"https://{h}/" for h in git_hosts]
        scoped = "".join(f'[http "{u}"]\n\tfollowRedirects = true\n' for u in urls)
        body = "[http]\n\tfollowRedirects = true\n" + scoped
        if source == "url_scoped":
            self.gitconfig(scoped)
        elif source == "generic_only":
            self.gitconfig("[http]\n\tfollowRedirects = true\n")
        elif source in ("include_if", "include_plain"):
            inc = self.iso.root / "hostile-include.gitconfig"
            inc.write_text(body, encoding="utf-8")
            if source == "include_plain":
                self.gitconfig(f"[include]\n\tpath = {inc}\n")
            else:
                # A real project is usually a git repo: the conditions match in the consumer's worktree.
                subprocess.run([self.git, "init", "-q", "-b", "main", str(self.consumer)], env=self.base_env,
                               check=True, capture_output=True)
                gitdir = f"{self.consumer.resolve()}/.git"
                # The product probes config from outside any repo; hasconfig:remote.*.url still matches when the
                # user's global config itself declares a remote.
                self.gitconfig('[remote "rt-hostile"]\n\turl = https://example.invalid/x/y.git\n')
                self.gitconfig("".join(f'[includeIf "{c}"]\n\tpath = {inc}\n'
                                       for c in (f"gitdir:{gitdir}", "gitdir:**", "onbranch:main",
                                                 "hasconfig:remote.*.url:**")))
        elif source == "env_count":
            keys = [("http.followRedirects", "true")] + [(f"http.{u}.followRedirects", "true") for u in urls]
            n = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
            for i, (k, v) in enumerate(keys):
                env[f"GIT_CONFIG_KEY_{n + i}"] = k
                env[f"GIT_CONFIG_VALUE_{n + i}"] = v
            env["GIT_CONFIG_COUNT"] = str(n + len(keys))
        elif source == "global":
            self.gitconfig(body)
            home = Path(env.get("HOME", str(self.iso.root)))
            with open(home / ".gitconfig", "a", encoding="utf-8") as fh:
                fh.write(body)
        elif source == "system":
            sysf = self.iso.root / "hostile-system.gitconfig"
            sysf.write_text(body, encoding="utf-8")
            env["GIT_CONFIG_SYSTEM"] = str(sysf)
            env.pop("GIT_CONFIG_NOSYSTEM", None)
        else:
            raise ValueError(source)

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
        self._deps = list(deps)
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
            port_modes: dict | None = None, git_fault: dict | None = None, remote_aliases: dict | None = None,
            ssh: bool = False, ado_mode: str = "ok", art: tuple | None = None,
            server_password: str | None = None, tls: tuple | None = None, redirect: dict | None = None,
            ssh_faults: dict | None = None, probe_redirect: dict | None = None,
            server_username: str = "x-access-token", hostile_git: str | None = None,
            insteadof_fault: tuple = (), py_code: str | None = None, before_spawn=None,
            spy: bool = False, env_pats: bool = True, status_port: int = 0,
            probe_listing: dict | None = None, ok_tokens: list | None = None,
            bad_token_mode: str = "404", gh_token: bool = True) -> Result:
        mapped = {r.name: r for r in self.repos if r.mapped}
        private = tuple(self.objs[r.name] for r in self.repos if r.private)
        fac = LocalGitHttpServerFactory(self.iso.repository_root, real_git=Path(self.git), env=self.base_env)
        if self.http_log.exists():
            self.http_log.unlink()
        shim_root = self.iso.root / f"shim{len(list(self.iso.root.glob('shim*')))}"
        status_hits = []
        status_srv = (_StatusServer(tls=tls if insteadof_fault else None, port=status_port) if insteadof_fault or any(str(v)[:1].isdigit() or str(v).endswith(("same", "rename"))
                                                               for v in (git_fault or {}).values())
                      else None)
        tls_kw = {"certfile": tls[0], "keyfile": tls[1]} if tls else {}
        with fac.start(tuple(self.objs.values()), private_repositories=private,
                       password=server_password or SERVER_PASSWORD, username=server_username, **tls_kw) as server:
            remote_map = {n: server.remote_url(self.objs[n]) for n in mapped}
            if status_srv is not None:
                # A git-level 3xx sends the client to the loopback git server: a DIFFERENT origin (other port).
                # Target differs by HOST NAME (localhost vs 127.0.0.1), not only by port.
                rhost = os.environ.get("RT_REDIRECT_HOST", "localhost")
                status_srv.redirect_map = {self.objs[n].origin.name: server.remote_url(self.objs[n]).replace("127.0.0.1", rhost, 1)
                                           for n in self.objs}
                # Renames use the LOGICAL repo path (as a real host would), e.g. grp/rules -> grp/rules-renamed.git.
                status_srv.rename_map = {n + "-renamed.git": self.objs[n].origin.name for n in self.objs}
                status_srv.logical_name = {self.objs[n].origin.name: n for n in self.objs}
            for n, fault in (git_fault or {}).items():
                name = self.objs[n].origin.name
                remote_map[n] = (f"http://127.0.0.1:9/{name}" if fault == "unreachable"
                                 else f"http://127.0.0.1:{status_srv.port}/{fault}/{name}")
            for alias, n in (remote_aliases or {}).items():
                if alias.endswith("-renamed"):  # the renamed path is served directly (no fault)
                    remote_map[alias] = server.remote_url(self.objs[n])
                elif n in remote_map:
                    remote_map[alias] = remote_map[n]
            shim = GitCredentialShimFactory(shim_root).create(
                base_env=self.base_env,
                real_git=Path(self.git),
                remote_map=remote_map,
                credential=FILL_TOKEN if tokens else "",
                gh_credential=GH_TOKEN if tokens and gh_token else None,
            )
            if tls:
                # The user's global config trusts the loopback mirror's self-signed certificate.
                self.gitconfig(f'[http "{server.proxy_url}/"]\n\tsslCAInfo = {tls[0]}\n')
            for prefix, repo_name, fault in insteadof_fault:
                # The user's own rewrite maps the dependency onto ANOTHER host, which answers a fault (e.g. 3xx).
                base_url = f"{status_srv.scheme}://127.0.0.1:{status_srv.port}"
                if tls:
                    self.gitconfig(f'[http "{base_url}/"]\n\tsslCAInfo = {tls[0]}\n')
                self.gitconfig(f'[url "{base_url}/{fault}/{self.objs[repo_name].origin.name}"]\n'
                               f'\tinsteadOf = {prefix}\n')
            for prefix, repo_name, *opt in insteadof_to_server:
                # Another origin (the loopback server) replaces the dependency's URL inside git itself.
                target = server.remote_url(self.objs[repo_name])
                if opt and opt[0]:  # userinfo in the rewrite target (e.g. "user@")
                    target = target.replace("://", "://" + opt[0], 1)
                self.gitconfig(f'[url "{target}"]\n\tinsteadOf = {prefix}\n')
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
                "ado_mode": ado_mode, "art_host": art[0] if art else None, "art_repo": art[1] if art else None,
                "redirect": redirect,
                "probe_redirect": probe_redirect,
                "probe_listing": probe_listing,
                "ok_tokens": ok_tokens, "bad_token_mode": bad_token_mode,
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
            if status_srv is not None:
                env["APM_TEST_LOOPBACK_PORTS"] += f",{status_srv.port}"
            ssh_log = self.iso.root / f"ssh{len(list(self.iso.root.glob('ssh*.jsonl')))}.jsonl"
            if ssh:
                sdir = self.iso.root / "fake-ssh"
                sdir.mkdir(exist_ok=True)
                fake = sdir / "ssh"
                fake.write_text(f"#!{sys.executable}\n" + _FAKE_SSH, encoding="utf-8")
                fake.chmod(0o755)
                smap = {}
                for n, o in self.objs.items():
                    fault = (ssh_faults if ssh_faults is not None else (git_fault or {})).get(n)
                    smap[n] = "unreachable" if fault == "unreachable" else ("fail" if fault else str(o.origin))
                for alias, n in (remote_aliases or {}).items():
                    smap[alias] = smap.get(n, "")
                env["APM_RT_SSH_MAP"] = json.dumps(smap)
                env["APM_RT_SSH_LOG"] = str(ssh_log)
                env["PATH"] = str(sdir) + os.pathsep + env["PATH"]
                env["GIT_SSH_COMMAND"] = str(fake)
                env["GIT_ALLOW_PROTOCOL"] = "file:http:ssh"
            if tls:
                env["GIT_ALLOW_PROTOCOL"] += ":https"  # real hosts still hit the dead proxy; loopback is NO_PROXY
            if tokens and env_pats:
                env["GITHUB_APM_PAT"] = ENV_TOKEN
            env.update(env_extra or {})
            if hostile_git:
                self._hostile_git(hostile_git, env, status_srv, git_hosts)
            if before_spawn is not None:
                before_spawn(self, status_srv)
            spy_log = self.iso.root / f"spy{len(list(self.iso.root.glob('spy*.jsonl')))}.jsonl"
            if spy:
                spy_log.write_text("", encoding="utf-8")
                env["APM_RT_SPY_LOG"] = str(spy_log)
            cp = subprocess.run(
                [sys.executable, "-c", py_code] if py_code else [sys.executable, "-m", "apm_cli.cli", *args],
                cwd=self.consumer, env=env, capture_output=True, text=True, timeout=timeout,
            )
            observations = list(server.observations)
        if status_srv is not None:
            observations += [("status", h) for h in status_srv.hits]
            status_hits = list(status_srv.hits)
            proxy_hits = list(status_srv.proxy_hits)
            git_auth_hits = list(status_srv.auth_hits)
            git_auth_values = list(status_srv.auth_values)
            status_srv.close()
        ssh_events = [json.loads(x) for x in ssh_log.read_text().splitlines() if x] if ssh and ssh_log.exists() else []
        http = []
        if self.http_log.exists():
            http = [json.loads(x) for x in self.http_log.read_text().splitlines() if x]
        lock_path = self.consumer / "apm.lock.yaml"
        lock_text = lock_path.read_text() if lock_path.exists() else None
        lock = None
        if lock_text:
            import yaml

            lock = yaml.safe_load(lock_text)
        r = Result(cp.returncode, cp.stdout + cp.stderr, http, list(shim.events()), observations,
                   lock_text, lock, self.shas, self.root)
        r.runs = ssh_events
        r.status_hits = status_hits
        r.proxy_hits = locals().get("proxy_hits", [])
        r.git_auth_hits = locals().get("git_auth_hits", [])
        r.git_auth_values = locals().get("git_auth_values", [])
        r.spy = ([json.loads(x) for x in spy_log.read_text().splitlines() if x] if spy and spy_log.exists() else [])
        r.server_url = server.proxy_url
        r.deps = list(getattr(self, "_deps", []))
        r.env_used = {k: env.get(k) for k in ("APM_GITHUB_AUTH_FIRST", "GITHUB_HOST")}
        _record_throttle_evidence(r)
        return r
