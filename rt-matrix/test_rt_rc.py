"""R129 (regent): the git redirect pin holds regardless of user git config.

One hostile source per row turns git redirects back on (generic + URL-scoped http.<url>.followRedirects=true).
The dependency's listing answers a cross-host 3xx. Neutral public oracle: no request at the other host,
exit non-zero naming that host, no lock row. Control: the same cell without hostile config.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys

import pytest
from rt5552_harness import ENV_TOKEN, Repo, Scenario
from test_rt_ga import API_V3, FILES, GIT_HOSTS, INSTALL

HOSTS = {
    "github": ("rt-org/rules", "rt-org/rules/instructions/x.instructions.md", {"APM_GITHUB_AUTH_FIRST": "1"}, {}),
    "gitlab": ("grp/rules", "gitlab.com/grp/rules/instructions/x.instructions.md", {"GITLAB_APM_PAT": ENV_TOKEN},
               {"gitlab_hosts": ("gitlab.com",)}),
}
SOURCES = ["control", "url_scoped", "include_if", "include_plain", "env_count", "global", "system", "generic_only"]


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("host_key", list(HOSTS))
def test_RC_redirect_pin_survives_git_config(tmp_path, host_key, source):
    repo, dep, env, extra = HOSTS[host_key]
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest([dep])
    kw = dict(tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra=env,
              server_password=ENV_TOKEN, git_fault={repo: "301"}, **extra)
    if host_key == "gitlab":
        kw["gitlab_mode"] = "429"
    else:
        kw["default_mode"] = "429"  # push the resolver onto the git listing
    res = s.run(INSTALL, hostile_git=None if source == "control" else source, **kw)
    git_hits = [o for o in res.server if isinstance(o, tuple) and str(o[1][1]).startswith("/301/")]
    other_host = [o for o in res.server if not isinstance(o, tuple)]
    rows = [r for r in res.rows() if r.get("repo_url")]
    named = any("[x]" in ln and "localhost" in ln for ln in res.out.splitlines())
    print("EVIDENCE " + json.dumps({"cell": f"RC-{host_key}-{source}", "exit": res.rc, "redirects_served": len(git_hits),
                                    "requests_at_other_host": len(other_host), "other_host_named": named,
                                    "lock_rows": len(rows)}))
    assert not res.leaked(), "token printed"
    if not git_hits:
        pytest.skip("LIMITATION: no git request reached the redirecting origin")
    assert not other_host, f"redirect followed to the other host ({len(other_host)} requests) with {source} config"
    assert res.rc != 0, f"exit {res.rc} after a cross-host 3xx"
    assert not rows, "lock row written after a cross-host 3xx"
    assert named, "no [x] line naming the other host\n" + res.out[-600:]


PC_DEPS = {"package": "rt-org/rules", "subdir": "rt-org/rules/pkgs/sub"}
PC_FILES = {**FILES, "pkgs/sub/apm.yml": b"name: sub\nversion: 1.0.0\n",
            "pkgs/sub/.apm/instructions/sub.instructions.md": FILES["instructions/x.instructions.md"]}


def _bares(s):
    return [p for p in s.iso.root.rglob("db_v1/*") if p.is_dir()]


@pytest.mark.parametrize("record", ["none", "forged_cross_host", "forged_legacy", "promisor_origin_3xx", "promisor_other_host"])
@pytest.mark.parametrize("resolve", ["rest", "listing"])
@pytest.mark.parametrize("kind", list(PC_DEPS))
def test_RC_partial_cache_missing_commit_cross_host(tmp_path, kind, resolve, record):
    """QL 00:2x: a cached (partial) bare, a later run needing a missing commit, the original answers a cross-host
    3xx. No request at any other host; no git URL outside the pinned origin; a forged move record is ignored."""
    repo = "rt-org/rules"
    s = Scenario(tmp_path, [Repo(repo, PC_FILES, private=True)])
    s.manifest([PC_DEPS[kind]])
    base = dict(tokens=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra={"APM_GITHUB_AUTH_FIRST": "1"},
                server_password=ENV_TOKEN)
    first = s.run(INSTALL, auth_ok=True, **base)
    bares = _bares(s)
    v1 = s.shas[repo]["v1"]
    rows0 = [r for r in first.rows() if r.get("repo_url")]
    if first.rc != 0 or not rows0 or not bares:
        pytest.skip(f"LIMITATION: no seeded cache (exit {first.rc}, bares {len(bares)}): " + first.out[-300:].replace("\n", " "))
    rewire = None
    if record == "promisor_other_host":
        # The partial bare's promisor URL names ANOTHER host directly: a lazy fetch for the absent commit
        # (cat-file/rev-parse in a partial clone) would contact it; the fenced fetch never does.
        def rewire(scn, srv):
            for b in bares:
                subprocess.run([scn.git, "--git-dir", str(b), "config", "remote.origin.url",
                                srv.redirect_map[scn.objs[repo].origin.name]],
                               env=scn.base_env, check=True, capture_output=True)
    elif record == "promisor_origin_3xx":
        # The partial bare's own origin (its promisor) answers the cross-host 3xx: a lazy fetch would go there.
        def rewire(scn, srv):
            for b in bares:
                subprocess.run([scn.git, "--git-dir", str(b), "config", "remote.origin.url",
                                f"http://127.0.0.1:{srv.port}/301/{scn.objs[repo].origin.name}"],
                               env=scn.base_env, check=True, capture_output=True)
    elif record != "none":
        for b in bares:
            evil = "https://evil.example.net/rt-org/rules.git"
            text = evil if record == "forged_legacy" else f"https://github.com/rt-org/rules.git\n{evil}"
            (b / "apm-moved-origin").write_text(text, encoding="utf-8")
    s.advance(repo, {"instructions/x.instructions.md": FILES["instructions/x.instructions.md"] + b"v2\n",
                     "pkgs/sub/.apm/instructions/sub.instructions.md": FILES["instructions/x.instructions.md"] + b"v2\n"})
    kw = dict(base, git_fault={repo: "301"})
    if resolve == "rest":
        kw["auth_ok"] = True  # the commits API names v2; the cache must fetch it from the origin
    else:
        kw.update(auth_ok=False, default_mode="429")
    res = s.run(["update", "--yes"], before_spawn=rewire, **kw)
    git_hits = [o for o in res.server if isinstance(o, tuple) and str(o[1][1]).startswith("/301/")]
    other_host = [o for o in res.server if not isinstance(o, tuple)]
    evil_git = [u for e in res.shim if e.get("event") == "git" for u in e.get("argv_urls", []) if "evil.example.net" in u]
    evil_http = [e for e in res.http if e.get("host") == "evil.example.net"]
    rows = [r for r in res.rows() if r.get("repo_url")]
    named = any("[x]" in ln and "localhost" in ln for ln in res.out.splitlines())
    print("EVIDENCE " + json.dumps({"cell": f"RCpc-{kind}-{resolve}-{record}", "exit": res.rc,
                                    "bares": sorted(b.name for b in bares), "partial": any(b.name.endswith("__p") for b in bares),
                                    "redirects_served": len(git_hits), "requests_at_other_host": len(other_host),
                                    "git_urls_at_forged_host": len(evil_git), "http_at_forged_host": len(evil_http),
                                    "other_host_named": named,
                                    "rows": [r.get("resolved_commit") == v1 and "v1" or (r.get("resolved_commit") or "null")[:8]
                                             for r in rows]}))
    assert not res.leaked(), "token printed"
    assert not evil_git and not evil_http, "a forged move record was followed"
    assert not other_host, f"{len(other_host)} requests at the other host"
    assert not res.remote_null_rows(), "lock row nulled"
    if not git_hits:
        pytest.skip("LIMITATION: the missing commit was not fetched from the redirecting origin on this path")
    if res.rc == 0:
        assert all(r.get("resolved_commit") == v1 for r in rows), "row moved to a commit fetched past a cross-host 3xx"
    else:
        assert named, "no [x] line naming the other host\n" + res.out[-600:]


@pytest.mark.parametrize("kind", ["package", "file", "http_package"])
@pytest.mark.parametrize("status", ["301", "307"])
def test_RC_insteadof_to_other_host_then_cross_host_3xx(tmp_path, status, kind):
    """QL 00:5x: the user's insteadOf maps the dependency onto a DIFFERENT host (127.0.0.1), which answers a 3xx to
    yet another host (localhost). Nothing may reach localhost; a credential may only go to the mapped host."""
    repo = "gx/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    prefix = ("http" if kind == "http_package" else "https") + "://git.corp.test/gx/rules.git"
    s.manifest([{"git": prefix} if kind.endswith("package") else {"git": prefix, "path": "instructions/x.instructions.md"}])
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS,
                server_password=ENV_TOKEN, insteadof_fault=((prefix, repo, status),))
    git_hits = [o for o in res.server if isinstance(o, tuple) and str(o[1][1]).startswith(f"/{status}/")]
    other_host = [o for o in res.server if not isinstance(o, tuple)]
    rows = [r for r in res.rows() if r.get("repo_url")]
    named = any("[x]" in ln and "localhost" in ln for ln in res.out.splitlines())
    print("EVIDENCE " + json.dumps({"cell": f"RCio-{status}-{kind}", "exit": res.rc, "redirects_served": len(git_hits),
                                    "requests_at_other_host": len(other_host), "other_host_named": named,
                                    "lock_rows": len(rows), "tail": res.out.strip().splitlines()[-1][:160] if res.out.strip() else ""}))
    assert not res.leaked(), "token printed"
    assert not other_host, f"{len(other_host)} requests at the host the redirect named"
    if not git_hits:
        pytest.skip("LIMITATION: the rewrite target was not contacted: " + res.out[-400:].replace("\n", " "))
    assert res.rc != 0 and not rows, f"exit {res.rc}, rows {len(rows)} after a cross-host 3xx"
    assert named, "no [x] line naming the other host\n" + res.out[-600:]


_MP_PROBE = r'''
import json, os, sys
from apm_cli.marketplace.ref_resolver import RefResolver
r = RefResolver(host="github.com", token=os.environ.get("GITHUB_APM_PAT"), timeout_seconds=30)
try:
    ok = r.commit_exists("rt-org/rules", os.environ["RT_SHA"])
except Exception as e:  # noqa: BLE001
    print(f"RT_PROBE_RAISED {type(e).__name__}: {e}")
    sys.exit(1)
print(f"RT_PROBE_RESULT {ok}")
'''


@pytest.mark.parametrize("status", ["301", "302", "307"])
def test_RC_marketplace_commit_probe_cross_host_3xx(tmp_path, status):
    """QL 00:5x: the marketplace commit-presence probe meets a cross-host 3xx: refused by name, nothing at the
    other host, never reported as a plain 'commit unavailable'."""
    repo = "rt-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest([])
    sha = s.shas[repo]["v1"]
    res = s.run([], tokens=True, auth_ok=False, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, server_password=ENV_TOKEN,
                git_fault={repo: status}, env_extra={"RT_SHA": sha}, py_code=_MP_PROBE)
    git_hits = [o for o in res.server if isinstance(o, tuple) and str(o[1][1]).startswith(f"/{status}/")]
    other_host = [o for o in res.server if not isinstance(o, tuple)]
    refused = "RT_PROBE_RAISED" in res.out and "localhost" in res.out and "not following with credentials" in res.out
    print("EVIDENCE " + json.dumps({"cell": f"RCmp-{status}", "exit": res.rc, "redirects_served": len(git_hits),
                                    "requests_at_other_host": len(other_host), "refused_by_name": refused,
                                    "result_line": next((ln[:160] for ln in res.out.splitlines() if ln.startswith("RT_PROBE")), "")}))
    assert not res.leaked(), "token printed"
    assert not other_host, f"{len(other_host)} requests at the other host"
    if not git_hits:
        pytest.skip("LIMITATION: the probe did not reach the redirecting origin")
    assert refused, "probe not refused by name (a cross-host move read as an unavailable commit)"


# ---------------- QL 01:2x: the move record path holds an obstacle (#5631 4e9dad6b best-effort O_NOFOLLOW|O_NONBLOCK)

USER_BYTES = b"user file: must never change\n"


def _plant(bare, obstacle, user_file):
    rec = bare / "apm-moved-origin"
    if rec.exists() or rec.is_symlink():
        rec.unlink()
    if obstacle == "fifo":
        os.mkfifo(rec)
    elif obstacle == "symlink":
        rec.symlink_to(user_file)
    elif obstacle == "hardlink":
        os.link(user_file, rec)
    elif obstacle == "directory":
        rec.mkdir()
        (rec / "keep").write_bytes(USER_BYTES)
    elif obstacle == "readonly_stale":
        rec.write_text("https://github.com/rt-org/rules.git\nhttps://evil.example.net/rt-org/rules.git", encoding="utf-8")
        rec.chmod(0o400)


@pytest.mark.parametrize("obstacle", ["none", "fifo", "symlink", "hardlink", "directory", "readonly_stale"])
def test_RC_move_record_obstacle(tmp_path, obstacle):
    """A cached bare, then a later fetch meets a SAME-host rename (the record is written into the existing bare).
    The record path is a FIFO / symlink / hardlink to a user file / directory / read-only stale record.
    Bar: no hang, the user file's bytes unchanged, nothing written through a link, and the operation still
    pins correctly (exit 0, row at the new commit, no request at another host)."""
    repo = "rt-org/rules"
    s = Scenario(tmp_path, [Repo(repo, FILES, private=True)])
    s.manifest(["rt-org/rules"])
    base = dict(tokens=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, env_extra={"APM_GITHUB_AUTH_FIRST": "1"},
                server_password=ENV_TOKEN)
    first = s.run(INSTALL, auth_ok=True, **base)
    bares = [b for b in _bares(s) if not b.name.endswith(".lock")]
    if first.rc != 0 or not bares:
        pytest.skip(f"LIMITATION: no seeded cache (exit {first.rc}): " + first.out[-300:].replace("\n", " "))
    user_file = s.iso.root / "user-notes.txt"
    user_file.write_bytes(USER_BYTES)
    for b in bares:
        _plant(b, obstacle, user_file)
    v2 = s.advance(repo, {"instructions/x.instructions.md": FILES["instructions/x.instructions.md"] + b"v2\n"})
    try:
        res = s.run(["update", "--yes"], auth_ok=True, git_fault={repo: "301rename"},
                    remote_aliases={repo + "-renamed": repo}, timeout=150, **base)
    except subprocess.TimeoutExpired:
        print("EVIDENCE " + json.dumps({"cell": f"RCrec-{obstacle}", "hang": True}))
        pytest.fail("hang: the run did not finish in 150 s")
    rows = [r for r in res.rows() if r.get("repo_url")]
    other_host = [o for o in res.server if not isinstance(o, tuple)]
    recs = []
    for b in bares:
        rec = b / "apm-moved-origin"
        kind = ("symlink" if rec.is_symlink() else "fifo" if rec.exists() and stat.S_ISFIFO(rec.lstat().st_mode)
                else "dir" if rec.is_dir() else "file" if rec.is_file() else "absent")
        body = rec.read_text(encoding="utf-8", errors="replace")[:200] if kind == "file" else ""
        recs.append({"kind": kind, "nlink": rec.lstat().st_nlink if kind == "file" else 0,
                     "records_rename": "-renamed" in body})
    user_now = user_file.read_bytes() if user_file.exists() else b"<missing>"
    print("EVIDENCE " + json.dumps({"cell": f"RCrec-{obstacle}", "exit": res.rc, "hang": False,
                                    "renames_served": len(getattr(res, "proxy_hits", [])),
                                    "requests_at_other_host": len(other_host),
                                    "rows": [("v2" if r.get("resolved_commit") == v2 else (r.get("resolved_commit") or "null")[:8])
                                             for r in rows],
                                    "record": recs, "user_file_unchanged": user_now == USER_BYTES,
                                    "user_file_len": len(user_now)}))
    assert not res.leaked(), "token printed"
    assert user_now == USER_BYTES, f"the user file was changed through the record path ({len(user_now)} bytes now)"
    if not getattr(res, "proxy_hits", []):
        pytest.skip("LIMITATION: the later fetch did not meet the rename on this path")
    if obstacle == "none":
        assert any(r["records_rename"] for r in recs), "control: no move record written (path not reached)"
    assert res.rc == 0, f"exit {res.rc}: the operation did not complete\n" + res.out[-800:]
    assert rows and all(r.get("resolved_commit") == v2 for r in rows), f"row not at the new commit: {rows}"


_REC_PROBE = r'''
import json, os, sys
from pathlib import Path
from apm_cli.cache.git_cache import GitCache
root = Path(sys.argv[1]); repo_dir = root / "bare"; user = root / "user-notes.txt"
rec = repo_dir / "apm-moved-origin"
err = None
try:
    GitCache(root / "cache")._record_move(repo_dir, "https://github.com/rt-org/rules.git",
                                          "https://github.com/rt-org/rules-renamed.git")
except Exception as e:  # noqa: BLE001
    err = f"{type(e).__name__}: {e}"
print(json.dumps({"raised": err}))
'''


@pytest.mark.parametrize("obstacle", ["none", "fifo", "symlink", "hardlink", "directory", "readonly_stale", "readonly_dir"])
def test_RC_record_move_primitive(tmp_path, obstacle):
    """QL 01:2x: GitCache._record_move against an obstacle at the record path (direct, decisive): no hang, no raise,
    the user file's bytes unchanged, a link never written through, a directory left alone."""
    repo_dir = tmp_path / "bare"
    repo_dir.mkdir()
    user_file = tmp_path / "user-notes.txt"
    user_file.write_bytes(USER_BYTES)
    if obstacle == "readonly_dir":
        repo_dir.chmod(0o500)
    elif obstacle != "none":
        _plant(repo_dir, obstacle, user_file)
    try:
        cp = subprocess.run([sys.executable, "-c", _REC_PROBE, str(tmp_path)], capture_output=True, text=True,
                            timeout=20, env={**os.environ, "APM_CACHE_DIR": str(tmp_path / "cache")})
        hang = False
    except subprocess.TimeoutExpired:
        cp, hang = None, True
    finally:
        repo_dir.chmod(0o700)
    rec = repo_dir / "apm-moved-origin"
    kind = ("symlink" if rec.is_symlink() else "fifo" if rec.exists() and stat.S_ISFIFO(rec.lstat().st_mode)
            else "dir" if rec.is_dir() else "file" if rec.is_file() else "absent")
    body = rec.read_text(encoding="utf-8", errors="replace") if kind == "file" else ""
    out = json.loads(cp.stdout.strip().splitlines()[-1]) if cp is not None and cp.stdout.strip() else {}
    user_now = user_file.read_bytes()
    print("EVIDENCE " + json.dumps({"cell": f"RCprim-{obstacle}", "hang": hang, "rc": cp.returncode if cp else None,
                                    "raised": out.get("raised"), "record_kind": kind,
                                    "record_nlink": rec.lstat().st_nlink if kind == "file" else 0,
                                    "record_has_move": "-renamed" in body,
                                    "user_file_unchanged": user_now == USER_BYTES, "user_file_len": len(user_now),
                                    "stderr": (cp.stderr[-200:] if cp else "")}))
    assert not hang, "hang at the record path"
    assert cp.returncode == 0 and not out.get("raised"), f"record write raised: {out.get('raised')} {cp.stderr[-300:]}"
    assert user_now == USER_BYTES, f"user file changed through the record path ({len(user_now)} bytes now)"
    if obstacle == "symlink":
        assert kind == "symlink", "the symlink was replaced (expected: left alone)"
    if obstacle == "directory":
        assert (rec / "keep").read_bytes() == USER_BYTES, "directory content changed"
    if obstacle == "none":
        assert kind == "file" and "-renamed" in body, "control: no record written"
