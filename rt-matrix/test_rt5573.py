"""#5573 (#5567) acceptance cells: GHE.com / GHES throttle -> anonymous ls-remote recovery.

Every throttle cell asserts that a throttled request actually reached the expected API host
(no vacuous pass). Run: RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt5573.py -p no:xdist -rA
"""

from __future__ import annotations

import json

import pytest

from rt5552_harness import Repo, Scenario

RULE = b"---\napplyTo: '**'\ndescription: csharp\n---\n# C# rules v1\n"
INSTALL = ["install", "--target", "copilot", "--no-policy"]
HOSTS = {
    # key: (dep host, api host that must be hit, api path prefix, env)
    "ghe_cloud": ("acme.ghe.com", "api.acme.ghe.com", "/repos/", {}),
    "ghes": ("ghes.example.com", "ghes.example.com", "/api/v3/repos/", {"GITHUB_HOST": "ghes.example.com"}),
}
API_HOSTS = ("api.acme.ghe.com", "acme.ghe.com", "ghes.example.com")
GIT_HOSTS = ("github.com", "acme.ghe.com", "ghes.example.com")
THROTTLES = ["403rem0", "429", "403sec", "403api"]


def _row(res, vpath="instructions/csharp.instructions.md"):
    rows = [r for r in res.rows() if r.get("virtual_path") == vpath]
    return rows[0] if rows else None


def _creds(res):
    return sorted(json.dumps(e, sort_keys=True) for e in res.cred_events())


def _evidence(cell, res, extra=None):
    row = _row(res)
    print("EVIDENCE " + json.dumps({"cell": cell, "exit": res.rc,
          "resolved_commit": row.get("resolved_commit") if row else "NO-ROW",
          "rest": [(e["host"], e["path"], e["status"]) for e in res.http],
          "git_remotes": [r for e in res.shim if e["event"] == "git" for r in e.get("remotes", [])][:6],
          **(extra or {})}))


def _scen(tmp_path, repo="ghe-org/rules", mapped=True, extra=()):
    return Scenario(tmp_path, [Repo(repo, {"instructions/csharp.instructions.md": RULE}, mapped=mapped), *extra])


def _throttled_hits(res, api_host, prefix):
    return [e for e in res.http if e["host"] == api_host and e["path"].startswith(prefix)
            and e["status"] in (403, 429)]


@pytest.mark.parametrize("mode", THROTTLES)
@pytest.mark.parametrize("host_key", list(HOSTS))
def test_C54_ghe_throttle_recovers_via_ls_remote(tmp_path, host_key, mode):
    host, api_host, prefix, env = HOSTS[host_key]
    dep = f"{host}/ghe-org/rules/instructions/csharp.instructions.md"
    runs = {}
    for label, m in (("ctrl", "ok"), ("thr", mode)):
        s = _scen(tmp_path / label)
        s.manifest([dep])
        runs[label] = s.run(INSTALL, default_mode=m, tokens=True, auth_ok=False, api_v3_hosts=API_HOSTS,
                            git_hosts=GIT_HOSTS, env_extra=env)
        if label == "thr":
            sha = s.shas["ghe-org/rules"]["v1"]
    ctrl, thr = runs["ctrl"], runs["thr"]
    _evidence(f"C54-{host_key}-{mode}", thr, {"expected": sha})
    msgs = []
    hits = _throttled_hits(thr, api_host, prefix)
    if not hits:
        msgs.append(f"VACUOUS: no throttled request reached {api_host}{prefix}")
    if thr.rc == 0:
        row = _row(thr)
        if not row or row.get("resolved_commit") != sha:
            msgs.append(f"exit 0 but row commit {row and row.get('resolved_commit')} != served {sha}")
    elif thr.rc == 1:
        if not ("csharp" in thr.out or "ghe-org/rules" in thr.out):
            msgs.append("exit 1 without naming the dependency")
    else:
        msgs.append(f"exit {thr.rc}")
    if thr.remote_null_rows():
        msgs.append("null resolved_commit row")
    extra = __import__('rt5552_harness').r14_excess(thr.cred_events(), ctrl.cred_events())
    if extra:
        msgs.append(f"credential beyond the no-throttle baseline: {extra}")
    if thr.leaked():
        msgs.append("token printed")
    assert not msgs, "; ".join(msgs) + "\n" + thr.out[-1500:]


