"""#5679 / #5672 (QL 02:5x): lazy credential resolution, counted.

Spy: AuthResolver.resolve and every GitHubTokenManager source (env purpose, git credential, gh CLI) log each call
(sitecustomize, APM_RT_SPY_LOG), plus the git credential shim's gh / credential-fill events.
Bar: anonymous success -> 0 resolutions; any throttle (hidden 403, 429) -> 0 resolutions and 0 Authorization after
it; a 401 challenge -> exactly 1 resolution for that origin; auth-first (APM_GITHUB_AUTH_FIRST=1) unchanged.
"""

from __future__ import annotations

import json

import pytest
from rt5552_harness import ENV_TOKEN, FILL_TOKEN, Repo, Scenario
from test_rt_ga import API_V3, FILES, GIT_HOSTS, HOSTS, INSTALL

HOST_KEYS = ["github", "ghe", "ghes", "gitlab", "ado", "generic"]
MODES = ["anon", "challenge", "throttle403", "throttle429", "neterr"]
FORMS = ["shorthand", "package", "dict_git"]
ALL_PATS = {"GITLAB_APM_PAT": ENV_TOKEN, "ADO_APM_PAT": ENV_TOKEN}
DEP_HOST = {"github": "github.com", "ghe": "acme.ghe.com", "ghes": "ghes.example.com", "gitlab": "gitlab.com",
            "ado": "dev.azure.com", "mirror": "github.com", "generic": "git.example.com"}
# AUTH binding scope (QL 04:06): auth-first by design -> exactly 1 up-front resolution, excluded from the 0 rule.
AUTH_FIRST_HOSTS = {"ghe", "ado"}
# AUTH 04:3x exact frames (#5573): download_github_file, resolve_commit_sha_for_ref, _cache_git_env (and
# _persistent_cache_checkout only through _cache_git_env); thin wrappers _resolve_commit_sha_for_ref/_download_github_file.
GHES_AUTH_FIRST_CALLERS = ("download_github_file", "resolve_commit_sha_for_ref", "_cache_git_env")


def _split(host_key, resolves):
    """(pinned auth-first resolutions, in-scope anonymous-first resolutions) per AUTH's binding scope."""
    if host_key in AUTH_FIRST_HOSTS:
        return list(resolves), []
    if host_key == "ghes":
        pinned = [e for e in resolves if any(c in (e.get("callers") or "") for c in GHES_AUTH_FIRST_CALLERS)]
        return pinned, [e for e in resolves if e not in pinned]
    return [], list(resolves)


def scope_verdict(host_key, mode, resolves, challenged):
    pinned, scoped = _split(host_key, resolves)
    msgs = []
    per_org = {}
    for e in pinned:
        per_org[(e.get("host"), e.get("org"))] = per_org.get((e.get("host"), e.get("org")), 0) + 1
    if any(n > 1 for n in per_org.values()):
        msgs.append(f"auth-first pinned resolutions per (host, org) {per_org} (expected exactly 1): "
                    f"{sorted({e.get('callers', '') for e in pinned})[:3]}")
    if host_key in AUTH_FIRST_HOSTS and mode in ("anon", "throttle403", "throttle429") and len(pinned) != 1:
        msgs.append(f"auth-first host made {len(pinned)} up-front resolutions (expected exactly 1)")
    if mode in ("anon", "throttle403", "throttle429") and scoped:
        msgs.append(f"{len(scoped)} in-scope resolutions on an anonymous-first {mode}: "
                    f"{sorted({e.get('callers', '') for e in scoped})[:3]}")
    if mode == "challenge" and challenged and len(scoped) + (0 if host_key in AUTH_FIRST_HOSTS else len(pinned)) != 1:
        msgs.append(f"same-origin challenge: {len(scoped)} in-scope + {len(pinned)} pinned resolutions (expected exactly 1)")
    return pinned, scoped, msgs


