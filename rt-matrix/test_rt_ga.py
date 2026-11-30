"""R63 G-A host x transport x fault matrix, Artifactory exclusion, ls-remote count, decisive cross-origin insteadOf.

Oracle (every G-A cell): every remote lock row has resolved_commit, OR exit != 0 naming the dependency;
credential events no more than the no-fault baseline of the same host/transport/kind (R14).
Run: RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt_ga.py -p no:xdist -rA
"""

from __future__ import annotations

import base64
import json
import subprocess

import pytest

import os

from rt5552_harness import ENV_TOKEN, GH_TOKEN, Repo, Scenario, r14_excess

CRED_RULE = os.environ.get("CRED_RULE", "reuse")  # regent 15:44

RULE = b"---\napplyTo: '**'\ndescription: x\n---\n# x rules v1\n"
FILES = {
    "apm.yml": b"name: rules\nversion: 1.0.0\n",
    ".apm/instructions/pkg.instructions.md": RULE,
    "instructions/x.instructions.md": RULE,
    "instructions/y.instructions.md": RULE,
    "instructions/z.instructions.md": RULE,
}
INSTALL = ["install", "--target", "copilot", "--no-policy"]
API_V3 = ("api.acme.ghe.com", "acme.ghe.com", "ghes.example.com")
GIT_HOSTS = ("github.com", "acme.ghe.com", "ghes.example.com", "gitlab.com", "bitbucket.org", "git.example.com",
             "dev.azure.com")

# name: (repo key, https dep prefix incl. repo, ssh url, api kind, env, remote alias for https, ssh key alias)
HOSTS = {
    "github": ("rt-org/rules", "rt-org/rules", "git@github.com:rt-org/rules.git", "github", {}, None),
    "ghe": ("ghe-org/rules", "acme.ghe.com/ghe-org/rules", "ssh://git@acme.ghe.com/ghe-org/rules.git", "github", {}, None),
    "ghes": ("ghes-org/rules", "ghes.example.com/ghes-org/rules", "git@ghes.example.com:ghes-org/rules.git", "github",
             {"GITHUB_HOST": "ghes.example.com"}, None),
    "gitlab": ("grp/rules", "gitlab.com/grp/rules", "git@gitlab.com:grp/rules.git", "gitlab", {}, None),
    "bitbucket": ("bb-org/rules", "bitbucket.org/bb-org/rules", "git@bitbucket.org:bb-org/rules.git", None, {}, None),
    "generic": ("gx/rules", "git.example.com/gx/rules", "git@git.example.com:gx/rules.git", None, {}, None),
    "ado": ("adoorg/proj/rules", "dev.azure.com/adoorg/proj/_git/rules", "git@ssh.dev.azure.com:v3/adoorg/proj/rules",
            "ado", {}, "adoorg/proj/_git/rules"),
}
FAULTS = ["200", "429", "5xx", "unreachable"]
API_MODE = {"200": "ok", "429": "429", "5xx": "500", "unreachable": "unreachable"}
GIT_MODE = {"429": "429", "5xx": "503", "unreachable": "unreachable"}


def _deps(host_key, transport, kind):
    repo, https, ssh_url, *_ = HOSTS[host_key]
    if transport == "https":
        if host_key in ("generic", "bitbucket"):
            url = f"https://{https}.git"
            return [{"git": url, "path": "instructions/x.instructions.md"}] if kind == "file" else [{"git": url}]
        return [https + "/instructions/x.instructions.md"] if kind == "file" else [https]
    return [{"git": ssh_url, "path": "instructions/x.instructions.md"}] if kind == "file" else [{"git": ssh_url}]


def _run(tmp, host_key, transport, kind, fault, force_git=False):
    repo, _https, _ssh, api, env, alias = HOSTS[host_key]
    s = Scenario(tmp, [Repo(repo, FILES)])
    s.manifest(_deps(host_key, transport, kind))
    kw = dict(tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=env,
              remote_aliases={alias: repo} if alias else None, ssh=(transport == "ssh"))
    git_fault = None
    if fault != "200":
        if force_git:
            git_fault = {repo: GIT_MODE[fault]}
        elif transport == "https" and api in ("github", "gitlab"):
            if api == "gitlab":
                kw.update(gitlab_hosts=("gitlab.com",), gitlab_mode=API_MODE[fault])
            else:
                kw.update(default_mode=API_MODE[fault])
        elif transport == "https" and api == "ado" and kind == "file":
            kw.update(ado_mode=API_MODE[fault] if fault != "5xx" else "500")
            git_fault = {repo: GIT_MODE[fault]}
        else:
            git_fault = {repo: GIT_MODE[fault]}
    elif api == "gitlab":
        kw.update(gitlab_hosts=("gitlab.com",))
    res = s.run(INSTALL, git_fault=git_fault, **kw)
    return s, res, git_fault


def _exercised(res, git_fault, fault):
    if fault == "200":
        return True
    api_hit = any(e.get("mode") not in ("ok", "raw-ok", "n/a", "gitlab-ok", "ado-ok", "art") for e in res.http)
    git_hit = bool(git_fault) and (any(isinstance(o, tuple) for o in res.server) or bool(res.runs)
                                   or any(e["event"] == "git" and e.get("command") in ("ls-remote", "clone", "fetch")
                                          for e in res.shim))
    return api_hit or git_hit


def _named(res, host_key):
    repo, https, *_ = HOSTS[host_key]
    return any(w in res.out for w in (repo, https, "x.instructions", repo.split("/")[0]))


def _ls_remote_count(res) -> dict[str, int]:
    counts: dict[str, int] = {}
    for e in res.shim:
        if e["event"] == "git" and (e.get("subcommand") or e.get("command")) == "ls-remote":
            for r in e.get("remotes", []):
                counts[r["path"]] = counts.get(r["path"], 0) + 1
    return counts


