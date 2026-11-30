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
R119 = {"schemeless", "dslash", "tslash", "bslash", "ftp"}  # R119a-bis: refused at GITHUB_URL parse: exit 1, zero lookups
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
    else:
        assert not public_hits, f"public GitHub contacted under APM_NO_DIRECT_FALLBACK=1: {public_hits}"
        assert cp.returncode != 0 and (refused or parse_refused), f"no named no-direct refusal (exit {cp.returncode}): {out[-400:]}"


@pytest.mark.parametrize("op", list(OPS))
def test_ND_schemeless_ghes(tmp_path, op):
    """R119a-bis regression row: a schemeless GHES GITHUB_URL is refused at parse (exit 1, 0 lookups).

    At v0.39.2 / main it failed generically with no lookup, so no working config breaks.
    """
    cp, hosts, out = _run(tmp_path, "ghes.corp.example", op)
    print("EVIDENCE " + json.dumps({"cell": f"ND-schemeless_ghes-{op}", "exit": cp.returncode, "hosts": sorted(set(hosts)),
                                    "tail": out.strip().splitlines()[-1][:200] if out.strip() else ""}))
    assert cp.returncode == 1, f"exit {cp.returncode}: {out[-400:]}"
    assert "GITHUB_URL takes" in out, f"no R119 parse refusal: {out[-400:]}"
    assert not hosts, f"schemeless GHES made lookups: {hosts}"


SECRET_URLS = {
    "userinfo_schemeless": ("user:secret@ghes.example.com", ["secret"]),
    "userinfo_badport": ("https://user:secret@ghes.example.com:badport", ["secret"]),
    "userinfo_at_in_pw": ("user:p@ss@ghes.example.com", ["p@ss"]),
}
SECRET_OPS = {"self_update": ["self-update"], "check": ["self-update", "--check"], "update": ["update"]}


@pytest.mark.parametrize("op", list(SECRET_OPS))
@pytest.mark.parametrize("key", list(SECRET_URLS))
def test_ND_secret_not_echoed(tmp_path, key, op):
    """An invalid GITHUB_URL carrying userinfo: exit 1, 0 lookups, the secret in no output and no file."""
    url, needles = SECRET_URLS[key]
    OPS.setdefault(f"_s_{op}", SECRET_OPS[op])
    cp, hosts, out = _run(tmp_path, url, f"_s_{op}")
    leaked_out = [n for n in needles if n in out]
    leaked_files = []
    for f in tmp_path.rglob("*"):
        if f.is_file() and "hook" not in f.parts:
            try:
                data = f.read_bytes()
            except OSError:
                continue
            leaked_files += [f"{f.relative_to(tmp_path)}:{n}" for n in needles if n.encode() in data]
    print("EVIDENCE " + json.dumps({"cell": f"ND-secret-{key}-{op}", "exit": cp.returncode, "hosts": sorted(set(hosts)),
                                    "leaked_out": leaked_out, "leaked_files": leaked_files,
                                    "files_scanned": sum(1 for f in tmp_path.rglob("*") if f.is_file()),
                                    "tail": "<redacted>" if leaked_out else (out.strip().splitlines()[-1][:200] if out.strip() else "")}))
    assert not leaked_out, f"secret echoed on stdout/stderr ({leaked_out})"
    assert not leaked_files, f"secret written to a file: {leaked_files}"
    assert cp.returncode == 1, f"exit {cp.returncode}"
    assert not hosts, f"lookups made: {hosts}"
