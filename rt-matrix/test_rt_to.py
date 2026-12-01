"""QL 05:4x (1): regression count on the transient-403 OPEN path (#5643 ListingProbe.OPEN).

Git's first info/refs per repository answers a plain 403 (no throttle signal, body hidden from git); every later
request is forwarded to the real repository (public). The in-process listing probe answers 200 (OPEN).
Counted per (origin, path): git GET info/refs (anonymous / with Authorization), git POST upload-pack, probe GETs,
REST requests. Run at v0.39.2 and at the head: the head's anonymous request count must be <= v0.39.2's.
Variants: direct (github.com, the shim maps the URL), mirror (the user's insteadOf maps github.com to a TLS
loopback mirror that answers the transient 403).
"""

from __future__ import annotations

import collections
import json
import subprocess

import pytest
from rt5552_harness import ENV_TOKEN, Repo, Scenario
from test_rt_ga import API_V3, FILES, GIT_HOSTS, INSTALL

REPO = "rt-org/rules"
FORMS = {"package": REPO, "file": REPO + "/instructions/x.instructions.md"}


@pytest.fixture(scope="module")
def tls_pair(tmp_path_factory):
    d = tmp_path_factory.mktemp("tls")
    cert, key = d / "cert.pem", d / "key.pem"
    cp = subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
                         "-keyout", str(key), "-out", str(cert)], capture_output=True, text=True)
    if cp.returncode:
        pytest.skip("LIMITATION: openssl cannot mint a loopback certificate")
    return str(cert), str(key)


@pytest.mark.parametrize("rest", ["ok", "429"])
@pytest.mark.parametrize("variant", ["direct", "mirror"])
@pytest.mark.parametrize("form", list(FORMS))
def test_TO_transient_403_open_counts(tmp_path, tls_pair, form, variant, rest):
    s = Scenario(tmp_path, [Repo(REPO, FILES, private=False)])
    s.manifest([FORMS[form]])
    kw = dict(tokens=True, auth_ok=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, server_password=ENV_TOKEN,
              default_mode=rest, probe_listing={"status": 200})
    if variant == "direct":
        kw["git_fault"] = {REPO: "403once"}
    else:
        kw.update(insteadof_fault=((f"https://github.com/{REPO}", REPO, "403once"),), tls=tls_pair)
    res = s.run(INSTALL, **kw)
    git = collections.Counter()
    for method, path, auth in res.git_auth_values:
        kind = "info_refs_403" if path.endswith("#403") else ("info_refs" if "info/refs" in path else path.rsplit("/", 1)[-1])
        git[f"{method} {kind} {'auth' if auth else 'anon'}"] += 1
    probes = collections.Counter(f"{e['host']} {'auth' if e.get('auth') else 'anon'}" for e in res.http
                                 if e.get("mode") == "probe-listing")
    rest_c = collections.Counter(f"{e['host']} {e['status']} {'auth' if e.get('auth') else 'anon'}" for e in res.http
                                 if e.get("mode") != "probe-listing")
    anon = sum(n for k, n in git.items() if k.endswith("anon")) + sum(n for k, n in probes.items() if k.endswith("anon"))
    authed = sum(n for k, n in git.items() if k.endswith("auth")) + sum(n for k, n in probes.items() if k.endswith("auth"))
    rows = [r for r in res.rows() if r.get("repo_url")]
    seq = [f"{m} {('info/refs#403' if pth.endswith('#403') else pth)} {'auth' if a else 'anon'}" for m, pth, a in res.git_auth_values]
    probe_seq = [f"GET probe {e['host']}{e['path']} {e['status']} {'auth' if e.get('auth') else 'anon'}" for e in res.http
                 if e.get("mode") == "probe-listing"]
    info_refs_get = sum(1 for m, pth, a in res.git_auth_values if m == "GET" and "info/refs" in pth) + len(probe_seq)
    print("EVIDENCE " + json.dumps({"cell": f"TO-{form}-{variant}-rest{rest}", "info_refs_gets": info_refs_get,
                                    "probe_seq": probe_seq, "git_seq": [x for x in seq if "info/refs" in x or "upload-pack" in x],
                                    "exit": res.rc, "anon_requests": anon,
                                    "authed_requests": authed, "git": dict(git), "probes": dict(probes),
                                    "rest": dict(rest_c), "cred_events": len(res.cred_events()),
                                    "rows": [bool(r.get("resolved_commit")) for r in rows],
                                    "errors": [ln.strip()[:220] for ln in res.out.splitlines()
                                               if "[x]" in ln or "+-" in ln][:3]}))
    assert not res.leaked()
    assert not res.remote_null_rows(), "null lock row"
    assert authed == 0, f"Authorization sent on the transient-403 path: {authed}"
    if variant == "direct" and form == "package" and res.rc == 0:
        # R160h: <= 4 anonymous: 1 failed listing (403), 1 probe (200), 1 clone info/refs, 1 reachability-fetch info/refs.
        assert info_refs_get <= 4, f"{info_refs_get} info/refs GETs per (origin, path) > 4: {probe_seq} {seq}"
        assert len(probe_seq) <= 1, f"more than one probe: {probe_seq}"