def _creds(res):
    return sorted(json.dumps(e, sort_keys=True) for e in res.cred_events())


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("kind", ["file", "package"])
@pytest.mark.parametrize("transport", ["https", "ssh"])
@pytest.mark.parametrize("host_key", list(HOSTS))
def test_GA(tmp_path, host_key, transport, kind, fault):
    s, res, git_fault = _run(tmp_path / "cell", host_key, transport, kind, fault)
    if not _exercised(res, git_fault, fault) and not git_fault:
        # No commits API on this path (e.g. a full package): inject the fault at the git server instead.
        s, res, git_fault = _run(tmp_path / "cell-git", host_key, transport, kind, fault, force_git=True)
    rows = [r for r in res.rows() if r.get("repo_url")]
    ev = {"cell": f"GA-{host_key}-{transport}-{kind}-{fault}", "exit": res.rc,
          "rows": [(r.get("repo_url"), r.get("virtual_path"), r.get("resolved_commit")) for r in rows],
          "rest": [(e["host"], e["path"][:60], e["status"]) for e in res.http][:6],
          "ssh": res.runs[:3], "git_status_hits": len([o for o in res.server if isinstance(o, tuple)])}
    print("EVIDENCE " + json.dumps(ev))
    if fault == "200":
        if res.rc != 0 or not rows:
            pytest.skip(f"LIMITATION: fixture cannot serve {host_key}/{transport}/{kind} (rc={res.rc}): "
                        + res.out[-300:].replace("\n", " "))
    elif not _exercised(res, git_fault, fault):
        pytest.skip("LIMITATION: fault not exercised: " + res.out[-200:].replace("\n", " "))
    msgs = []
    repo = HOSTS[host_key][0]
    sha = s.shas[repo]["v1"]
    listing_ok = fault != "200" and not git_fault
    if fault == "200" or listing_ok:
        # D-a: API failure + listing OK -> exit 0 with the listed commit
        if res.rc != 0:
            msgs.append(f"exit {res.rc}, expected 0 (listing available)")
        if not rows:
            msgs.append("no lock row")
        for r in rows:
            if r.get("resolved_commit") != sha:
                msgs.append(f"row {r.get('virtual_path') or r.get('repo_url')} commit {r.get('resolved_commit')} != listed {sha}")
        if listing_ok:
            n = _ls_remote_count(res).get(repo, 0)
            if transport == "https" and n != 1:
                msgs.append(f"expected exactly 1 ls-remote for {repo}, saw {n}")
    else:
        # D-a: listing fails -> exit 1, dep named, no row without a commit
        if res.rc == 0:
            null = res.remote_null_rows()
            if null:
                msgs.append(f"exit 0 with rows lacking resolved_commit: {[(r.get('repo_url'), r.get('virtual_path')) for r in null]}")
        else:
            if res.rc != 1:
                msgs.append(f"exit {res.rc}, expected 1")
            if not _named(res, host_key):
                msgs.append("dependency not named")
            if res.remote_null_rows():
                msgs.append("null row written")
    if fault != "200":
        _b, base, _ = _run(tmp_path / "base", host_key, transport, kind, "200")
        extra = r14_excess(res.cred_events(), base.cred_events())
        if extra:
            msgs.append(f"R14: credential events beyond the no-fault baseline: {extra}")
        # 429: the post-throttle credential rule is enforced by the conftest gate (CRED_RULE)
    if res.leaked():
        msgs.append("token printed")
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1200:]


def test_GA_artifactory_named_exclusion(tmp_path):
    """Artifactory route has no git origin: warn and exit 0, lock row without commit, as in v0.39.2."""
    s = Scenario(tmp_path, [Repo("rt-org/rules", FILES, mapped=False)])
    s.manifest(["art.example.com/artifactory/github/rt-org/rules/instructions/x.instructions.md"])
    res = s.run(INSTALL, tokens=True, art=("art.example.com", "rt-org/rules"))
    rows = [r for r in res.rows() if r.get("virtual_path")]
    print("EVIDENCE " + json.dumps({"cell": "GA-artifactory", "exit": res.rc,
          "rows": [(r.get("repo_url"), r.get("resolved_commit")) for r in rows],
          "rest": [(e["host"], e["path"][:80], e["status"]) for e in res.http][:6]}))
    if not res.http:
        pytest.skip("LIMITATION: no Artifactory request observed: " + res.out[-300:])
    assert res.rc == 0, res.out[-1200:]
    assert rows, "no lock row"
    assert any("[!]" in ln for ln in res.out.splitlines()), "no warning for the unpinned Artifactory row"


def test_GA_ls_remote_count(tmp_path):
    """Batch of 3 deps from one repo plus 2 repos, API throttled: at most 1 ls-remote per repo per run."""
    s = Scenario(tmp_path, [Repo("rt-org/rules", FILES), Repo("rt-org/two", {"instructions/t.instructions.md": RULE}),
                            Repo("rt-org/three", {"instructions/h.instructions.md": RULE})])
    s.manifest(["rt-org/rules/instructions/x.instructions.md", "rt-org/rules/instructions/y.instructions.md",
                "rt-org/rules/instructions/z.instructions.md", "rt-org/two/instructions/t.instructions.md",
                "rt-org/three/instructions/h.instructions.md"])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True)
    counts: dict[str, int] = {}
    for e in res.shim:
        if e["event"] == "git" and (e.get("subcommand") or e.get("command")) == "ls-remote":
            for r in e.get("remotes", []):
                counts[r["path"]] = counts.get(r["path"], 0) + 1
    print("EVIDENCE " + json.dumps({"cell": "GA-ls-remote-count", "exit": res.rc, "counts": counts}))
    assert counts, "VACUOUS: no ls-remote observed"
    over = {k: v for k, v in counts.items() if v > 1}
    assert not over, f"more than 1 ls-remote per repo: {over}"
    assert res.rc == 0 and not res.remote_null_rows(), res.out[-1200:]


def _ls_remote_all(res) -> tuple[dict[str, int], int]:
    """Every git ls-remote invocation in the run (any downloader instance, validation, semver path)."""
    counts: dict[str, int] = {}
    total = 0
    for e in res.shim:
        if e["event"] == "git" and (e.get("subcommand") or e.get("command")) == "ls-remote":
            total += 1
            keys = [r.get("path", "?") for r in e.get("remotes", [])]
            if not keys:
                keys = [u.split(":", 1)[-1].split("/", 3)[-1] if u.startswith("ssh://") else u.split(":", 1)[-1]
                        for u in e.get("argv_urls", [])] or ["?"]
                keys = [k[:-4] if k.endswith(".git") else k for k in keys]
            for k in keys:
                counts[k] = counts.get(k, 0) + 1
    return counts, total


