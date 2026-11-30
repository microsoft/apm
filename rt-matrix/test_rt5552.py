"""#5552 acceptance cells. Run: RT_REPO=<apm checkout> <venv>/bin/python -m pytest test_rt5552.py -p no:xdist -rA"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from rt5552_harness import ENV_TOKEN, FILL_TOKEN, GH_TOKEN, REPO, Repo, Scenario

RULE = b"---\napplyTo: '**'\ndescription: csharp\n---\n# C# rules v1\n"
RULE2 = b"---\napplyTo: '**'\ndescription: go\n---\n# Go rules v1\n"
PKG_YML = b"name: fullpkg\nversion: 1.0.0\n"
FILES = {
    "instructions/csharp.instructions.md": RULE,
    "presets/common/apm.yml": b"name: common\nversion: 1.0.0\n",
    "presets/common/.apm/instructions/common.instructions.md": b"---\napplyTo: '**'\n---\n# common\n",
}
VDEP = "rt-org/rules/instructions/csharp.instructions.md"
VDEP2 = "rt-org/other/instructions/go.instructions.md"
DEPNAME = "csharp.instructions.md"
INSTALL = ["install", "--target", "copilot", "--no-policy"]


def scen(tmp_path: Path, **kw) -> Scenario:
    repos = kw.pop("repos", None) or [Repo("rt-org/rules", FILES, **kw)]
    return Scenario(tmp_path, repos)


def vrow(res, vpath="instructions/csharp.instructions.md"):
    rows = [r for r in res.rows() if r.get("virtual_path") == vpath]
    return rows[0] if rows else None


def assert_d1(res, *, sha: str | None, dep: str = DEPNAME, creds_offered: bool = False):
    """D1 contract. Either exit 0 with every row carrying resolved_commit (== sha when
    given), or exit != 0 naming the dependency and APM_GITHUB_AUTH_FIRST. Never a null row
    with exit 0. On a throttle alone no credential is resolved or sent."""
    null_rows = res.remote_null_rows()
    msgs = []
    if res.rc == 0:
        if null_rows:
            msgs.append(f"exit 0 with null resolved_commit rows: {[r.get('virtual_path') or r.get('repo_url') for r in null_rows]}")
        if sha is not None:
            row = vrow(res)
            if row is None or row.get("resolved_commit") != sha:
                msgs.append(f"row commit {row and row.get('resolved_commit')} != {sha}")
    else:
        if dep not in res.out and "rt-org/rules" not in res.out:
            msgs.append("non-zero exit does not name the dependency")
        if "APM_GITHUB_AUTH_FIRST" not in res.out:
            msgs.append("non-zero exit does not name APM_GITHUB_AUTH_FIRST")
        if null_rows:
            msgs.append("non-zero exit but lock carries null rows")
    if res.api_auth():
        msgs.append(f"credential sent on REST after throttle: {[(e['path'], e['mode']) for e in res.api_auth()]}")
    if res.cred_events():
        msgs.append(f"credential resolved: {[e.get('command') or e['event'] for e in res.cred_events()]}")
    if res.git_auth():
        msgs.append("credential sent on git")
    if res.leaked():
        msgs.append(f"token printed: {len(res.leaked())}")
    assert not msgs, "; ".join(msgs) + "\n---\n" + res.out[-2500:]


# ---------------- baseline / controls ----------------

def test_C00_control_ok(tmp_path):
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL)
    assert res.rc == 0, res.out
    assert vrow(res)["resolved_commit"] == s.shas["rt-org/rules"]["v1"], res.lock_text


@pytest.mark.parametrize("mode", ["403rem0", "429", "403sec", "403retry"])
def test_C01_04_throttle_unpinned_vfile_lsremote_ok(tmp_path, mode):
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode=mode)
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


def test_C05_throttle_with_tokens_present_never_sent(tmp_path):
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL + ["--verbose"], default_mode="403rem0", tokens=True)
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"], creds_offered=True)


@pytest.mark.parametrize("mode", ["403sec", "403api", "403abuse"])
def test_C05b_body_only_throttle_with_tokens_never_sent(tmp_path, mode):
    """403 without rate-limit headers, throttle wording in the body; tokens in env, gh and git credential fill."""
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL + ["--verbose"], default_mode=mode, tokens=True)
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"], creds_offered=True)


def test_C06_auth_first_sends_token_up_front(tmp_path):
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True, env_extra={"APM_GITHUB_AUTH_FIRST": "1"})
    assert res.rc == 0, res.out
    assert vrow(res)["resolved_commit"] == s.shas["rt-org/rules"]["v1"]
    assert res.api_auth(), "auth-first did not authenticate the REST call"
    assert not res.leaked(), "token printed"


def test_C07_throttle_and_lsremote_unreachable_fails_closed(tmp_path):
    s = scen(tmp_path, mapped=False)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode="403rem0")
    assert res.rc != 0, "exit 0 although commit is unresolvable\n" + str(res.lock_text) + res.out[-1500:]
    assert_d1(res, sha=None)


def test_C08a_throttle_and_lsremote_auth_challenge_no_creds(tmp_path):
    s = scen(tmp_path, private=True)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode="403rem0")
    assert res.rc != 0, "exit 0 although commit is unresolvable\n" + str(res.lock_text)
    assert_d1(res, sha=None)


def test_C08b_throttle_then_git_auth_challenge_with_creds(tmp_path):
    """After a GENUINE git auth challenge (#3185) a credential may be used. Never exit0+null."""
    s = scen(tmp_path, private=True)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True)
    null_rows = [r for r in res.rows() if not r.get("resolved_commit")]
    assert not (res.rc == 0 and null_rows), "exit 0 with null row\n" + res.out[-1500:]
    assert not res.api_auth(), "token sent on REST after throttle"
    assert not res.leaked()