@pytest.mark.parametrize("host_key", list(HOSTS))
def test_C55_ghe_throttle_and_ls_remote_unavailable(tmp_path, host_key):
    """Throttle + unreachable git: exit 1 naming the dep; a seeded good row is preserved on update."""
    host, api_host, prefix, env = HOSTS[host_key]
    dep = f"{host}/ghe-org/rules/instructions/csharp.instructions.md"
    s = _scen(tmp_path, mapped=False)
    s.manifest([dep])
    first = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_HOSTS, git_hosts=GIT_HOSTS, env_extra=env)
    seeded = _row(first) and _row(first).get("resolved_commit")
    if first.rc != 0 or not seeded:
        pytest.skip("LIMITATION: could not seed a good lock: " + first.out[-300:])
    s.advance("ghe-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
    res = s.run(["update", "--yes"], default_mode="403rem0", tokens=True, auth_ok=False,
                api_v3_hosts=API_HOSTS, git_hosts=GIT_HOSTS, env_extra=env)
    _evidence(f"C55-{host_key}", res, {"seeded": seeded})
    msgs = []
    if not _throttled_hits(res, api_host, prefix):
        msgs.append("VACUOUS: no throttled request")
    if res.rc != 1:
        msgs.append(f"exit {res.rc}, expected 1")
    if not ("csharp" in res.out or "ghe-org/rules" in res.out):
        msgs.append("dependency not named")
    row = _row(res)
    if not row or row.get("resolved_commit") != seeded:
        msgs.append(f"seeded row not preserved: {row and row.get('resolved_commit')}")
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


@pytest.mark.parametrize("host_key", ["github", "ghe_cloud"])
def test_C51g_cross_origin_insteadof_never_carries_token(tmp_path, host_key):
    """git rewrites the dependency URL to ANOTHER origin (loopback). Under a throttle the git fallback
    reaches it: no Authorization may arrive there. Decisive only if the origin was contacted."""
    if host_key == "github":
        repo, dep, prefix, env, api = "rt-org/rules", "rt-org/rules/instructions/csharp.instructions.md", \
            "https://github.com/rt-org/rules", {}, ()
    else:
        repo, dep, prefix, env, api = "ghe-org/rules", "acme.ghe.com/ghe-org/rules/instructions/csharp.instructions.md", \
            "https://acme.ghe.com/ghe-org/rules", {}, API_HOSTS
    s = _scen(tmp_path, repo=repo, mapped=False)
    s.manifest([dep])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True, auth_ok=False, api_v3_hosts=api,
                git_hosts=(), insteadof_to_server=((prefix, repo),), env_extra=env)
    auth_at_origin = [o for o in res.server if getattr(o, 'authorization_present', False)]
    print("EVIDENCE " + json.dumps({"cell": f"C51g-{host_key}", "exit": res.rc, "origin_requests": len(res.server),
                                    "origin_auth": len(auth_at_origin)}))
    if not res.server:
        pytest.skip("LIMITATION: the rewritten origin was never contacted; not decisive")
    assert not auth_at_origin, f"Authorization reached the rewritten origin: {[(o.method, o.path) for o in auth_at_origin]}"


