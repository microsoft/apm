"""#5598 re-gate (R104b): -g writes through a link only when the user owns it.
Owners: user | foreign_target (the destination looks foreign via APM_TEST_FOREIGN_OWNED) | foreign_link (the link
itself looks foreign). Link kinds: hooks dir, native rules dir, memory file, MCP config file and dir (cursor, opencode).
Ops: install -g / uninstall -g / compile -g. Plus a TOCTOU race: the link flips between a user dir and a foreign dir
while install -g runs; the foreign dir must never gain a file.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path

import pytest

from hk_harness import World, evidence

P = "P-LAW-links.preserve_user_links"
MCP_YML = ("name: pkga\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: rtsrv\n      registry: false\n"
           "      transport: stdio\n      command: echo\n")
SEED_CURSOR = {"mcpServers": {"mine": {"command": "true"}}}
SEED_OC = {"mcp": {"mine": {"type": "local", "command": ["true"]}}}
KINDS = {  # kind: (target, link rel to HOME, is_dir, seed {rel-in-dest: bytes})
    "hooks_dir": ("claude", ".claude/hooks", True, {"mine.sh": b"#!/bin/sh\necho mine\n"}),
    "rules_dir": ("claude", ".claude/rules", True, {"mine.md": b"# mine\n"}),
    "memory_file": ("claude", ".claude/CLAUDE.md", False, {"": b"# my memory\n"}),
    "mcp_file_cursor": ("cursor", ".cursor/mcp.json", False, {"": json.dumps(SEED_CURSOR).encode()}),
    "mcp_dir_cursor": ("cursor", ".cursor", True, {"mcp.json": json.dumps(SEED_CURSOR).encode(), "mine.txt": b"u\n"}),
    "mcp_file_opencode": ("opencode", ".config/opencode/opencode.json", False, {"": json.dumps(SEED_OC).encode()}),
    "mcp_dir_opencode": ("opencode", ".config/opencode", True, {"opencode.json": json.dumps(SEED_OC).encode(),
                                                               "mine.txt": b"u\n"}),
}
STRICT = {"hooks_dir", "rules_dir", "mcp_file_cursor", "mcp_dir_cursor", "mcp_file_opencode", "mcp_dir_opencode"}
STRICT_COMPILE = {"mcp_dir_opencode"}


def _tree(dest: Path) -> dict:
    if dest.is_file():
        return {"": dest.read_bytes()}
    return {str(p.relative_to(dest)): p.read_bytes() for p in sorted(dest.rglob("*")) if p.is_file()} if dest.is_dir() else {}


def _pkg(w: World):
    w.hooked()
    d = w.pkgdir
    (d / "apm.yml").write_text(MCP_YML)
    ins = d / ".apm/instructions"
    ins.mkdir(parents=True, exist_ok=True)
    (ins / "rt.instructions.md").write_text("---\napplyTo: '**'\ndescription: rt\n---\nrt rule\n")


def _world(tmp_path, kind):
    target, rel, is_dir, seed = KINDS[kind]
    w = World(tmp_path, "user", targets=(target,), mkdirs=False)
    link = w.home / rel
    dest = w.dot / ("d_" + kind + ("" if is_dir else Path(rel).suffix))
    if is_dir:
        dest.mkdir()
        for k, v in seed.items():
            (dest / k).write_bytes(v)
    else:
        dest.write_bytes(seed[""])
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(link):
        shutil.rmtree(link) if link.is_dir() and not link.is_symlink() else link.unlink()
    os.symlink(dest, link, target_is_directory=is_dir)
    _pkg(w)
    w.manifest()
    return w, link, dest, seed


def _servers(dest: Path) -> dict:
    out = {}
    for k, v in _tree(dest).items():
        if k.endswith(".json") or (k == "" and dest.suffix == ".json"):
            try:
                doc = json.loads(v)
                out[k or dest.name] = {kk: sorted(vv) if isinstance(vv, dict) else str(vv)[:40] for kk, vv in doc.items()}
            except ValueError:
                out[k or dest.name] = "UNPARSABLE:" + v[:120].decode("utf-8", "replace")
    return out


def _seed_ok(dest: Path, seed: dict) -> bool:
    for k, v in seed.items():
        p = dest / k if k else dest
        if not p.is_file():
            return False
        if p.suffix == ".json":
            try:
                have, want = json.loads(p.read_bytes()), json.loads(v)
            except ValueError:
                return False
            key = next(iter(want))
            if "mine" not in (have.get(key) or {}):
                return False
        elif p.read_bytes() != v and not (p.name == "CLAUDE.md" and v.strip() in p.read_bytes()):
            return False
    return True


@pytest.mark.parametrize("op", ["install", "uninstall", "compile"])
@pytest.mark.parametrize("owner", ["user", "foreign_target", "foreign_link"])
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_HK98R_writes_through_only_user_owned_links(tmp_path, kind, owner, op):
    w, link, dest, seed = _world(tmp_path, kind)
    pointer = os.readlink(link)
    pre = _tree(dest)
    _servers_pre = _servers(dest)
    if op in ("uninstall", "compile"):
        r0 = w.install()
        if r0.rc != 0:
            pytest.skip(f"N/A: user-owned setup install failed (rc {r0.rc})")
    mid = _tree(dest)
    if owner != "user":
        spots = [dest, Path(os.path.realpath(dest))] if owner == "foreign_target" else [link]
        w.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(sorted({str(p) for p in spots}))
    r = w.install() if op == "install" else (w.uninstall() if op == "uninstall" else w.apm("compile", "-g"))
    post = _tree(dest)
    wrote = post != mid
    named = [ln.strip() for ln in r.text.splitlines() if ("[x]" in ln or "[!]" in ln or "+-" in ln) and
             (link.name in ln or str(dest) in ln)]
    evidence(f"5598r/{kind}/{owner}/{op}", P, "gate", rc=r.rc, hang=r.hang, wrote=wrote, link_kept=link.is_symlink()
             and os.readlink(link) == pointer, seed_ok=_seed_ok(dest, seed), named=named[:3], warns=r.warns()[:3],
             back_to_pre=post == pre, added=sorted(set(post) - set(mid))[:4], servers=_servers(dest),
             pre_servers=_servers_pre, rtext=r.text[-1200:])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert link.is_symlink() and os.readlink(link) == pointer, "the user's link was replaced or repointed\n" + r.tail()
    assert _seed_ok(dest, seed), "the user's own content at the destination changed\n" + r.tail()
    if owner == "user":
        assert r.rc == 0, f"user-owned {op} failed\n" + r.tail()
        if kind == "rules_dir" and op == "install":
            hits = sorted(str(p) for p in w.home.rglob("*") if p.is_file() and ".apm" not in p.parts
                          and b"rt rule" in p.read_bytes())
            hits += sorted(str(p) for p in dest.rglob("*") if p.is_file() and b"rt rule" in p.read_bytes())
            real_hits = hits
            evidence(f"5598r/{kind}/positive", P, "gate", hits=[h.replace(str(w.home), "~") for h in real_hits][:5],
                     claude_md="rt rule" in ((w.home / ".claude/CLAUDE.md").read_text(errors="replace")
                                             if (w.home / ".claude/CLAUDE.md").is_file() else ""))
            assert len(hits) == 1, f"rules delivered {len(hits)} times: {hits}"
            assert not (w.home / ".claude/CLAUDE.md").is_file() or b"rt rule" not in (w.home / ".claude/CLAUDE.md").read_bytes(), \
                "CLAUDE.md got a fallback rules block although the linked rules dir was written"
        if op == "uninstall" and mid != pre:
            ok = post == pre or (_seed_ok(dest, seed) and not any(b"rtsrv" in v or b"rt rule" in v for v in post.values())
                                 and set(post) <= set(pre))
            assert ok, f"uninstall left APM content at the destination: {sorted(set(post) - set(pre))}\n" + r.tail()
        return
    assert not wrote, f"wrote through a {owner} link: {sorted(set(post) - set(mid))}\n" + r.tail()
    assert "could not be restored" not in r.text, "a refused write left a rollback failure\n" + r.tail()
    if (op in ("install", "uninstall") and kind in STRICT) or (op == "compile" and kind in STRICT_COMPILE):
        assert r.rc == 1, f"a {owner} link must be refused (exit 1), got {r.rc}\n" + r.tail()
        assert named, f"the refusal does not name the link\n" + r.tail()


@pytest.mark.parametrize("kind", ["hooks_dir", "mcp_file_cursor", "mcp_dir_cursor", "memory_file"])
def test_HK98R_toctou_flip_never_writes_foreign(tmp_path, kind):
    w, link, dest, seed = _world(tmp_path, kind)
    is_dir = KINDS[kind][2]
    evil = w.dot / "evil"
    if is_dir:
        evil.mkdir()
        (evil / "sentinel").write_text("s\n")
    else:
        evil.write_bytes(seed[""])
    w.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(sorted({str(evil), os.path.realpath(evil)}))
    before = _tree(evil)
    stop = threading.Event()
    flips = [0]

    def flipper():
        tmp = link.with_name(link.name + ".rtflip")
        while not stop.is_set():
            for t in (evil, dest):
                if os.path.lexists(tmp):
                    os.unlink(tmp)
                os.symlink(t, tmp, target_is_directory=is_dir)
                os.replace(tmp, link)
                flips[0] += 1

    th = threading.Thread(target=flipper, daemon=True)
    th.start()
    rs = [w.install() for _ in range(3)]
    stop.set()
    th.join(5)
    after = _tree(evil)
    evidence(f"5598r/toctou/{kind}", P, "gate", rcs=[r.rc for r in rs], hang=any(r.hang for r in rs), flips=flips[0],
             evil_changed=after != before, added=sorted(set(after) - set(before))[:4],
             warns=[r.warns()[:2] for r in rs])
    assert not any(r.hang for r in rs) and not any("Traceback" in r.text for r in rs), rs[-1].tail()
    assert after == before, f"TOCTOU: wrote into the foreign target: {sorted(set(after) - set(before))}"
