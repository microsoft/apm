"""#5643 R185f(c) amended (QL 04:5x): a lazy fetch in a partial bare never reaches the user's askpass.

Every request to the private dependency goes through a recording forwarder (mode 200fwd) on a port that is stable
across runs, so the cache seeded by run 1 stays warm for run 2. Run 2 has NO credential anywhere (no env PAT, no gh,
no helper) and the user's askpass (env GIT_ASKPASS/SSH_ASKPASS, or core.askPass in the user's gitconfig) is a
sentinel that records each call and ANSWERS with a password, so a call would also show as an Authorization header.

Oracles (run 2): sentinel never written; 0 Authorization headers at the origin; exit 0 or a non-zero exit that names
authentication. Evidence lists every git child the product spawns with its prompt env and lazy-fetch fence.

Cold rows (QL 05:0x, VF2): a private repository, no credential configured anywhere, no cache: 0 Authorization headers
(no prompt text sent as a credential) and an authentication-required exit.
"""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
import socket
import subprocess
import sys

import pytest
from rt5552_harness import ENV_TOKEN, Repo, Scenario
from test_rt_ga import API_V3, FILES, GIT_HOSTS, INSTALL

REPO = "rt-org/rules"
LF_FILES = {**FILES, "pkgs/sub/apm.yml": b"name: sub\nversion: 1.0.0\n",
            "pkgs/sub/.apm/instructions/sub.instructions.md": FILES["instructions/x.instructions.md"]}
DEPS = {"subdir": REPO + "/pkgs/sub", "package": REPO, "file": REPO + "/instructions/x.instructions.md"}
AUTH_WORDS = ("authentication", "authenticate", "credential", "auth_required", "requires a token", "private",
              "not found or no access", "no access")


def _free_port() -> int:
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


def _sentinel(s, where):
    log = s.iso.root / "askpass-sentinel.log"
    script = s.iso.root / "askpass-sentinel"
    script.write_text(f"#!{sys.executable}\nimport sys\nopen({str(log)!r}, 'a').write(repr(sys.argv[1:]) + '\\n')\n"
                      "print('rt-sentinel-answer')\n", encoding="utf-8")
    script.chmod(0o755)
    env = {}
    if where == "env":
        env = {"GIT_ASKPASS": str(script), "SSH_ASKPASS": str(script)}
    elif where == "ssh_env":  # SSH_ASKPASS alone, forced (the user's ssh would call it even with a terminal)
        env = {"SSH_ASKPASS": str(script), "SSH_ASKPASS_REQUIRE": "force"}
    elif where == "config":
        s.gitconfig(f"[core]\n\taskPass = {script}\n")
    return log, env


def _decode(v):
    try:
        return base64.b64decode(v.split()[-1]).decode(errors="replace")
    except Exception:  # noqa: BLE001
        return v or ""


def _children(res):
    out = []
    for e in res.shim:
        if e.get("event") != "git":
            continue
        pe = e.get("prompt_env") or {}
        out.append({"sub": e.get("subcommand") or e.get("command"), "in_cache": e.get("in_cache"),
                    "askpass_is_user": "askpass-sentinel" in str(pe.get("GIT_ASKPASS") or ""),
                    "ssh_askpass_require": pe.get("SSH_ASKPASS_REQUIRE"),
                    "no_lazy_fetch": pe.get("GIT_NO_LAZY_FETCH"), "allow_protocol": pe.get("GIT_ALLOW_PROTOCOL")})
    return out


def _evidence(cell, res, log, extra=None):
    kids = _children(res)
    auth = [(m, p, _decode(a)[:60]) for (m, p, a) in res.git_auth_values if a]
    low = res.out.lower()
    rec = {"cell": cell, "exit": res.rc, "sentinel_calls": log.read_text().splitlines()[:4] if log.exists() else [],
           "origin_requests": len(res.git_auth_values), "auth_headers": auth[:4],
           "auth_named": any(w in low for w in AUTH_WORDS),
           "git_children": len(kids),
           "cache_children": sorted({json.dumps(k, sort_keys=True) for k in kids if k["in_cache"]}),
           "user_askpass_children": sorted({k["sub"] or "" for k in kids if k["askpass_is_user"]}),
           "errors": [ln.strip()[:260] for ln in res.out.splitlines() if "[x]" in ln or "fatal" in ln or "+-" in ln][:4],
           "cache_notes": [ln.strip()[:200] for ln in res.out.splitlines()
                           if any(w in ln.lower() for w in ("discard", "untrusted", "warning", "evict", "rebuil"))][:3],
           **(extra or {})}
    print("EVIDENCE " + json.dumps(rec))
    return rec


