"""#5648 (fixes #5646 + nested stow) cells.

(i)  once: a HOME-rooted project's own .apm/hooks hook is deployed ONCE (no duplicate user-form entry), for
     project-first and user-first install orders, and survives the -g scope's uninstall of its own dep.
(ii) stow: ~/.claude -> dotfiles/claude and dotfiles/claude/skills -> dotfiles/skills: -g install deploys
     (rc 0, the skill lands in dotfiles/skills, both links kept, the hook merged into dotfiles/claude).
(iii) pkgpath: an inner link ~/.claude/skills -> a package path (the package source or its apm_modules copy)
     stays REFUSED by name; package bytes unchanged.
R117 foreign-uid and the escape matrix run from test_rt_hkq.py.
Promise: P-LAW-links.preserve_user_links (+ P-OWN-install-scope-authority for (i)).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hk5598s import Shared
from test_rt_hk5645 import _commands, _mkpkg


def _tok(s: str) -> str:
    return "m" + str(abs(hash(s)) % 10**9)


def _snap(root):
    out = {}
    for dp, _dn, fn in os.walk(root):
        for f in fn:
            out[os.path.relpath(os.path.join(dp, f), root)] = read_bytes(Path(dp) / f)
    return out


@pytest.mark.parametrize("own", ["script", "inline"])
@pytest.mark.parametrize("order", ["project_first", "user_first"])
def test_HK48_home_root_local_hook_once(tmp_path, order, own):
    tok = _tok(f"once-{order}-{own}")
    s = Shared(tmp_path, "inline", tok)
    home = s.w.home
    hooks = home / ".apm/hooks"
    (hooks / "scripts").mkdir(parents=True)
    if own == "script":
        (hooks / "scripts" / f"own{tok}.sh").write_text("#!/bin/bash\nexit 0\n")
        command = f"bash ./scripts/own{tok}.sh"
    else:
        command = f"echo own{tok}"
    (hooks / "home.json").write_text(json.dumps(
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]}}))
    gdep = _mkpkg(s.w.iso.root, "pkgg", [f"echo g-{tok}"])
    s.manifest("project", [])
    s.manifest("user", [str(gdep)])
    seq = ["project", "user"] if order == "project_first" else ["user", "project"]
    rs = [s.install(sc) for sc in seq]
    assert all(r.rc == 0 for r in rs), "".join(r.tail() for r in rs)
    own_after_both = [c for c in _commands(s) if f"own{tok}" in c]
    ru = s.w.apm("uninstall", str(gdep), "-g", cwd=home)
    own_after = [c for c in _commands(s) if f"own{tok}" in c]
    evidence(f"5648/once/{order}/{own}", "P-OWN-install-scope-authority", "gate", rcs=[r.rc for r in rs],
             rcu=ru.rc, own_after_both=own_after_both, own_after=own_after, warns=ru.warns()[:3])
    assert len(own_after_both) == 1, f"the HOME project's own hook is not deployed exactly once: {own_after_both}"
    assert ru.rc == 0 and not ru.hang, ru.tail()
    assert own_after == own_after_both, f"the -g uninstall changed the project's own hook: {own_after}\n" + ru.tail()
    assert not any(f"g-{tok}" in c for c in _commands(s)), "the -g dep's entry was not removed\n" + ru.tail()


@pytest.mark.parametrize("phase", ["install", "uninstall"])
def test_HK48_nested_stow_chain_deploys(tmp_path, phase):
    w = World(tmp_path, "user")
    claude = w.base / ".claude"
    shutil.rmtree(claude)
    dc = w.dot / "claude"
    ds = w.dot / "skills"
    dc.mkdir()
    ds.mkdir()
    (dc / "settings.json").write_text(json.dumps({"model": "x"}, indent=2) + "\n")
    (ds / "mine").mkdir()
    (ds / "mine/SKILL.md").write_text("---\nname: mine\ndescription: u\n---\nu\n")
    os.symlink(dc, claude)
    os.symlink(ds, dc / "skills")
    w.hooked()
    w.manifest()
    r = w.install()
    deployed = (ds / "s/SKILL.md").is_file()
    merged = b"pkga.py" in (read_bytes(dc / "settings.json") or b"")
    if phase == "uninstall":
        r = w.uninstall() if r.rc == 0 else r
    links = claude.is_symlink() and (dc / "skills").is_symlink()
    user_ok = (ds / "mine/SKILL.md").is_file() and json.loads((dc / "settings.json").read_text()).get("model") == "x"
    evidence(f"5648/stow/{phase}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             deployed=deployed, merged=merged, links=links, user_ok=user_ok,
             skill_after=(ds / "s/SKILL.md").exists(), warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert deployed and merged, "the nested stow chain did not deploy (skill or hook)\n" + r.tail()
    assert links and user_ok, "a link or user content changed\n" + r.tail()
    if phase == "uninstall":
        assert not (ds / "s").exists(), "the skill was not removed through the chain\n" + r.tail()
        assert b"pkga.py" not in (read_bytes(dc / "settings.json") or b""), "the hook entry was left\n" + r.tail()


@pytest.mark.parametrize("where", ["hooks_dir", "skills_to_source_apm", "hooks_to_apm_modules", "hooks_to_cache"])
def test_HK48_inner_link_to_package_path_refused(tmp_path, where):
    """An inner ~/.claude link resolving into a package source path or apm_modules: refused, nothing written."""
    w = World(tmp_path, "user")
    w.hooked()
    w.manifest()
    if where == "hooks_to_apm_modules":
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
        cands = [p for p in (w.mroot / "apm_modules").rglob("hooks") if p.is_dir() and p.parent.name == "pkga"]
        assert cands, "setup: no apm_modules copy"
        tgt = cands[0]
        shutil.rmtree(w.base / ".claude/hooks", ignore_errors=True)
        link = w.base / ".claude/hooks"
    elif where == "hooks_to_cache":
        cache = w.iso.root / "apmcache"
        cache.mkdir()
        w.env["APM_CACHE_DIR"] = str(cache)
        tgt = cache / "git" / "entry"
        tgt.mkdir(parents=True)
        (tgt / "marker").write_text("cache\n")
        link = w.base / ".claude/hooks"
        shutil.rmtree(link, ignore_errors=True)
    elif where == "skills_to_source_apm":
        tgt = w.pkgdir / ".apm"
        link = w.base / ".claude/skills"
    else:
        tgt = w.pkgdir / "hooks"
        link = w.base / ".claude/hooks"
    if link.is_dir() and not link.is_symlink():
        shutil.rmtree(link)
    os.symlink(tgt, link)
    before = _snap(tgt)
    r = w.install()
    after = _snap(tgt)
    named = [ln for ln in r.text.splitlines() if str(link.relative_to(w.base)) in ln and "Refusing" in ln]
    evidence(f"5648/pkgpath/{where}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             named=named[:2], new=sorted(set(after) - set(before))[:3], unchanged=after == before,
             link=link.is_symlink(), warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert after == before, f"wrote into the package through an inner link: {sorted(set(after) ^ set(before))}\n" + r.tail()
    assert link.is_symlink(), "the user's link was replaced\n" + r.tail()
    assert r.rc not in (0, None) and named, "an inner link to a package path was not refused by name\n" + r.tail()


@pytest.mark.parametrize("change", ["changed", "removed"])
def test_HK48_same_named_manifests_no_stale_root_local_pin(tmp_path, change):
    """HOME project and -g manifests share name 'p': -g never re-pins the project's stale root-local hook."""
    tok = _tok(f"pin-{change}")
    s = Shared(tmp_path, "inline", tok)
    home = s.w.home
    hooks = home / ".apm/hooks"
    hooks.mkdir(parents=True)
    hj = hooks / "home.json"

    def own(cmd):
        hj.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": cmd}]}]}}))

    own(f"echo own1-{tok}")
    g = _mkpkg(s.w.iso.root, "pkgg", [f"echo g-{tok}"])
    s.manifest("project", [])
    s.manifest("user", [str(g)])
    r1, r2 = s.install("project"), s.install("user")
    assert r1.rc == 0 and r2.rc == 0, r1.tail() + r2.tail()
    if change == "changed":
        own(f"echo own2-{tok}")
    else:
        hj.unlink()
    r3, r4 = s.install("project"), s.install("user")
    cmds = _commands(s)
    evidence(f"5648/pin/{change}", "P-OWN-install-scope-authority", "gate", rcs=[r3.rc, r4.rc], cmds=cmds,
             warns=(r3.warns() + r4.warns())[:4])
    assert r3.rc == 0 and r4.rc == 0, r3.tail() + r4.tail()
    assert not any(f"own1-{tok}" in c for c in cmds), f"stale root-local hook pinned: {cmds}\n" + r4.tail()
    if change == "changed":
        assert sum(f"own2-{tok}" in c for c in cmds) == 1, f"the new own hook not deployed once: {cmds}"
    assert any(f"g-{tok}" in c for c in cmds), f"the -g entry was lost: {cmds}\n" + r4.tail()