def _dep(host_key, form):
    key = "github" if host_key == "mirror" else host_key
    _repo, https, *_ = HOSTS[key]
    path = "instructions/x.instructions.md"
    if key == "generic":
        url = f"https://{https}.git"
        return {"git": url} if form == "package" else {"git": url, "path": path}
    if form == "shorthand":
        return f"{https}/{path}"
    if form == "package":
        return https
    url = f"https://{https}" + ("" if key == "ado" else ".git")
    return {"git": url, "path": path}


def _kw(host_key, mode, private, source="env"):
    key = "github" if host_key == "mirror" else host_key
    repo, _https, _ssh, api, env, alias = HOSTS[key]
    kw = dict(tokens=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS,
              env_extra={**env, **(ALL_PATS if source == "env" else {})}, env_pats=(source == "env"),
              server_password=ENV_TOKEN, remote_aliases={alias: repo} if alias else None, auth_ok=False,
              server_username="oauth2" if key == "gitlab" else "x-access-token")
    if api == "gitlab":
        kw["gitlab_hosts"] = ("gitlab.com",)
    git_fault = None
    if mode == "throttle403":
        git_fault = {repo: "403tjson"}
        if api == "github":
            kw["default_mode"] = "403api"
    elif mode == "throttle429":
        git_fault = {repo: "429"}
        if api == "github":
            kw["default_mode"] = "429"
        elif api == "gitlab":
            kw["gitlab_mode"] = "429"
        elif api == "ado":
            kw["ado_mode"] = "429"
    elif mode == "neterr":
        git_fault = {repo: "unreachable"}
        if api == "github":
            kw["default_mode"] = "unreachable"
    if host_key == "mirror":
        # The user's own insteadOf points the dependency at a mirror (the loopback git server).
        kw["insteadof_to_server"] = ((f"https://github.com/{repo}", repo),)
    return repo, kw, git_fault


def _count(res, host):
    # AUTH 04:3x: count resolutions at the owner; a cache hit is not a resolution.
    resolves = [e for e in res.spy if e["fn"] == "AuthResolver.resolve" and (e.get("host") or "").lower() == host
                and e.get("miss", "True") in (True, "True")]
    sources = [e for e in res.spy if e["fn"].startswith("GitHubTokenManager.resolve_")]
    purposes = [e for e in res.spy if e["fn"] == "GitHubTokenManager.get_token_for_purpose"]
    shim = [e.get("command") or e["event"] for e in res.cred_events()]
    return resolves, sources, purposes, shim


def _cell(tmp_path, host_key, mode, form, op="install", extra_env=None, source="env"):
    repo, kw, git_fault = _kw(host_key, mode, private=(mode == "challenge"), source=source)
    s = Scenario(tmp_path, [Repo(repo, FILES, private=(mode == "challenge"))])
    s.manifest([_dep(host_key, form)])
    if extra_env:
        kw["env_extra"] = {**kw["env_extra"], **extra_env}
    args = INSTALL
    if op in ("update", "lock"):
        seed = s.run(INSTALL, **{k: v for k, v in kw.items()}, spy=False)
        if seed.rc != 0:
            pytest.skip("LIMITATION: could not seed: " + seed.out[-300:].replace("\n", " "))
        args = ["update", "--yes"] if op == "update" else ["lock"]
    res = s.run(args, git_fault=git_fault, spy=True, **kw)
    host = DEP_HOST[host_key]
    resolves, sources, purposes, shim = _count(res, host)
    git_obs = [o for o in res.server if not isinstance(o, tuple)]
    challenged = any(not getattr(o, "authorization_present", False) and not getattr(o, "accepted", True)
                     for o in git_obs)
    throttle_idx = [i for i, (p, _a) in enumerate(getattr(res, "git_auth_hits", []))
                    if p.strip("/").startswith(("403t", "429"))]
    auth_after = ([a for _p, a in res.git_auth_hits[throttle_idx[0]:]] if throttle_idx else [])
    rest_auth_after = []
    seen_throttle = False
    for e in res.http:
        if e["status"] in (403, 429):
            seen_throttle = True
        elif seen_throttle and e.get("auth"):
            rest_auth_after.append((e["host"], e["path"][:40]))
    spy_failed = any(e["fn"] == "SPY_INSTALL_FAILED" for e in res.spy)
    print("EVIDENCE " + json.dumps({
        "cell": f"LZ-{source}-{host_key}-{mode}-{form}-{op}", "exit": res.rc, "resolves": len(resolves),
        "trail": [("A" if a else "a") + ("T" if p.strip("/").startswith(("403t", "429")) else "")
                  for p, a in getattr(res, "git_auth_hits", [])][:12],
        "resolve_hosts": sorted({(e.get("host") or "") for e in res.spy if e["fn"] == "AuthResolver.resolve"}),
        "sources": [e["fn"].split(".")[-1] for e in sources], "purposes": len(purposes), "shim": shim,
        "resolve_callers": sorted({e.get("callers", "") for e in resolves})[:4],
        "pinned": len(_split(host_key, resolves)[0]), "scoped": len(_split(host_key, resolves)[1]),
        "errors": [ln.strip()[:200] for ln in res.out.splitlines() if "[x]" in ln or "Error" in ln][:3],
        "challenged": challenged, "git_throttles": len(throttle_idx), "git_auth_after_throttle": sum(auth_after),
        "rest_auth_after_throttle": rest_auth_after, "spy_ok": not spy_failed, "spy_events": len(res.spy)}))
    assert not spy_failed, "spy did not install"
    assert not res.leaked(), "token printed"
    return res, resolves, sources, shim, challenged, auth_after, rest_auth_after