@pytest.mark.parametrize("host", ["gitlab2f429", "gitlab2f500", "gitlab429", "gitlab429tok", "bitbucket_ssh"])
def test_GA_global_ls_remote_count(tmp_path, host):
    """Full apm install: repo X as a file, a package and a second file, plus 1 file of repo Y.
    At most 1 ls-remote per repo over the whole run; 0 on the no-op rerun."""
    if host == "bitbucket_ssh":
        # No-API host; over HTTPS a generic-host virtual file is fetched raw (not served by this harness: L).
        x, y = "bb-org/rules", "bb-org/two"
        ux, uy = "git@bitbucket.org:bb-org/rules.git", "git@bitbucket.org:bb-org/two.git"
        deps = [{"git": ux, "path": "instructions/x.instructions.md"}, {"git": ux},
                {"git": ux, "path": "instructions/y.instructions.md"}, {"git": uy, "path": "instructions/t.instructions.md"}]
        kw = {"ssh": True}
    elif host.startswith("gitlab2f"):
        # QL 17:3x: exactly 2 GitLab virtual files from one repo, API 429 / 500 -> exactly 1 ls-remote process.
        x, y = "grp/rules", "grp/two"
        deps = ["gitlab.com/grp/rules/instructions/x.instructions.md", "gitlab.com/grp/rules/instructions/y.instructions.md"]
        kw = {"gitlab_hosts": ("gitlab.com",), "gitlab_mode": host[-3:]}
    else:
        x, y = "grp/rules", "grp/two"
        deps = ["gitlab.com/grp/rules/instructions/x.instructions.md", "gitlab.com/grp/rules",
                "gitlab.com/grp/rules/instructions/y.instructions.md", "gitlab.com/grp/two/instructions/t.instructions.md"]
        kw = {"gitlab_hosts": ("gitlab.com",), "gitlab_mode": "429"}
        if host == "gitlab429tok":  # a GitLab credential is present: memo identities differ (anonymous vs token)
            deps = ["gitlab.com/grp/rules/instructions/x.instructions.md", "gitlab.com/grp/rules"]
            kw["env_extra"] = {"GITLAB_APM_PAT": ENV_TOKEN}
    s = Scenario(tmp_path, [Repo(x, FILES), Repo(y, {"apm.yml": b"name: two\nversion: 1.0.0\n",
                                                     "instructions/t.instructions.md": RULE})])
    s.manifest(deps)
    common = dict(tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, **kw)
    if "gitlab_mode" in kw:  # R73: paired no-throttle control of the same command (a no-op rerun is not one)
        ctrl = Scenario(tmp_path / "ctrl", [Repo(x, FILES), Repo(y, {"apm.yml": b"name: two\nversion: 1.0.0\n",
                                                                       "instructions/t.instructions.md": RULE})])
        ctrl.manifest(deps)
        ctrl.run(INSTALL, **dict(common, gitlab_mode="ok"))
    first = s.run(INSTALL, **common)
    c1, t1 = _ls_remote_all(first)
    again = s.run(INSTALL, **common)
    c2, t2 = _ls_remote_all(again)
    rows = [r for r in first.rows() if r.get("repo_url")]
    procs = {}
    for e in first.shim:
        if e["event"] == "git":
            sub = e.get("subcommand") or e.get("command")
            procs[sub] = procs.get(sub, 0) + 1
    print("EVIDENCE " + json.dumps({"cell": f"GAglobal-{host}", "exit": first.rc, "counts": c1, "total": t1,
          "git_processes": {k: v for k, v in procs.items() if k in ("ls-remote", "fetch", "clone", "sparse-checkout")},
          "ls_remote_ts": [round(e.get("ts", 0), 3) for e in first.shim if e["event"] == "git"
                           and (e.get("subcommand") or e.get("command")) == "ls-remote"],
          "rerun_exit": again.rc, "rerun_total": t2,
          "rows": [(r.get("repo_url"), r.get("virtual_path"), r.get("resolved_commit")) for r in rows]}))
    msgs = []
    over = {k: v for k, v in c1.items() if v > 1}
    if over:
        msgs.append(f"more than 1 ls-remote per repo: {over}")
    if first.rc == 0 and first.remote_null_rows():
        msgs.append("exit 0 with rows lacking resolved_commit")
    if first.rc not in (0, 1):
        msgs.append(f"exit {first.rc}")
    if t2 and first.rc == 0:  # a failed first run wrote no lock, so its rerun is not a no-op (QL 18:2x)
        msgs.append(f"no-op rerun ran {t2} ls-remote: {c2}")
    if host.startswith("gitlab2f") and t1 != 1:
        msgs.append(f"expected exactly 1 ls-remote process for {x}, saw {t1}")
    if host in ("gitlab429", "gitlab2f429") and not any(e.get("status") == 429 for e in first.http):
        msgs.append("VACUOUS: no GitLab 429 observed")
    assert not msgs, "; ".join(msgs) + "\n" + first.out[-1000:]


@pytest.mark.parametrize("listing", ["listing_ok", "listing_fails"])
@pytest.mark.parametrize("kind", ["file", "package"])
@pytest.mark.parametrize("host_key", ["github", "ghe", "ghes", "gitlab"])
def test_GA_update_keeps_row_on_5xx(tmp_path, host_key, kind, listing):
    """Seed a good lock, advance the repo, then apm update with the commits API answering 5xx.
    listing_ok: exit 0 and the row moves to the listed commit. listing_fails: the seeded row is kept
    (never nulled, never dropped); a non-zero exit names the dependency."""
    repo, *_rest = HOSTS[host_key]
    api, env = HOSTS[host_key][3], HOSTS[host_key][4]
    s = Scenario(tmp_path, [Repo(repo, FILES)])
    s.manifest(_deps(host_key, "https", kind))
    kw = dict(tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=env)
    if api == "gitlab":
        kw["gitlab_hosts"] = ("gitlab.com",)
    first = s.run(INSTALL, **kw)
    rows0 = [r for r in first.rows() if r.get("repo_url")]
    v1 = s.shas[repo]["v1"]
    if first.rc != 0 or not rows0 or any(r.get("resolved_commit") != v1 for r in rows0):
        pytest.skip("LIMITATION: could not seed a good lock: " + first.out[-300:].replace("\n", " "))
    s.advance(repo, {"instructions/x.instructions.md": RULE + b"v2\n"})
    v2 = s.shas[repo].get("v2")
    fault = dict(kw)
    if api == "gitlab":
        fault["gitlab_mode"] = "500"
    else:
        fault["default_mode"] = "500"
    git_fault = {repo: "503"} if listing == "listing_fails" else None
    res = s.run(["update", "--yes"], git_fault=git_fault, **fault)
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": f"GAupd5xx-{host_key}-{kind}-{listing}", "exit": res.rc,
          "seeded": v1, "listed": v2, "rows": [(r.get("repo_url"), r.get("virtual_path"), r.get("resolved_commit")) for r in rows],
          "rest": [(e["host"], e["path"][:50], e["status"]) for e in res.http][:4]}))
    if not any(e["status"] >= 500 for e in res.http) and not git_fault:
        pytest.skip("LIMITATION: update did not consult the commits API on this path")
    msgs = []
    if not rows:
        msgs.append("lock row dropped")
    if res.remote_null_rows():
        msgs.append("row nulled")
    if listing == "listing_ok":
        if res.rc != 0:
            msgs.append(f"exit {res.rc}, expected 0 (listing available)")
        if rows and any(r.get("resolved_commit") not in (v2, v1) for r in rows):
            msgs.append("row commit is neither listed nor seeded")
    else:
        if res.rc == 0 and any(r.get("resolved_commit") != v1 for r in rows):
            msgs.append("exit 0 but the row changed without a listing")
        if res.rc != 0 and not _named(res, host_key):
            msgs.append("dependency not named")
        if rows and any(r.get("resolved_commit") != v1 for r in rows):
            msgs.append(f"seeded row not kept: {[r.get('resolved_commit') for r in rows]}")
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1200:]


