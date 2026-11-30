"""#5575 acceptance cells: GHE.com REST base is api.<sub>.ghe.com; requests and credentials
reach only the dependency's own tenant. Hermetic (in-process HTTP fault, no network).
Run: RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt5575.py -p no:xdist -rA
"""

from __future__ import annotations

import re

import pytest

from rt5552_harness import ENV_TOKEN, Repo, Scenario

RULE = b"---\napplyTo: '**'\ndescription: csharp\n---\n# C# rules v1\n"
FILES = {
    "instructions/csharp.instructions.md": RULE,
    "presets/common/apm.yml": b"name: common\nversion: 1.0.0\n",
    "presets/common/.apm/instructions/common.instructions.md": b"---\napplyTo: '**'\n---\n# common\n",
}
INSTALL = ["install", "--target", "copilot", "--no-policy"]
# Serve every plausible base so the install can proceed; the assertions decide which were used.
SERVE = ("acme.ghe.com", "api.acme.ghe.com", "acme-x.ghe.com", "api.acme-x.ghe.com",
         "ghes.example.com", "api.acme.ghe.com.evil", "acme.ghe.com.evil")


def scen(tmp_path, extra_repos=()):
    return Scenario(tmp_path, [Repo("ghe-org/rules", FILES, mapped=False), *extra_repos])


def hosts(res):
    return sorted({e["host"] for e in res.http})


def auth_hosts(res):
    return sorted({e["host"] for e in res.http if e["auth"]})


def routing_msgs(res, allowed: set[str], *, require_any=True):
    msgs = []
    bad = [h for h in hosts(res) if h not in allowed]
    if bad:
        msgs.append(f"requests to hosts outside {sorted(allowed)}: {bad}")
    bad_auth = [h for h in auth_hosts(res) if h not in allowed]
    if bad_auth:
        msgs.append(f"credential sent to {bad_auth}")
    if require_any and not res.http:
        msgs.append("no REST request observed")
    if any(e["path"].startswith("/api/v3/") and e["host"].endswith(".ghe.com") for e in res.http):
        msgs.append("GHE.com request used the <sub>.ghe.com/api/v3 base")
    if res.leaked():
        msgs.append("token printed")
    return msgs


def detail(res):
    return f"\nrest={[(e['host'], e['path'], e['status'], bool(e['auth'])) for e in res.http]}\n" + res.out[-1200:]


@pytest.mark.parametrize("journey", ["manifest_vfile", "positional_vfile", "positional_subdir"])
def test_G01_ghe_com_rest_goes_to_api_subdomain_only(tmp_path, journey):
    s = scen(tmp_path)
    dep = "acme.ghe.com/ghe-org/rules/instructions/csharp.instructions.md"
    if journey == "manifest_vfile":
        s.manifest([dep])
        args = INSTALL
    else:
        (s.consumer / "apm.yml").write_text("name: consumer\nversion: 1.0.0\ntarget: copilot\n", encoding="utf-8")
        target = dep if journey == "positional_vfile" else "acme.ghe.com/ghe-org/rules/presets/common"
        args = ["install", target, "--target", "copilot", "--no-policy"]
    res = s.run(args, tokens=True, api_v3_hosts=SERVE)
    msgs = routing_msgs(res, {"api.acme.ghe.com"})
    if journey == "manifest_vfile" and res.rc == 0:
        rows = [r for r in res.rows() if r.get("virtual_path")]
        if not rows or rows[0].get("resolved_commit") != s.shas["ghe-org/rules"]["v1"]:
            msgs.append(f"row commit {rows and rows[0].get('resolved_commit')}")
    assert not msgs, "; ".join(msgs) + detail(res)


@pytest.mark.parametrize("dep_host,allowed", [
    ("ACME.ghe.com", {"api.acme.ghe.com"}),
    ("Acme.GHE.com", {"api.acme.ghe.com"}),
    ("acme.ghe.com.", {"api.acme.ghe.com"}),
    ("acme-x.ghe.com", {"api.acme-x.ghe.com"}),
    ("acme.ghe.com.evil", {"acme.ghe.com.evil"}),
    ("api.acme.ghe.com.evil", {"api.acme.ghe.com.evil"}),
])
def test_G02_tenant_lookalikes_never_cross_tenant(tmp_path, dep_host, allowed):
    """Case variants and a trailing dot stay on the same tenant; another tenant gets only its own
    api host; a non-GHE lookalike never receives a GitHub credential or a GHE-routed request."""
    s = scen(tmp_path)
    s.manifest([f"{dep_host}/ghe-org/rules/instructions/csharp.instructions.md"])
    res = s.run(INSTALL, tokens=True, api_v3_hosts=SERVE)
    lookalike = not dep_host.lower().rstrip(".").endswith(".ghe.com")
    msgs = routing_msgs(res, allowed, require_any=False)  # no request at all is not a routing violation
    if lookalike and any(e["auth"] for e in res.http):
        msgs.append("credential sent to a non-GHE lookalike host")
    assert not msgs, "; ".join(msgs) + detail(res)