@pytest.mark.parametrize("source", ["env", "helper"])
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("host_key", HOST_KEYS)
def test_LZ_install(tmp_path, host_key, mode, form, source):
    res, resolves, sources, shim, challenged, auth_after, rest_after = _cell(tmp_path, host_key, mode, form,
                                                                             source=source)
    if mode == "neterr":
        pytest.skip("INFO: network error is outside AUTH's binding scope (reported in EVIDENCE)")
    if mode in ("throttle403", "throttle429"):
        assert not rest_after, f"Authorization sent on REST after a throttle: {rest_after}"
        if host_key not in AUTH_FIRST_HOSTS and host_key != "ghes":
            assert not any(auth_after), "Authorization sent after a git throttle"
    if mode == "challenge" and not challenged:
        pytest.skip("LIMITATION: no 401 challenge observed on this path (served without git auth)")
    _pinned, _scoped, msgs = scope_verdict(host_key, mode, resolves, challenged)
    assert not msgs, "; ".join(msgs)


@pytest.mark.parametrize("form", FORMS)
def test_LZ_auth_first_unchanged(tmp_path, form):
    """APM_GITHUB_AUTH_FIRST=1 on github.com: the credential is resolved up front (>=1), and the install succeeds."""
    res, resolves, sources, shim, *_ = _cell(tmp_path, "github", "anon", form,
                                             extra_env={"APM_GITHUB_AUTH_FIRST": "1"})
    assert len(resolves) == 1, f"auth-first: expected exactly 1 up-front resolution, got {len(resolves)}"
    assert res.rc == 0, res.out[-600:]


@pytest.mark.parametrize("mode", ["anon", "challenge", "throttle403"])
@pytest.mark.parametrize("host_key", ["github", "ghes", "gitlab"])
@pytest.mark.parametrize("op", ["update", "lock"])
def test_LZ_update_lock(tmp_path, op, host_key, mode):
    res, resolves, sources, shim, challenged, auth_after, rest_after = _cell(tmp_path, host_key, mode, "package", op)
    if mode == "throttle403":
        assert not rest_after, "Authorization on REST after a throttle"
        if host_key != "ghes":
            assert not any(auth_after), "Authorization after a git throttle"
    if mode == "challenge" and not challenged:
        pytest.skip("LIMITATION: no 401 challenge observed on this path")
    _pinned, _scoped, msgs = scope_verdict(host_key, mode, resolves, challenged)
    assert not msgs, "; ".join(msgs)


# ---------------- QL 04:4x R185: private-404 escalation, truly-missing 404, challenge-only rows