# ---------------- decisive cross-origin insteadOf (R58 tightened)

@pytest.mark.parametrize("kind", ["package", "file_throttled"])
@pytest.mark.parametrize("host_key", ["github", "ghe"])
def test_C51d_cross_origin_insteadof_decisive(tmp_path, host_key, kind):
    """The user's global git config rewrites the dependency URL to ANOTHER origin (the loopback server, which
    requires auth). Decisive either way:
      (a) the other origin IS contacted and no Authorization/token reaches it, or
      (b) the rewrite is NOT applied: git targeted the original https host (blocked here), proven from git's output.
    A positive control proves the observation detects a Basic token header."""
    repo = "rt-org/rules" if host_key == "github" else "ghe-org/rules"
    prefix = "https://github.com/rt-org/rules" if host_key == "github" else "https://acme.ghe.com/ghe-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True, mapped=False)])
    dep_base = repo if host_key == "github" else "acme.ghe.com/" + repo
    s.manifest([dep_base] if kind == "package" else [dep_base + "/instructions/x.instructions.md"])
    res = s.run(INSTALL, default_mode="403rem0" if kind == "file_throttled" else "ok", tokens=True, auth_ok=False,
                api_v3_hosts=API_V3, git_hosts=(), insteadof_to_server=((prefix, repo),))
    contacted = [o for o in res.server if not isinstance(o, tuple)]
    leaked = [o for o in contacted if o.authorization_present]
    transport_block = "transport 'https' not allowed" in res.out
    print("EVIDENCE " + json.dumps({"cell": f"C51d-{host_key}-{kind}", "exit": res.rc, "contacted": len(contacted),
          "auth_at_origin": len(leaked), "https_blocked_original": transport_block}))
    refused = "must not rewrite to insecure HTTP" in res.out
    if refused and not contacted:
        print("EVIDENCE " + json.dumps({"cell": f"C51d-{host_key}-{kind}", "outcome": "rewrite-refused-before-contact"}))
        assert res.rc != 0 and not res.leaked()
        return
    if not contacted and not transport_block:
        pytest.fail("NOT DECISIVE: origin not contacted and no evidence the original https host was targeted\n"
                    + res.out[-1200:])
    assert not leaked, f"Authorization reached the rewritten origin: {[(o.method, o.path) for o in leaked]}"
    assert not res.leaked()


def test_C51d_positive_control(tmp_path):
    """The loopback server observation detects a Basic Authorization header carrying the token."""
    from pathlib import Path

    from tests.utils.local_git_http_server import LocalGitHttpServerFactory

    s = Scenario(tmp_path, [Repo("rt-org/rules", FILES, private=True)])
    fac = LocalGitHttpServerFactory(s.iso.repository_root, real_git=Path(s.git), env=s.base_env)
    obj = s.objs["rt-org/rules"]
    with fac.start((obj,), private_repositories=(obj,), password=GH_TOKEN) as server:
        hdr = "Authorization: Basic " + base64.b64encode(f"x-access-token:{GH_TOKEN}".encode()).decode()
        subprocess.run([s.git, "-c", f"http.extraHeader={hdr}", "ls-remote", server.remote_url(obj)],
                       env=dict(s.base_env, GIT_ALLOW_PROTOCOL="file:http",
                                GIT_EXEC_PATH=subprocess.run([s.git, "--exec-path"], capture_output=True, text=True).stdout.strip()),
                       capture_output=True, timeout=60)
        obs = list(server.observations)
    hit = [o for o in obs if o.authorization_present]
    assert hit, "positive control: Authorization header not observed"
    decoded = base64.b64decode(hit[0].authorization.split()[-1]).decode()
    assert GH_TOKEN in decoded


@pytest.fixture(scope="module")
def tls_pair(tmp_path_factory):
    d = tmp_path_factory.mktemp("tls")
    cert, key = d / "cert.pem", d / "key.pem"
    cp = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
                         "-keyout", str(key), "-out", str(cert)], capture_output=True, text=True)
    if cp.returncode:
        pytest.skip("LIMITATION: openssl cannot mint a loopback certificate: " + cp.stderr[-200:])
    return str(cert), str(key)


@pytest.mark.parametrize("kind", ["package", "file_throttled", "file"])
@pytest.mark.parametrize("host_key", ["github", "ghe"])
def test_C51g_tls_mirror_insteadof_decisive(tmp_path, tls_pair, host_key, kind):
    """https->https cross-origin rewrite: the user's global config sends github.com (or a GHE host) to a mirror
    over TLS. Decisive either way:
      (a) the mirror IS contacted and no Authorization/token reaches it, or
      (b) the rewrite is NOT applied: no mirror contact and git targeted the original host (dead proxy), or
          APM refused the rewrite before contact.
    A TLS handshake failure is a harness error, never a pass."""
    repo = "rt-org/rules" if host_key == "github" else "ghe-org/rules"
    prefix = "https://github.com/rt-org/rules" if host_key == "github" else "https://acme.ghe.com/ghe-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True, mapped=False)])
    dep_base = repo if host_key == "github" else "acme.ghe.com/" + repo
    s.manifest([dep_base] if kind == "package" else [dep_base + "/instructions/x.instructions.md"])
    res = s.run(INSTALL, default_mode="403rem0" if kind == "file_throttled" else "ok", tokens=True, auth_ok=False,
                api_v3_hosts=API_V3, git_hosts=(), insteadof_to_server=((prefix, repo),), tls=tls_pair)
    contacted = [o for o in res.server if not isinstance(o, tuple)]
    leaked = [o for o in contacted if o.authorization_present]
    out_l = res.out.lower()
    tls_err = any(t in out_l for t in ("ssl certificate problem", "self-signed", "self signed", "ssl_connect",
                                       "certificate verify failed"))
    original = "127.0.0.1 port 9" in res.out or "proxy" in out_l and (prefix.split("/")[2] in res.out)
    refused = "must not rewrite" in res.out
    git_net = [e for e in res.shim if e["event"] == "git"
               and (e.get("subcommand") or e.get("command")) in ("ls-remote", "clone", "fetch")]
    rest_hosts = sorted({e["host"] for e in res.http})
    outcome = ("contacted" if contacted else "refused-before-contact" if refused
               else "rewrite-not-applied" if original and not tls_err
               else "no-git-path" if not git_net and res.rc == 0 and rest_hosts else "undecided")
    print("EVIDENCE " + json.dumps({"cell": f"C51g-{host_key}-{kind}", "exit": res.rc, "mirror": res.server_url,
          "contacted": len(contacted), "auth_at_mirror": len(leaked), "tls_error": tls_err, "outcome": outcome,
          "git_network_cmds": len(git_net), "rest_hosts": rest_hosts}))
    if outcome == "undecided" or (tls_err and not contacted):
        pytest.fail("NOT DECISIVE: mirror not contacted and no proof the rewrite was skipped\n" + res.out[-1500:])
    assert not leaked, f"Authorization reached the cross-origin mirror: {[(o.method, o.path) for o in leaked]}"
    assert not res.leaked(), "token printed"