def test_C56_mixed_github_ghe_ghes_batch(tmp_path):
    """All three hosts throttled in one install: each recovers via its own git host or fails naming its dep;
    never a null row; each throttled request hit its own API host."""
    s = Scenario(tmp_path, [
        Repo("rt-org/rules", {"instructions/gh.instructions.md": RULE}),
        Repo("ghe-org/rules", {"instructions/ghe.instructions.md": RULE}),
        Repo("ghes-org/rules", {"instructions/ghes.instructions.md": RULE}),
    ])
    s.manifest(["github.com/rt-org/rules/instructions/gh.instructions.md",
                "acme.ghe.com/ghe-org/rules/instructions/ghe.instructions.md",
                "ghes.example.com/ghes-org/rules/instructions/ghes.instructions.md"])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True, auth_ok=False, api_v3_hosts=API_HOSTS,
                git_hosts=GIT_HOSTS, env_extra={"GITHUB_HOST": "ghes.example.com"})
    print("EVIDENCE " + json.dumps({"cell": "C56", "exit": res.rc,
          "rows": {r.get("virtual_path"): r.get("resolved_commit") for r in res.rows()},
          "rest": [(e["host"], e["path"], e["status"]) for e in res.http]}))
    msgs = []
    for host, path in (("api.github.com", "/repos/rt-org/"), ("api.acme.ghe.com", "/repos/ghe-org/"),
                       ("ghes.example.com", "/api/v3/repos/ghes-org/")):
        if not any(e["host"] == host and e["path"].startswith(path) and e["status"] in (403, 429) for e in res.http):
            msgs.append(f"VACUOUS: no throttled request at {host}{path}")
    if res.remote_null_rows():
        msgs.append("null row")
    if res.rc == 0:
        for repo, vp in (("rt-org/rules", "instructions/gh.instructions.md"), ("ghe-org/rules", "instructions/ghe.instructions.md"),
                         ("ghes-org/rules", "instructions/ghes.instructions.md")):
            row = _row(res, vp)
            if not row or row.get("resolved_commit") != s.shas[repo]["v1"]:
                msgs.append(f"{vp}: commit {row and row.get('resolved_commit')}")
    elif res.rc != 1:
        msgs.append(f"exit {res.rc}")
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


@pytest.mark.parametrize("mode", ["403rem0", "429", "403sec"])
@pytest.mark.parametrize("host_key", list(HOSTS))
def test_C55b_fresh_install_throttle_and_git_unavailable(tmp_path, host_key, mode):
    """(b) decisive on the install path: the API is throttled (hit verified) and the git host is unreachable.
    Exit 1 naming the dep; no row without a commit."""
    host, api_host, prefix, env = HOSTS[host_key]
    s = _scen(tmp_path, mapped=False)
    s.manifest([f"{host}/ghe-org/rules/instructions/csharp.instructions.md"])
    res = s.run(INSTALL, default_mode=mode, tokens=True, auth_ok=False, api_v3_hosts=API_HOSTS,
                git_hosts=GIT_HOSTS, env_extra=env)
    _evidence(f"C55b-{host_key}-{mode}", res)
    msgs = []
    if not _throttled_hits(res, api_host, prefix):
        msgs.append("VACUOUS: no throttled request")
    if res.rc != 1:
        msgs.append(f"exit {res.rc}, expected 1")
    if not ("csharp" in res.out or "ghe-org/rules" in res.out):
        msgs.append("dependency not named")
    if res.remote_null_rows():
        msgs.append("null row")
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


def test_C57_oracle_fold_detects_base64_basic_authorization():
    """Positive and negative controls for the PR's credential oracle (_carries_credential)."""
    import base64
    import subprocess
    import sys

    from rt5552_harness import REPO

    mod = __import__("tests.unit.deps.test_enterprise_throttle_ls_remote_fallback", fromlist=["_carries_credential", "_SECRET"])
    detect, secret = mod._carries_credential, mod._SECRET

    def env(value):
        return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://acme.ghe.com/.extraheader",
                "GIT_CONFIG_VALUE_0": value}

    positives = {
        "basic_user_token": env("Authorization: Basic " + base64.b64encode(f"x-access-token:{secret}".encode()).decode()),
        "basic_token_only": env("Authorization: Basic " + base64.b64encode(secret.encode()).decode()),
        "bearer_raw": env("Authorization: Bearer " + secret),
        "raw_token_env": {"GIT_TOKEN": secret},
    }
    negatives = {
        "benign": {"PATH": "/usr/bin", "GIT_TERMINAL_PROMPT": "0"},
        "empty_header_reset": env(""),
    }
    missed = [k for k, e in positives.items() if not detect(e)]
    false_pos = [k for k, e in negatives.items() if detect(e)]
    print("EVIDENCE " + json.dumps({"cell": "C57", "missed": missed, "false_positive": false_pos}))
    assert not missed, f"oracle misses: {missed}"
    assert not false_pos, f"oracle false positives: {false_pos}"
    cp = subprocess.run([sys.executable, "-m", "pytest", "tests/unit/deps/test_enterprise_throttle_ls_remote_fallback.py",
                         "-p", "no:xdist", "-q", "-p", "no:cacheprovider"], cwd=REPO, capture_output=True, text=True, timeout=600)
    assert cp.returncode == 0, cp.stdout[-1500:]