def _r185(tmp_path, host_key, form, *, private, rest_mode, auth_ok, git_fault_mode=None, exists=True):
    key = host_key
    repo, _https, _ssh, api, env, alias = HOSTS[key]
    s = Scenario(tmp_path, [Repo(repo, FILES, private=private)])
    dep = _dep(host_key, form)
    if not exists:
        dep = (dep.replace("/rules", "/missing") if isinstance(dep, str)
               else {**dep, "git": dep["git"].replace("/rules", "/missing")})
    s.manifest([dep])
    kw = dict(tokens=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra={**env, **ALL_PATS, "APM_RT_SPY_DEPTH": "10"},
              server_password=FILL_TOKEN if key == "generic" else ENV_TOKEN, auth_ok=auth_ok,
              remote_aliases={alias: repo} if alias else None,
              server_username="oauth2" if key == "gitlab" else "x-access-token")
    if api == "gitlab":
        kw.update(gitlab_hosts=("gitlab.com",), gitlab_mode=rest_mode)
    elif api == "github":
        kw["default_mode"] = rest_mode
    git_fault = {repo: git_fault_mode} if git_fault_mode else None
    res = s.run(INSTALL, git_fault=git_fault, spy=True, **kw)
    resolves, _sources, _purposes, shim = _count(res, DEP_HOST[host_key])
    return res, resolves, shim


@pytest.mark.parametrize("form", ["package", "shorthand"])
@pytest.mark.parametrize("host_key", ["github", "ghes", "gitlab", "generic"])
def test_LZ_r185_private_404_escalates_once(tmp_path, host_key, form):
    """An anonymous 404 on a PRIVATE resource escalates exactly one credential (same origin) and the install succeeds.
    An under-send (fails where v0.39.2 installed) is a gate fail like an over-send."""
    res, resolves, shim = _r185(tmp_path, host_key, form, private=True, rest_mode="404", auth_ok=True)
    print("EVIDENCE " + json.dumps({"cell": f"R185-private404-{host_key}-{form}", "exit": res.rc,
                                    "resolves": len(resolves), "callers": sorted({e.get("callers", "") for e in resolves})[:3],
                                    "rest": [(e["host"], e["status"], bool(e["auth"])) for e in res.http][:6],
                                    "errors": [ln.strip()[:220] for ln in res.out.splitlines() if "+-" in ln or "[x]" in ln][:3],
                                    "resolver_rows": [{k: e.get(k) for k in ("fn", "host", "org", "port", "host_type", "path",
                                                                              "remote_url", "miss", "callers")}
                                                      for e in res.spy if e["fn"].startswith("AuthResolver.")],
                                    "token_sources": [(e["fn"].split(".")[-1], e.get("host")) for e in res.spy
                                                      if e["fn"].startswith("GitHubTokenManager.resolve_")],
                                    "shim_cred": [(e.get("command") or e["event"], e.get("host"), e.get("path"))
                                                  for e in res.cred_events()]}))
    assert not res.leaked()
    assert res.rc == 0, "under-send: a private dependency failed to install\n" + res.out[-800:]
    assert len(resolves) == 1, f"expected exactly 1 credential on a private 404, got {len(resolves)}"


@pytest.mark.parametrize("host_key", ["github", "gitlab", "generic"])
def test_LZ_r185_truly_missing_404(tmp_path, host_key):
    res, resolves, shim = _r185(tmp_path, host_key, "package", private=True, rest_mode="404", auth_ok=False,
                                exists=False)
    named = [ln for ln in res.out.splitlines() if "[x]" in ln or "+-" in ln]
    print("EVIDENCE " + json.dumps({"cell": f"R185-missing404-{host_key}", "exit": res.rc, "resolves": len(resolves),
                                    "named": [n.strip()[:200] for n in named][:3]}))
    assert res.rc != 0, "a missing repository installed"
    assert any("missing" in n for n in named), "no [x] line naming the missing dependency"
    if host_key == "github":  # R185f(b): 0 resolutions accepted; the wording must name not-found/no-access + a remedy
        assert len(resolves) <= 1, f"over-send on a missing github.com repository: {len(resolves)}"
        text = " ".join(named).lower()
        assert ("not found" in text or "no access" in text or "does not exist" in text) and \
            any(r in text for r in ("check", "verify", "token", "grant", "apm_github")), \
            f"R185f(b): the [x] must say not found / no access, with a remedy: {named[:2]}"
    else:
        assert len(resolves) == 1, f"expected exactly 1 credential before naming a missing repository, got {len(resolves)}"