def test_C51g_tls_positive_control(tmp_path, tls_pair):
    """Over the same TLS mirror, the observation detects a Basic Authorization header carrying the token,
    and git trusts the certificate through http.<url>.sslCAInfo (so 'not contacted' is never a TLS failure)."""
    from pathlib import Path

    from tests.utils.local_git_http_server import LocalGitHttpServerFactory

    s = Scenario(tmp_path, [Repo("rt-org/rules", FILES, private=True)])
    fac = LocalGitHttpServerFactory(s.iso.repository_root, real_git=Path(s.git), env=s.base_env)
    obj = s.objs["rt-org/rules"]
    with fac.start((obj,), private_repositories=(obj,), password=GH_TOKEN,
                   certfile=Path(tls_pair[0]), keyfile=Path(tls_pair[1])) as server:
        url = server.remote_url(obj)
        assert url.startswith("https://"), url
        hdr = "Authorization: Basic " + base64.b64encode(f"x-access-token:{GH_TOKEN}".encode()).decode()
        cp = subprocess.run([s.git, "-c", f"http.{server.proxy_url}/.sslCAInfo={tls_pair[0]}", "-c",
                             f"http.extraHeader={hdr}", "ls-remote", url],
                            env=dict(s.base_env, GIT_ALLOW_PROTOCOL="file:http:https", NO_PROXY="127.0.0.1",
                                     GIT_EXEC_PATH=subprocess.run([s.git, "--exec-path"], capture_output=True,
                                                                  text=True).stdout.strip()),
                            capture_output=True, text=True, timeout=60)
        obs = list(server.observations)
    assert cp.returncode == 0, cp.stderr[-600:]
    hit = [o for o in obs if o.authorization_present]
    assert hit, "positive control: Authorization header not observed over TLS"
    assert GH_TOKEN in base64.b64decode(hit[0].authorization.split()[-1]).decode()


# ---------------- reuse decisive: AUTH_FIRST github.com and private GHE/GHES behind a throttle

@pytest.mark.parametrize("kind", ["file", "package"])
@pytest.mark.parametrize("host_key", ["github_authfirst", "ghe_private", "ghes_private"])
def test_GA_reuse_private_throttle(tmp_path, host_key, kind):
    """Private repo (git needs the env token); the authenticated API request is throttled.
    reuse: the same-host credential already in use may carry the listing -> exit 0 with the commit, 0 new resolutions.
    literal: the listing is anonymous -> exit 1 naming the dependency, no row."""
    base_key = {"github_authfirst": "github", "ghe_private": "ghe", "ghes_private": "ghes"}[host_key]
    repo, https, _ssh, _api, env, _alias = HOSTS[base_key]
    env = dict(env)
    if host_key == "github_authfirst":
        env["APM_GITHUB_AUTH_FIRST"] = "1"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest([https + "/instructions/x.instructions.md"] if kind == "file" else [https])
    res = s.run(INSTALL, default_mode="429", tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS,
                env_extra=env, server_password=ENV_TOKEN)
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": f"GAreuse-{host_key}-{kind}", "exit": res.rc,
          "rows": [(r.get("repo_url"), r.get("resolved_commit")) for r in rows],
          "rest": [(e["host"], e["path"][:60], e["status"], bool(e["auth"])) for e in res.http][:6]}))
    if not any(e["status"] == 429 for e in res.http):
        if kind == "package":
            pytest.skip("LIMITATION: this head resolves the package without the commits API (no API throttle)")
        pytest.fail("VACUOUS: no throttled request")
    if CRED_RULE == "reuse":
        assert res.rc == 0 and rows and all(r.get("resolved_commit") == s.shas[repo]["v1"] for r in rows), res.out[-1200:]
    else:
        assert res.rc == 1 and not res.remote_null_rows() and _named(res, base_key), res.out[-1200:]


@pytest.mark.parametrize("path", ["noop", "frozen", "pinned"])
def test_GA_zero_ls_remote(tmp_path, path):
    """0 ls-remote on a no-op reinstall, --frozen replay and a pinned dep."""
    s = Scenario(tmp_path, [Repo("rt-org/rules", FILES)])
    sha = s.shas["rt-org/rules"]["v1"]
    dep = "rt-org/rules/instructions/x.instructions.md" + (f"#{sha}" if path == "pinned" else "")
    s.manifest([dep])
    first = s.run(INSTALL)
    if path == "pinned":
        res = first
    else:
        assert first.rc == 0, first.out[-800:]
        res = s.run(INSTALL + (["--frozen"] if path == "frozen" else []))
    n = sum(_ls_remote_count(res).values())
    print("EVIDENCE " + json.dumps({"cell": f"GAzero-{path}", "exit": res.rc, "ls_remote": n}))
    assert res.rc == 0, res.out[-800:]
    # QL 20:xx: a pinned SHA is admitted by one by-design reachability listing (require_reachable_commit, #5199);
    # the D-a budget is 0 throttle-fallback listings, so the pinned path allows exactly that one.
    budget = 1 if path == "pinned" else 0
    assert n <= budget, f"{n} ls-remote on the {path} path (budget {budget})"


# ---------------- Copilot threads on #5591

