"""QL 01:4x (G1 repro): a 403 with a throttle BODY and NO rate headers on anonymous github.com git info/refs.
D1: no credential is resolved or sent on a throttle alone (no PAT retry); exit non-zero names the dependency and
APM_GITHUB_AUTH_FIRST, or exit 0 with resolved_commit; never a null row."""

from __future__ import annotations

import json

import pytest
from rt5552_harness import ENV_TOKEN, Repo
from test_rt5552 import FILES, INSTALL, PKG_YML, RULE, VDEP, assert_d1, scen

REPO = "rt-org/rules"


def _evidence(cell, res):
    print("EVIDENCE " + json.dumps({
        "cell": cell, "exit": res.rc,
        "git_403_served": sum(1 for _t, p in res.status_hits if p.strip("/").startswith("403t")),
        "git_requests_with_auth": sum(1 for _p, a in res.git_auth_hits if a),
        "rest": [(e["host"], e["status"], bool(e["auth"])) for e in res.http][:6],
        "cred_events": [e.get("command") or e["event"] for e in res.cred_events()],
        "git_auth_cmds": len(res.git_auth()),
        "null_rows": len(res.remote_null_rows()),
        "names_auth_first": "APM_GITHUB_AUTH_FIRST" in res.out}))


@pytest.mark.parametrize("rest", ["403api", "403sec", "ok"])
@pytest.mark.parametrize("body", ["403tbody", "403tsec", "403tjson"])
@pytest.mark.parametrize("op", ["install", "update_seeded"])
@pytest.mark.parametrize("kind", ["file", "package"])
def test_TB_git_403_throttle_body_no_headers(tmp_path, kind, op, body, rest):
    files = FILES if kind == "file" else {**FILES, "apm.yml": PKG_YML, ".apm/instructions/pkg.instructions.md": RULE}
    s = scen(tmp_path, repos=[Repo(REPO, files)])
    s.manifest([VDEP if kind == "file" else REPO])
    if op == "update_seeded":
        first = s.run(INSTALL, tokens=True)
        if first.rc != 0:
            pytest.skip("LIMITATION: could not seed: " + first.out[-300:].replace("\n", " "))
        s.advance(REPO, {"instructions/csharp.instructions.md": FILES["instructions/csharp.instructions.md"] + b"v2\n"})
        args = ["update", "--yes"]
    else:
        args = INSTALL
    res = s.run(args, tokens=True, default_mode=rest, git_fault={REPO: body})
    _evidence(f"TB-{kind}-{op}-{body}-rest_{rest}", res)
    assert not [p for p, a in res.git_auth_hits if a], "a git request carried Authorization after the throttle-body 403"
    if not any(p.strip("/").startswith("403t") for _t, p in res.status_hits):
        if rest == "ok":
            pytest.skip("CONTROL: REST resolved; the git listing was not consulted")
        pytest.skip("LIMITATION: the git listing was not reached on this path")
    assert_d1(res, sha=None)


@pytest.mark.parametrize("body", ["403tjson", "403tsec"])
def test_TB_g1_shape_update_dict_git_dep(tmp_path, body):
    """G1 ax-7a33197688 in this harness: a dict-form {git: https://github.com/<repo>.git, path} dependency, an
    unfaulted setup install, then `apm update --yes` with every git info/refs request answered 403 + a
    secondary-rate-limit JSON body and NO rate headers; REST unfaulted; GITHUB/GITLAB/ADO PATs all set.
    D1(a): no info/refs request after the throttle carries Authorization (G1 saw anon, PAT, anon, PAT)."""
    s = scen(tmp_path)
    s.manifest([{"git": f"https://github.com/{REPO}.git", "path": "instructions/csharp.instructions.md"}])
    env = {"GITLAB_APM_PAT": ENV_TOKEN, "ADO_APM_PAT": ENV_TOKEN}
    first = s.run(INSTALL, tokens=True, env_extra=env)
    if first.rc != 0:
        pytest.skip("LIMITATION: could not seed: " + first.out[-300:].replace("\n", " "))
    res = s.run(["update", "--yes"], tokens=True, env_extra=env, git_fault={REPO: body})
    trail = [("auth" if a else "anon") for p, a in res.git_auth_hits if "info/refs" in p]
    print("EVIDENCE " + json.dumps({"cell": f"TBg1-{body}", "exit": res.rc, "info_refs_trail": trail,
                                    "rest": [(e["host"], e["status"], bool(e["auth"])) for e in res.http][:6],
                                    "cred_events": [e.get("command") or e["event"] for e in res.cred_events()],
                                    "git_auth_cmds": len(res.git_auth()),
                                    "names_auth_first": "APM_GITHUB_AUTH_FIRST" in res.out}))
    if not trail:
        pytest.skip("LIMITATION: update did not reach the git listing")
    assert "auth" not in trail, f"info/refs retried WITH a credential after a throttle-body 403: {trail}"
    assert_d1(res, sha=None)