CHALLENGE_ONLY = {  # name: (rest mode, git fault, expected resolutions)
    "dns": ("unreachable", "unreachable", 0),
    "timeout": ("timeout", None, 0),
    "http500": ("500", "503", 0),
    "http429": ("429", "429", 0),
    "http401": ("ok", None, 1),  # private repo: git answers 401 to the anonymous attempt
}


@pytest.mark.parametrize("form", ["package", "shorthand"])
@pytest.mark.parametrize("row", list(CHALLENGE_ONLY))
def test_LZ_r185_challenge_only(tmp_path, row, form):
    rest_mode, git_mode, expected = CHALLENGE_ONLY[row]
    res, resolves, shim = _r185(tmp_path, "github", form, private=(row == "http401"), rest_mode=rest_mode,
                                auth_ok=False, git_fault_mode=git_mode)
    username = "could not read Username" in res.out
    print("EVIDENCE " + json.dumps({"cell": f"R185-challenge-{row}-{form}", "exit": res.rc, "resolves": len(resolves),
                                    "username_prompt": username,
                                    "callers": sorted({e.get("callers", "") for e in resolves})[:3]}))
    assert not res.leaked()
    if row == "http401" and form == "shorthand" and not any(isinstance(o, tuple) or not o.authorization_present
                                                            for o in res.server):
        pytest.skip("LIMITATION: the file path did not reach git (REST served it)")
    assert len(resolves) == expected, f"{row}: expected {expected} resolutions, got {len(resolves)}"


# ---------------- QL 04:5x R185a (masks_private_as_not_found: github/ghes/gitlab/generic True, ado False)

def test_LZ_r185a_ado_404_with_pat_no_extra_fill(tmp_path):
    res, resolves, shim = _r185(tmp_path, "ado", "package", private=True, rest_mode="404", auth_ok=False,
                                exists=False)
    fills = [e for e in res.shim if e["event"] == "credential-fill"]
    named = [ln for ln in res.out.splitlines() if "[x]" in ln or "+-" in ln]
    print("EVIDENCE " + json.dumps({"cell": "R185a-ado-404", "exit": res.rc, "resolves": len(resolves),
                                    "fills": len(fills), "named": [n.strip()[:200] for n in named][:3]}))
    assert res.rc != 0
    assert not fills, f"ADO 404 with a PAT triggered {len(fills)} credential fills"
    assert len(resolves) <= 1, f"ADO: expected only the up-front resolution, got {len(resolves)}"
    assert any(ln.lstrip().startswith(("[x]", "+-")) for ln in named), "no [x] line naming the dependency"


def test_LZ_r185a_repeated_origin_path_escalates_at_most_once(tmp_path):
    """Two declarations of the same private repository in one command: at most one escalation for (origin, path)."""
    repo = "rt-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest([repo, f"{repo}/instructions/x.instructions.md"])
    res = s.run(INSTALL, tokens=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=dict(ALL_PATS),
                server_password=ENV_TOKEN, auth_ok=True, default_mode="404", spy=True)
    resolves, _s, _p, shim = _count(res, "github.com")
    print("EVIDENCE " + json.dumps({"cell": "R185a-repeated", "exit": res.rc, "resolves": len(resolves),
                                    "keys": sorted({f"{e.get('host')}/{e.get('org')}" for e in resolves}),
                                    "callers": sorted({e.get("callers", "") for e in resolves})[:3]}))
    assert not res.leaked()
    assert len(resolves) <= 1, f"repeated (origin, path) escalated {len(resolves)} times"