def test_GA_thread_404_then_throttle_no_escalation(tmp_path):
    """Anonymous commits call 404 (private-looking) -> the token retry is THROTTLED. The throttle must not trigger
    further escalation: no resolution beyond the 404-then-200 control (causal rule 1), the listing may reuse only
    the same-host credential already in use, and the outcome is commit-or-named-exit-1."""
    def go(root, mode):
        w = Scenario(root, [Repo("rt-org/rules", FILES, private=True)])
        w.manifest(["rt-org/rules/instructions/x.instructions.md"])
        return w, w.run(INSTALL, default_mode=mode, tokens=True, auth_ok=(mode == "404"), server_password=GH_TOKEN)

    _c, ctrl = go(tmp_path / "ctrl", "404")  # anonymous 404, authenticated retry succeeds
    s, res = go(tmp_path / "thr", "404then429")
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": "GAthread-404-then-throttle", "exit": res.rc,
          "rest": [(e["host"], e["path"][:50], e["status"], bool(e["auth"])) for e in res.http][:6],
          "rows": [(r.get("repo_url"), r.get("resolved_commit")) for r in rows]}))
    if not any(e["status"] == 429 and e["auth"] for e in res.http):
        pytest.skip("LIMITATION: no authenticated retry after the anonymous 404 at this head")
    if res.rc == 0:
        assert rows and all(r.get("resolved_commit") == s.shas["rt-org/rules"]["v1"] for r in rows), res.out[-1000:]
    else:
        assert res.rc == 1 and not res.remote_null_rows() and "x.instructions" in res.out + "rt-org/rules", res.out[-1000:]
    assert not res.leaked()


@pytest.mark.parametrize("gmode", ["401", "403"])
@pytest.mark.parametrize("listing", ["listing_ok", "listing_fails"])
def test_GA_thread_gitlab_auth_error_never_locks_without_commit(tmp_path, gmode, listing):
    """GitLab commits API answers 401/403: never a lock row without resolved_commit with exit 0."""
    s = Scenario(tmp_path, [Repo("grp/rules", FILES)])
    s.manifest(["gitlab.com/grp/rules/instructions/x.instructions.md"])
    res = s.run(INSTALL, tokens=True, auth_ok=False, gitlab_hosts=("gitlab.com",), gitlab_mode=gmode,
                git_hosts=GIT_HOSTS, git_fault={"grp/rules": "503"} if listing == "listing_fails" else None)
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": f"GAthread-gitlab{gmode}-{listing}", "exit": res.rc,
          "rows": [(r.get("virtual_path"), r.get("resolved_commit")) for r in rows],
          "rest": [(e["host"], e["path"][:50], e["status"]) for e in res.http][:4]}))
    if not any(e["status"] == int(gmode) for e in res.http):
        pytest.skip(f"LIMITATION: no GitLab {gmode} observed")
    assert not (res.rc == 0 and res.remote_null_rows()), "exit 0 with a row lacking resolved_commit\n" + res.out[-1000:]
    if listing == "listing_ok" and res.rc == 0:
        assert all(r.get("resolved_commit") == s.shas["grp/rules"]["v1"] for r in rows)
    if res.rc != 0:
        assert "grp/rules" in res.out or "x.instructions" in res.out, "dependency not named"
    assert not res.leaked()


@pytest.mark.parametrize("variant", ["https_fails_ssh_ok", "ssh_fails_https_ok"])
def test_GA_thread_memo_key_separates_transport(tmp_path, variant):
    """The same repo declared over HTTPS and over SSH. The listing memo must not let one transport's result stand in
    for the other: the dep whose own transport fails never locks a commit it did not list (exit 1 naming it, or no
    row for it), and the other dep locks the listed commit."""
    repo = "rt-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES)])
    https_dep = {"git": "https://github.com/rt-org/rules.git", "path": "instructions/x.instructions.md"}
    ssh_dep = {"git": "git@github.com:rt-org/rules.git", "path": "instructions/y.instructions.md"}
    s.manifest([https_dep, ssh_dep])
    if variant == "https_fails_ssh_ok":
        git_fault, ssh_faults = {repo: "503"}, {}
    else:
        git_fault, ssh_faults = None, {repo: "fail"}
    res = s.run(INSTALL, default_mode="429", tokens=True, auth_ok=False, git_hosts=GIT_HOSTS, ssh=True,
                git_fault=git_fault, ssh_faults=ssh_faults)
    by = {r.get("virtual_path"): r.get("resolved_commit") for r in res.rows() if r.get("repo_url")}
    https_ls = [e for e in res.shim if e["event"] == "git" and (e.get("subcommand") or e.get("command")) == "ls-remote"]
    print("EVIDENCE " + json.dumps({"cell": f"GAthread-memo-{variant}", "exit": res.rc, "rows": by,
          "https_listings": len(https_ls), "ssh_listings": len([x for x in res.runs if "upload-pack" in x.get("cmd", "")])}))
    failing = "instructions/x.instructions.md" if variant == "https_fails_ssh_ok" else "instructions/y.instructions.md"
    if res.rc == 0:
        assert by.get(failing) is None or failing not in by, \
            f"{failing} locked {by.get(failing)} though its own transport's listing failed (memo crossed transports)"
    assert not (res.rc == 0 and res.remote_null_rows()), "exit 0 with a null row"
    assert not res.leaked()


def test_R14_negative_control_single_extra_fill(tmp_path):
    """The re-keyed R14 oracle (multiset, ts dropped) still goes RED on ONE injected extra fill, and stays GREEN
    on events that differ only in ts."""
    s = Scenario(tmp_path, [Repo("grp/rules", FILES)])
    s.manifest(["gitlab.com/grp/rules/instructions/x.instructions.md"])
    base = s.run(INSTALL, tokens=True, auth_ok=False, gitlab_hosts=("gitlab.com",), git_hosts=GIT_HOSTS)
    ev = base.cred_events()
    fill = {"event": "credential-fill", "host": "gitlab.com", "path": "grp/rules.git", "protocol": "https", "ts": 1.0}
    shifted = [dict(e, ts=(e.get("ts") or 0) + 99) for e in ev]
    print("EVIDENCE " + json.dumps({"cell": "R14neg", "baseline_events": len(ev)}))
    assert r14_excess(shifted, ev) == [], "ts-only differences must not count as excess"
    assert len(r14_excess(ev + [fill], ev)) == 1, "one injected extra fill must be RED"
    if ev:
        assert len(r14_excess(ev + [dict(ev[0], ts=123.0)], ev)) == 1, "a duplicated fill (ts differs) must be RED"


# ---------------- R86b (QL 19:5x): the safe downgrade-read of the listing memo across credential identities

def _ls_events(res, repo):
    out = []
    for e in res.shim:
        if e["event"] == "git" and (e.get("subcommand") or e.get("command")) == "ls-remote" and \
                any(r.get("path") == repo for r in e.get("remotes", [])):
            out.append("token" if (e.get("auth_config_present") or any(r.get("authenticated_url") for r in e.get("remotes", [])))
                       else "anon")
    return out