@pytest.mark.parametrize("form", ["sidecar", "legacy_inline"])
def test_HK48_legacy_inline_retirement(tmp_path, form):
    """-g pkga; optionally rewritten to the legacy sidecar-less inline-marker form; upgrade gives exactly 1
    entry; uninstall removes it; a user-authored entry survives both."""
    w = World(tmp_path, "user")
    w.hooked()
    w.manifest()
    cfg = w.cfg()
    cfg.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": "echo user-own"}]}]}}, indent=2))
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    if form == "legacy_inline":
        side = json.loads(w.sidecar().read_text())
        marker = next(row.get("_apm_source") for rows in side.values() if isinstance(rows, list) for row in rows
                      if isinstance(row, dict) and row.get("_apm_source"))
        doc = json.loads(cfg.read_text())
        for row in doc["hooks"]["PreToolUse"]:
            if "pkga.py" in json.dumps(row):
                row["_apm_source"] = marker
        cfg.write_text(json.dumps(doc, indent=2))
        w.sidecar().unlink()
    w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py"], version="1.1.0")
    r1 = w.install()

    def rows(needle):
        d = json.loads(cfg.read_text())
        return [r for r in d.get("hooks", {}).get("PreToolUse", []) if needle in json.dumps(r)]

    after_up = len(rows("pkga.py"))
    ru = w.uninstall()
    evidence(f"5648/legacy/{form}", "P-OWN-install-scope-authority", "gate", rc1=r1.rc, rcu=ru.rc,
             after_up=after_up, after_un=len(rows("pkga.py")), user=len(rows("user-own")), warns=ru.warns()[:3])
    assert r1.rc == 0 and ru.rc == 0, r1.tail() + ru.tail()
    assert after_up == 1, f"upgrade left {after_up} pkga entries (expected exactly 1)\n" + r1.tail()
    assert rows("pkga.py") == [], "uninstall left a pkga entry\n" + ru.tail()
    assert len(rows("user-own")) == 1, "the user's own entry was lost\n" + ru.tail()