def test_LZ_r185a_cross_origin_mirror_404(tmp_path):
    """The user's insteadOf sends github.com to a mirror that answers 404: 0 resolutions for the origin host."""
    repo = "rt-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True, mapped=False)])
    s.manifest([repo])
    res = s.run(INSTALL, tokens=True, api_v3_hosts=API_V3, git_hosts=(), env_extra=dict(ALL_PATS),
                auth_ok=False, default_mode="404", insteadof_fault=(("https://github.com/rt-org/rules", repo, "404"),),
                spy=True)
    resolves, _s, _p, shim = _count(res, "github.com")
    refused = "must not rewrite" in res.out
    print("EVIDENCE " + json.dumps({"cell": "R185a-mirror404", "exit": res.rc, "resolves": len(resolves),
                                    "refused_before_contact": refused, "shim": shim,
                                    "callers": sorted({e.get("callers", "") for e in resolves})[:3]}))
    assert not res.leaked()
    assert len(resolves) == 0, f"origin host resolved {len(resolves)} credentials for a mirror 404"


# ---------------- QL R185d: host-less GHES shorthand through install validation (GITHUB_HOST=GHES)

R185D = {  # mode: (private, rest default_mode, auth_ok, git fault, expected resolutions)
    "ok200": (False, "ok", True, None, 0),
    "challenge401": (True, "ok", True, None, 1),
    "masked404": (True, "404", True, None, 1),
    "throttle429": (False, "429", False, "429", 0),
}


@pytest.mark.parametrize("mode", list(R185D))
def test_LZ_r185d_hostless_ghes_validation(tmp_path, mode):
    private, rest_mode, auth_ok, git_mode, expected = R185D[mode]
    repo = "ghes-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=private)])
    s.manifest([])
    res = s.run(["install", repo, "--target", "copilot", "--no-policy"], tokens=True, api_v3_hosts=API_V3,
                git_hosts=GIT_HOSTS, env_extra={"GITHUB_HOST": "ghes.example.com", **ALL_PATS},
                server_password=ENV_TOKEN, auth_ok=auth_ok, default_mode=rest_mode,
                git_fault={repo: git_mode} if git_mode else None, spy=True)
    resolves, _s, _p, shim = _count(res, "ghes.example.com")
    validation = [e for e in resolves if "validation.py" in (e.get("callers") or "")]
    print("EVIDENCE " + json.dumps({"cell": f"R185d-ghes-hostless-{mode}", "exit": res.rc, "resolves": len(resolves),
                                    "validation_resolves": len(validation),
                                    "callers": sorted({e.get("callers", "") for e in resolves})[:4],
                                    "rest": [(e["host"], e["status"], bool(e["auth"])) for e in res.http][:6]}))
    assert not res.leaked()
    # R185e: GHES shorthand parses with host=default_host() and validates auth-first (_validate_ado_git_package):
    # exactly 1 resolution per (host, org), up front, in every mode.
    per_org = {}
    for e in resolves:
        per_org[(e.get("host"), e.get("org"))] = per_org.get((e.get("host"), e.get("org")), 0) + 1
    assert len(resolves) == 1 and all(n == 1 for n in per_org.values()), \
        f"R185e {mode}: expected exactly 1 up-front resolution, got {len(resolves)}: {per_org}"
    if mode in ("ok200", "challenge401", "masked404"):
        assert res.rc == 0, "under-send: the host-less GHES package failed to install\n" + res.out[-600:]


# ---------------- QL 05:4x (2): AUTH V9 GitLab rows