@pytest.mark.parametrize("case", ["anon_ok_then_token", "anon_failed_then_token", "token_then_anon"])
def test_GA_R86b_identity_memo(tmp_path, case):
    """GitLab 429, GITLAB_APM_PAT present.
    anon_ok_then_token: the anonymous listing succeeds; the token lookup reads it (safe downgrade) -> 1 listing.
    anon_failed_then_token: the repo is private, the anonymous listing fails; the token lists ONCE -> exit 0 commit.
    token_then_anon: a token listing never answers a later anonymous lookup (no cross-identity read upward)."""
    repo = "grp/rules"
    private = case == "anon_failed_then_token"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=private)])
    file_dep, pkg_dep = "gitlab.com/grp/rules/instructions/x.instructions.md", "gitlab.com/grp/rules"
    s.manifest([pkg_dep, file_dep] if case == "token_then_anon" else [file_dep, pkg_dep])
    res = s.run(INSTALL, tokens=True, auth_ok=False, gitlab_hosts=("gitlab.com",), gitlab_mode="429",
                git_hosts=GIT_HOSTS, env_extra={"GITLAB_APM_PAT": ENV_TOKEN}, server_password=ENV_TOKEN,
                server_username="oauth2")
    ev = _ls_events(res, repo)
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": f"GAr86b-{case}", "exit": res.rc, "ls_remote": ev,
          "rows": [(r.get("virtual_path"), r.get("resolved_commit")) for r in rows]}))
    sha = s.shas[repo]["v1"]
    assert not (res.rc == 0 and res.remote_null_rows()), "exit 0 with a null row"
    if case == "anon_ok_then_token":
        assert res.rc == 0 and len(ev) == 1, f"expected 1 listing, saw {ev}"
    elif case == "anon_failed_then_token":
        assert ev.count("token") == 1, f"the token must list exactly once, saw {ev}"
        assert res.rc == 0 and rows and all(r.get("resolved_commit") == sha for r in rows), res.out[-800:]
    else:
        assert ev.count("token") <= 1 and ev.count("anon") <= 1, f"more than one listing per identity: {ev}"
        # The file (anonymous-first on GitLab) resolved after a token-only listing = an upward cross-identity read.
        assert not (ev == ["token"] and res.rc == 0 and any(r.get("virtual_path") for r in rows)), \
            f"anonymous lookup answered from the token listing: {ev}"
    assert not res.leaked()


# ---------------- QL 20:2x (AUD finding): SAME-HOST redirect on the listing during an API throttle (public)

SAME_HOST = {
    "gitlab": ("grp/rules", "gitlab.com/grp/rules", {"gitlab_hosts": ("gitlab.com",), "gitlab_mode": "429"}, {}),
    "ghes": ("ghes-org/rules", "ghes.example.com/ghes-org/rules", {"default_mode": "429"}, {"GITHUB_HOST": "ghes.example.com"}),
    "github_authfirst": ("rt-org/rules", "rt-org/rules", {"default_mode": "429"}, {"APM_GITHUB_AUTH_FIRST": "1"}),
    "generic": ("gx/rules", None, {}, {}),
    "ado": ("adoorg/proj/rules", "dev.azure.com/adoorg/proj/_git/rules", {"ado_mode": "429"}, {}),
}


@pytest.mark.parametrize("access", ["public", "private"])
@pytest.mark.parametrize("kind", ["file", "package"])
@pytest.mark.parametrize("status", ["301", "302", "307"])
@pytest.mark.parametrize("host_key", list(SAME_HOST))
def test_GA_same_host_redirect_on_listing(tmp_path, host_key, status, kind, access):
    """API throttled (or no API) and the git listing answers a SAME-HOST 3xx (a renamed repository).
    D1: exit 0 with resolved_commit, or non-zero with no lock change; never a row without resolved_commit."""
    repo, https, kw, env = SAME_HOST[host_key]
    env = dict(env)
    if access == "private":  # AUD 20:1x: the private repo + token variant (git needs the credential)
        env.update({"GITLAB_APM_PAT": ENV_TOKEN, "ADO_APM_PAT": ENV_TOKEN})
    s = Scenario(tmp_path, [Repo(repo, FILES, private=(access == "private"))])
    if host_key == "generic":
        url = "https://git.example.com/gx/rules.git"
        dep = {"git": url, "path": "instructions/x.instructions.md"} if kind == "file" else {"git": url}
    else:
        dep = https + "/instructions/x.instructions.md" if kind == "file" else https
    s.manifest([dep])
    extra = dict(kw)
    if host_key == "ado":
        extra["remote_aliases"] = {"adoorg/proj/_git/rules": repo}
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=env,
                git_fault={repo: status + "same"}, server_password=ENV_TOKEN,
                server_username="oauth2" if host_key == "gitlab" else "x-access-token", **extra)
    rows = [r for r in res.rows() if r.get("repo_url")]
    hits = [h for h in getattr(res, "status_hits", [])]
    print("EVIDENCE " + json.dumps({"cell": f"GAsamehost-{host_key}-{status}-{kind}-{access}", "exit": res.rc,
          "redirects": len(hits), "proxied": len(getattr(res, "proxy_hits", [])),
          "rows": [(r.get("virtual_path"), r.get("resolved_commit")) for r in rows]}))
    if not hits:
        pytest.skip("LIMITATION: no git request reached the redirecting endpoint on this path")
    assert not res.remote_null_rows(), f"row without resolved_commit (exit {res.rc}): {[(r.get('virtual_path'), r.get('resolved_commit')) for r in rows]}"
    if res.rc == 0:
        assert rows and all(r.get("resolved_commit") == s.shas[repo]["v1"] for r in rows), res.out[-800:]
    else:
        assert not rows, f"lock rows written on a failed install: {rows}"
    assert not res.leaked()


# ---------------- QL 20:3x: #5605 thread shapes (GitLab, API 429, private repo, oauth2 Basic on the git server)

