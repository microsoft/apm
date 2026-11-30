"""#5606 NO-DIRECT bypass matrix (QL 22:1x): APM_NO_DIRECT_FALLBACK=1 never reaches public GitHub.

Every DNS lookup in the apm process is logged and refused (no real network). Public GitHub hosts must never be
looked up; lookalike hosts must NOT be treated as public GitHub (no no-direct refusal for them).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment  # noqa: E402

PUBLIC = {"github.com", "www.github.com", "api.github.com", "objects.githubusercontent.com",
          "raw.githubusercontent.com", "codeload.github.com", "uploads.github.com"}
URLS = {
    "plain": "https://github.com", "port443": "https://github.com:443", "case_dot": "https://GitHub.com.",
    "prefix": "https://github.com/prefix", "api": "https://api.github.com", "userinfo": "https://user@github.com",
    "schemeless": "github.com", "www": "https://www.github.com",
    "dslash": "//github.com", "tslash": "///github.com", "bslash": "\\\\github.com",
    "ftp": "ftp://github.com",
    "lookalike_suffix": "https://github.com.evil.test", "lookalike_prefix": "https://notgithub.com",
}
R119 = {"dslash", "tslash", "bslash", "ftp"}  # refused at GITHUB_URL parse: exit 1, zero lookups
OPS = {"check": ["self-update", "--check"], "update": ["self-update"]}
HOOK = r'''
import json, os, socket
_log = os.environ["RT_DNS_LOG"]
_orig = socket.getaddrinfo
def _gai(host, *a, **k):
    h = host.decode() if isinstance(host, bytes) else str(host)
    if h not in ("127.0.0.1", "localhost", "::1"):
        with open(_log, "a") as fh:
            fh.write(json.dumps({"host": h.lower().rstrip(".")}) + "\n")
        raise socket.gaierror(socket.EAI_NONAME, "rt: no network")
    return _orig(host, *a, **k)
socket.getaddrinfo = _gai
'''


def _run(tmp_path, url, op):
    iso = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
    env = iso.subprocess_env(overrides={"NO_COLOR": "1", "COLUMNS": "200"})
    for v in ("CI", "GITHUB_ACTIONS", "GITHUB_APM_PAT", "GITHUB_TOKEN", "GH_TOKEN", "APM_RELEASE_METADATA_URL",
              "APM_RELEASE_BASE_URL", "APM_INSTALLER_BASE_URL", "VERSION", "HTTPS_PROXY", "https_proxy"):
        env.pop(v, None)
    hook = tmp_path / "hook"
    hook.mkdir(parents=True)
    (hook / "sitecustomize.py").write_text(HOOK)
    log = tmp_path / "dns.jsonl"
    env.update({"APM_NO_DIRECT_FALLBACK": "1", "GITHUB_URL": url, "RT_DNS_LOG": str(log),
                "PYTHONPATH": str(hook) + os.pathsep + env.get("PYTHONPATH", "")})
    cp = subprocess.run([sys.executable, "-m", "apm_cli.cli", *OPS[op]], cwd=iso.work_root, env=env,
                        capture_output=True, text=True, timeout=120, input="")
    hosts = [json.loads(x)["host"] for x in log.read_text().splitlines()] if log.exists() else []
    return cp, hosts, cp.stdout + cp.stderr


@pytest.mark.parametrize("op", list(OPS))
@pytest.mark.parametrize("url_key", list(URLS))
def test_ND_no_direct(tmp_path, url_key, op):
    cp, hosts, out = _run(tmp_path, URLS[url_key], op)
    refused = "APM_NO_DIRECT_FALLBACK" in out
    parse_refused = "GITHUB_URL" in out
    public_hits = sorted({h for h in hosts if h in PUBLIC})
    print("EVIDENCE " + json.dumps({"cell": f"ND-{url_key}-{op}", "exit": cp.returncode, "hosts": sorted(set(hosts)),
                                    "public_hits": public_hits, "no_direct_refusal": refused,
                                    "parse_refusal": parse_refused,
                                    "tail": out.strip().splitlines()[-1][:200] if out.strip() else ""}))
    if url_key.startswith("lookalike"):
        assert not refused or public_hits, "a lookalike host was treated as public GitHub (no-direct refusal)"
        assert not public_hits, f"lookalike config reached public GitHub: {public_hits}"
    elif url_key in R119:
        assert cp.returncode == 1, f"R119 shape not exit 1 (exit {cp.returncode}): {out[-400:]}"
        assert parse_refused, f"R119 refusal does not name GITHUB_URL: {out[-400:]}"
        assert not hosts, f"R119 shape made network lookups: {hosts}"
    elif url_key == "schemeless":  # R119a: normalised to https://, classified public
        assert not hosts, f"schemeless github.com made lookups: {hosts}"
        assert cp.returncode != 0 and refused and "GITHUB_URL takes" not in out, (
            f"R119a: schemeless github.com must get the no-direct refusal, not a parse refusal: {out[-400:]}")
    else:
        assert not public_hits, f"public GitHub contacted under APM_NO_DIRECT_FALLBACK=1: {public_hits}"
        assert cp.returncode != 0 and (refused or parse_refused), f"no named no-direct refusal (exit {cp.returncode}): {out[-400:]}"


@pytest.mark.parametrize("op", list(OPS))
def test_ND_schemeless_ghes_matches_https(tmp_path, op):
    """R119a: a schemeless GHES GITHUB_URL works as at main == its https:// form (no R119 refusal)."""
    cp_s, hosts_s, out_s = _run(tmp_path / "s", "ghes.corp.example", op)
    cp_h, hosts_h, out_h = _run(tmp_path / "h", "https://ghes.corp.example", op)
    tail = lambda o: o.strip().splitlines()[-1][:200] if o.strip() else ""  # noqa: E731
    print("EVIDENCE " + json.dumps({"cell": f"ND-schemeless_ghes-{op}", "exit": cp_s.returncode, "hosts": sorted(set(hosts_s)),
                                    "https_exit": cp_h.returncode, "https_hosts": sorted(set(hosts_h)),
                                    "tail": tail(out_s), "https_tail": tail(out_h)}))
    assert "GITHUB_URL takes" not in out_s, f"R119a: schemeless GHES refused at parse: {tail(out_s)}"
    assert not (set(hosts_s) & PUBLIC), f"schemeless GHES reached public GitHub: {hosts_s}"
    assert (cp_s.returncode, sorted(set(hosts_s)), tail(out_s)) == (cp_h.returncode, sorted(set(hosts_h)), tail(out_h)), (
        "schemeless GHES differs from https:// form")