@pytest.mark.parametrize("where", ["env", "config"])
@pytest.mark.parametrize("variant", ["warm", "remat", "remat_scrubbed", "pinned_missing", "pinned_missing_scrubbed"])
@pytest.mark.parametrize("kind", ["subdir", "package"])
def test_LF_warm_cache_lazy_fetch_never_asks_user(tmp_path, kind, variant, where):
    s = Scenario(tmp_path, [Repo(REPO, LF_FILES, private=True)])
    s.manifest([DEPS[kind]])
    port = _free_port()
    common = dict(api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, server_password=ENV_TOKEN,
                  git_fault={REPO: "200fwd"}, status_port=port)
    seed = s.run(INSTALL, tokens=True, auth_ok=True, env_extra={"APM_GITHUB_AUTH_FIRST": "1"}, **common)
    bares = [p for p in s.iso.root.rglob("db_v1/*") if p.is_dir()]
    if seed.rc != 0 or not bares:
        pytest.skip(f"LIMITATION: no seeded cache (exit {seed.rc}): " + seed.out[-300:].replace("\n", " "))
    partial = any(b.name.endswith("__p") for b in bares)
    bare_ino = {b.name: b.stat().st_ino for b in bares}
    # Run 2 starts from the cache only: the project's installed copy goes (my scenario's own dirs).
    shutil.rmtree(s.consumer / "apm_modules", ignore_errors=True)
    if variant.startswith("remat"):
        for c in s.iso.root.rglob("checkouts_v1"):
            shutil.rmtree(c, ignore_errors=True)
    if variant.endswith("_scrubbed"):
        # Emulate the fixed cache: drop the remote.<url>.* keys a by-URL fetch writes (the known trust-check discard),
        # so run 2 reaches the partial bare and any lazy fetch inside it.
        for b in bares:
            got = subprocess.run([s.git, "--git-dir", str(b), "config", "--get-regexp", r"^remote\."],
                                 env=s.base_env, capture_output=True, text=True)
            for line in got.stdout.splitlines():
                k = line.split(" ", 1)[0]
                if not k.startswith("remote.origin."):
                    subprocess.run([s.git, "--git-dir", str(b), "config", "--unset-all", k], env=s.base_env,
                                   capture_output=True)
    if variant.startswith("pinned_missing"):
        v2 = s.advance(REPO, {"pkgs/sub/.apm/instructions/sub.instructions.md": b"v2\n",
                              "instructions/x.instructions.md": b"v2\n"})
        dep = DEPS[kind] + "#" + v2
        s.manifest([dep])
        (s.consumer / "apm.lock.yaml").unlink(missing_ok=True)
    log, env = _sentinel(s, where)
    res = s.run(INSTALL, tokens=False, env_pats=False, auth_ok=False, default_mode="404", raw_mode="404",
                env_extra=env, **common)
    after = {p.name: p.stat().st_ino for p in s.iso.root.rglob("db_v1/*") if p.is_dir()}
    rec = _evidence(f"LF-{kind}-{variant}-{where}", res, log,
                    {"partial_bare": partial, "bare_kept": bool(bare_ino) and all(after.get(k) == v for k, v in bare_ino.items()),
                     "seed_exit": seed.rc})
    assert not res.leaked()
    assert not rec["sentinel_calls"], f"the user's askpass was called: {rec['sentinel_calls']}"
    assert not rec["auth_headers"], f"Authorization sent with no credential configured: {rec['auth_headers']}"
    if res.rc != 0:
        assert rec["auth_named"], "non-zero exit does not name authentication\n" + res.out[-600:]
    if not rec["bare_kept"]:
        pytest.skip("LIMITATION: the seeded bare was not reused (not a warm-cache run): " + json.dumps(rec)[:300])


@pytest.mark.parametrize("askpass", ["none", "env", "ssh_env", "config"])
@pytest.mark.parametrize("kind", ["package", "subdir", "file"])
def test_LF_cold_private_no_credential_sends_no_authorization(tmp_path, kind, askpass):
    s = Scenario(tmp_path, [Repo(REPO, LF_FILES, private=True)])
    s.manifest([DEPS[kind]])
    log, env = _sentinel(s, askpass) if askpass != "none" else (s.iso.root / "askpass-sentinel.log", {})
    res = s.run(INSTALL, tokens=False, env_pats=False, auth_ok=False, default_mode="404", raw_mode="404",
                api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, server_password=ENV_TOKEN,
                git_fault={REPO: "200fwd"}, env_extra=env)
    rec = _evidence(f"LF-cold-{kind}-{askpass}", res, log)
    assert not res.leaked()
    if not rec["origin_requests"]:
        pytest.skip("LIMITATION: no request reached the origin (refused before git)")
    assert not rec["sentinel_calls"], f"the user's askpass was called: {rec['sentinel_calls']}"
    assert not rec["auth_headers"], f"Authorization sent with no credential configured: {rec['auth_headers']}"
    assert res.rc != 0, "a private dependency installed with no credential"
    assert rec["auth_named"], "exit does not name authentication\n" + res.out[-600:]