def test_C09_404_control_escalates_to_token(tmp_path):
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode="404", tokens=True)
    assert res.rc == 0, res.out
    assert vrow(res)["resolved_commit"] == s.shas["rt-org/rules"]["v1"], res.lock_text
    assert res.api_auth(), "404 did not escalate to the token (control)"
    assert not res.leaked()


def test_C10_pinned_sha_unaffected(tmp_path):
    s = scen(tmp_path)
    sha = s.shas["rt-org/rules"]["v1"]
    s.manifest([f"{VDEP}#{sha}"])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True)
    assert_d1(res, sha=sha)


def test_C11_named_tag_vfile_under_throttle(tmp_path):
    s = scen(tmp_path)
    s.manifest([f"{VDEP}#v1.0.0"])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True)
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


def test_C12_full_package_named_ref_under_throttle(tmp_path):
    s = scen(tmp_path, repos=[Repo("rt-org/fullpkg", {"apm.yml": PKG_YML, ".apm/instructions/x.instructions.md": RULE})])
    s.manifest(["rt-org/fullpkg#v1.0.0"])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True)
    rows = res.rows()
    assert res.rc == 0 and rows and rows[0].get("resolved_commit") == s.shas["rt-org/fullpkg"]["v1"], res.out[-1500:]
    assert not res.api_auth() and not res.cred_events()


def test_C13_unpinned_subdir_under_throttle(tmp_path):
    s = scen(tmp_path)
    s.manifest([{"git": "https://github.com/rt-org/rules.git", "path": "presets/common"}])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True)
    null_rows = [r for r in res.rows() if not r.get("resolved_commit")]
    assert res.rc == 0 and not null_rows, res.out[-1500:]
    assert not res.api_auth() and not res.cred_events()


def test_C14_mixed_batch_one_throttled_no_null_row(tmp_path):
    s = scen(tmp_path, repos=[Repo("rt-org/rules", FILES), Repo("rt-org/other", {"instructions/go.instructions.md": RULE2})])
    s.manifest([VDEP, VDEP2])
    res = s.run(INSTALL, modes={"rt-org/rules": "403rem0"})
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


def test_C15_mixed_batch_throttled_and_unreachable_no_partial_lock(tmp_path):
    s = scen(tmp_path, repos=[Repo("rt-org/rules", FILES, mapped=False), Repo("rt-org/other", {"instructions/go.instructions.md": RULE2})])
    s.manifest([VDEP, VDEP2])
    res = s.run(INSTALL, modes={"rt-org/rules": "403rem0"})
    assert res.rc != 0, "exit 0 although one dep is unresolvable\n" + str(res.lock_text)
    assert_d1(res, sha=None)


def _locked(s):
    s.manifest([VDEP])
    first = s.run(INSTALL)
    assert first.rc == 0 and vrow(first)["resolved_commit"], first.out
    return first


def test_C16_existing_row_preserved_on_reinstall(tmp_path):
    s = scen(tmp_path)
    first = _locked(s)
    res = s.run(INSTALL, default_mode="403rem0")
    assert res.rc == 0, res.out[-1500:]
    assert res.lock_text == first.lock_text, "lock rewritten under throttle"