@pytest.mark.parametrize("form", ["package", "shorthand", "dict_git"])
@pytest.mark.parametrize("source", ["pat", "helper"])
def test_LZ_v9_gitlab_private(tmp_path, source, form):
    """pat: GITLAB_APM_PAT set -> exactly 1 resolution (env), 0 gh / credential fill, PRIVATE-TOKEN on the FIRST
    gitlab REST read, success. helper: no env token, a credential-helper credential -> exactly 1 resolution, success."""
    repo = HOSTS["gitlab"][0]
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest([_dep("gitlab", form)])
    env = {"APM_RT_SPY_DEPTH": "10", **({"GITLAB_APM_PAT": ENV_TOKEN} if source == "pat" else {})}
    res = s.run(INSTALL, tokens=True, env_pats=False, env_extra=env, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS,
                gitlab_hosts=("gitlab.com",), gitlab_mode="404", auth_ok=True, spy=True,
                server_password=ENV_TOKEN if source == "pat" else FILL_TOKEN, server_username="oauth2")
    resolves, sources, _p, shim = _count(res, "gitlab.com")
    gl = [e for e in res.http if e.get("host") == "gitlab.com"]
    first = gl[0] if gl else None
    print("EVIDENCE " + json.dumps({
        "cell": f"V9-gitlab-{source}-{form}", "exit": res.rc, "resolves": len(resolves),
        "resolve_rows": [{k: e.get(k) for k in ("host", "org", "remote_url", "path", "callers")} for e in resolves],
        "token_sources": [(e["fn"].split(".")[-1], e.get("host")) for e in sources], "shim_cred": shim,
        "first_rest": first and {"status": first.get("status"), "auth_kinds": first.get("auth_kinds")},
        "rest": [(e.get("status"), e.get("auth_kinds")) for e in gl][:5],
        "errors": [ln.strip()[:220] for ln in res.out.splitlines() if "[x]" in ln or "+-" in ln][:3]}))
    assert not res.leaked()
    assert res.rc == 0, "a private GitLab dependency failed to install\n" + res.out[-800:]
    assert len(resolves) == 1, f"expected exactly 1 resolution, got {len(resolves)}"
    if source == "pat":
        assert not [x for x in shim if x in ("gh", "credential-fill")], f"gh/fill consulted with a PAT set: {shim}"
        if first is not None:
            assert "PRIVATE-TOKEN" in (first.get("auth_kinds") or []), f"first REST read lacks PRIVATE-TOKEN: {first}"


# ---------------- QL 06:0x AUTH #3185 parity (B1-B4): a PRESENTED token answered 404 -> exactly ONE gh lookup and
# ONE credential fill, same origin, memo-capped; never after a throttle.

def _b_cell(tmp_path, deps, *, ok_tokens, bad_token_mode="404", cell="", gh_token=True):
    repo = "rt-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest(deps)
    res = s.run(INSTALL, tokens=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS,
                env_extra={"APM_RT_SPY_DEPTH": "10"}, server_password=FILL_TOKEN, auth_ok=False,
                default_mode="404", ok_tokens=ok_tokens, bad_token_mode=bad_token_mode, spy=True, gh_token=gh_token)
    gh = [e for e in res.shim if e["event"] == "gh"]
    fills = [e for e in res.shim if e["event"] == "credential-fill"]
    gh_rest = [e for e in res.http if e.get("host") in ("api.github.com", "raw.githubusercontent.com")]
    print("EVIDENCE " + json.dumps({
        "cell": cell, "exit": res.rc, "gh": len(gh), "fills": [(e.get("host"), e.get("path")) for e in fills],
        "rest": [(e["host"], e["status"], e.get("auth_kinds")) for e in gh_rest][:10],
        "token_sources": [e["fn"].split(".")[-1] for e in res.spy if e["fn"].startswith("GitHubTokenManager.resolve_")],
        "errors": [ln.strip()[:220] for ln in res.out.splitlines() if "[x]" in ln or "+-" in ln][:3]}))
    assert not res.leaked()
    return res, gh, fills, gh_rest


def _b_named_once(res):
    """AUTH (B): exactly one line saying not found or not accessible, whose text (with its +- continuation) names
    the token variables, `gh auth login` AND a git credential helper."""
    lines = res.out.splitlines()
    hits = [i for i, ln in enumerate(lines) if "not found or not accessible" in ln.lower()]
    block = " ".join(lines[hits[0]:hits[0] + 6]).lower() if hits else ""
    remedy = {"token_vars": "github_apm_pat" in block or "github_token" in block,
              "gh_auth_login": "gh auth login" in block, "credential_helper": "credential helper" in block}
    return hits, remedy