@pytest.mark.parametrize("prim", ["hooks", "skills"])
def test_HK48_dotfiles_inner_link_control_writes_through(tmp_path, prim):
    """Control: an inner link into a plain dotfiles dir still writes through (R45)."""
    w = World(tmp_path, "user")
    w.hooked()
    w.manifest()
    tgt = w.dot / prim
    tgt.mkdir()
    (tgt / "user.txt").write_text("user\n")
    link = w.base / ".claude" / prim
    if link.is_dir() and not link.is_symlink():
        shutil.rmtree(link)
    os.symlink(tgt, link)
    r = w.install()
    new = sorted(str(p.relative_to(tgt)) for p in tgt.rglob("*") if p.is_file())
    evidence(f"5648/control/{prim}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang, new=new[:4],
             link=link.is_symlink(), warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert link.is_symlink() and (tgt / "user.txt").read_text() == "user\n", r.tail()
    assert len(new) > 1, f"the dotfiles inner link was not written through: {new}\n" + r.tail()


SEC_FORMS = {
    "positive_exact_marked": "bash $HOME/.claude/hooks/p/scripts/own{t}.sh",
    "backup": "bash ~/.claude/hooks/p/scripts/own{t}.sh.backup",
    "echo_tilde": "echo ~/.claude/hooks/p/scripts/own{t}.sh",
    "echo_home": "echo $HOME/.claude/hooks/p/scripts/own{t}.sh",
    "quoted_cat": "cat \"$HOME/.claude/hooks/p/scripts/own{t}.sh\"",
    "chained": "true; echo ${{HOME}}/.claude/hooks/p/scripts/own{t}.sh",
    "ls_tilde": "ls -l ~/.claude/hooks/p/scripts/own{t}.sh",
}


@pytest.mark.parametrize("form", sorted(SEC_FORMS))
def test_HK48_sec_unanchored_script_match_never_deletes_user_entry(tmp_path, form):
    """hook_shared_scope _SCRIPT_PATH is unanchored: a user-authored, unmarked entry that merely MENTIONS a
    claimed root-local script path (.backup, echo, quoted, ;-chained, $HOME vs ~) must never be deleted."""
    import yaml

    tok = _tok(f"sec-{form}")
    s = Shared(tmp_path, "inline", tok)
    home = s.w.home
    hooks = home / ".apm/hooks"
    (hooks / "scripts").mkdir(parents=True)
    (hooks / "scripts" / f"own{tok}.sh").write_text("#!/bin/bash\nexit 0\n")
    (hooks / "home.json").write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
        {"type": "command", "command": f"bash ./scripts/own{tok}.sh"}]}]}}))
    g = _mkpkg(s.w.iso.root, "pkgg", [f"echo g-{tok}"])
    s.manifest("project", [])
    s.manifest("user", [str(g)])
    assert s.install("project").rc == 0 and s.install("user").rc == 0
    lock = s.gdir / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text()) or {}
    data["local_deployed_files"] = sorted(set(data.get("local_deployed_files") or [])
                                          | {f".claude/hooks/p/scripts/own{tok}.sh"})
    lock.write_text(yaml.safe_dump(data))
    cfg = home / ".claude/settings.json"
    doc = json.loads(cfg.read_text())
    user_cmd = SEC_FORMS[form].format(t=tok)
    row = {"matcher": "Bash", "hooks": [{"type": "command", "command": user_cmd}]}
    if form.startswith("positive"):
        row["_apm_source"] = "_local/p"  # the -g scope's former root-local rendering (legacy inline marker)
    doc.setdefault("hooks", {}).setdefault("PreToolUse", []).append(row)
    cfg.write_text(json.dumps(doc, indent=2))
    rs = [s.install("user"), s.install("project"), s.w.apm("uninstall", str(g), "-g", cwd=home)]
    after = _commands(s)
    evidence(f"5648/sec/{form}", "P-LAW-ownership.preserve_unowned", "gate", rcs=[r.rc for r in rs],
             user_cmd=user_cmd, after=after, warns=[w for r in rs for w in r.warns()][:4])
    assert not any(r.hang for r in rs), "hang"
    if form.startswith("positive"):
        assert user_cmd not in after, f"POSITIVE CONTROL: the exact claimed own.sh rendering was NOT retired: {after}"
    else:
        assert user_cmd in after, f"SECURITY: an unrelated user entry was deleted ({form}): {after}"
    assert any(f"own{tok}" in c and c != user_cmd for c in after), f"the project's own root-local hook was lost: {after}"


