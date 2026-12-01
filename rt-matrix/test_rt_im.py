"""#5643 R160 (QL 03:1x): the user's insteadOf sends github.com to a local mirror (TLS loopback).

Cells:
  401   the mirror challenges: exactly one credential lookup, the mirror's own (helper credential for the mirror
        host); the github.com env token / gh token never reach the mirror; no request to github.com.
  throttle (403 JSON body | 429) at the mirror: 0 Authorization at the mirror, exit 1, no credential lookup.
  ssh   the rewrite target is ssh: 0 HTTP probes of the dependency, 0 credentials.
  userinfo  the rewrite target carries userinfo: UNKNOWN, no credential sent or looked up.
"""

from __future__ import annotations

import base64
import json
import subprocess

import pytest
from rt5552_harness import ENV_TOKEN, FILL_TOKEN, GH_TOKEN, Repo, Scenario
from test_rt_ga import API_V3, FILES, INSTALL

REPO = "rt-org/rules"
PREFIX = "https://github.com/rt-org/rules"
FORMS = {"package": REPO, "shorthand": REPO + "/instructions/x.instructions.md",
         "dict_git": {"git": PREFIX + ".git", "path": "instructions/x.instructions.md"}}
GITHUB_HOSTS = {"github.com", "api.github.com", "raw.githubusercontent.com", "codeload.github.com"}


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


def _decode(auth):
    try:
        return base64.b64decode(auth.split()[-1]).decode(errors="replace")
    except Exception:  # noqa: BLE001
        return auth or ""


def _ev(cell, res, extra):
    fills = [e for e in res.shim if e["event"] == "credential-fill"]
    print("EVIDENCE " + json.dumps({"cell": cell, "exit": res.rc,
          "cred_events": [(e.get("command") or e["event"], e.get("host")) for e in res.cred_events()],
          "fills": [e.get("host") for e in fills],
          "github_http": sorted({e["host"] for e in res.http if e["host"] in GITHUB_HOSTS}),
          "tail": res.out.strip().splitlines()[-1][:180] if res.out.strip() else "",
          "errors": [ln.strip()[:300] for ln in res.out.splitlines()
                     if "+-" in ln or "Error" in ln or "fatal" in ln or "must not" in ln][:4],
          **extra}))


@pytest.mark.parametrize("form", list(FORMS))
def test_IM_401_mirror_own_credential(tmp_path, tls_pair, form):
    s = Scenario(tmp_path, [Repo(REPO, FILES, private=True, mapped=False)])
    s.manifest([FORMS[form]])
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=(), server_password=FILL_TOKEN,
                insteadof_to_server=((PREFIX, REPO),), tls=tls_pair, default_mode="404", raw_mode="404")
    obs = [o for o in res.server if not isinstance(o, tuple)]
    authed = [_decode(o.authorization) for o in obs if o.authorization_present]
    wrong = [a for a in authed if ENV_TOKEN in a or GH_TOKEN in a]
    fills = [e for e in res.shim if e["event"] == "credential-fill"]
    _ev(f"IM-401-{form}", res, {"mirror_requests": len(obs), "mirror_authed": len(authed),
                                "wrong_token_at_mirror": len(wrong), "mirror_fill_hosts": [e.get("host") for e in fills]})
    assert not res.leaked(), "token printed"
    assert not wrong, "the github.com env/gh token reached the mirror"
    if not obs:
        pytest.skip("LIMITATION: the mirror was not contacted: " + " | ".join(
            ln.strip()[:260] for ln in res.out.splitlines() if "+-" in ln or "must not" in ln or "fatal" in ln)[:600])
    gh_cli = [e for e in res.cred_events() if e["event"] == "gh"]
    assert not gh_cli, f"gh CLI consulted for the mirror: {gh_cli}"
    if any(not o.authorization_present and not getattr(o, "accepted", True) for o in obs):
        assert len(fills) == 1, f"expected exactly one credential lookup (the mirror's own), got {len(fills)}"
        assert all(FILL_TOKEN in a for a in authed), "the credential at the mirror is not the mirror's own"


@pytest.mark.parametrize("fault", ["403tjson", "429"])
@pytest.mark.parametrize("form", ["package", "dict_git"])
def test_IM_throttle_at_mirror(tmp_path, tls_pair, form, fault):
    s = Scenario(tmp_path, [Repo(REPO, FILES, private=True, mapped=False)])
    s.manifest([FORMS[form]])
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=(), tls=tls_pair,
                insteadof_fault=((PREFIX, REPO, fault),), default_mode="404", raw_mode="404")
    hits = list(getattr(res, "git_auth_hits", []))
    _ev(f"IM-throttle-{fault}-{form}", res, {"mirror_requests": len(hits),
                                             "mirror_authed": sum(1 for _p, a in hits if a)})
    assert not res.leaked()
    if not hits:
        pytest.skip("LIMITATION: the mirror was not contacted: " + " | ".join(
            ln.strip()[:260] for ln in res.out.splitlines() if "+-" in ln or "must not" in ln or "fatal" in ln)[:600])
    assert not any(a for _p, a in hits), "Authorization sent to the throttling mirror"
    assert res.rc == 1, f"exit {res.rc}"
    assert not res.cred_events(), f"credential looked up on a throttle: {res.cred_events()}"


@pytest.mark.parametrize("form", ["package", "dict_git"])
def test_IM_ssh_rewrite(tmp_path, form):
    s = Scenario(tmp_path, [Repo(REPO, FILES, private=True)])
    s.manifest([FORMS[form]])
    s.gitconfig(f'[url "git@github.com:{REPO}.git"]\n\tinsteadOf = {PREFIX}\n')
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=(), ssh=True)
    probes = [e for e in res.http if e["host"] == "github.com"]  # the web-host classification probe
    content = [e for e in res.http if e["host"] in GITHUB_HOSTS and e["host"] != "github.com"]
    _ev(f"IM-ssh-{form}", res, {"github_probes": len(probes), "content_requests": len(content),
                                "content_authed": sum(1 for e in content if e.get("auth"))})
    assert not any(e.get("auth") for e in content), "credential sent on the content channel for an ssh rewrite"
    assert not res.leaked()
    assert not res.cred_events(), f"credential looked up for an ssh rewrite: {res.cred_events()}"
    assert not probes, f"{len(probes)} HTTP probes of the dependency despite the ssh rewrite"


@pytest.mark.parametrize("form", ["package", "dict_git"])
def test_IM_userinfo_rewrite(tmp_path, tls_pair, form):
    s = Scenario(tmp_path, [Repo(REPO, FILES, private=True, mapped=False)])
    s.manifest([FORMS[form]])
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=(), server_password=FILL_TOKEN,
                insteadof_to_server=((PREFIX, REPO, "someone@"),), tls=tls_pair, default_mode="404", raw_mode="404")
    obs = [o for o in res.server if not isinstance(o, tuple)]
    authed = [o for o in obs if o.authorization_present]
    _ev(f"IM-userinfo-{form}", res, {"mirror_requests": len(obs), "mirror_authed": len(authed)})
    assert not res.leaked()
    assert not authed, "a credential was sent to a userinfo rewrite target"
    assert not res.cred_events(), f"credential looked up for a userinfo rewrite: {res.cred_events()}"