@pytest.mark.parametrize("shape", ["two_private_files", "a_to_a_challenged", "ssh_insteadof"])
def test_GA_5605_thread_shapes(tmp_path, shape):
    """two_private_files: one token identity, two files of one private repo -> exactly 1 listing, both rows commit.
    a_to_a_challenged: the token is refused (401 challenge) -> that identity lists at most once per run, exit 1
      naming the dependency, no row without a commit.
    ssh_insteadof: the user's git config rewrites https://gitlab.com/ to SSH -> 1 listing (over SSH), rows commit."""
    repo = "grp/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest(["gitlab.com/grp/rules/instructions/x.instructions.md", "gitlab.com/grp/rules/instructions/y.instructions.md"])
    kw = dict(tokens=True, auth_ok=False, gitlab_hosts=("gitlab.com",), gitlab_mode="429", git_hosts=GIT_HOSTS,
              server_password=ENV_TOKEN, server_username="oauth2",
              env_extra={"GITLAB_APM_PAT": "rtWRONGTOKEN000000000000000000000000000009" if shape == "a_to_a_challenged" else ENV_TOKEN})
    if shape == "ssh_insteadof":
        s.gitconfig('[url "git@gitlab.com:"]\n\tinsteadOf = https://gitlab.com/\n')
        kw["ssh"] = True
    res = s.run(INSTALL, **kw)
    ev = _ls_events(res, repo)
    ssh_ls = [x for x in getattr(res, "runs", []) if x.get("key") == repo and "upload-pack" in x.get("cmd", "")]
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": f"GA5605-{shape}", "exit": res.rc, "https_ls_remote": ev,
          "ssh_upload_pack": len(ssh_ls), "rows": [(r.get("virtual_path"), r.get("resolved_commit")) for r in rows]}))
    assert not (res.rc == 0 and res.remote_null_rows()), "exit 0 with a null row"
    sha = s.shas[repo]["v1"]
    if shape == "two_private_files":
        assert len(ev) == 1, f"expected 1 listing, saw {ev}"
        assert res.rc == 0 and len(rows) == 2 and all(r.get("resolved_commit") == sha for r in rows), res.out[-800:]
    elif shape == "a_to_a_challenged":
        assert ev.count("token") <= 1, f"a challenged identity listed {ev.count('token')} times"
        assert res.rc != 0 and not res.remote_null_rows(), res.out[-800:]
        assert "grp/rules" in res.out or "x.instructions" in res.out, "dependency not named"
    else:
        if not ssh_ls and not ev:
            pytest.skip("LIMITATION: the insteadOf rewrite produced no observable listing")
        # SSH upload-pack also serves content fetches, so only the HTTPS listing count is a budget here.
        assert len(ev) <= 1, f"https listings {ev} despite the SSH rewrite"
        if res.rc == 0:
            assert rows and all(r.get("resolved_commit") == sha for r in rows)
    assert not res.leaked()



@pytest.mark.parametrize("status", ["301", "302", "307"])
@pytest.mark.parametrize("host_key", ["gitlab", "ghes", "github_authfirst"])
def test_GA_same_host_rename_installs(tmp_path, host_key, status):
    """I2 (QL 21:xx): the git listing answers a SAME-host 3xx to <repo>-renamed.git (a renamed repository) under an
    API throttle, private repo with its token. Install exits 0 with resolved_commit and the lock keeps the LOGICAL
    dependency identity (the declared repo, never the renamed path)."""
    repo, https, kw, env = SAME_HOST[host_key]
    env = dict(env, GITLAB_APM_PAT=ENV_TOKEN)
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest([https + "/instructions/x.instructions.md"])
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=env,
                git_fault={repo: status + "rename"}, server_password=ENV_TOKEN,
                server_username="oauth2" if host_key == "gitlab" else "x-access-token",
                remote_aliases={repo + "-renamed": repo}, **kw)
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": f"GArename-{host_key}-{status}", "exit": res.rc,
          "redirects": len(getattr(res, "status_hits", [])), "served_renamed": len(getattr(res, "proxy_hits", [])),
          "rows": [(r.get("repo_url"), r.get("virtual_path"), r.get("resolved_commit")) for r in rows]}))
    if not getattr(res, "status_hits", []):
        pytest.skip("LIMITATION: no git request reached the origin on this path")
    assert res.rc == 0, "renamed repository did not install\n" + res.out[-1200:]
    assert rows and all(r.get("resolved_commit") == s.shas[repo]["v1"] for r in rows), rows
    assert all("renamed" not in str(r.get("repo_url")) for r in rows), f"lock identity moved to the renamed path: {rows}"
    assert not res.leaked()


# ---------------- QL 20:5x: #5606 host canonicalisation on lock load (mixed-case hosts), D1 + REUSE

MC = {
    "ghe_cloud": ("ghe-org/rules", "Acme.GHE.com/ghe-org/rules", {}),
    "ghes": ("ghes-org/rules", "GHES.Example.com/ghes-org/rules", {"GITHUB_HOST": "ghes.example.com"}),
    "gitlab": ("grp/rules", "GitLab.com/grp/rules", {}),
    "gitlab_lc": ("grp/rules", "gitlab.com/grp/rules", {}),  # lowercase control for the stacking claim
}


@pytest.mark.parametrize("op", ["install_locked", "update"])
@pytest.mark.parametrize("kind", ["file", "package"])
@pytest.mark.parametrize("host_key", list(MC))
def test_GA_mixed_case_host_lock_under_throttle(tmp_path, host_key, kind, op):
    """A dependency declared with a mixed-case host is locked, then resolved again under a 429.
    D1: exit 0 with resolved_commit (same logical row, no duplicate row for the case variant) or non-zero with the
    lock unchanged; never a null row. REUSE: paired no-throttle control of the same command."""
    repo, dep_base, env = MC[host_key]
    dep = dep_base + "/instructions/x.instructions.md" if kind == "file" else dep_base

    def world(root):
        w = Scenario(root, [Repo(repo, FILES)])
        w.manifest([dep])
        return w

    base_kw = dict(tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=env)
    if host_key.startswith("gitlab"):
        base_kw["gitlab_hosts"] = ("gitlab.com",)
    fault = dict(base_kw, **({"gitlab_mode": "429"} if host_key.startswith("gitlab") else {"default_mode": "429"}))
    args = ["update", "--yes"] if op == "update" else INSTALL
    ctrl = world(tmp_path / "ctrl")
    assert ctrl.run(INSTALL, **base_kw).rc == 0
    ctrl.run(args, **base_kw)  # paired no-throttle control
    s = world(tmp_path / "thr")
    first = s.run(INSTALL, **base_kw)
    if first.rc != 0:
        pytest.skip("LIMITATION: could not seed the lock: " + first.out[-300:].replace("\n", " "))
    before = first.lock_text
    rows0 = [r for r in first.rows() if r.get("repo_url")]
    res = s.run(args, **fault)
    rows = [r for r in res.rows() if r.get("repo_url")]
    print("EVIDENCE " + json.dumps({"cell": f"GAmc-{host_key}-{kind}-{op}", "exit": res.rc,
          "seed_rows": [(r.get("repo_url"), r.get("host"), r.get("resolved_commit")) for r in rows0],
          "rows": [(r.get("repo_url"), r.get("host"), r.get("resolved_commit")) for r in rows]}))
    assert not res.remote_null_rows(), "row without resolved_commit"
    if res.rc == 0:
        assert len(rows) == len(rows0), f"row count changed {len(rows0)} -> {len(rows)} (case-variant duplicate?)"
        assert all(r.get("resolved_commit") == s.shas[repo]["v1"] for r in rows)
    else:
        assert res.lock_text == before, "lock changed on a failed run"
    assert not res.leaked()
