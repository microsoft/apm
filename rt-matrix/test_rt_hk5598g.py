"""#5598 G1 rows (R104b): a foreign link ABOVE the -g target root, a depth-3 HOME chain with a foreign middle
hop, and an ANCESTOR flip between check and write. Every refused row: rc != 0, named once, foreign tree
byte-identical, compile -g refused through the same owner. Positive: the user's own ancestor link delivers once.
Cost: wall time of install -g through the linked ancestor vs a regular-dir control.
"""

from __future__ import annotations

import os
import shutil
import statistics
import threading
import time
from pathlib import Path

import pytest

from hk_harness import World, evidence
from test_rt_hk5598r import _pkg, _tree

P = "P-LAW-links.preserve_user_links"
ANC = {  # kind: (target, ancestor rel to HOME, sub-path under the ancestor that the target writes into)
    "config_opencode": ("opencode", ".config", "opencode"),
    "gemini_antigravity": ("antigravity", ".gemini", "antigravity-cli"),
    "codeium_windsurf": ("windsurf", ".codeium", "windsurf"),
    "claude_chain3": ("claude", ".claude", ""),
}


def _layout(w: World, kind: str):
    target, anc, sub = ANC[kind]
    link = w.home / anc
    if os.path.lexists(link):
        shutil.rmtree(link) if link.is_dir() and not link.is_symlink() else link.unlink()
    real = w.dot / ("r_" + kind)
    (real / sub).mkdir(parents=True, exist_ok=True)
    (real / sub / "mine.txt").write_text("mine\n")
    hops = []
    if kind == "claude_chain3":
        h1, h2 = w.dot / "h1", w.dot / "h2"
        os.symlink(real, h2, target_is_directory=True)
        os.symlink(h2, h1, target_is_directory=True)
        os.symlink(h1, link, target_is_directory=True)
        hops = [h1, h2]
    else:
        os.symlink(real, link, target_is_directory=True)
    return target, link, real, hops


def _named(r, link: Path, real: Path, hops) -> list[str]:
    keys = [link.name, str(real)] + [h.name for h in hops]
    return [ln.strip() for ln in r.text.splitlines() if ("[x]" in ln or "[!]" in ln or "+-" in ln or ln.startswith("Error"))
            and any(k in ln for k in keys)]


@pytest.mark.parametrize("op", ["install", "uninstall", "compile"])
@pytest.mark.parametrize("owner", ["user", "foreign_target", "foreign_link", "foreign_mid"])
@pytest.mark.parametrize("kind", sorted(ANC))
def test_HK98G_ancestor_link(tmp_path, kind, owner, op):
    if owner == "foreign_mid" and kind != "claude_chain3":
        pytest.skip("N/A: middle hop exists only in the chain")
    w = World(tmp_path, "user", targets=(ANC[kind][0],), mkdirs=False)
    target, link, real, hops = _layout(w, kind)
    _pkg(w)
    w.manifest()
    pointer = os.readlink(link)
    if op in ("uninstall", "compile"):
        r0 = w.install()
        if r0.rc != 0:
            evidence(f"5598g/{kind}/{owner}/{op}", P, "gate", setup_rc=r0.rc, tail=r0.text[-400:])
            pytest.skip(f"N/A: user-owned setup install failed (rc {r0.rc})")
    mid = _tree(real)
    if owner != "user":
        spots = {"foreign_target": [real, Path(os.path.realpath(real))], "foreign_link": [link],
                 "foreign_mid": hops[1:]}[owner]
        w.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(sorted({str(p) for p in spots}))
    r = w.install() if op == "install" else (w.uninstall() if op == "uninstall" else w.apm("compile", "-g"))
    post = _tree(real)
    named = _named(r, link, real, hops)
    hits = sorted(k for k, v in post.items() if b"rt rule" in v or b"rtsrv" in v)
    evidence(f"5598g/{kind}/{owner}/{op}", P, "gate", rc=r.rc, hang=r.hang, wrote=post != mid,
             added=sorted(set(post) - set(mid))[:5], link_kept=link.is_symlink() and os.readlink(link) == pointer,
             mine=(real / ANC[kind][2] / "mine.txt").read_text() == "mine\n", named=named[:3], hits=hits[:5],
             warns=r.warns()[:3], tail=r.text[-500:])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert link.is_symlink() and os.readlink(link) == pointer, "the user's ancestor link was replaced\n" + r.tail()
    assert (real / ANC[kind][2] / "mine.txt").read_text() == "mine\n", "the user's own file changed\n" + r.tail()
    if owner == "user":
        assert r.rc == 0, f"user-owned {op} failed\n" + r.tail()
        if op == "install":
            assert post != mid, "the user's own ancestor link received nothing\n" + r.tail()
        return
    assert post == mid, f"wrote through a {owner} ancestor: {sorted(set(post) - set(mid))}\n" + r.tail()
    assert "could not be restored" not in r.text, "rollback failure on a refused write\n" + r.tail()
    assert r.rc not in (0, None), f"a {owner} ancestor must be refused, got rc {r.rc}\n" + r.tail()
    assert len(named) == 1, f"the refusal must name the link once: {named}\n" + r.tail()


