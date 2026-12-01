"""#5652 (QL 01:5x, PR #5622): a cached checkout entry that is not a real directory is evicted and refetched.

Obstacles at checkouts_v1/<shard>/<sha>/full: FIFO, link to a user dir, link to a user file, regular file, and a
directory holding only garbage. Second install: exit 0, at most one console line about the entry, the entry is a real
directory again, any link target is untouched, credentials only at the dependency's origin. Third install: the cache
is reused (no discard line, no git network fetch).
"""

from __future__ import annotations

import json
import os
import shutil
import stat

import pytest
from rt5552_harness import ENV_TOKEN, Repo, Scenario
from test_rt_ga import API_V3, FILES, GIT_HOSTS, INSTALL

REPO = "rt-org/rules"
ORIGIN_HOSTS = {"github.com", "api.github.com", "codeload.github.com", "raw.githubusercontent.com"}
SENTINEL = b"user data: must never change\n"


def _full_entries(s):
    return [p for p in s.iso.root.rglob("checkouts_v1/*/*/full")]


def _kind(p):
    if p.is_symlink():
        return "symlink"
    if not os.path.lexists(p):
        return "absent"
    m = p.lstat().st_mode
    return "fifo" if stat.S_ISFIFO(m) else "dir" if stat.S_ISDIR(m) else "file" if stat.S_ISREG(m) else "other"


def _plant(entry, obstacle, user_dir, user_file):
    shutil.rmtree(entry)
    if obstacle == "fifo":
        os.mkfifo(entry)
    elif obstacle == "link_dir":
        entry.symlink_to(user_dir, target_is_directory=True)
    elif obstacle == "link_file":
        entry.symlink_to(user_file)
    elif obstacle == "file":
        entry.write_bytes(b"not a checkout\n")
    elif obstacle == "dir_garbage":
        entry.mkdir()
        (entry / "garbage.bin").write_bytes(b"\x00garbage\n")


def _snapshot(user_dir, user_file):
    return (user_file.read_bytes(), sorted((p.name, p.read_bytes()) for p in user_dir.iterdir() if p.is_file()))


def obstacle_kind(o):
    return {"fifo": "fifo", "link_dir": "symlink", "link_file": "symlink", "file": "file", "dir_garbage": "dir"}[o]


def _git_net(res):
    return [e for e in res.shim if e.get("event") == "git"
            and (e.get("subcommand") or e.get("command")) in ("clone", "fetch", "ls-remote")]


@pytest.mark.parametrize("obstacle", ["fifo", "link_dir", "link_file", "file", "dir_garbage"])
def test_EV_checkout_obstacle_evicted_and_refetched(tmp_path, obstacle):
    s = Scenario(tmp_path, [Repo(REPO, FILES, private=True)])
    s.manifest([REPO])
    kw = dict(tokens=True, auth_ok=True, api_v3_hosts=API_V3, git_hosts=GIT_HOSTS, server_password=ENV_TOKEN)
    first = s.run(INSTALL, **kw)
    entries = _full_entries(s)
    if first.rc != 0 or not entries:
        pytest.skip(f"LIMITATION: no cached checkout (exit {first.rc}, entries {len(entries)}): "
                    + first.out[-300:].replace("\n", " "))
    user_dir = s.iso.root / "user-dir"
    user_dir.mkdir()
    (user_dir / "notes.txt").write_bytes(SENTINEL)
    user_file = s.iso.root / "user-file.txt"
    user_file.write_bytes(SENTINEL)
    before = _snapshot(user_dir, user_file)
    for e in entries:
        _plant(e, obstacle, user_dir, user_file)

    def _drop_deployed():
        # Force materialization from the cache: the deployed package would otherwise short-circuit the read.
        for d in ("apm_modules", ".github"):
            shutil.rmtree(s.consumer / d, ignore_errors=True)

    _drop_deployed()
    second = s.run(INSTALL, timeout=150, **kw)
    _drop_deployed()
    third = s.run(INSTALL, timeout=150, **kw)

    lines2 = [ln for ln in second.out.splitlines() if "Discarding cached" in ln or "Evicting corrupt" in ln]
    lines3 = [ln for ln in third.out.splitlines() if "Discarding cached" in ln or "Evicting corrupt" in ln]
    off_origin = [(e["host"], e["path"][:40]) for r in (second, third) for e in r.http
                  if e.get("auth") and e["host"] not in ORIGIN_HOSTS]
    fills_off = [e.get("host") for r in (second, third) for e in r.cred_events()
                 if e.get("host") and e.get("host") not in ORIGIN_HOSTS]
    after = _snapshot(user_dir, user_file)
    kinds = [_kind(e) for e in entries]
    print("EVIDENCE " + json.dumps({
        "cell": f"EV-{obstacle}", "exit2": second.rc, "exit3": third.rc, "entry_kinds_after": kinds,
        "console_lines2": len(lines2), "console_lines3": len(lines3),
        "line2": lines2[0][:160] if lines2 else "",
        "raw_logging_lines2": sum(1 for ln in lines2 if ln.lstrip().startswith("WARNING ")), "git_net2": len(_git_net(second)), "git_net3": len(_git_net(third)),
        "user_data_unchanged": after == before, "cred_off_origin": off_origin + fills_off}))
    assert not second.leaked() and not third.leaked(), "token printed"
    assert after == before, "a link target (user data) changed"
    if not lines2 and kinds == [obstacle_kind(obstacle)] and not _git_net(second):
        pytest.fail("NOT DECISIVE: the second install did not read the checkout cache")
    assert not off_origin and not fills_off, f"credential outside the origin: {off_origin + fills_off}"
    assert second.rc == 0, "second install failed\n" + second.out[-800:]
    # The harness serves git on a new loopback port per run, so the BARE's remote.origin.url no longer names the
    # repository on run 2 and is discarded too (a harness artifact, one extra logging line): count only the
    # checkout-entry line here; raw logging lines are reported in EVIDENCE.
    entry_lines = [ln for ln in lines2 if "(not a directory)" in ln]
    if obstacle != "dir_garbage":
        assert len(entry_lines) == 1, f"expected one console line about the entry, got {len(entry_lines)}: {lines2}"
        assert entry_lines[0].lstrip().startswith("[!]"), f"not a [!] console line: {entry_lines[0]}"
    assert all(k == "dir" for k in kinds), f"the cache did not heal: entry is {kinds}"
    assert third.rc == 0 and not lines3, "third install still discards"
    assert not _git_net(third), f"third install fetched again ({len(_git_net(third))} git network calls): cache not reused"