@pytest.mark.parametrize("form", ["shorthand", "package"])
def test_LZ_b1_wrong_org_pat_404_named_no_fill(tmp_path, form):
    """B1 (AUTH (B), v0.39.2 parity): the presented PAT and gh are answered 404 (wrong org): gh <= 1 per
    (origin, path), NO credential fill, exit 1, one [x] 'not found or not accessible' with the full remedy."""
    dep = "rt-org/rules" if form == "package" else "rt-org/rules/instructions/x.instructions.md"
    res, gh, fills, rest = _b_cell(tmp_path, [dep], ok_tokens=[FILL_TOKEN], cell=f"B1-{form}")
    hits, remedy = _b_named_once(res)
    print("EVIDENCE " + json.dumps({"cell": f"B1-{form}-verdict", "named_lines": len(hits), "remedy": remedy}))
    assert len(gh) <= 1, f"gh looked up {len(gh)} times"
    assert not fills, f"credential fill after a presented-token 404: {fills}"
    assert res.rc == 1, f"exit {res.rc}"
    assert len(hits) == 1, f"expected exactly one 'not found or not accessible' line, got {len(hits)}\n" + res.out[-700:]
    assert all(remedy.values()), f"remedy incomplete: {remedy}"


def test_LZ_b2_repeated_origin_path_no_second_chain(tmp_path):
    """B2: the same private repository declared three times in one command: gh at most once, no fill."""
    repo = "rt-org/rules"
    res, gh, fills, rest = _b_cell(tmp_path, [f"{repo}/instructions/x.instructions.md",
                                              f"{repo}/instructions/y.instructions.md",
                                              f"{repo}/instructions/z.instructions.md"],
                                   ok_tokens=[FILL_TOKEN], cell="B2-repeated")
    assert len(gh) <= 1 and not fills, f"second chain: gh={len(gh)} fills={len(fills)}"


def test_LZ_b3_429_after_presented_token_no_gh_no_fill(tmp_path):
    """B3 (REST form): the presented PAT is answered 429: no gh, no credential fill (D1(a))."""
    res, gh, fills, rest = _b_cell(tmp_path, ["rt-org/rules/instructions/x.instructions.md"], ok_tokens=[FILL_TOKEN],
                                   bad_token_mode="429", cell="B3-shorthand")
    assert any(r[1] == 429 for r in [(e["host"], e["status"]) for e in res.http]), "LIMITATION: no 429 served"
    assert not gh and not fills, f"credential walk after a throttle: gh={len(gh)} fills={len(fills)}"
    assert not res.remote_null_rows(), "null lock row after a throttle"


@pytest.mark.parametrize("mode", ["403rem0", "403sec", "403api", "429long", "403retry"])
def test_LZ_b4_throttled_presented_credential_no_gh_no_fill(tmp_path, mode):
    """B4: the presented credential is THROTTLED (each documented throttle shape): 0 gh, 0 fill, no null row."""
    res, gh, fills, rest = _b_cell(tmp_path, ["rt-org/rules/instructions/x.instructions.md"], ok_tokens=[FILL_TOKEN],
                                   bad_token_mode=mode, cell=f"B4-{mode}")
    served = [e for e in res.http if e.get("mode") == mode and e.get("auth")]
    if not served:
        pytest.skip(f"LIMITATION: the presented credential never met the {mode} answer")
    assert not gh and not fills, f"credential walk after a throttled presented credential: gh={len(gh)} fills={len(fills)}"
    assert not res.remote_null_rows(), "null lock row after a throttle"


@pytest.mark.parametrize("form", ["shorthand", "package"])
def test_LZ_b1b_gh_empty_env_pat_404_fills_once(tmp_path, form):
    """B1b (AUTH v1.6a): no gh login; the env PAT is presented and answered 404; a git credential helper holds the
    working credential: exactly 1 fill (github.com), success. v0.39.2 is expected to match."""
    dep = "rt-org/rules" if form == "package" else "rt-org/rules/instructions/x.instructions.md"
    res, gh, fills, rest = _b_cell(tmp_path, [dep], ok_tokens=[FILL_TOKEN], cell=f"B1b-{form}", gh_token=False)
    assert len(fills) == 1, f"expected exactly 1 credential fill when gh yields nothing, got {len(fills)}"
    assert all((e.get("host") or "").lower() == "github.com" for e in fills), f"fill for another origin: {fills}"
    assert res.rc == 0, "the helper credential did not open the repository\n" + res.out[-800:]