def test_C17_update_under_throttle_never_nulls_row(tmp_path):
    s = scen(tmp_path)
    _locked(s)
    v2 = s.advance("rt-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
    ctrl = scen(tmp_path / "ctrl")  # no-throttle control of the same update (in_no_throttle_control)
    _locked(ctrl)
    ctrl.advance("rt-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
    ctrl.run(["update", "--yes"])
    res = s.run(["update", "--yes"], default_mode="403rem0")
    row = vrow(res)
    assert row and row.get("resolved_commit"), "update nulled the existing row\n" + res.out[-1500:]
    if res.rc == 0:
        assert row["resolved_commit"] in (v2, s.shas["rt-org/rules"]["v1"])
    assert not res.api_auth(), "credential sent on REST after throttle"


def test_C17c_update_listing_anonymous_after_throttle(tmp_path):
    """R73 (b): apm update on github.com, anonymous-first (no APM_GITHUB_AUTH_FIRST), commits call throttled.
    The post-throttle git LISTING carries no Authorization/extraheader, even though the content phase of the
    same command may later resolve a token (rule 2 holds per request). Paired no-throttle control included."""
    def world(root):
        w = scen(root)
        _locked(w)
        w.advance("rt-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
        return w

    world(tmp_path / "ctrl").run(["update", "--yes"], tokens=True)
    s = world(tmp_path / "thr")
    res = s.run(["update", "--yes"], path_modes={"commits": "403rem0"}, tokens=True)
    thr = [e.get("ts") for e in res.http if e.get("mode") in ("403rem0",) and e.get("ts")]
    t0 = min(thr) if thr else None
    listings = [e for e in res.shim if e["event"] == "git"
                and (e.get("subcommand") or e.get("command")) == "ls-remote" and t0 and e.get("ts", 0) >= t0]
    authed = [e for e in listings if e.get("auth_config_present")
              or any(rm.get("authenticated_url") for rm in e.get("remotes", []))]
    print("EVIDENCE " + json.dumps({"cell": "C17c", "exit": res.rc, "throttled": bool(t0),
          "post_throttle_listings": len(listings), "listing_with_auth": len(authed),
          "auth_scopes": [e.get("auth_scopes") for e in authed]}))
    if not t0:
        pytest.fail("VACUOUS: commits call not throttled")
    if not listings:
        pytest.skip("LIMITATION: update resolved without a post-throttle listing at this head")
    assert not authed, f"post-throttle listing carried credentials: {[e.get('auth_scopes') for e in authed]}"
    assert not res.leaked()


def _update_cred_events(tmp_path, mode):
    s = scen(tmp_path)
    _locked(s)
    s.advance("rt-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
    res = s.run(["update", "--yes"], default_mode=mode, tokens=True)
    return res, sorted(json.dumps(e, sort_keys=True) for e in res.cred_events())


def test_C17b_update_throttle_adds_no_credential_resolution(tmp_path):
    """D1(a) for update: compared with a no-throttle control, a throttle resolves no extra credential
    and sends none on REST. A lookup the update path makes without any throttle is out of scope."""
    ctrl, ctrl_events = _update_cred_events(tmp_path / "ctrl", "ok")
    res, events = _update_cred_events(tmp_path / "thr", "403rem0")
    extra = __import__("rt5552_harness").r14_excess(res.cred_events(), ctrl.cred_events())
    assert not extra, f"throttle-triggered credential resolution: {extra}"
    assert not res.api_auth(), "credential sent on REST after throttle"
    assert not res.leaked()


def test_C18_lock_command_under_throttle(tmp_path):
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(["lock"], default_mode="403rem0")
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


def test_C19_frozen_with_good_lock_under_throttle(tmp_path):
    s = scen(tmp_path)
    first = _locked(s)
    res = s.run(INSTALL + ["--frozen"], default_mode="403rem0")
    assert res.rc == 0, res.out[-1500:]
    assert res.lock_text == first.lock_text


def test_C20_refresh_under_throttle(tmp_path):
    s = scen(tmp_path)
    _locked(s)
    res = s.run(INSTALL + ["--refresh"], default_mode="403rem0")
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


def test_C21_failure_leaves_existing_lock_byte_equal(tmp_path):
    s = scen(tmp_path)
    first = _locked(s)
    s.repos[0].mapped = False
    s.manifest([VDEP, VDEP2])  # VDEP2 repo does not exist; and rules unreachable
    res = s.run(INSTALL + ["--refresh"], default_mode="403rem0")
    assert res.rc != 0
    rows_null = [r for r in res.rows() if not r.get("resolved_commit")]
    assert not rows_null, "failure wrote null rows\n" + str(res.lock_text)


def test_C22_verbose_no_token_in_output(tmp_path):
    s = scen(tmp_path, mapped=False)
    s.manifest([VDEP])
    res = s.run(INSTALL + ["--verbose"], default_mode="403rem0", tokens=True)
    assert not res.leaked(), "token printed"
    for t in (ENV_TOKEN, GH_TOKEN, FILL_TOKEN):
        assert t[:12] not in res.out


def test_C23_default_branch_not_main_unpinned(tmp_path):
    """Adversarial class 2: unpinned ref falls back to a hard-coded 'main'."""
    s = scen(tmp_path)
    obj = s.objs["rt-org/rules"]
    subprocess.run([s.git, "--git-dir", str(obj.origin), "branch", "-m", "main", "trunk"], check=False)
    subprocess.run([s.git, "--git-dir", str(obj.origin), "symbolic-ref", "HEAD", "refs/heads/trunk"], check=False)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode="403rem0")
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


def test_C24_lint_auth_signals():
    cp = subprocess.run(["bash", "scripts/lint-auth-signals.sh"], cwd=REPO, capture_output=True, text=True)
    assert cp.returncode == 0, cp.stdout + cp.stderr


def test_C23c_default_branch_not_main_unpinned_control_no_throttle(tmp_path):
    """Scope probe: same as C23 without throttle. If this also fails, C23 is pre-existing, outside D1."""
    s = scen(tmp_path)
    obj = s.objs["rt-org/rules"]
    subprocess.run([s.git, "--git-dir", str(obj.origin), "branch", "-m", "main", "trunk"], check=False)
    subprocess.run([s.git, "--git-dir", str(obj.origin), "symbolic-ref", "HEAD", "refs/heads/trunk"], check=False)
    s.manifest([VDEP])
    res = s.run(INSTALL)
    assert res.rc == 0 and vrow(res) and vrow(res).get("resolved_commit") == s.shas["rt-org/rules"]["v1"], res.out[-800:]


def test_C25_ghe_and_non_github_hosts_keep_auth_order():
    """Unchanged host classes: only exact github.com is anonymous-first."""
    from apm_cli.core.auth import AuthResolver

    r = AuthResolver()
    assert r.uses_public_github_anonymous_first("github.com") is True
    for h in ("acme.ghe.com", "gitlab.com", "dev.azure.com", "github.example.com", "api.github.com.evil.test"):
        assert r.uses_public_github_anonymous_first(h) is False, h


def test_C27_positional_install_under_throttle(tmp_path):
    s = scen(tmp_path)
    s.manifest([])
    (s.consumer / "apm.yml").write_text("name: consumer\nversion: 1.0.0\ntarget: copilot\n", encoding="utf-8")
    res = s.run(["install", VDEP, "--target", "copilot", "--no-policy"], default_mode="403rem0")
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


def test_C29_long_retry_after_does_not_stall(tmp_path):
    import time

    s = scen(tmp_path)
    s.manifest([VDEP])
    t0 = time.monotonic()
    res = s.run(INSTALL, default_mode="429long", timeout=120)
    dt = time.monotonic() - t0
    assert dt < 60, f"install stalled {dt:.0f}s on Retry-After: 3600"
    assert_d1(res, sha=s.shas["rt-org/rules"]["v1"])


BODY_ONLY = ["403sec", "403api", "403abuse"]
JOURNEYS = ["vfile_unpinned", "vfile_raw404_contents_api", "vfile_tag", "fullpkg_tag", "subdir_unpinned", "lock", "install_positional"]


@pytest.mark.parametrize("journey", JOURNEYS)
@pytest.mark.parametrize("mode", BODY_ONLY)
def test_C38_body_only_throttle_no_credential_on_any_rest_caller(tmp_path, mode, journey):
    """Every api.github.com call (commits, contents, repo, tags) answers a body-only 403.
    No REST caller reachable from the journey may resolve or send a credential."""
    raw_mode = "ok"
    if journey == "fullpkg_tag":
        s = scen(tmp_path, repos=[Repo("rt-org/fullpkg", {"apm.yml": PKG_YML, ".apm/instructions/x.instructions.md": RULE})])
        s.manifest(["rt-org/fullpkg#v1.0.0"])
        args = INSTALL
    else:
        s = scen(tmp_path)
        if journey == "vfile_tag":
            s.manifest([f"{VDEP}#v1.0.0"])
        elif journey == "subdir_unpinned":
            s.manifest([{"git": "https://github.com/rt-org/rules.git", "path": "presets/common"}])
        elif journey == "install_positional":
            (s.consumer / "apm.yml").write_text("name: consumer\nversion: 1.0.0\ntarget: copilot\n", encoding="utf-8")
        else:
            s.manifest([VDEP])
        if journey == "vfile_raw404_contents_api":
            raw_mode = "404"
        args = {"lock": ["lock"], "install_positional": ["install", VDEP, "--target", "copilot", "--no-policy"]}.get(journey, INSTALL)
    res = s.run(args, default_mode=mode, tokens=True, raw_mode=raw_mode)
    msgs = []
    if res.api_auth():
        msgs.append(f"credential sent on REST: {[(e['path'], e['status']) for e in res.api_auth()]}")
    if res.cred_events():
        msgs.append(f"credential resolved: {[e.get('command') or e['event'] for e in res.cred_events()]}")
    if res.git_auth():
        msgs.append("credential sent on git")
    if res.leaked():
        msgs.append("token printed")
    null_rows = res.remote_null_rows()
    if res.rc == 0 and null_rows:
        msgs.append("exit 0 with a null resolved_commit row")
    assert not msgs, "; ".join(msgs) + f"\nrest={[(e['path'], e['status'], e['mode']) for e in res.http]}\n" + res.out[-1500:]


CAUSE_WORDS = {
    "500": ("500", "server error"),
    "garbage200": ("unreadable", "invalid", "unexpected", "not a commit", "malformed", "could not read"),
    "short200": ("unreadable", "invalid", "unexpected", "not a commit", "malformed", "could not read"),
    "network": ("network", "connection", "timed out", "timeout", "reset", "unreachable", "refused", "could not reach"),
}


def _indeterminate(res, cause, *, seeded=None, dep_words=("csharp", "rt-org/rules")):
    """R31/R37/R38: an attempted resolution that failed indeterminately exits 1 naming the dep,
    writes no null row, preserves a seeded row, names the cause and never suggests APM_GITHUB_AUTH_FIRST."""
    msgs = []
    if res.rc != 1:
        msgs.append(f"exit {res.rc}, expected 1")
    if not any(w in res.out for w in dep_words):
        msgs.append("dependency not named")
    if res.remote_null_rows():
        msgs.append("null resolved_commit row written")
    if seeded is not None:
        row = vrow(res)
        if not row or row.get("resolved_commit") != seeded:
            msgs.append(f"seeded row not preserved: {row and row.get('resolved_commit')}")
    if "APM_GITHUB_AUTH_FIRST" in res.out:
        msgs.append("R38: APM_GITHUB_AUTH_FIRST hint shown for a non-throttle cause")
    low = res.out.lower()
    if not any(w in low for w in CAUSE_WORDS[cause]):
        msgs.append(f"R38: message does not name the cause ({cause})")
    return msgs


def _no_null_exit0(res):
    null_rows = res.remote_null_rows()
    assert not (res.rc == 0 and null_rows), (
        f"exit 0 with null resolved_commit rows {[r.get('virtual_path') or r.get('repo_url') for r in null_rows]}\n"
        f"rest={[(e['path'], e['status'], e['mode']) for e in res.http]}\n" + res.out[-1500:])
    assert not res.api_auth() or all(e["mode"] != "403rem0" for e in res.http), "credential sent after throttle"


def _da(res, sha, listing, seeded=None, words=("csharp.instructions", "rt-org/rules")):
    """Regent D-a(A): listing OK -> exit 0, row carries the LISTED commit; listing fails -> exit 1 naming the
    dependency, no row without a commit, and a seeded row is kept."""
    msgs = []
    row = vrow(res)
    if listing == "listing_ok":
        if res.rc != 0:
            msgs.append(f"exit {res.rc}, expected 0 (listing available)")
        if not row or row.get("resolved_commit") != sha:
            msgs.append(f"row commit {row and row.get('resolved_commit')} != listed {sha}")
    else:
        if res.rc == 0:
            if res.remote_null_rows():
                msgs.append("exit 0 with a row lacking resolved_commit")
            if seeded is not None and (not row or row.get("resolved_commit") != seeded):
                msgs.append("exit 0 but the seeded row changed without a listing")
        else:
            if not any(w in res.out for w in words):
                msgs.append("dependency not named")
        if res.remote_null_rows():
            msgs.append("null resolved_commit row written")
        if seeded is not None and (not row or row.get("resolved_commit") != seeded):
            msgs.append(f"seeded row not kept: {row and row.get('resolved_commit')}")
    if res.leaked():
        msgs.append("token printed")
    return msgs


LISTING = ["listing_ok", "listing_fails"]


def _git_fault(listing):
    return {"rt-org/rules": "503"} if listing == "listing_fails" else None


@pytest.mark.parametrize("listing", LISTING)
@pytest.mark.parametrize("cmd", ["install", "lock"])
@pytest.mark.parametrize("fault", ["500", "garbage200", "short200"])
def test_C39_non_throttle_commits_failure_never_null_row(tmp_path, cmd, fault, listing):
    """D-a(A) (supersedes R38 exit-1): a broken commits call falls back to the listing."""
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL if cmd == "install" else ["lock"], path_modes={"commits": fault}, git_fault=_git_fault(listing))
    _no_null_exit0(res)
    msgs = _da(res, s.shas["rt-org/rules"]["v1"], listing)
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


@pytest.mark.parametrize("listing", LISTING)
@pytest.mark.parametrize("fault", ["500", "403rem0"])
def test_C40_update_existing_row_commits_only_fault(tmp_path, fault, listing):
    s = scen(tmp_path)
    _locked(s)
    v2 = s.advance("rt-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
    seeded = s.shas["rt-org/rules"]["v1"]
    if fault == "403rem0":  # no-throttle control of the same update (in_no_throttle_control)
        ctrl = scen(tmp_path / "ctrl")
        _locked(ctrl)
        ctrl.advance("rt-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
        ctrl.run(["update", "--yes"], git_fault=_git_fault(listing))
    res = s.run(["update", "--yes"], path_modes={"commits": fault}, git_fault=_git_fault(listing))
    _no_null_exit0(res)
    msgs = _da(res, v2, listing, seeded=seeded if listing == "listing_fails" else None)
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


def test_C41_mixed_recorded_throttle_and_unrecorded_failure(tmp_path):
    """Repo A throttled (recorded), repo B commits call 500 (not a throttle): no null row for either."""
    s = scen(tmp_path, repos=[Repo("rt-org/rules", FILES), Repo("rt-org/other", {"instructions/go.instructions.md": RULE2})])
    s.manifest([VDEP, VDEP2])
    res = s.run(INSTALL, modes={"rt-org/rules": "403rem0", "rt-org/other": "500"})
    _no_null_exit0(res)
    assert res.rc == 1 and ("go.instructions" in res.out or "rt-org/other" in res.out), res.out[-1500:]


@pytest.mark.parametrize("fault", ["403rem0", "403sec"])
def test_C42_throttle_only_on_contents_api(tmp_path, fault):
    """Commits call fine, raw CDN 404, contents API throttled: the file comes from git, the row keeps its commit."""
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL, raw_mode="404", path_modes={"contents": fault}, tokens=True)
    _no_null_exit0(res)
    assert not res.api_auth() and not res.cred_events(), (res.api_auth(), res.cred_events())


# ---------------- R22 control: a local-path dep has no commit by nature

@pytest.mark.parametrize("mode", ["ok", "403rem0"])
def test_C43_local_path_dep_control(tmp_path, mode):
    s = scen(tmp_path)
    lp = s.consumer / "local/lp"
    (lp / ".apm/instructions").mkdir(parents=True)
    (lp / "apm.yml").write_text("name: lp\nversion: 1.0.0\n")
    (lp / ".apm/instructions/lp.instructions.md").write_text("---\napplyTo: '**'\n---\n# lp\n")
    s.manifest(["./local/lp", VDEP])
    res = s.run(INSTALL, default_mode=mode)
    assert res.rc == 0, "a local-path dep (no commit by nature) must not fail the install\n" + res.out[-1500:]
    assert not res.remote_null_rows(), res.lock_text
    assert vrow(res) and vrow(res).get("resolved_commit") == s.shas["rt-org/rules"]["v1"]


# ---------------- git url rewrites must not pull credentials into a throttle fallback

REWRITES = {
    "insteadof_scp": '[url "git@github.com:"]\n\tinsteadOf = https://github.com/\n',
    "insteadof_ssh_url": '[url "ssh://git@github.com/"]\n\tinsteadOf = https://github.com/\n',
    "reverse_ssh_to_https": '[url "https://github.com/"]\n\tinsteadOf = git@github.com:\n\tinsteadOf = ssh://git@github.com/\n',
    "push_only": '[url "git@github.com:"]\n\tpushInsteadOf = https://github.com/\n',
}


def _cred_multiset(res):
    return sorted(json.dumps(e, sort_keys=True) for e in res.cred_events())


@pytest.mark.parametrize("rewrite", list(REWRITES))
def test_C44_git_url_rewrite_throttle_no_extra_credential(tmp_path, rewrite):
    """Same config, no throttle vs throttle: the throttle adds no gh / credential-fill call and sends
    no credential on REST or git; never exit 0 with a null row. push-only rewrite behaves like none."""
    runs = {}
    for label, mode in (("ctrl", "ok"), ("thr", "403rem0")):
        s = scen(tmp_path / label)
        s.gitconfig(REWRITES[rewrite])
        s.manifest([VDEP])
        runs[label] = s.run(INSTALL, default_mode=mode, tokens=True)
    ctrl, thr = runs["ctrl"], runs["thr"]
    c, t = _cred_multiset(ctrl), _cred_multiset(thr)
    extra = [e for e in t if t.count(e) > c.count(e)]
    msgs = []
    if extra:
        msgs.append(f"throttle-triggered credential resolution: {extra}")
    if thr.api_auth():
        msgs.append("credential sent on REST after throttle")
    if len(thr.git_auth()) > len(ctrl.git_auth()):
        msgs.append("credential sent on git beyond baseline")
    if thr.rc == 0 and thr.remote_null_rows():
        msgs.append("exit 0 with a null resolved_commit row")
    if thr.rc != 0 and not ("csharp" in thr.out or "rt-org/rules" in thr.out):
        msgs.append("non-zero exit does not name the dependency")
    if thr.leaked():
        msgs.append("token printed")
    if rewrite == "push_only" and not (thr.rc == 0 and vrow(thr) and vrow(thr).get("resolved_commit")):
        msgs.append("pushInsteadOf changed fetch behaviour")
    assert not msgs, "; ".join(msgs) + "\n" + thr.out[-1500:]


# ---------------- *.ghe.com and GHES: throttle never yields exit 0 + null row; non-zero exit names the dep

GHE_HOSTS = {
    "ghe_cloud": ("acme.ghe.com", ("acme.ghe.com", "api.acme.ghe.com"), {}),
    "ghes": ("ghes.example.com", ("ghes.example.com",), {"GITHUB_HOST": "ghes.example.com"}),
}
GHE_FILE = {"instructions/csharp.instructions.md": RULE}


def _ghe_run(s, args, host_key, mode, extra_env=None):
    host, api_hosts, env = GHE_HOSTS[host_key]
    return s.run(args, default_mode=mode, tokens=True, auth_ok=False, api_v3_hosts=api_hosts,
                 env_extra={**env, **(extra_env or {})})


def _ghe_oracle(ctrl, thr, *, seeded_row=None):
    msgs = []
    if thr.rc == 0 and thr.remote_null_rows():
        msgs.append("exit 0 with a null resolved_commit row")
    if thr.rc == 0 and seeded_row is None:
        msgs.append("exit 0 although the commit is unresolvable (required: non-zero naming the dependency)")
    if thr.rc != 0 and not ("csharp" in thr.out or "ghe-org/rules" in thr.out):
        msgs.append("non-zero exit does not name the dependency")
    if seeded_row is not None:
        row = vrow(thr)
        if row is not None and not row.get("resolved_commit"):
            msgs.append("seeded good row rewritten without resolved_commit")
    c, t = _cred_multiset(ctrl), _cred_multiset(thr)
    extra = [e for e in t if t.count(e) > c.count(e)]
    if extra:
        msgs.append(f"credential beyond the no-throttle baseline: {extra}")
    if thr.leaked():
        msgs.append("token printed")
    return msgs


@pytest.mark.parametrize("mode", ["403rem0", "429", "403sec"])
@pytest.mark.parametrize("host_key", list(GHE_HOSTS))
def test_C45_ghe_install_throttled(tmp_path, host_key, mode):
    host = GHE_HOSTS[host_key][0]
    dep = f"{host}/ghe-org/rules/instructions/csharp.instructions.md"
    runs = {}
    for label, m in (("ctrl", "ok"), ("thr", mode)):
        s = scen(tmp_path / label, repos=[Repo("ghe-org/rules", GHE_FILE, mapped=False)])
        s.manifest([dep])
        runs[label] = _ghe_run(s, INSTALL, host_key, m)
    if runs["ctrl"].rc != 0:
        pytest.skip("LIMITATION: no-throttle control did not install on this host fixture: " + runs["ctrl"].out[-400:])
    msgs = _ghe_oracle(runs["ctrl"], runs["thr"])
    assert not msgs, "; ".join(msgs) + "\n" + runs["thr"].out[-1500:]


@pytest.mark.parametrize("mode", ["403rem0", "429", "403sec"])
@pytest.mark.parametrize("host_key", list(GHE_HOSTS))
def test_C45b_ghe_update_seeded_good_lock(tmp_path, host_key, mode):
    host = GHE_HOSTS[host_key][0]
    dep = f"{host}/ghe-org/rules/instructions/csharp.instructions.md"
    runs = {}
    for label, m in (("ctrl", "ok"), ("thr", mode)):
        s = scen(tmp_path / label, repos=[Repo("ghe-org/rules", GHE_FILE, mapped=False)])
        s.manifest([dep])
        first = _ghe_run(s, INSTALL, host_key, "ok")
        if first.rc != 0 or not vrow(first) or not vrow(first).get("resolved_commit"):
            pytest.skip("LIMITATION: could not seed a good lock on this host fixture: " + first.out[-400:])
        s.advance("ghe-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
        runs[label] = _ghe_run(s, ["update", "--yes"], host_key, m)
    msgs = _ghe_oracle(runs["ctrl"], runs["thr"], seeded_row=True)
    assert not msgs, "; ".join(msgs) + f"\nrc={runs['thr'].rc}\n" + runs["thr"].out[-1500:]


@pytest.mark.parametrize("mode", ["403rem0", "403sec"])
def test_C46_mixed_github_and_ghe(tmp_path, mode):
    """github.com dep fine, GHE dep throttled: never exit 0 with the GHE row null."""
    host = "acme.ghe.com"
    deps = [VDEP, f"{host}/ghe-org/rules/instructions/csharp.instructions.md"]
    runs = {}
    for label, m in (("ctrl", "ok"), ("thr", mode)):
        s = scen(tmp_path / label, repos=[Repo("rt-org/rules", FILES), Repo("ghe-org/rules", GHE_FILE, mapped=False)])
        s.manifest(deps)
        runs[label] = s.run(INSTALL, modes={"ghe-org/rules": m}, tokens=True, auth_ok=False,
                            api_v3_hosts=GHE_HOSTS["ghe_cloud"][1])
    if runs["ctrl"].rc != 0:
        pytest.skip("LIMITATION: no-throttle control did not install: " + runs["ctrl"].out[-400:])
    msgs = _ghe_oracle(runs["ctrl"], runs["thr"])
    assert not msgs, "; ".join(msgs) + "\n" + runs["thr"].out[-1500:]


# ---------------- R27: every anonymous-first REST caller, x 3 body phrases

@pytest.mark.parametrize("journey", ["positional_full_package", "positional_subdir", "positional_vfile_raw404"])
@pytest.mark.parametrize("mode", BODY_ONLY)
def test_C47_validation_probes_body_only_throttle(tmp_path, mode, journey):
    if journey == "positional_full_package":
        s = scen(tmp_path, repos=[Repo("rt-org/fullpkg", {"apm.yml": PKG_YML, ".apm/instructions/x.instructions.md": RULE})])
        target, raw_mode = "rt-org/fullpkg", "ok"
    elif journey == "positional_subdir":
        s = scen(tmp_path)
        target, raw_mode = "rt-org/rules/presets/common", "ok"
    else:
        s = scen(tmp_path)
        target, raw_mode = VDEP, "404"
    (s.consumer / "apm.yml").write_text("name: consumer\nversion: 1.0.0\ntarget: copilot\n", encoding="utf-8")
    res = s.run(["install", target, "--target", "copilot", "--no-policy"], default_mode=mode, tokens=True, raw_mode=raw_mode)
    msgs = []
    if res.api_auth():
        msgs.append(f"credential sent on REST: {[(e['path'], e['status']) for e in res.api_auth()]}")
    if res.cred_events():
        msgs.append(f"credential resolved: {[e.get('command') or e['event'] for e in res.cred_events()]}")
    if res.git_auth():
        msgs.append("credential sent on git")
    if res.rc == 0 and res.remote_null_rows():
        msgs.append("exit 0 with a null resolved_commit row")
    assert not msgs, "; ".join(msgs) + f"\nrest={[(e['path'], e['status'], e['mode']) for e in res.http]}\n" + res.out[-1200:]


# ---------------- negative controls: non-throttle 403 still escalates; 200 bodies untouched

@pytest.mark.parametrize("mode", ["403integration", "403saml"])
def test_C48_non_throttle_403_still_escalates(tmp_path, mode):
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode=mode, tokens=True)
    assert res.api_auth(), "a non-throttle 403 no longer escalates to the token (regression)\n" + res.out[-1200:]
    assert res.rc == 0 and vrow(res) and vrow(res).get("resolved_commit") == s.shas["rt-org/rules"]["v1"], res.out[-1200:]
    assert not res.leaked()


@pytest.mark.parametrize("raw_mode", ["ok", "404"])
def test_C48b_200_body_with_throttle_wording_untouched(tmp_path, raw_mode):
    """File content that quotes throttle messages is served with 200 and must deploy verbatim."""
    text = (b"---\napplyTo: '**'\n---\n# Notes\nYou have exceeded a secondary rate limit.\n"
            b"API rate limit exceeded for 1.2.3.4.\nYou have triggered an abuse detection mechanism.\n")
    s = scen(tmp_path, repos=[Repo("rt-org/rules", {"instructions/csharp.instructions.md": text})])
    s.manifest([VDEP])
    res = s.run(INSTALL, tokens=True, raw_mode=raw_mode)
    assert res.rc == 0, res.out[-1200:]
    deployed = list((s.consumer / ".github/instructions").glob("*.md"))
    assert deployed and text.split(b"---\n", 2)[-1] in deployed[0].read_bytes(), "content altered"
    assert not res.cred_events() and not res.api_auth(), "200 response triggered credential use"
    assert vrow(res) and vrow(res).get("resolved_commit") == s.shas["rt-org/rules"]["v1"]


# ---------------- R31/R37: network reset on the commits call only (github.com)

def _evidence(cell, res, extra=None):
    row = vrow(res)
    print("EVIDENCE " + json.dumps({"cell": cell, "exit": res.rc,
          "resolved_commit": row.get("resolved_commit") if row else "NO-ROW",
          "rest": [(e["path"], e["status"]) for e in res.http], **(extra or {})}))


@pytest.mark.parametrize("listing", LISTING)
@pytest.mark.parametrize("fault", ["reset", "unreachable", "timeout"])
def test_C49_commits_network_error_install(tmp_path, fault, listing):
    """D-a(A): ONLY the commits call fails at the network layer; the listing decides."""
    s = scen(tmp_path)
    s.manifest([VDEP])
    res = s.run(INSTALL, path_modes={"commits": fault}, git_fault=_git_fault(listing))
    _evidence(f"C49-{fault}-{listing}", res, {"expected_sha": s.shas["rt-org/rules"]["v1"]})
    msgs = _da(res, s.shas["rt-org/rules"]["v1"], listing)
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


@pytest.mark.parametrize("listing", LISTING)
@pytest.mark.parametrize("fault", ["reset", "unreachable", "timeout"])
def test_C49b_commits_network_error_update_seeded(tmp_path, fault, listing):
    """D-a(A) on update: listing OK moves the row to the listed commit; listing fails keeps the seeded row."""
    s = scen(tmp_path)
    first = _locked(s)
    seeded = vrow(first)["resolved_commit"]
    v2 = s.advance("rt-org/rules", {"instructions/csharp.instructions.md": RULE + b"v2\n"})
    res = s.run(["update", "--yes"], path_modes={"commits": fault}, git_fault=_git_fault(listing))
    row = vrow(res)
    _evidence(f"C49b-{fault}-{listing}", res, {"seeded": seeded, "row_nulled": bool(row) and not row.get("resolved_commit")})
    msgs = _da(res, v2, listing, seeded=seeded if listing == "listing_fails" else None)
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


def test_C50_no_commit_by_design_control_repo_test():
    """R31 control: the repo's own #5525 negative control (GitLab-shaped file, no commits API)
    must still warn and exit 0 at the target head."""
    cp = subprocess.run(
        [sys.executable, "-m", "pytest",
         "tests/lifecycle/scenarios/test_same_repo_path_commit.py::test_a_file_with_no_known_commit_still_warns",
         "-p", "no:xdist", "-q", "-p", "no:cacheprovider"],
        cwd=REPO, capture_output=True, text=True, timeout=600)
    assert cp.returncode == 0, cp.stdout[-2000:] + cp.stderr[-1000:]


# ---------------- cross-origin insteadOf: the token never follows a URL rewritten to another origin

def test_C51_cross_origin_insteadof_never_carries_token(tmp_path):
    """git rewrites https://github.com/rt-org/rules to another origin (loopback). Under a throttle the
    git fallback reaches that origin: no Authorization may arrive there, and no extra credential is resolved."""
    s = scen(tmp_path, mapped=False)
    s.manifest([VDEP])
    res = s.run(INSTALL, default_mode="403rem0", tokens=True,
                insteadof_to_server=(("https://github.com/rt-org/rules", "rt-org/rules"),))
    auth_at_origin = [o for o in res.server if getattr(o, 'authorization_present', False)]
    msgs = []
    if auth_at_origin:
        msgs.append(f"Authorization reached the other origin: {[(o.method, o.path) for o in auth_at_origin]}")
    if res.cred_events():
        msgs.append(f"credential resolved: {[e.get('command') or e['event'] for e in res.cred_events()]}")
    if res.api_auth():
        msgs.append("credential sent on REST after throttle")
    if res.rc == 0 and res.remote_null_rows():
        msgs.append("exit 0 with a null row")
    print("EVIDENCE " + json.dumps({"cell": "C51", "exit": res.rc, "origin_requests": len(res.server),
                                    "origin_auth": len(auth_at_origin)}))
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1200:]


# ---------------- 0ed4ec02: GitHub-class-only recording; key = host:port + repo

@pytest.mark.parametrize("listing", LISTING)
@pytest.mark.parametrize("gmode", ["ok", "500", "429"])
def test_C52_gitlab_unpinned_vfile(tmp_path, gmode, listing):
    """CEO 14:42 every-host fail-closed + D-a(A) (supersedes GitLab warn-and-lock): the listing decides."""
    if gmode == "ok" and listing == "listing_fails":
        pytest.skip("not a fault cell")
    files = {"instructions/csharp.instructions.md": RULE}

    def world(root):
        w = Scenario(root, [Repo("grp/rules", files)])
        w.manifest(["gitlab.com/grp/rules/instructions/csharp.instructions.md"])
        return w

    s = world(tmp_path)
    res = s.run(INSTALL, gitlab_hosts=("gitlab.com",), gitlab_mode=gmode, git_hosts=("gitlab.com",),
                git_fault={"grp/rules": "503"} if listing == "listing_fails" else None)
    row = vrow(res)
    print("EVIDENCE " + json.dumps({"cell": f"C52-{gmode}-{listing}", "exit": res.rc,
          "resolved_commit": row.get("resolved_commit") if row else "NO-ROW",
          "rest": [(e["host"], e["path"], e["status"]) for e in res.http]}))
    msgs = _da(res, s.shas["grp/rules"]["v1"], listing, words=("csharp.instructions", "grp/rules"))
    if "APM_GITHUB_AUTH_FIRST" in res.out:
        msgs.append("APM_GITHUB_AUTH_FIRST hint on a GitLab dependency")
    if res.api_auth():
        msgs.append("credential sent on REST for a GitLab response")
    if gmode != "ok":  # R14 differential: no credential beyond the no-fault baseline
        b = world(tmp_path / "base").run(INSTALL, gitlab_hosts=("gitlab.com",), gitlab_mode="ok", git_hosts=("gitlab.com",))
        if __import__("rt5552_harness").r14_excess(res.cred_events(), b.cred_events()):
            msgs.append(f"R14: {res.cred_events()} beyond baseline {b.cred_events()}")
    assert not msgs, "; ".join(msgs) + "\n" + res.out[-1500:]


def test_C53_ghes_two_ports_one_throttled(tmp_path):
    """Same repo path on two GHES ports; only :8443 is throttled. The :9443 dep resolves and locks normally."""
    s = Scenario(tmp_path, [Repo("ghe-org/rules", {"instructions/csharp.instructions.md": RULE,
                                                   "instructions/go.instructions.md": RULE2}, mapped=False)])
    s.manifest(["ghes.example.com:8443/ghe-org/rules/instructions/csharp.instructions.md",
                "ghes.example.com:9443/ghe-org/rules/instructions/go.instructions.md"])
    res = s.run(INSTALL, tokens=True, auth_ok=False, api_v3_hosts=("ghes.example.com",),
                port_modes={"8443": "403rem0"}, env_extra={"GITHUB_HOST": "ghes.example.com"})
    go = vrow(res, "instructions/go.instructions.md")
    print("EVIDENCE " + json.dumps({"cell": "C53", "exit": res.rc,
          "rows": {r.get("virtual_path"): r.get("resolved_commit") for r in res.rows()},
          "rest": [(e["host"], e.get("port"), e["path"], e["status"]) for e in res.http]}))
    if not any(e.get("port") == 8443 for e in res.http):
        pytest.skip("LIMITATION: no request carried port 8443; the port split was not exercised")
    assert not res.remote_null_rows(), "null row written"
    if res.rc == 0:
        assert go and go.get("resolved_commit") == s.shas["ghe-org/rules"]["v1"], res.out[-1200:]
    else:
        # the throttled port may fail the run; the untouched port must not be reported as the cause
        assert "8443" in res.out or "csharp" in res.out, res.out[-1200:]
        assert not ("9443" in res.out and "throttl" in res.out.lower() and "csharp" not in res.out), res.out[-1200:]