def test_G03_ghes_unchanged(tmp_path):
    s = scen(tmp_path)
    s.manifest(["ghes.example.com/ghe-org/rules/instructions/csharp.instructions.md"])
    res = s.run(INSTALL, tokens=True, api_v3_hosts=SERVE, env_extra={"GITHUB_HOST": "ghes.example.com"})
    msgs = routing_msgs(res, {"ghes.example.com"})
    if res.http and not all(e["path"].startswith("/api/v3/") for e in res.http):
        msgs.append("GHES request without the /api/v3 prefix")
    assert not msgs, "; ".join(msgs) + detail(res)


def test_G04_github_com_unchanged(tmp_path):
    s = Scenario(tmp_path, [Repo("rt-org/rules", FILES)])
    s.manifest(["rt-org/rules/instructions/csharp.instructions.md"])
    res = s.run(INSTALL, tokens=True)
    msgs = routing_msgs(res, {"api.github.com", "raw.githubusercontent.com"})
    assert res.rc == 0, res.out[-800:]
    assert not msgs, "; ".join(msgs) + detail(res)


@pytest.mark.parametrize("env", [
    {"GITHUB_HOST": "acme.ghe.com"},
    {"GITHUB_HOST": "https://acme.ghe.com"},
    {"GITHUB_HOST": "https://acme.ghe.com/"},
    {"GITHUB_HOST": "HTTPS://acme.ghe.com"},
    {"GITHUB_HOST": "acme.ghe.com", "GH_ENTERPRISE_TOKEN": ENV_TOKEN},
    {"GH_HOST": "acme.ghe.com"},
])
def test_G05_enterprise_env_paths_follow_rule(tmp_path, env):
    """Unqualified dep with the enterprise host configured by env: requests and credentials only to api.acme.ghe.com."""
    s = scen(tmp_path)
    dep = "ghe-org/rules/instructions/csharp.instructions.md" if "GITHUB_HOST" in env else \
        "acme.ghe.com/ghe-org/rules/instructions/csharp.instructions.md"
    s.manifest([dep])
    res = s.run(INSTALL, tokens=True, api_v3_hosts=SERVE, env_extra=env)
    msgs = routing_msgs(res, {"api.acme.ghe.com"}, require_any=True)  # R50: scheme forms must reach the API
    if any("https:" in e["host"] or e["host"].startswith("https") for e in res.http):
        msgs.append("double-scheme host")
    assert not msgs, "; ".join(msgs) + detail(res)


def test_G06_mixed_github_and_ghe_hosts_isolated(tmp_path):
    s = Scenario(tmp_path, [Repo("rt-org/rules", FILES), Repo("ghe-org/rules", FILES, mapped=False)])
    s.manifest(["rt-org/rules/instructions/csharp.instructions.md",
                "acme.ghe.com/ghe-org/rules/presets/common"])
    res = s.run(INSTALL, tokens=True, api_v3_hosts=SERVE)
    ghe = [e for e in res.http if "/ghe-org/" in e["path"]]
    gh = [e for e in res.http if "/rt-org/" in e["path"]]
    msgs = []
    if any(e["host"] != "api.acme.ghe.com" for e in ghe):
        msgs.append(f"GHE dep requests off-tenant: {sorted({e['host'] for e in ghe})}")
    if any(e["host"] not in ("api.github.com", "raw.githubusercontent.com") for e in gh):
        msgs.append(f"github.com dep requests off-host: {sorted({e['host'] for e in gh})}")
    assert not msgs, "; ".join(msgs) + detail(res)


def test_G07_policy_discovery_ghe_com_origin(tmp_path):
    """policy/discovery: a project whose git origin is a GHE.com tenant discovers policy only via api.<sub>.ghe.com."""
    import subprocess as sp

    s = scen(tmp_path)
    s.manifest([])
    sp.run(["git", "init", "-q"], cwd=s.consumer, env=s.base_env, check=True)
    sp.run(["git", "remote", "add", "origin", "https://acme.ghe.com/ghe-org/proj.git"], cwd=s.consumer, env=s.base_env, check=True)
    res = s.run(["policy", "status"], tokens=True, api_v3_hosts=SERVE)
    if not res.http:
        pytest.skip("LIMITATION: policy status made no REST request in this fixture: " + res.out[-300:])
    msgs = routing_msgs(res, {"api.acme.ghe.com"})
    assert not msgs, "; ".join(msgs) + detail(res)


def test_G08_marketplace_add_ghe_com_host(tmp_path):
    """marketplace/builder: OWNER/REPO with --host <sub>.ghe.com uses only api.<sub>.ghe.com for REST."""
    s = scen(tmp_path)
    s.manifest([])
    res = s.run(["marketplace", "add", "ghe-org/rules", "--host", "acme.ghe.com", "-y"], tokens=True, api_v3_hosts=SERVE)
    if not res.http:
        pytest.skip("LIMITATION: marketplace add made no REST request in this fixture: " + res.out[-300:])
    msgs = routing_msgs(res, {"api.acme.ghe.com"})
    assert not msgs, "; ".join(msgs) + detail(res)