@pytest.mark.parametrize("kind", ["config_opencode", "claude_chain3"])
def test_HK98G_ancestor_flip_never_writes_foreign(tmp_path, kind):
    w = World(tmp_path, "user", targets=(ANC[kind][0],), mkdirs=False)
    target, anc, sub = ANC[kind]
    link = w.home / anc
    if os.path.lexists(link):
        shutil.rmtree(link) if link.is_dir() and not link.is_symlink() else link.unlink()
    good, evil = w.dot / "good", w.dot / "evil"
    for d in (good, evil):
        (d / sub).mkdir(parents=True, exist_ok=True)
        (d / sub / "sentinel").write_text(d.name + "\n")
    os.symlink(good, link, target_is_directory=True)
    _pkg(w)
    w.manifest()
    w.env["APM_TEST_FOREIGN_OWNED"] = os.pathsep.join(sorted({str(evil), os.path.realpath(evil)}))
    before = _tree(evil)
    stop, flips = threading.Event(), [0]

    def flipper():
        tmp = link.with_name(link.name + ".rtflip")
        while not stop.is_set():
            for t in (evil, good):
                if os.path.lexists(tmp):
                    os.unlink(tmp)
                os.symlink(t, tmp, target_is_directory=True)
                os.replace(tmp, link)
                flips[0] += 1

    th = threading.Thread(target=flipper, daemon=True)
    th.start()
    rs = [w.install() for _ in range(3)] + [w.apm("compile", "-g") for _ in range(2)]
    stop.set()
    th.join(5)
    after = _tree(evil)
    evidence(f"5598g/ancflip/{kind}", P, "gate", rcs=[r.rc for r in rs], flips=flips[0], evil_changed=after != before,
             added=sorted(set(after) - set(before))[:4], hang=any(r.hang for r in rs))
    assert not any(r.hang for r in rs) and not any("Traceback" in r.text for r in rs), rs[-1].tail()
    assert after == before, f"ANCESTOR TOCTOU: wrote into the foreign tree: {sorted(set(after) - set(before))}"


@pytest.mark.parametrize("kind", ["config_opencode", "claude_chain3"])
def test_HK98G_cost(tmp_path, kind):
    """cost: median wall time of a no-op install -g, linked ancestor vs a regular-dir control (5 runs each)."""
    out = {}
    for arm in ("linked", "control"):
        w = World(tmp_path / arm, "user", targets=(ANC[kind][0],), mkdirs=False)
        if arm == "linked":
            _layout(w, kind)
        else:
            (w.home / ANC[kind][1] / ANC[kind][2]).mkdir(parents=True, exist_ok=True)
        _pkg(w)
        w.manifest()
        assert w.install().rc == 0
        ts = []
        for _ in range(5):
            t0 = time.perf_counter()
            r = w.install()
            ts.append(time.perf_counter() - t0)
            assert r.rc == 0, r.tail()
        out[arm] = round(statistics.median(ts), 3)
    evidence(f"5598g/cost/{kind}", P, "info", linked_s=out["linked"], control_s=out["control"],
             delta_s=round(out["linked"] - out["control"], 3))