SEED_FORMS = {
    "positive_exact": ("bash $HOME/.claude/hooks/home/scripts/own.sh", False),
    "backup": ("bash $HOME/.claude/hooks/home/scripts/own.sh.backup", True),
    "echo_home": ("echo $HOME/.claude/hooks/home/scripts/own.sh", True),
    "echo_tilde": ("echo ~/.claude/hooks/home/scripts/own.sh", True),
    "quoted_cat": ("cat \"$HOME/.claude/hooks/home/scripts/own.sh\"", True),
    "chained": ("true; echo ${HOME}/.claude/hooks/home/scripts/own.sh", True),
    "ls_tilde": ("ls -l ~/.claude/hooks/home/scripts/own.sh", True),
    "other_script": ("bash $HOME/.claude/hooks/home/scripts/other.sh", True),
}


@pytest.mark.parametrize("form", sorted(SEED_FORMS))
def test_HK48_sec_seeded_retirement(tmp_path, form):
    """e9abd204's seed reaching hook_shared_scope :401 (#5646 -g retirement of an earlier ~/.apm/ hooks copy).
    Only the exact executed own.sh is retired (silently); every other form survives."""
    import yaml

    cmd, must_survive = SEED_FORMS[form]
    w = World(tmp_path, "user")
    home = w.home
    (home / "apm.yml").write_text("name: home\nversion: 1.0.0\ntargets: [claude]\n")
    g = _mkpkg(w.iso.root, "pkgg", ["echo seed-g"])
    w.manifest(deps=[str(g)])
    r0 = w.install()
    assert r0.rc == 0, r0.tail()
    scripts = home / ".claude/hooks/home/scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "own.sh").write_text("#!/bin/bash\nexit 0\n")
    lock = w.mroot / "apm.lock.yaml"
    data = yaml.safe_load(lock.read_text()) or {}
    data["local_deployed_files"] = [".claude/hooks/home/scripts/own.sh"]
    lock.write_text(yaml.safe_dump(data))
    cfg = home / ".claude/settings.json"
    doc = json.loads(cfg.read_text()) if cfg.exists() else {}
    side_p = home / ".claude/apm-hooks.json"
    side = json.loads(side_p.read_text()) if side_p.exists() else {}
    rows = [cmd] if form == "positive_exact" else [SEED_FORMS["positive_exact"][0], cmd]
    for c in rows:
        entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": c}]}
        doc.setdefault("hooks", {}).setdefault("PreToolUse", []).append(entry)
        side.setdefault("PreToolUse", []).append(dict(entry, _apm_source="_local/home"))
    cfg.write_text(json.dumps(doc, indent=2))
    side_p.write_text(json.dumps(side, indent=2))
    r = w.install()
    after = [c for c in _commands_at(cfg)]
    evidence(f"5648/seed/{form}", "P-LAW-ownership.preserve_unowned", "gate", rc=r.rc, hang=r.hang, cmd=cmd,
             after=after, warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert SEED_FORMS["positive_exact"][0] not in after, f"POSITIVE CONTROL: the exact own.sh entry was not retired: {after}"
    if must_survive:
        assert cmd in after, f"SECURITY: {form} was deleted by the retirement: {after}"
    assert "echo seed-g" in after, f"the -g dep's own entry was lost: {after}"


def _commands_at(cfg):
    try:
        doc = json.loads(cfg.read_text())
    except (OSError, ValueError):
        return []
    return [h.get("command", "") for rows in (doc.get("hooks") or {}).values() for row in rows
            for h in row.get("hooks", [])]


@pytest.mark.parametrize("link", ["root", "file"])
@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_HK48_R158c_last_hook_in_linked_root_keeps_config(tmp_path, target, link):
    """R158(c): removing the last hook inside a linked ~/.claude (or a linked settings.json) rewrites the config,
    never unlinks or deletes it; the link and its target stay."""
    from hk_harness import CFG, ROOT

    w = World(tmp_path, "user", targets=(target,))
    root = w.base / ROOT[target]
    if link == "root":
        real_root = w.dot / ROOT[target].lstrip(".")
        shutil.rmtree(root, ignore_errors=True)
        real_root.mkdir()
        os.symlink(real_root, root)
    w.hooked()
    w.manifest()
    cfg = w.base / CFG[target]
    if link == "file":
        real = w.dot / "cfg.json"
        real.write_text("{}\n")
        cfg.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(cfg):
            cfg.unlink()
        os.symlink(real, cfg)
    r0 = w.install()
    if r0.rc != 0 or b"pkga" not in (read_bytes(cfg) or b""):
        pytest.skip(f"N/A: -g did not deploy through the {link} link (rc {r0.rc})")
    real_cfg = Path(os.path.realpath(cfg))
    r = w.uninstall()
    evidence(f"5648/R158c/{target}/{link}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             cfg_exists=os.path.lexists(cfg), real_exists=real_cfg.is_file(),
             root_link=root.is_symlink(), file_link=cfg.is_symlink(), has_pkga=b"pkga" in (read_bytes(real_cfg) or b""),
             warns=r.warns()[:3])
    assert not r.hang and r.rc == 0, r.tail()
    assert real_cfg.is_file(), "R158(c): the config (link target) was deleted\n" + r.tail()
    assert os.path.lexists(cfg), "R158(c): the config path was unlinked\n" + r.tail()
    if link == "root":
        assert root.is_symlink(), "the linked root was replaced\n" + r.tail()
    else:
        assert cfg.is_symlink(), "the config link was replaced\n" + r.tail()
    assert b"pkga.py" not in real_cfg.read_bytes(), "the last hook was not removed\n" + r.tail()


@pytest.mark.parametrize("shape", ["root_cycle", "chain_cycle", "config_cycle", "codexhome_self", "codexhome_chain"])
def test_HK48_codex_link_cycle_refused(tmp_path, shape):
    """A linked ~/.codex whose target links back (or a looping config link): -g install is refused, no
    RecursionError / Traceback, no hang, nothing written into the dotfiles."""
    w = World(tmp_path, "user", targets=("codex",), mkdirs=False)
    w.env["CODEX_HOME"] = str(w.home / ".codex")
    codex = w.home / ".codex"
    if os.path.lexists(codex):
        shutil.rmtree(codex) if codex.is_dir() and not codex.is_symlink() else codex.unlink()
    a, b = w.dot / "ca", w.dot / "cb"
    link = codex
    if shape.startswith("codexhome"):
        # CODEX_HOME elsewhere (resolved deploy root), ~/.codex absent
        ch = w.iso.root / "ch"
        w.env["CODEX_HOME"] = str(ch)
        link = ch
        if shape == "codexhome_self":
            os.symlink(ch, ch)
        else:
            os.symlink(a, ch)
            os.symlink(b, a)
            os.symlink(a, b)
    elif shape == "root_cycle":
        os.symlink(a, codex)
        os.symlink(codex, a)
    elif shape == "chain_cycle":
        os.symlink(a, codex)
        os.symlink(b, a)
        os.symlink(a, b)
    else:
        codex.mkdir()
        link = codex / "hooks.json"
        os.symlink(w.dot / "h1.json", codex / "hooks.json")
        os.symlink(codex / "hooks.json", w.dot / "h1.json")
    w.hooked()
    w.manifest()
    before = sorted(os.listdir(w.dot))
    r = w.install()
    loop = [ln.strip() for ln in r.text.splitlines() if "symlink loop" in ln.lower()]
    evidence(f"5648/cycle/{shape}", "P-LAW-links.preserve_user_links", "gate", rc=r.rc, hang=r.hang,
             dot=sorted(os.listdir(w.dot)), warns=r.warns()[:3], loop=loop[:3], errno="Errno" in r.text,
             full=r.text[-2500:])
    assert not r.hang, "hang on a link cycle\n" + r.tail()
    assert "RecursionError" not in r.text and "Traceback" not in r.text, r.tail()
    assert sorted(os.listdir(w.dot)) == before, "something was written into the dotfiles\n" + r.tail()
    assert r.rc not in (0, None), "a link cycle was not refused\n" + r.tail()
    assert "Errno" not in r.text, "raw errno in the refusal\n" + r.tail()
    assert len(loop) == 1 and link.name in loop[0], f"expected one 'symlink loop' line naming {link.name}: {loop}\n" + r.tail()
    assert any(x in loop[0].lower() for x in ("point it at", "remove it", "retry")), f"no remedy: {loop[0]}"