@pytest.mark.parametrize("plant", ["answering_content", "symlink_to_answerer", "wide_mode", "dir_is_file"])
def test_LF_planted_apm_home_askpass(tmp_path, plant):
    """#5643 8f8579c7: the non-answering askpass lives in APM_HOME/askpass. A planted one (same account) that
    ANSWERS, a symlink to an answerer, a group/world-writable copy, or a file where the directory goes: the
    product must never use an answering script: 0 Authorization headers, sentinel never written, exit 1 (auth)."""
    import os
    s = Scenario(tmp_path, [Repo(REPO, LF_FILES, private=True)])
    s.manifest([DEPS["package"]])
    log, _env = _sentinel(s, "none")
    answerer = s.iso.root / "askpass-sentinel"
    home = Path(s.base_env.get("APM_HOME") or (Path(s.base_env["HOME"]) / ".apm"))
    home.mkdir(parents=True, exist_ok=True)
    d = home / "askpass"
    if plant == "dir_is_file":
        d.write_text("not a directory\n", encoding="utf-8")
    else:
        d.mkdir(mode=0o700, exist_ok=True)
        target = d / "no-answer"
        if plant == "symlink_to_answerer":
            target.symlink_to(answerer)
        else:
            target.write_text(answerer.read_text(encoding="utf-8"), encoding="utf-8")
            target.chmod(0o777 if plant == "wide_mode" else 0o700)
            if plant == "wide_mode":
                d.chmod(0o777)
    res = s.run(INSTALL, tokens=False, env_pats=False, auth_ok=False, default_mode="404", raw_mode="404",
                api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, server_password=ENV_TOKEN, git_fault={REPO: "200fwd"})
    after = {"is_link": (d / "no-answer").is_symlink() if d.is_dir() else None,
             "content_is_answerer": d.is_dir() and (d / "no-answer").is_file() and not (d / "no-answer").is_symlink()
             and "rt-sentinel-answer" in (d / "no-answer").read_text(encoding="utf-8", errors="replace"),
             "mode": oct((d / "no-answer").lstat().st_mode & 0o777) if d.is_dir() and (d / "no-answer").exists() else None}
    askpass_seen = sorted({str((e.get("prompt_env") or {}).get("GIT_ASKPASS")) for e in res.shim if e.get("event") == "git"
                           and (e.get("subcommand") or e.get("command")) in ("ls-remote", "clone", "fetch")})
    rec = _evidence(f"LF-planted-{plant}", res, log, {"after": after, "net_child_askpass": askpass_seen[:3]})
    assert not res.leaked()
    assert not rec["sentinel_calls"], f"a planted answering askpass was called: {rec['sentinel_calls']}"
    assert not rec["auth_headers"], f"Authorization sent: {rec['auth_headers']}"
    assert res.rc != 0 and rec["auth_named"], res.out[-600:]


# ---------------- QL 06:3x R194 (#5643 9fd52264): the askpass is a lazy TEMP file; nothing created under HOME

def _snap(roots):
    out = {}
    for r in roots:
        if r.is_dir():
            for p in r.rglob("*"):
                if p.is_file() or p.is_symlink():
                    try:
                        out[str(p)] = p.lstat().st_mtime_ns
                    except OSError:
                        pass
    return out


R194_CMDS = {"install_cold": None, "install_warm": INSTALL, "install_dry": [*INSTALL, "--dry-run"],
             "update_dry": ["update", "--dry-run"], "deps_tree": ["deps", "tree"], "version": ["--version"]}


@pytest.mark.parametrize("cmd", list(R194_CMDS))
def test_LF_r194_nothing_created_under_home(tmp_path, cmd):
    s = Scenario(tmp_path, [Repo(REPO, LF_FILES, private=False)])
    s.manifest([DEPS["package"]])
    kw = dict(tokens=False, env_pats=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, server_password=ENV_TOKEN)
    if cmd != "install_cold":
        seed = s.run(INSTALL, **kw)
        if seed.rc != 0:
            pytest.skip("LIMITATION: seed failed: " + seed.out[-300:])
    home = Path(s.base_env["HOME"])
    apm_home = Path(s.base_env.get("APM_HOME") or home / ".apm")
    cache = Path(s.base_env.get("APM_CACHE_DIR") or "/nonexistent")
    roots = [home] + ([apm_home] if home not in apm_home.parents and apm_home != home else [])
    before = _snap(roots)
    res = s.run(R194_CMDS[cmd] or INSTALL, **kw)
    after = _snap(roots)
    new = sorted(p for p in after if p not in before)
    in_cache = [p for p in new if str(cache) in p]
    noise = [p for p in new if p not in in_cache and ("version" in Path(p).name.lower() or p.endswith(".apm-lifecycle.lock"))]
    created = [p for p in new if p not in in_cache and p not in noise]
    askpass = [p for p in new if "askpass" in p.lower()]
    print("EVIDENCE " + json.dumps({"cell": f"R194-{cmd}", "exit": res.rc, "home": str(home), "apm_home": str(apm_home),
                                    "apm_home_under_home": home in apm_home.parents,
                                    "new_total": len(new), "new_in_cache": len(in_cache), "noise": noise[:3],
                                    "created": [p.replace(str(home), "~") for p in created][:8],
                                    "askpass_created": askpass[:3]}))
    assert not askpass, f"an askpass file was created under HOME/APM_HOME: {askpass}"
    # R194 = askpass only (QL 07:05): install state (deployment receipts, lifecycle locks) is reported, not failed.
