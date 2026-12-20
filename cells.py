"""Verification cells. Each cell(b) returns (ok: bool, rc, fact: str)."""

from __future__ import annotations

import glob
import re
import shutil
import sys

sys.path.insert(0, "/opt/ver")
from lib import *  # noqa: F403


CONF_DIR = "/opt/ver/conf"


def follow(w, b, text, cwd=None, skip=("apm compile",)):
    """S-rule (#7324): run every command *text* prints, in printed order, byte-identical (shell quoting
    removed, nothing added); consecutive duplicates run once. -> [(printed, Result)]."""
    done, last = [], None
    for c in printed_commands(text):
        if c in skip or c == last:
            continue
        last = c
        done.append((c, w.run(b, *hint_argv(c), cwd=cwd)))
    return done


def hints_ok(hs):
    return bool(hs) and all(r.rc == 0 for _, r in hs)


def _conf(name):
    """Exec a CONF fragment (local only, never pushed; see conf/README) into this module, if present."""
    import os as _os
    p = _os.path.join(CONF_DIR, name + ".py")
    if _os.path.isfile(p):
        exec(compile(open(p).read(), p, "exec"), globals())


LINKS = [
    ("frag", "../context/arch.context.md#intro", "arch.context.md#intro"),
    ("plain1", "../context/arch.context.md?plain=1", "arch.context.md?plain=1"),
    ("qf", "../context/arch.context.md?q#f", "arch.context.md?q#f"),
    ("fonly", "#intro", None),
    ("long", "../context/arch.context.md#" + "a" * 300, "arch.context.md#" + "a" * 300),
    ("ctrl", "../context/other.context.md", "other.context.md"),
]
SKIP = (".git", ".apm-local/installation")
LONG = [("enl", "arch.context.md#" + "x" * 290 + ".context.md", None)]
MISS = [("miss", "../context/missing.context.md#sub/other.context.md", None)]


def instr(w, base, n, body=None):
    w.write(
        f".apm/instructions/{n}.instructions.md",
        f"---\ndescription: {n}\napplyTo: '**'\n---\n{body or n + ' rules.'}\n",
        base,
    )


def link_pkg(w, base, n, links):
    w.write(".apm/context/arch.context.md", "# Arch\n\n## intro\n\nArch body.\n", base)
    w.write(".apm/context/other.context.md", "# Other\n\nOther body.\n", base)
    body = "".join(f"{n} {k}: [{k}]({t})\n" for k, t, _ in links)
    w.write(
        f".apm/instructions/{n}-rules.instructions.md",
        f"---\ndescription: {n} rules\napplyTo: '**'\n---\n{body}",
        base,
    )
    w.write(f".apm/agents/{n}-agent.agent.md", f"---\nname: {n}-agent\ndescription: d\n---\n{body}", base)


def link_world(proj_links=LINKS, dep_links=LINKS):
    w = World("links")
    w.write(
        "apm.yml",
        "name: proj\nversion: 1.0.0\ntargets: [copilot, claude]\n"
        "dependencies:\n  apm:\n    - ./packages/shared\n",
    )
    link_pkg(w, w.proj, "proj", proj_links)
    sh = w.proj / "packages/shared"
    w.write("apm.yml", "name: shared\nversion: 1.0.0\n", sh)
    link_pkg(w, sh, "shared", dep_links)
    return w


def links_in(text, who, key):
    return re.findall(rf"^{who} {key}: \[{key}\]\(([^)]*)\)", text, re.M)


def warn_lines(out):
    return [ln.strip() for ln in out.splitlines() if ln.strip().startswith("[!]")]


# ----------------------------------------------------------------- D9 cells


def d9_7211(b):
    with link_world(LINKS + LONG, LINKS + LONG) as w:
        i = w.run(b, "install")
        c = w.run(b, "compile")
        allout = i.out + c.out
        enl = "Errno 36" in allout or "File name too long" in allout
        tb = has_tb(allout)
        ok = i.rc == 0 and c.rc == 0 and not enl and not tb
        return ok, f"{i.rc}/{c.rc}", f"install/compile rc; ENAMETOOLONG={enl} tb={tb}"


def d9_7220(b):
    with link_world([("ctrl", "../context/arch.context.md", None)], MISS) as w:
        i = w.run(b, "install")
        dep = (w.proj / ".github/instructions/shared-rules.instructions.md").read_text() if (
            w.proj / ".github/instructions/shared-rules.instructions.md"
        ).exists() else ""
        c = w.run(b, "compile")
        ag = (w.proj / "AGENTS.md").read_text() if (w.proj / "AGENTS.md").exists() else ""
        s = w.run(b, "compile", "--single-agents")
        ags = (w.proj / "AGENTS.md").read_text() if (w.proj / "AGENTS.md").exists() else ""
        li = links_in(dep, "shared", "miss")
        lc = links_in(ag, "shared", "miss")
        redir_i = any("other.context.md" in x and "missing" not in x for x in li) or not li
        redir_c = any("other.context.md" in x and "missing" not in x for x in lc) or not lc
        inl = "Other body" in ags
        rep_i = "missing.context.md" in i.out
        rep_c = "missing.context.md" in c.out
        # QL 09:41: install-side missing-file reporting is a 1.1 card; reported as info only.
        ok = not redir_i and not redir_c and not inl and rep_c and i.rc == 0
        return ok, f"{i.rc}/{c.rc}/{s.rc}", (
            f"install-link={li[:1]} compile-link={lc[:1]} single-inlines-other={inl} "
            f"reported-missing compile={rep_c} (info: install={rep_i}, 1.1 card)"
        )


def _p_world(w, parents, child="p-child", targets="[claude]"):
    deps = "".join(f"    - ./vendor/{p}\n" for p in parents)
    w.write("apm.yml", f"name: proj\nversion: 1.0.0\ntargets: {targets}\ndependencies:\n  apm:\n{deps}")
    for n in parents:
        w.write(f"vendor/{n}/apm.yml", f"name: {n}\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../{child}\n")
        instr(w, w.proj / f"vendor/{n}", n)
    w.write(f"vendor/{child}/apm.yml", f"name: {child}\nversion: 1.0.0\n")
    instr(w, w.proj / f"vendor/{child}", child)


def d9_7244(b):
    with World("d44") as w:
        _p_world(w, ["p-parent", "p-parent2"])
        w.run(b, "install")
        u = w.run(b, "uninstall", "./vendor/p-parent")
        ch = next((d for d in lock_deps(w.proj) if d.get("name") == "p-child"), {})
        dp, rb = ch.get("declaring_parent"), ch.get("resolved_by")
        probs = invariants(w, b, ("install",))
        ok = u.rc == 0 and dp != "./vendor/p-parent" and not probs
        return ok, u.rc, f"declaring_parent={dp} resolved_by={rb} inv={probs or 'ok'}"


def _sigint_sweep(w, b, args, points, reset=None):
    strays, tbs, silent, n = [], [], [], 0
    for at in points:
        if reset:
            reset()
        r = w.run(b, *args, sigint_at=at)
        n += 1
        s = [os.path.basename(x) for x in glob.glob(str(w.proj / "*apm-atomic*"))]
        if s:
            strays.append((at, s))
            pass  # recorded only; never select deletions by pattern (r0.3.6)
        if has_tb(r.out) or "PYI-" in r.out:
            last = [ln for ln in r.out.splitlines() if ln.strip()][-1:]
            tbs.append((at, r.rc, last[0][:70] if last else ""))
        elif r.rc not in (0,) and "Aborted!" not in r.out:
            silent.append((at, r.rc))
    return n, strays, tbs, silent


def _bundle_world(b):
    w = World("bund")
    prod = w.root / "producer"
    w.write(
        "apm.yml",
        "name: producer\nversion: 1.0.0\nlicense: MIT\ntargets: [claude, copilot]\ndependencies:\n  apm: []\n",
        prod,
    )
    for i in range(6):
        instr(w, prod, f"i{i}")
        w.write(f".apm/skills/s{i}/SKILL.md", f"---\nname: s{i}\ndescription: s{i}\n---\nskill {i}\n", prod)
    w.run(b, "install", cwd=prod)
    w.run(b, "pack", "-o", str(w.root / "dist"), cwd=prod)
    bundle = str(w.root / "dist/producer-1.0.0")
    w.write("apm.yml", "name: cons\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    w.run(b, "install", bundle)
    return w, bundle


STAGING = re.compile(r"apm-atomic-[a-z0-9_]{8}")


def _staging_files(proj):
    out = []
    for e in os.scandir(proj):
        if e.name == "apm-atomic-u644abcd":
            continue
        if STAGING.fullmatch(e.name) and e.is_file(follow_symlinks=False):
            out.append(e.name)
    return sorted(out)


def _stray(w, name, base=None):
    """A leftover exactly as mkstemp creates it: owner-only 0600, one link."""
    p = w.write(name, "half-written\n", base)
    os.chmod(p, 0o600)
    if os.geteuid() == 0:  # owned as apm will see it; a later chown would bump ctime and make it look fresh
        import pwd
        u = pwd.getpwnam("vscode")
        os.chown(p, u.pw_uid, u.pw_gid)
    return p


def _plant_controls(w):
    w.write("user-target.txt", "keep me\n")
    w.write("apm-atomic-notes.txt", "user notes\n")
    w.write("apm-atomic-u644abcd", "user file, staging-shaped name, 0644\n")
    os.symlink("user-target.txt", w.proj / "apm-atomic-x")
    os.symlink("user-target.txt", w.proj / "apm-atomic-lnk12345")
    (w.proj / "apm-atomic-y").mkdir()
    (w.proj / "apm-atomic-dir12345").mkdir()
    w.write("apm-atomic-dir12345/inner.txt", "inner\n")


def _controls_ok(w):
    p = w.proj
    return (
        (p / "apm-atomic-notes.txt").is_file()
        and os.path.islink(p / "apm-atomic-x")
        and os.path.islink(p / "apm-atomic-lnk12345")
        and (p / "apm-atomic-y").is_dir()
        and (p / "apm-atomic-dir12345/inner.txt").is_file()
        and (p / "user-target.txt").read_text() == "keep me\n"
        and (p / "apm-atomic-u644abcd").is_file()
    )


def d9_7223(b):
    w, bundle = _bundle_world(b)
    with w:
        _plant_controls(w)
        ref = snapshot(w.proj, SKIP)
        # The state an interrupted write leaves: a staging-named regular file beside apm.yml.
        _stray(w, "apm-atomic-r4prfgdz")
        time.sleep(11)
        _stray(w, "apm-atomic-fresh000")
        imm = w.run(b, "install", bundle)
        imm_left = "apm-atomic-fresh000" in _staging_files(w.proj)
        transient, n = [], 0
        for i in range(160):
            at = round(0.05 + 0.008 * i, 3)
            r = w.run(b, "install", bundle, sigint_at=at)
            n += 1
            s = [x for x in _staging_files(w.proj) if x not in ("apm-atomic-r4prfgdz", "apm-atomic-fresh000")]
            if s:
                transient.append((at, r.rc, s))
        fin = w.run(b, "install", bundle)
        left = _staging_files(w.proj)
        cdiff = diff(ref, snapshot(w.proj, SKIP))
        conv = fin.rc == 0 and not cdiff
        ctrl = _controls_ok(w)
    with link_world() as w2:
        _plant_controls(w2)
        for i in range(40):
            for p in ("apm_modules", ".claude", ".github"):
                w2.rm_in(w2.proj / p)
            w2.rm_in(w2.proj / "apm.lock.yaml")
            at = round(0.1 + 0.02 * i, 3)
            r = w2.run(b, "install", sigint_at=at)
            n += 1
            s = _staging_files(w2.proj)
            if s:
                transient.append((at, r.rc, s))
        fin2 = w2.run(b, "install")
        left2 = _staging_files(w2.proj)
        ctrl2 = _controls_ok(w2)
    ok = not left and not left2 and ctrl and ctrl2 and conv and fin2.rc == 0
    return ok, f"{fin.rc}/{fin2.rc}", (
        f"{n} SIGINT points; planted staging file (>10s old) left after rerun={'apm-atomic-r4prfgdz' in left}; info: one planted <10s before an immediate rerun kept by it={imm_left}; "
        f"staging files after final rerun={left + left2}; natural strays after an interrupt={transient[:3]}; "
        f"controls (notes.txt, 0644 staging-named file, 2 symlinks, 2 dirs) survive={ctrl and ctrl2}; rerun converges={conv} {cdiff[:4]}"
    )


def d9_7223w(b):
    """An interrupt leaves a fresh stray; a rerun >10s later removes it (QL: 10s guard accepted)."""
    w, bundle = _bundle_world(b)
    with w:
        _plant_controls(w)
        ref = snapshot(w.proj, SKIP)
        r = w.run(b, "install", bundle, sigint_at=0.5)
        natural = _staging_files(w.proj)
        # The interrupt's leftover (natural strays are too rare to wait for): created now, so fresh.
        _stray(w, "apm-atomic-k7q2m9xa")
        imm = w.run(b, "install", bundle)
        kept_fresh = "apm-atomic-k7q2m9xa" in _staging_files(w.proj)
        time.sleep(11)
        late = w.run(b, "install", bundle)
        left = _staging_files(w.proj)
        ctrl = _controls_ok(w)
        conv = not diff(ref, snapshot(w.proj, SKIP))
    ok = not left and ctrl and conv and late.rc == 0
    return ok, f"{r.rc}/{imm.rc}/{late.rc}", (
        f"interrupt@0.5s rc={r.rc} natural-stray={natural}; fresh stray kept by immediate rerun={kept_fresh} (by design); "
        f"after >10s install: staging files={left}; controls survive={ctrl}; converges={conv}"
    )


def d9_7235(b):
    with link_world() as w:
        def reset():
            for p in ("apm_modules", ".claude", ".github"):
                w.rm_in(w.proj / p)
            w.rm_in(w.proj / "apm.lock.yaml")

        pts = [round(0.02 + 0.004 * i, 3) for i in range(70)] + [round(0.3 + 0.02 * i, 3) for i in range(61)]
        bad, done, n, post_commit = [], 0, 0, 0
        rcs = {}
        for at in pts:
            reset()
            r = w.run(b, "install", sigint_at=at)
            n += 1
            tb = has_tb(r.out) or "PYI-" in r.out or "Exception ignored" in r.out
            last = ([ln for ln in r.out.splitlines() if ln.strip()] or [""])[-1]
            if last.strip() == "Aborted!":
                rcs[r.rc] = rcs.get(r.rc, 0) + 1
            if r.rc == 0 and r.signalled:
                bad.append((at, r.rc, f"COMPLETED-AFTER-SIGINT(sig@{r.t_sig:.3f}s exit@{r.secs:.3f}s)" + ("+TB" if tb else "")))
                ev = os.environ.get("VER_EVID")
                if ev:
                    Path(ev).mkdir(parents=True, exist_ok=True)
                    Path(ev, f"7235-completed-{os.path.basename(os.path.dirname(os.path.dirname(b)))}-{at}-{int(time.time())}.txt").write_text(
                        f"sigint_sent_at={r.t_sig} exit_at={r.secs} rc={r.rc}\n" + r.out)
                continue
            if r.rc == 0 and not tb:
                done += 1
            elif tb or r.rc != 1 or last.strip() != "Aborted!":
                if r.rc == -2 and not tb and "[*] Installed" in r.out:
                    post_commit += 1
                    continue
                bad.append((at, r.rc, "TB" if tb else last[:50]))
                ev = os.environ.get("VER_EVID")
                if ev:
                    Path(ev).mkdir(parents=True, exist_ok=True)
                    Path(ev, f"7235-{os.path.basename(os.path.dirname(os.path.dirname(b)))}-{at}.txt").write_text(r.out)
        extra = []
        for at in [round(0.02 + 0.02 * i, 3) for i in range(20)]:
            r = w.run(b, "compile", sigint_at=at)
            if has_tb(r.out) or "PYI-" in r.out:
                extra.append(("compile", at, r.rc))
        w.run(b, "install")
        for at in [round(0.02 + 0.02 * i, 3) for i in range(15)]:
            r = w.run(b, "uninstall", "--dry-run", "./packages/shared", sigint_at=at)
            if has_tb(r.out) or "PYI-" in r.out:
                extra.append(("uninstall", at, r.rc))
    tbs = [x for x in bad if x[2] == "TB"]
    return not bad, "-", (
        f"install: {n} points 0.02-1.5s, Aborted!-rc-histogram={rcs}, completed-before-signal={done}, post-commit SIGINT exit (#6519, rc -2 after Installed)={post_commit}, bad={len(bad)} "
        f"(traceback/exception-ignored {len(tbs)}) points={bad}; info: compile/uninstall tracebacks={extra[:3]}"
    )


# ----------------------------------------------------------------- UNINSTALL


def _mcp_world(w, target_line="target: agents"):
    w.write(
        "pkgmcp/apm.yml",
        "name: pkgmcp\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: echo-srv\n"
        "      registry: false\n      transport: stdio\n      command: echo\n",
    )
    w.write("apm.yml", f"name: proj\nversion: 1.0.0\n{target_line}\ndependencies:\n  apm:\n    - ./pkgmcp\n")


def _mcp_has_server(w):
    j = jload(w.proj / ".mcp.json")
    return bool(j and "echo-srv" in (j.get("mcpServers") or {}))


def a1(b):
    with World("a1") as w:
        _mcp_world(w)
        i = w.run(b, "install")
        had = _mcp_has_server(w)
        u = w.run(b, "uninstall", "./pkgmcp")
        left = _mcp_has_server(w)
        x = xlines(u.out)
        probs = invariants(w, b, ("install",))
        ok = had and u.rc == 0 and not x and not left and not probs
        return ok, u.rc, f"server-left={left} [x]={len(x)} complete={'Uninstall complete' in u.out} inv={probs or 'ok'}"


def a2(b):
    with World("a2") as w:
        _mcp_world(w)
        w.run(b, "install")
        lk0 = (w.proj / "apm.lock.yaml").read_bytes()
        s0 = snapshot(w.proj)
        subprocess.run(["chattr", "+i", str(w.proj / ".mcp.json")], check=True)
        u = w.run(b, "uninstall", "./pkgmcp")
        subprocess.run(["chattr", "-i", str(w.proj / ".mcp.json")], check=True)
        x = xlines(u.out)
        complete = "complete" in u.out.lower() and "incomplete" not in u.out.lower()
        lock_kept = (w.proj / "apm.lock.yaml").exists() and b"pkgmcp" in (w.proj / "apm.lock.yaml").read_bytes()
        d = diff(s0, snapshot(w.proj))
        hs = follow(w, b, x[0] if x else "")  # "Fix the reported target configs, then run 'apm install' ..."
        conv = hints_ok(hs) and not _mcp_has_server(w)
        ok = u.rc == 1 and len(x) == 1 and not complete and lock_kept and conv
        return ok, u.rc, (
            f"[x]={len(x)} complete-line={complete} lock-kept={lock_kept} lock-bytes-same={lk0 == (w.proj / 'apm.lock.yaml').read_bytes() if (w.proj / 'apm.lock.yaml').exists() else 'n/a'} "
            f"tree-diff={len(d)} printed={[h for h, _ in hs]} followed-verbatim-reconciles={conv} x='{short(x[0], 90) if x else ''}'"
        )


def a3(b):
    with World("a3") as w:
        _mcp_world(w, "targets: [claude]")
        s_pre = snapshot(w.proj)
        w.run(b, "install")
        u = w.run(b, "uninstall", "./pkgmcp")
        left = _mcp_has_server(w)
        extra = [k for k in diff(s_pre, snapshot(w.proj)) if not k.startswith(("apm.yml", ".gitignore", "apm.lock.yaml", "apm_modules", ".apm-local"))]
        probs = invariants(w, b, ("install",))
        ok = u.rc == 0 and not xlines(u.out) and not left and not probs and not non_ascii(u.out)
        return ok, u.rc, f"server-left={left} residue={extra[:3]} inv={probs or 'ok'}"


def a4(b):
    ref = None
    with World("a4ref") as w:
        _mcp_world(w, "targets: [claude]")
        w.run(b, "install")
        w.run(b, "uninstall", "./pkgmcp")
        ref = snapshot(w.proj, SKIP)
    bad, tbs = [], 0
    for at in [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]:
        with World("a4") as w:
            _mcp_world(w, "targets: [claude]")
            w.run(b, "install")
            r = w.run(b, "uninstall", "./pkgmcp", sigint_at=at)
            tbs += has_tb(r.out)
            if "./pkgmcp" in (w.proj / "apm.yml").read_text():
                r2 = w.run(b, "uninstall", "./pkgmcp")
            else:
                r2 = w.run(b, "install")
            d = diff(ref, snapshot(w.proj, SKIP))
            if d or r2.rc != 0 or _mcp_has_server(w):
                bad.append((at, r.rc, r2.rc, d[:2]))
    return not bad, "-", f"9 SIGINT points 0.1-0.9s; non-converged={bad[:3]}; info: early-SIGINT tracebacks={tbs} (7235 class)"


def _a5_world(w):
    w.write(
        "apm.yml",
        "name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n"
        "    - ./vendor/p\n    - ./vendor/p2\n    - ./vendor/doc\n",
    )
    for n in ("p", "p2"):
        w.write(f"vendor/{n}/apm.yml", f"name: {n}\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../c\n")
        instr(w, w.proj / f"vendor/{n}", n)
    w.write("vendor/c/apm.yml", "name: c\nversion: 1.0.0\n")
    instr(w, w.proj / "vendor/c", "c")
    w.write("vendor/doc/apm.yml", "name: doc\nversion: 1.0.0\n")
    instr(w, w.proj / "vendor/doc", "doc")


def a5(b):
    with World("a5") as w:
        _a5_world(w)
        w.run(b, "install")
        lk = (w.proj / "apm.lock.yaml").read_text()
        lk2 = re.sub(r"resolved_by: _local/p2?\n", "resolved_by: _local/zz\n", lk, count=1)
        (w.proj / "apm.lock.yaml").write_text(lk2)
        s0 = snapshot(w.proj)
        u = w.run(b, "uninstall", "./vendor/doc")
        d = diff(s0, snapshot(w.proj))
        msg = "Uninstall refused: cleanup cannot prove these tracked files lie outside a local source. Nothing was removed" in u.out
        names = ".claude/rules/doc.md" in u.out
        hs = follow(w, b, u.out)  # "Run 'apm install' to re-resolve the lockfile's local dependencies."
        remedy = hints_ok(hs)
        r = w.run(b, "uninstall", "./vendor/doc")  # the user's own command again, not a hint
        done = r.rc == 0 and "Uninstall complete" in r.out and not (w.proj / ".claude/rules/doc.md").exists()
        ok = u.rc == 1 and not d and msg and names and remedy and done
        return ok, u.rc, f"tree-diff={d[:2] or 'none'} refusal-msg={msg} names-doc.md={names} printed={[h for h, _ in hs]} followed-verbatim-rc0={remedy} retry-completes={done}"


# ----------------------------------------------------------------- LINKS


def _expected(who, rel):
    pre = ".apm/context/" if who == "proj" else "apm_modules/_local/shared/.apm/context/"
    return pre + rel


def l1(b):
    with link_world() as w:
        i = w.run(b, "install")
        c = w.run(b, "compile")
        ag = (w.proj / "AGENTS.md").read_text() if (w.proj / "AGENTS.md").exists() else ""
        bad = []
        for who in ("proj", "shared"):
            for key, _, rel in LINKS:
                got = links_in(ag, who, key)
                exp = "#intro" if rel is None else _expected(who, rel)
                if got != [exp]:
                    bad.append(f"{who}.{key}={got[0][:45] if got else None}")
        lw = [x for x in warn_lines(c.out) if "context" in x or "link" in x.lower() or "not found" in x]
        s = w.run(b, "compile", "--single-agents")
        sw = [x for x in warn_lines(s.out) if "not found" in x or "link" in x.lower()]
        tb = has_tb(i.out + c.out + s.out)
        ok = i.rc == 0 and c.rc == 0 and s.rc == 0 and not bad and not lw and not tb
        return ok, f"{i.rc}/{c.rc}/{s.rc}", (
            f"wrong-links={len(bad)} {bad[:3]} link-warnings={len(lw)} tb={tb} "
            f"single-agents link-warnings={len(sw)} (bare suffixed links warn by design #7172)"
        )


# ----------------------------------------------------------------- FIFO


def _hooks_world(w):
    w.write("apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - ./hk\n")
    w.write("hk/apm.yml", "name: hk\nversion: 1.0.0\n")
    hook = {"type": "command", "command": "${PLUGIN_ROOT}/scripts/check.sh", "timeout": 5}
    w.write("hk/.apm/hooks/guard.json", json.dumps({"hooks": {"PreToolUse": [{"hooks": [hook]}]}}, indent=2) + "\n")
    w.write("hk/scripts/check.sh", "#!/bin/sh\nexit 0\n")


def _f1_one(b, link):
    with World("f1") as w:
        _hooks_world(w)
        w.run(b, "install")
        side = w.proj / ".claude/apm-hooks.json"
        if not side.exists():
            return False, "-", "no sidecar after install"
        w.rm_in(side)
        if link:
            os.mkfifo(w.root / "fifo")
            os.symlink(w.root / "fifo", side)
            fpath = w.root / "fifo"
        else:
            os.mkfifo(side)
            fpath = side
        a = w.run(b, "audit", "--ci", timeout=60)
        kept = stat.S_ISFIFO(os.lstat(fpath).st_mode) and (not link or os.path.islink(side))
        hs = follow(w, b, a.out)  # "Run 'apm install' to re-sync deployed files with the lockfile."
        a2 = w.run(b, "audit", "--ci", timeout=60) if hs else None
        synced = hints_ok(hs) and a2 is not None and a2.rc == 0
        ok = a.rc == 1 and a.secs < 10 and "unreadable" in a.out and "unintegrated" in a.out and kept
        return ok, a.rc, (f"secs={a.secs:.1f} timeout={a.timed_out} unreadable={'unreadable' in a.out} unintegrated={'unintegrated' in a.out} fifo-kept={kept} "
                          f"printed={[h for h, _ in hs]} rcs={[r.rc for _, r in hs]} then audit --ci rc={a2.rc if a2 else '-'} re-synced={synced}"
                          + ("" if synced or a2 is None else f" audit2='{short(' '.join(xlines(a2.out)) or a2.out[-160:], 160)}'")), synced


def f1(b):
    r1 = _f1_one(b, False)
    r2 = _f1_one(b, True)
    return r1[0] and r2[0], f"{r1[1]}/{r2[1]}", f"fifo: {r1[2]} | symlink->fifo: {r2[2]}"


_BASELINE_OK = "MCP configs match lockfile baseline"


def _a6_break(w, mj, mode):
    if mode == "entry-removed":
        j = jload(mj) or {}
        j.setdefault("mcpServers", {}).pop("echo-srv", None)
        mj.write_text(json.dumps(j, indent=2) + "\n")
    elif mode == "file-deleted":
        w.rm_in(mj)
    else:
        w.rm_in(mj)
        os.mkfifo(mj)


def a6_mcp_drift(b, wording_only=False):
    """B1 (QL 18:28, VER): a server the lock records as deployed is gone from its config (entry removed / file deleted /
    file replaced by a FIFO). audit --ci must fail and must not print the 'match lockfile baseline' all-good line.
    Project scope: .mcp.json. User scope (-g, ~/.claude.json): audit has no user-scope mode, so it must at least not
    report all-good from ~."""
    rows, ok = [], True
    for scope in ("project", "-g"):
        for mode in ("entry-removed", "file-deleted", "fifo"):
            with World("a6") as w:
                if scope == "project":
                    _mcp_world(w, "targets: [claude]")
                    i = w.run(b, "install")
                    mj, lkp, cwd = w.proj / ".mcp.json", w.proj / "apm.lock.yaml", w.proj
                else:
                    home = w.root / "home"
                    w.write("apm.yml", "name: pkgmcp\nversion: 1.0.0\ndependencies:\n  mcp:\n    - name: echo-srv\n"
                            "      registry: false\n      transport: stdio\n      command: echo\n", w.root / "pkgmcp")
                    (home / ".claude").mkdir(parents=True, exist_ok=True)
                    w.own()
                    i = w.run(b, "install", "-g", "--target", "claude", str(w.root / "pkgmcp"), cwd=home)
                    mj, lkp, cwd = home / ".claude.json", home / ".apm/apm.lock.yaml", home
                had = "echo-srv" in ((jload(mj) or {}).get("mcpServers") or {})
                recorded = lkp.is_file() and "echo-srv" in lkp.read_text()
                _a6_break(w, mj, mode)
                a = w.run(b, "audit", "--ci", cwd=cwd, timeout=60)
                says_ok = _BASELINE_OK in a.out
                if wording_only:  # binding for 1.0.1 (QL 18:31): no all-good claim while the deployed config disagrees
                    good = i.rc == 0 and had and recorded and not says_ok and not a.timed_out
                else:  # INFO (1.1 feature): audit --ci fails and names the server
                    good = i.rc == 0 and had and recorded and a.rc != 0 and not says_ok and not a.timed_out
                    if scope == "project":
                        good = good and "echo-srv" in a.out
                ok = ok and good
                rows.append(f"{scope}/{mode}: deployed={had} lock-records={recorded} audit --ci rc={a.rc} says-'{_BASELINE_OK}'={says_ok}"
                            + (f" names-echo-srv={'echo-srv' in a.out}" if scope == "project" else ""))
    return ok, "-", " | ".join(rows)


# INFO cells: reported, never a FAIL line (QL 18:31: the deployed-MCP-entry audit check is a 1.1 feature).
INFO_CELLS = {"A6-mcp-drift", "D9-7262-res-freshpack", "D9-7262-journal-freshpack"}
# VER 21:5x: the re-pack cells are INFO until C2's #7375 push; set VER_REPACK_BINDING=1 for that push.
if os.environ.get("VER_REPACK_BINDING") != "1":
    INFO_CELLS |= {"D9-7262-res", "D9-7262-journal", "D9-repack-identical", "D9-repack-changed"}


_REMEDY_SENT = re.compile(r"'(apm install[^']*)'([^|\n]*)")  # the quoted remedy and its clause (dots in paths are fine)


def _remedies(out):
    return [("'" + m.group(1) + "'" + m.group(2)).rstrip(" .") for m in _REMEDY_SENT.finditer(out)]
_LOCK_ROW_KEYS = ("content_hash:", "fingerprint:")


def _repack_world(w, b, change=False, scope="project"):
    """Producer packs; consumer installs it (project, or -g from ~); the producer re-packs (identical, or 1 byte
    changed). Returns (bundle, first-install rc, cwd, root, install-args prefix)."""
    import time as _t
    prod = w.root / "producer"
    w.write("apm.yml", "name: producer\nversion: 1.0.0\nlicense: MIT\ntargets: [claude, copilot]\ndependencies:\n  apm: []\n", prod)
    for i in range(3):
        w.write(f".apm/instructions/i{i}.instructions.md", f"---\ndescription: i{i}\napplyTo: '**'\n---\nrule {i}\n", prod)
        w.write(f".apm/skills/s{i}/SKILL.md", f"---\nname: s{i}\ndescription: s{i}\n---\nskill {i}\n", prod)
    w.run(b, "install", cwd=prod)
    w.run(b, "pack", "-o", str(w.root / "dist"), cwd=prod)
    bundle = w.root / "dist/producer-1.0.0"
    if scope == "project":
        w.write("apm.yml", "name: cons\nversion: 1.0.0\ntargets: [claude, copilot]\n")
        cwd, root, pre = w.proj, w.proj, ("install",)
    else:
        home = w.root / "home"
        (home / ".claude").mkdir(parents=True, exist_ok=True)
        w.own()
        cwd, root, pre = home, home, ("install", "-g")
    r0 = w.run(b, *pre, str(bundle), cwd=cwd)
    _t.sleep(1.1)
    if change:
        w.write(".apm/skills/s0/SKILL.md", "---\nname: s0\ndescription: s0\n---\nskill 0!\n", prod)
        w.run(b, "install", cwd=prod)
    w.rm_in(w.root / "dist")
    w.run(b, "pack", "-o", str(w.root / "dist"), cwd=prod)
    return bundle, r0.rc, cwd, root, pre


_SNAP_SKIP_G = (".cache",)


def _snap(root, scope):
    return snapshot(root, SKIP) if scope == "project" else snapshot(root, _SNAP_SKIP_G)


def _refusals(w, b, bundle, scope, cwd, root, pre):
    """#7375 bar (QL 22:26): frozen rc 1 before any write, [x] naming the bundle + apm.lock.yaml, exactly ONE remedy
    (any scoped 'apm install ...' form; at user scope it must carry -g), ASCII, no duplicate lines; audit --ci
    non-zero with ONE finding for the bundle and remedy text IDENTICAL to frozen's (I3). Audit has no user-scope
    mode, so the audit checks are N/A at -g."""
    names = (str(bundle), "producer-1.0.0")
    s0 = _snap(root, scope)
    fr = w.run(b, *pre, "--frozen", cwd=cwd)
    fr_wrote = diff(s0, _snap(root, scope))
    fr_lines = [l.strip() for l in fr.out.splitlines() if l.strip()]
    fr_cmds = sorted(set(printed_commands(fr.out)) - {"apm compile"})
    fr_rem = _remedies(fr.out)
    checks = {
        "frozen-rc1": fr.rc == 1,
        "frozen-before-any-write": not fr_wrote,
        "frozen-names-bundle+lock": any(any(n in l for n in names) for l in fr_lines) and "apm.lock.yaml" in fr.out,
        "frozen-one-remedy": len(fr_cmds) == 1 and fr_cmds[0].startswith("apm install") and len(set(fr_rem)) == 1,
        "frozen-ascii": all(ord(ch) < 128 for ch in fr.out),
        "frozen-no-dup-lines": len(fr_lines) == len(set(fr_lines)),
    }
    info = {"frozen_cmds": fr_cmds, "frozen_remedy": fr_rem, "frozen_wrote": fr_wrote[:2]}
    if scope == "project":
        au = w.run(b, "audit", "--ci", cwd=cwd)
        au_rows = [l for l in au.out.splitlines() if "[x]" in l and any(n in l for n in names)]
        au_rem = _remedies(au.out)
        checks.update({"audit-nonzero": au.rc != 0, "audit-one-finding": len(au_rows) == 1,
                       "audit-remedy-equal(I3)": len(set(au_rem)) == 1 and set(au_rem) == set(fr_rem)})
        info.update({"audit_remedy": au_rem, "audit_rows": len(au_rows)})
    else:
        checks["remedy-carries-g"] = bool(fr_cmds) and "-g" in hint_argv(fr_cmds[0])
        info["audit"] = "N/A at user scope (audit has no -g mode)"
    return checks, info, (fr_cmds or [""])[0]


def _changed_set(root, scope, before_raw, before_text, lock_rel):
    d = diff(before_raw, _snap(root, scope))
    paths = sorted({x.split(":")[0] for x in d})
    import difflib
    now = (root / lock_rel).read_text().splitlines() if (root / lock_rel).exists() else []
    keys = sorted({l[1:].strip().split(" ")[0] for l in difflib.unified_diff(before_text, now, lineterm="", n=0)
                   if l[:1] in "+-" and l[:3] not in ("+++", "---")})
    return paths, keys


def _allowed(paths, keys, lock_rel):
    bundle_locks = [p for p in paths if p != lock_rel and p.endswith("/apm.lock.yaml") and "producer" in p]
    other = [p for p in paths if p != lock_rel and p not in bundle_locks]
    return not other and all(k in _LOCK_ROW_KEYS for k in keys), other


def _converged(w, b, scope, cwd, root, pre):
    rows, ok = [], True
    legs = [("frozen", (*pre, "--frozen"))] + ([("audit", ("audit", "--ci"))] if scope == "project" else []) + [("rerun", pre)]
    for name, args in legs:
        s1 = _snap(root, scope)
        r = w.run(b, *args, cwd=cwd)
        d = diff(s1, _snap(root, scope))
        ok = ok and r.rc == 0 and not d
        rows.append(f"{name} rc={r.rc} changed={d[:2]}")
    return ok, rows


def _repack_identical_scope(b, scope):
    out, ok, sets = [], True, {}
    lock_rel = "apm.lock.yaml" if scope == "project" else ".apm/apm.lock.yaml"
    for leg in ("remedy", "plain"):
        with World("rpk") as w:
            bundle, r0, cwd, root, pre = _repack_world(w, b, scope=scope)
            checks, info, remedy = _refusals(w, b, bundle, scope, cwd, root, pre)
            if leg == "remedy":
                ok = ok and r0 == 0 and all(checks.values())
                out.append(f"[{scope}] refusal: " + " ".join(f"{k}={v}" for k, v in checks.items()) +
                           f" | cmds={info['frozen_cmds']} remedy={info['frozen_remedy'][:1]}" +
                           (f" audit-remedy={info['audit_remedy'][:2]}" if scope == "project" else f" audit={info['audit']}"))
            raw0 = _snap(root, scope)
            txt0 = (root / lock_rel).read_text().splitlines() if (root / lock_rel).exists() else []
            pre_bytes = {n: (root / ".apm" / n).read_bytes() if (root / ".apm" / n).exists() else None for n in ("apm.lock.yaml", "apm.yml")}
            r = w.run(b, *hint_argv(remedy), cwd=cwd) if (leg == "remedy" and remedy) else w.run(b, *pre, cwd=cwd)
            paths, keys = _changed_set(root, scope, raw0, txt0, lock_rel)
            prev_note = ""
            if scope == "-g" and any(p == ".apm/previous" or p.startswith(".apm/previous/") for p in paths):
                # VER ruling: ~/.apm/previous/ is allowed iff it is a real rollback snapshot of the PRE-command lock + manifest
                real = all((root / ".apm/previous" / n).exists() and (root / ".apm/previous" / n).read_bytes() == pre_bytes[n]
                           for n in ("apm.lock.yaml", "apm.yml"))
                prev_note = f" previous/=rollback-snapshot-of-pre-command:{real}"
                if real:
                    paths = [p for p in paths if not (p == ".apm/previous" or p.startswith(".apm/previous/"))]
            allowed, other = _allowed(paths, keys, lock_rel)
            conv, rows = _converged(w, b, scope, cwd, root, pre)
            sets[leg] = (paths, keys)
            ok = ok and r.rc == 0 and allowed and conv
            out.append(f"[{scope}] {leg} leg ('{remedy if leg == 'remedy' else ' '.join(('apm',) + pre)}'): rc={r.rc} changed={paths} "
                       f"lock-keys={keys} only-allowed={allowed}{' other=' + str(other) if other else ''}{prev_note} then {'; '.join(rows)}")
    same = sets.get("remedy") == sets.get("plain")
    ok = ok and same
    out.append(f"[{scope}] plain == remedy changed-set: {same}")
    return ok, out


def _samepack(fn):
    def cell(b):
        SHARED_PACK[0] = True
        try:
            return fn(b)
        finally:
            SHARED_PACK[0] = False
    return cell


def d9_repack_identical(b):
    """#7375 bar (QL D14 + 22:26 via VER), project and user scope: identical re-pack -> honest refusal; the verbatim
    remedy rewrites only the lock's content_hash/fingerprint + the bundle's lock copies, then converged; a plain
    install behaves exactly like the remedy."""
    ok_p, out_p = _repack_identical_scope(b, "project")
    ok_g, out_g = _repack_identical_scope(b, "-g")
    return ok_p and ok_g, "-", "identical re-pack: " + " || ".join(out_p + out_g)


def d9_repack_changed(b):
    """Negative control (#7375 bar), project and user scope: a 1-byte change re-packed -> the same refusal shape, and
    the change is visible in the deployed skill after the verbatim remedy."""
    rows, ok = [], True
    for scope in ("project", "-g"):
        with World("rpc") as w:
            bundle, r0, cwd, root, pre = _repack_world(w, b, change=True, scope=scope)
            checks, info, remedy = _refusals(w, b, bundle, scope, cwd, root, pre)
            need = ("frozen-rc1", "frozen-before-any-write") + (("audit-nonzero", "audit-remedy-equal(I3)") if scope == "project" else ("remedy-carries-g",))
            shape = all(checks[k] for k in need)
            r = w.run(b, *hint_argv(remedy), cwd=cwd) if remedy else None
            picked = [str(p.relative_to(root)) for p in root.rglob("SKILL.md")
                      if "s0" in p.parts and b"skill 0!" in p.read_bytes() and "apm_modules" not in p.parts]
            good = r0 == 0 and shape and r is not None and r.rc == 0 and bool(picked)
            ok = ok and good
            rows.append(f"[{scope}] " + " ".join(f"{k}={v}" for k, v in checks.items()) +
                        f" | remedy='{remedy}' rc={r.rc if r else '-'} deployed new byte={picked[:2]}")
    return ok, "-", "1-byte change re-packed: " + " || ".join(rows)


def f1_hint(b):
    """S-rule (#7324): audit's printed "Run 'apm install' to re-sync deployed files" followed verbatim must re-sync."""
    r1 = _f1_one(b, False)
    r2 = _f1_one(b, True)
    return r1[3] and r2[3], f"{r1[1]}/{r2[1]}", f"fifo: {r1[2]} | symlink->fifo: {r2[2]}"


def _norm(out, w):
    out = out.replace(str(w.root), "<W>")
    out = re.sub(r"\d+\.\d+s", "<T>s", out)
    return out


def f1c_out(b):
    with World("f1c") as w:
        _hooks_world(w)
        w.run(b, "install")
        w.rm_in(w.proj / ".claude/apm-hooks.json")
        a = w.run(b, "audit", "--ci", timeout=60)
        return a.rc, _norm(a.out, w)


CELLS = {
    "D9-7211": d9_7211,
    "D9-7220": d9_7220,
    "D9-7244": d9_7244,
    "D9-7223": d9_7223,
    "D9-7235": d9_7235,
    "A1": a1,
    "A2": a2,
    "A3": a3,
    "A4": a4,
    "A5": a5,
    "L1": l1,
    "F1": f1,
    "F1-hint": f1_hint,
    "A6-mcp-drift": a6_mcp_drift,
    "D9-repack-identical": d9_repack_identical,
    "D9-repack-changed": d9_repack_changed,
    "A6-wording": lambda b: a6_mcp_drift(b, wording_only=True),
}


# ----------------------------------------------------------------- UPGRADE

def _u_plain(w):
    w.write("apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude, copilot]\ndependencies:\n  apm:\n    - ./pk\n")
    w.write("pk/apm.yml", "name: pk\nversion: 1.0.0\n")
    instr(w, w.proj / "pk", "pk")
    w.write("pk/.apm/agents/rev.agent.md", "---\nname: rev\ndescription: r\n---\nReview.\n")
    w.write("pk/.apm/skills/helper/SKILL.md", "---\nname: helper\ndescription: h\n---\nHelp.\n")
    w.write(".github/copilot-instructions.md", "User file.\n")
    w.write(".github/workflows/ci.yml", "on: push\n")
    w.write(".claude/commands/mine.md", "Mine.\n")
    w.write(".claude/settings.local.json", '{"x": 1}\n')


_MCP = (
    "  mcp:\n    - name: s1\n      registry: false\n      transport: stdio\n      command: echo\n"
    "      env:\n        TOKEN: ${MY_TOKEN}\n"
    "    - name: h1\n      registry: false\n      transport: http\n      url: https://example.invalid/mcp\n"
    "      headers:\n        Authorization: Bearer ${MY_TOKEN}\n"
)


def _u_mcp(w):
    _u_plain(w)
    w.write("apm.yml", (w.proj / "apm.yml").read_text() + _MCP)


def _u_personal(w):
    _u_plain(w)
    subprocess.run(["git", "init", "-q", str(w.proj)], check=True, env=w.env)


def _u_legacy_var(w):
    _u_mcp(w)
    w.write("apm.yml", (w.proj / "apm.yml").read_text().replace("${MY_TOKEN}", "<MY_TOKEN>"))


USER_FILES = (".github/copilot-instructions.md", ".github/workflows/ci.yml", ".claude/commands/mine.md", ".claude/settings.local.json")
SHAPES = {
    "plain": (_u_plain, "v100", ()),
    "mcp": (_u_mcp, "v100", ()),
    "personal": (_u_personal, "v100", (("targets", "add", "cursor", "--local"),)),
    "legacy042": (_u_plain, "v042", ()),
    "legacy042-var": (_u_legacy_var, "v042", ()),
}


def _u_base(shape):
    make, base, pre = SHAPES[shape]
    w = World("u-" + shape)
    make(w)
    for cmd in pre:
        r = w.run(bin_for("v100"), *cmd)
        assert r.rc == 0, r.out
    r = w.run(bin_for(base), "install")
    return w, r


def _add_skill(w):
    w.write("pk/.apm/skills/extra/SKILL.md", "---\nname: extra\ndescription: e\n---\nExtra.\n")


def _apm_ver(w):
    return lock(w.proj).get("apm_version")


def upgrade(shape, cand):
    V, C = bin_for("v100"), bin_for(cand)
    res = {}
    skip = SKIP
    w, base_r = _u_base(shape)
    with w:
        ver0 = _apm_ver(w)
        av, ac = w.run(V, "audit", "--ci"), w.run(C, "audit", "--ci")
        eq = av.rc == ac.rc and _norm(av.out, w) == _norm(ac.out, w)
        res["U0"] = (eq, f"audit v100 rc={av.rc} cand rc={ac.rc} byte-equal={eq}" + ("" if eq else f" cand='{short(xlines(ac.out)[0] if xlines(ac.out) else ac.out[-120:], 110)}'"))
        s0 = snapshot(w.proj, skip)
        i1 = w.run(C, "install")
        d1 = diff(s0, snapshot(w.proj, skip))
        nochg = "No changes" in i1.out
        upd = "Updated apm.lock.yaml" in i1.out
        res["U1"] = (i1.rc == 0 and nochg and not d1, f"rc={i1.rc} 'No changes'={nochg} 'Updated apm.lock.yaml'={upd} diff={d1[:3]} apm_version {ver0}->{_apm_ver(w)}")
        ud = [k for k in d1 if k.split(":")[0] in USER_FILES]
        miss = [u for u in USER_FILES if not (w.proj / u).exists()]
        res["U2"] = (not ud and not miss, f"user-file diff={ud} missing={miss}")
        s1 = snapshot(w.proj, skip)
        i2 = w.run(C, "install")
        d2 = diff(s1, snapshot(w.proj, skip))
        res["U3"] = (not d2 and i2.rc == i1.rc, f"2nd install rc={i2.rc} diff={d2[:3]}")
        p = invariants(w, C, None)
        res["U4"] = (not p, f"{p or 'frozen==audit'}")
    # U1b: add a skill, v100 vs candidate in identical worlds
    ch = {}
    final = None
    for lab, B in (("v100", V), ("cand", C)):
        w, _ = _u_base(shape)
        with w:
            _add_skill(w)
            s = snapshot(w.proj, skip)
            r = w.run(B, "install")
            after = snapshot(w.proj, skip)
            ch[lab] = (r.rc, sorted(k.split(":")[0] for k in diff(s, after)), _apm_ver(w))
            if lab == "cand":
                final = after
    same = ch["v100"][:2] == ch["cand"][:2]
    res["U1b"] = (same, f"v100 rc={ch['v100'][0]} changed={len(ch['v100'][1])} cand rc={ch['cand'][0]} changed={len(ch['cand'][1])} same-set={same} only-v100={sorted(set(ch['v100'][1]) - set(ch['cand'][1]))[:3]} only-cand={sorted(set(ch['cand'][1]) - set(ch['v100'][1]))[:3]} apm_version v100={ch['v100'][2]} cand={ch['cand'][2]}")
    bad, tbs = [], 0
    for at in (0.4, 0.7, 1.0, 1.3):
        w, _ = _u_base(shape)
        with w:
            _add_skill(w)
            r = w.run(C, "install", sigint_at=at)
            tbs += has_tb(r.out)
            r2 = w.run(C, "install")
            d = diff(final, snapshot(w.proj, skip))
            if d or r2.rc != ch["cand"][0]:
                bad.append((at, r.rc, r2.rc, d[:2]))
    res["U5"] = (not bad and not tbs, f"4 SIGINT points; non-converged={bad[:2]} tracebacks={tbs}")
    return res


# ----------------------------------------------------------------- cross-binary cells (cand vs v100)

def _install_snap(b, make):
    w = make()
    with w:
        r = w.run(b, "install")
        snap = snapshot(w.proj, SKIP + ("apm.lock.yaml", ".apm-local"))
        lk = (w.proj / "apm.lock.yaml").read_text() if (w.proj / "apm.lock.yaml").exists() else ""
        files = {k: (w.proj / k).read_bytes() for k, v in snap.items() if v.startswith("F:")}
        return r.rc, snap, re.sub(r"apm_version: .*", "apm_version: X", lk), files


def l2(cand):
    out = []
    ok = True
    for name, make in (("L1-world", link_world), ("7220-world", lambda: link_world([("ctrl", "../context/arch.context.md", None)], MISS))):
        rv, sv, lv, fv = _install_snap(bin_for("v100"), make)
        rc, sc, lc, fc = _install_snap(bin_for(cand), make)
        d = [k.split(":")[0] for k in diff(sv, sc)]
        lock_eq = lv == lc
        if name == "L1-world":
            ok = ok and rv == rc == 0 and not d and lock_eq
        else:
            allowed = all("shared-" in k for k in d)
            ok = ok and rv == rc == 0 and allowed
        out.append(f"{name}: differing deployed files={d[:4]} lock-equal(apm_version masked)={lock_eq}")
    return ok, "-", "; ".join(out)


def f1c(cand):
    rv, ov = f1c_out(bin_for("v100"))
    rc, oc = f1c_out(bin_for(cand))
    eq = rv == rc and ov == oc
    known = "modified: .claude/settings.json" in oc or ".claude/settings.json" in oc
    return eq, f"{rv}/{rc}", f"audit --ci output byte-equal to v1.0.0 (paths/timings masked)={eq}; known settings.json finding present={known} (#7233)"


def a2c(b):
    with World("a2c") as w:
        _mcp_world(w, "targets: [claude]")
        w.run(b, "install")
        subprocess.run(["chattr", "+i", str(w.proj / ".mcp.json")], check=True)
        u = w.run(b, "uninstall", "./pkgmcp")
        subprocess.run(["chattr", "-i", str(w.proj / ".mcp.json")], check=True)
        x = xlines(u.out)
        complete = "complete" in u.out.lower() and "incomplete" not in u.out.lower()
        lock_kept = b"pkgmcp" in (w.proj / "apm.lock.yaml").read_bytes()
        hs = follow(w, b, x[0] if x else "")
        conv = hints_ok(hs) and not _mcp_has_server(w)
        ok = u.rc == 1 and len(x) == 1 and not complete and lock_kept and conv
        return ok, u.rc, f"(targets [claude]) [x]={len(x)} complete-line={complete} lock-kept={lock_kept} printed={[h for h, _ in hs]} followed-verbatim-reconciles={conv} x='{short(x[0], 90) if x else short(u.out[-120:], 120)}'"


CELLS.update({"A2c": a2c, "D9-7223": d9_7223, "D9-7223w": d9_7223w, "D9-7235": d9_7235})
CROSS = {"L2": l2, "F1c": f1c}


LOOPS = [
    ("lp", "../context/loop1", None),
    ("lpf", "../context/loop1#frag", None),
    ("lpc", "../context/loopc1.context.md", None),
    ("lpcf", "../context/loopc1.context.md#frag", None),
]


def _loop_run(b, in_dep, loops=LOOPS):
    with link_world(LINKS[:1] + loops, LINKS[:1] + (loops if in_dep else [])) as w:
        bases = [w.proj] + ([w.proj / "packages/shared"] if in_dep else [])
        for base in bases:
            ctx = base / ".apm/context"
            os.symlink("loop2", ctx / "loop1")
            os.symlink("loop1", ctx / "loop2")
            os.symlink("loopc2.context.md", ctx / "loopc1.context.md")
            os.symlink("loopc1.context.md", ctx / "loopc2.context.md")
        i = w.run(b, "install")
        c = w.run(b, "compile")
        ag = (w.proj / "AGENTS.md").read_text() if (w.proj / "AGENTS.md").exists() else ""
        s = w.run(b, "compile", "--single-agents")
        tb = has_tb(i.out + c.out + s.out)
        dep = w.proj / ".github/instructions/proj-rules.instructions.md"
        dep_t = dep.read_text() if dep.exists() else ""
        asw = {k: t for k, t, _ in loops}
        kept_i = all(links_in(dep_t, "proj", k) == [t] for k, t in asw.items())
        got_c = [(links_in(ag, "proj", k) or [None])[0] for k in asw]
        kept_c = all(v is not None and "loop" in v and "arch" not in v and "other" not in v for v in got_c)
        warn = [x for x in warn_lines(c.out) if "loop" in x]
        errs = short(" ".join(ln.strip() for ln in (i.out + c.out + s.out).splitlines() if "[x]" in ln or "+- " in ln), 220)
        ok = not tb and i.rc == 0 and c.rc == 0 and s.rc == 0 and kept_i and kept_c
        return ok, f"{i.rc}/{c.rc}/{s.rc}", tb, kept_i, got_c, warn, errs


def d9_7249_loopc(b):
    ok, rc, tb, kept_i, got_c, warn, errs = _loop_run(b, False, LOOPS[2:])
    warned = any("loopc1.context.md" in x and "not found" in x for x in warn)
    ok = ok and warned
    return ok, rc, f"link to looped *.context.md (+#frag): tb={tb} install-links-as-written={kept_i} compile-links={got_c} compile-warns-missing={warned} errs='{errs[:200]}'"


def d9_7249_loop(b):
    ok, rc, tb, kept_i, got_c, warn, errs = _loop_run(b, False, LOOPS[:2])
    _, rc2, tb2, _, _, _, errs2 = _loop_run(b, True, LOOPS[:2])
    return ok, rc, (
        f"project loops: tb={tb} install-links-as-written={kept_i} compile-links={got_c} "
        f"loop-warnings={len(warn)} e.g. '{short(warn[0], 100) if warn else ''}' errs='{errs}' "
        f"|| info dep-also-has-loops: rc={rc2} tb={tb2} errs='{errs2[:160]}'"
    )


CELLS["7249-loop"] = d9_7249_loop
CELLS["7249-loopc"] = d9_7249_loopc


def d9_7223g(b):
    """User scope: interrupted `apm install -g` leaves no staging stray beside ~/.apm/apm.yml; Ctrl-C ends Aborted!."""
    w = World("g")
    with w:
        uh = w.root / "home/.apm"
        pg = w.root / "pkgg"
        w.write("apm.yml", "name: pg\nversion: 1.0.0\n", pg)
        for i in range(6):
            instr(w, pg, f"g{i}")
            w.write(f".apm/skills/gs{i}/SKILL.md", f"---\nname: gs{i}\ndescription: s\n---\nskill\n", pg)
        r0 = w.run(b, "install", "-g", str(pg), cwd=w.root / "home")
        if r0.rc != 0 or not (uh / "apm.yml").exists():
            return False, r0.rc, f"setup failed: {short(r0.out[-200:], 200)}"
        # controls beside the user manifest
        w.write("user-target.txt", "keep me\n", uh)
        w.write("apm-atomic-notes.txt", "user notes\n", uh)
        os.symlink("user-target.txt", uh / "apm-atomic-x")
        os.symlink("user-target.txt", uh / "apm-atomic-lnk12345")
        (uh / "apm-atomic-y").mkdir()
        (uh / "apm-atomic-dir12345").mkdir()
        _stray(w, "apm-atomic-r4prfgdz", uh)
        time.sleep(11)
        ref = snapshot(w.root / "home", ("apm-atomic-r4prfgdz",) + tuple(SKIP) + (".apm/deployment-receipts", ".apm/previous", ".cache"))
        bad, transient, done, post = [], [], 0, 0
        pts = [round(0.02 + 0.01 * i, 3) for i in range(30)] + [round(0.35 + 0.05 * i, 3) for i in range(24)]
        for at in pts:
            r = w.run(b, "install", "-g", sigint_at=at, cwd=w.root / "home")
            if not (uh / "apm.yml").exists() or not (uh / "user-target.txt").exists():
                bad.append((at, r.rc, "USER-HOME-LOST"))
                break
            s = [x for x in _staging_files(uh) if x != "apm-atomic-r4prfgdz"]
            if s:
                transient.append((at, s))
            tb = has_tb(r.out) or "PYI-" in r.out
            last = ([ln for ln in r.out.splitlines() if ln.strip()] or [""])[-1].strip()
            if r.rc == 0 and not tb:
                done += 1
            elif r.rc == -2 and not tb and ("Installed" in r.out or "No changes" in r.out):
                post += 1
            elif tb or r.rc != 1 or last != "Aborted!":
                bad.append((at, r.rc, "TB" if tb else last[:50]))
        fin = w.run(b, "install", "-g", cwd=w.root / "home")
        left = _staging_files(uh)
        ctrl = (
            (uh / "apm-atomic-notes.txt").is_file()
            and os.path.islink(uh / "apm-atomic-x")
            and os.path.islink(uh / "apm-atomic-lnk12345")
            and (uh / "apm-atomic-y").is_dir()
            and (uh / "apm-atomic-dir12345").is_dir()
        )
        gdiff = [d for d in diff(ref, snapshot(w.root / "home", ("apm-atomic-r4prfgdz",) + tuple(SKIP) + (".apm/deployment-receipts", ".apm/previous", ".cache"))) if not d.startswith(".apm-local/installation")]
        conv = not gdiff
    ok = not bad and not left and ctrl and fin.rc == 0 and not transient
    return ok, fin.rc, (
        f"-g: {len(pts)} SIGINT points 0.02-1.5s; completed={done} post-commit-exit={post} bad={len(bad)} e.g. {bad[:3]}; "
        f"planted stray (>10s) beside ~/.apm/apm.yml left after rerun={'apm-atomic-r4prfgdz' in left}; staging after rerun={left}; "
        f"natural strays={transient[:3]}; controls survive={ctrl}; converges={conv} {gdiff[:4]}"
    )


CELLS["D9-7223g"] = d9_7223g


# ----------------------------------------------------------------- #7230 / #7234 (control = main)

CTRL_MAIN = os.environ.get("VER_CTRL_MAIN", "bb21d378")[:8]  # final.sh <sha> [main-sha] sets it
SETTING = "compilation: {strategy: single-file}"


def _w30(policy="allow"):
    w = World("7230")
    w.write("apm.yml", "name: proj\nversion: 1.0.0\ntargets: [codex]\ndependencies:\n  apm:\n    - ./pk\n")
    w.write(".apm/instructions/root.instructions.md", "---\ndescription: root\napplyTo: '**'\n---\nRoot rule.\n")
    w.write(".apm/instructions/api.instructions.md", "---\ndescription: api\napplyTo: 'src/api/**'\n---\nApi rule.\n")
    w.write("src/api/app.py", "x=1\n")
    w.write("src/web/app.py", "y=1\n")
    w.write("pk/apm.yml", "name: pk\nversion: 1.0.0\n")
    instr(w, w.proj / "pk", "pk")
    pol = w.root / "policy.yml"
    body = "name: t\nversion: '1'\nenforcement: block\n"
    if policy == "distributed":
        body += "compilation:\n  strategy:\n    enforce: distributed\n"
    pol.write_text(body)
    if policy != "none":
        w.env["APM_POLICY_SOURCE"] = str(pol)
    return w


def _amd(out):
    return [ln.strip() for ln in out.splitlines() if "agents-md-current" in ln and "|" in ln][:1]


def _details(out):
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if "agents-md-current details" in ln:
            return [x.strip() for x in lines[i + 1:i + 6] if x.strip().startswith("- ")]
    return []


def _set_single(w):
    w.write("apm.yml", (w.proj / "apm.yml").read_text() + "compilation:\n  strategy: single-file\n")


def c7230_base(b, policy="allow"):
    with _w30(policy) as w:
        w.run(b, "install")
        w.run(b, "compile", "--single-agents")
        a = w.run(b, "audit", "--ci")
        row = _amd(a.out)
        offered = any(SETTING in r for r in row)
        _set_single(w)
        a2 = w.run(b, "audit", "--ci")
        return a.rc, offered, a2.rc, row


def c7230_nested(b):
    with _w30() as w:
        w.run(b, "install")
        w.run(b, "compile")
        has_nested = (w.proj / "src/api/AGENTS.md").exists()
        w.write(".apm/instructions/api.instructions.md", "---\ndescription: api\napplyTo: 'src/api/**'\n---\nApi rule v2.\n")
        w.run(b, "compile", "--single-agents")
        a = w.run(b, "audit", "--ci")
        return a.rc, any(SETTING in r for r in _amd(a.out)), _details(a.out), has_nested


def c7230_dist(b):
    with _w30("distributed") as w:
        w.run(b, "install")
        w.run(b, "compile", "--single-agents")
        a = w.run(b, "audit", "--ci")
        offered = SETTING in a.out or "single-file" in " ".join(_amd(a.out))
        m = re.search(r"Run '(apm compile[^']*)'", a.out)
        if not m:
            return a.rc, offered, "NO-PRINTED-COMMAND", None, _amd(a.out)
        cmd = hint_argv(m.group(1))
        w.run(b, *cmd)
        a2 = w.run(b, "audit", "--ci")
        return a.rc, offered, " ".join(cmd), a2.rc, _amd(a.out)


def c7230_check(b):
    with _w30() as w:
        w.run(b, "install")
        w.run(b, "compile", "--single-agents")
        r = w.run(b, "compile", "--check")
        hs = follow(w, b, r.out, skip=())
        after = w.run(b, "compile", "--check")
        return r.rc, _norm(r.out, w), ([h for h, _ in hs], hints_ok(hs) and after.rc == 0)


def cross_7230(cand):
    C, M = bin_for(cand), bin_for(CTRL_MAIN)
    res = {}
    rc, off, rc2, row = c7230_base(C)
    mrc, moff, _, mrow = c7230_base(M)
    res["7230-base"] = (rc == 1 and off and rc2 == 0, f"audit rc={rc} offers-setting={off} after-setting audit rc={rc2} | main: rc={mrc} row='{short(mrow[0] if mrow else '', 90)}'")
    rc, off, det, nested = c7230_nested(C)
    mrc, moff, mdet, _ = c7230_nested(M)
    ok = rc == 1 and off and "- src/api/AGENTS.md is out of date" in det
    res["7230-stale-nested"] = (ok, f"nested-existed={nested} rc={rc} offers-setting={off} details={det} | main: rc={mrc} offers={moff} details={mdet}")
    rc, off, rc2, row = c7230_base(C, "none")
    res["7230-nopolicy"] = (rc == 1 and off and rc2 == 0, f"no APM_POLICY_SOURCE: audit rc={rc} offers-setting={off} after-setting rc={rc2}")
    rc, off, cmd, rc2, row = c7230_dist(C)
    mrc, moff, mcmd, mrc2, _ = c7230_dist(M)
    ok = rc == 1 and not off and rc2 == 0 and cmd != "NO-PRINTED-COMMAND" and (rc, cmd, rc2) == (mrc, mcmd, mrc2)
    res["7230-distributed"] = (ok, f"rc={rc} single-file-suggested={off} printed='apm {cmd}' then audit rc={rc2} | main: rc={mrc} 'apm {mcmd}' then rc={mrc2}")
    crc, cout, (chs, cfix) = c7230_check(C)
    mrc, mout, _ = c7230_check(M)
    eq = crc == mrc and cout == mout
    res["7230-check"] = (eq and (crc == 0 or cfix), f"compile --check rc={crc} main rc={mrc} output-equal={eq} printed={chs} followed-verbatim-then-check-rc0={cfix}" + ("" if eq else f" cand='{short(cout[-150:], 150)}' main='{short(mout[-150:], 150)}'"))
    return res


def c7234_home(b):
    w = World("7234")
    with w:
        pg = w.root / "pkgg"
        w.write("apm.yml", "name: pg\nversion: 1.0.0\n", pg)
        instr(w, pg, "pg")
        home = w.root / "home"
        i = w.run(b, "install", "-g", str(pg), cwd=home)
        a = w.run(b, "audit", "--ci", cwd=home)
        a2 = w.run(b, "audit", cwd=home)
        return i.rc, a.rc, _norm(a.out, w), a2.rc, _norm(a2.out, w)


def c7234_nonhome(b):
    w = World("7234n")
    with w:
        w.write(".apm/instructions/x.instructions.md", "---\napplyTo: '**'\n---\nx\n")
        a = w.run(b, "audit", "--ci")
        a2 = w.run(b, "audit")
        hs = follow(w, b, a.out)  # "Run 'apm init --yes' to create apm.yml."
        made = hints_ok(hs) and (w.proj / "apm.yml").is_file()
        return a.rc, _norm(a.out, w), a2.rc, _norm(a2.out, w), ([h for h, _ in hs], made)


def cross_7234(cand):
    C, M = bin_for(cand), bin_for(CTRL_MAIN)
    res = {}
    ci, crc, cout, crc2, cout2 = c7234_home(C)
    mi, mrc, mout, mrc2, mout2 = c7234_home(M)
    hint = "apm init" in cout or "apm init" in cout2
    mhint = "apm init" in mout or "apm init" in mout2
    res["7234-home"] = (ci == 0 and not hint and crc == mrc and crc2 == mrc2, f"install -g rc={ci}; audit --ci rc={crc} (main {mrc}), audit rc={crc2} (main {mrc2}); 'apm init' hint cand={hint} main={mhint}; cand msg='{short(' '.join(xlines(cout)) or cout[-160:], 160)}'")
    a, ao, b2, bo, (nhs, made) = c7234_nonhome(C)
    ma, mao, mb, mbo, _ = c7234_nonhome(M)
    eq = (a, ao, b2, bo) == (ma, mao, mb, mbo)
    res["7234-nonhome"] = (eq and made, f"audit --ci rc={a} (main {ma}), audit rc={b2} (main {mb}), outputs byte-equal to main={eq}; printed={nhs} followed-verbatim-creates-apm.yml={made}; 'apm init' in cand={'apm init' in ao + bo}")
    return res


CROSS_MAIN = {"7230": cross_7230, "7234": cross_7234}


def _prune_cell(b, alias):
    with World("prune") as w:
        p2ref = "./vendor/p2-link" if alias else "./vendor/p2"
        w.write("apm.yml", f"name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - ./vendor/p1\n    - {p2ref}\n")
        for n in ("p1", "p2"):
            w.write(f"vendor/{n}/apm.yml", f"name: {n}\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../c\n")
            instr(w, w.proj / f"vendor/{n}", n)
        w.write("vendor/c/apm.yml", "name: c\nversion: 1.0.0\n")
        instr(w, w.proj / "vendor/c", "c")
        if alias:
            os.symlink("p2", w.proj / "vendor/p2-link")
        i = w.run(b, "install")
        keys = [d.get("repo_url") for d in lock_deps(w.proj)]
        c0 = next((d for d in lock_deps(w.proj) if d.get("name") == "c"), {})
        cfiles = {f: (w.proj / f).read_bytes() for f in c0.get("deployed_files") or [] if (w.proj / f).is_file()}
        w.write("apm.yml", f"name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - {p2ref}\n")
        pr = w.run(b, "prune")
        c1 = next((d for d in lock_deps(w.proj) if d.get("name") == "c"), {})
        dp, rb = c1.get("declaring_parent"), c1.get("resolved_by")
        kept = bool(c1) and all((w.proj / f).is_file() and (w.proj / f).read_bytes() == v for f, v in cfiles.items())
        consistent = rb is not None and dp is not None and rb.split("/")[-1] == dp.rstrip("/").split("/")[-1]
        s1 = snapshot(w.proj, SKIP)
        pr2 = w.run(b, "prune")
        d2 = diff(s1, snapshot(w.proj, SKIP))
        probs = invariants(w, b, None)
        a = w.run(b, "audit", "--ci")
        ok = i.rc == 0 and pr.rc == 0 and kept and consistent and not d2 and not probs and a.rc == 0
        return ok, f"{pr.rc}/{pr2.rc}", (
            f"lock keys={keys}; after prune c: declaring_parent={dp} resolved_by={rb} consistent={consistent} "
            f"c-files-unchanged={kept}; 2nd prune diff={d2[:3]}; frozen/audit={probs or 'ok'} audit rc={a.rc}"
        )


CELLS["P-alias"] = lambda b: _prune_cell(b, True)
CELLS["P-plain"] = lambda b: _prune_cell(b, False)


# ----------------------------------------------------------------- #7263 prune (#7250 layout)

def _p50_world(tag="p50"):
    w = World(tag)
    w.write("apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - ./vendor/a\n    - ./vendor/b\n")
    w.write("vendor/a/apm.yml", "name: a\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../c\n")
    instr(w, w.proj / "vendor/a", "a")
    w.write("vendor/b/apm.yml", "name: b\nversion: 1.0.0\ndependencies:\n  apm:\n    - ../c-alias\n")
    instr(w, w.proj / "vendor/b", "b")
    w.write("vendor/c/apm.yml", "name: c\nversion: 1.0.0\n")
    instr(w, w.proj / "vendor/c", "c")
    os.symlink("c", w.proj / "vendor/c-alias")
    return w


def _p50_ready(w, b):
    r = w.run(b, "install")
    assert r.rc == 0, r.out
    w.write("apm.yml", "name: proj\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - ./vendor/b\n")


def _p50_ref(b):
    with _p50_world("p50ref") as w:
        _p50_ready(w, b)
        r = w.run(b, "prune")
        return r.rc, snapshot(w.proj, SKIP)


def _seam_prune(w, b, delay_ms):
    tgt = None
    p = subprocess.Popen([b, "prune"], cwd=w.proj, env=w.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True, user="vscode", group="vscode", extra_groups=[])
    hit = False
    t0 = time.time()
    while p.poll() is None and time.time() - t0 < 30:
        if glob.glob(str(w.proj / "apm_modules/_local/*/c-alias")):
            hit = True
            if delay_ms:
                time.sleep(delay_ms / 1000)
            try:
                os.killpg(p.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            break
        time.sleep(0.0003)
    out = p.communicate()[0].decode()
    return hit, p.returncode, out


def p_int(b):
    ref_rc, ref = _p50_ref(b)
    bad, hits, n, stuck = [], 0, 0, []
    plan = [("seam", d) for d in (0, 0, 0, 0, 1, 2, 5, 10, 20)] + [("time", round(0.25 + 0.07 * i, 2)) for i in range(12)]
    for kind, v in plan:
        with _p50_world() as w:
            _p50_ready(w, b)
            if kind == "seam":
                hit, rc, out = _seam_prune(w, b, v)
                hits += hit
            else:
                r = w.run(b, "prune", sigint_at=v)
                rc, out = r.rc, r.out
            n += 1
            r2 = w.run(b, "prune")
            d = diff(ref, snapshot(w.proj, SKIP))
            if r2.rc != 0 or d:
                stuck.append((kind, v, rc, r2.rc, d[:2], short(xlines(r2.out)[0] if xlines(r2.out) else "", 90)))
                continue
            p = invariants(w, b, None)
            a = w.run(b, "audit", "--ci")
            if p or a.rc != 0 or has_tb(out + r2.out):
                bad.append((kind, v, p, a.rc))
    ok = ref_rc == 0 and not stuck and not bad
    return ok, "-", (
        f"{n} interrupted prunes (9 pinned to the c-alias copy move, seam-hit={hits}; 12 timed 0.25-1.02s): "
        f"rerun rc!=0 or != uninterrupted prune={len(stuck)} e.g. {stuck[:2]}; frozen/audit/traceback problems={bad[:2]}"
    )


def p_lockfail(b):
    with _p50_world("plf") as w:
        _p50_ready(w, b)
        dep0 = snapshot(w.proj, SKIP + ("apm_modules", "apm.lock.yaml", "apm.yml"))
        lk = w.proj / "apm.lock.yaml"
        lk0 = lk.read_bytes()
        subprocess.run(["chattr", "+i", str(lk)], check=True)
        r = w.run(b, "prune")
        subprocess.run(["chattr", "-i", str(lk)], check=True)
        dep1 = snapshot(w.proj, SKIP + ("apm_modules", "apm.lock.yaml", "apm.yml"))
        lost = diff(dep0, dep1)
        lock_same = lk.read_bytes() == lk0
        hs = follow(w, b, r.out)  # "Run 'apm prune' to finish the filesystem cleanup, then run 'apm audit'."
        printed = [h for h, _ in hs]
        r2 = next((res for h, res in hs if h == "apm prune"), None)
        ref_rc, ref = _p50_ref(b)
        conv = r2 is not None and hints_ok(hs) and not diff(ref, snapshot(w.proj, SKIP))
        p = invariants(w, b, None)
        x = xlines(r.out)
        ok = r.rc == 1 and not lost and lock_same and conv and not p and not has_tb(r.out)
        return ok, f"{r.rc}/{r2.rc if r2 else '-'}", (
            f"immutable lock: prune rc={r.rc} lock-identical={lock_same} deployed-file diff={lost[:3]} x='{short(x[0] if x else r.out[-120:], 110)}'; "
            f"after chattr -i printed={printed} rcs={[res.rc for _, res in hs]} followed-verbatim == uninterrupted prune={conv}; frozen/audit={p or 'ok'}"
        )


def p_repeat(b):
    with _p50_world("prep") as w:
        _p50_ready(w, b)
        w.run(b, "prune")
        s = snapshot(w.proj, SKIP)
        d = []
        for _ in range(3):
            r = w.run(b, "prune")
            d += diff(s, snapshot(w.proj, SKIP))
        p = invariants(w, b, None)
        return not d and not p, r.rc, f"3 repeated prunes after the alias re-key: diff={d[:3]}; frozen/audit={p or 'ok'}"


CELLS.update({"P-int": p_int, "P-lockfail": p_lockfail, "P-repeat": p_repeat})


def _gf_variant(b, variant):
    w = World("gf")
    with w:
        if variant == "home-symlink":
            os.rename(w.root / "home", w.root / "realhome")
            os.symlink("realhome", w.root / "home")
        if variant == "apmhome-symlink":
            os.symlink("home/.apm", w.root / "apmlink")
            w.env["APM_HOME"] = str(w.root / "apmlink")
        if variant == "apmhome-parent-symlink":
            os.symlink("home", w.root / "homelink")
            w.env["APM_HOME"] = str(w.root / "homelink/.apm")
        if variant == "apmhome-relative":
            w.env["APM_HOME"] = "rel/apmhome"
        home = Path(w.env["HOME"])
        uh = Path(w.env["APM_HOME"]) if os.path.isabs(w.env["APM_HOME"]) else home / w.env["APM_HOME"]
        pg = w.root / "pkgg"
        w.write("apm.yml", "name: pg\nversion: 1.0.0\n", pg)
        instr(w, pg, "pg")
        r0 = w.run(b, "install", "-g", str(pg), cwd=home)
        if r0.rc != 0 or not (uh / "apm.yml").exists():
            return False, f"[{variant}] setup rc={r0.rc} apm.yml-at-{uh.relative_to(w.root)}={(uh / 'apm.yml').exists()} '{short(' '.join(xlines(r0.out)) or r0.out[-160:], 160)}'"
        base = w.run(b, "install", "-g", cwd=home)
        _stray(w, "apm-atomic-aged0001", uh)
        w.write("apm-atomic-u644abcd", "lookalike 0644\n", uh)
        os.symlink("apm.yml", uh / "apm-atomic-lnk12345")
        (uh / "apm-atomic-dir12345").mkdir()
        time.sleep(11)
        _stray(w, "apm-atomic-fresh001", uh)
        r1 = w.run(b, "install", "-g", cwd=home)
        aged_gone = not (uh / "apm-atomic-aged0001").exists()
        fresh_kept = (uh / "apm-atomic-fresh001").is_file()
        look_kept = (uh / "apm-atomic-u644abcd").is_file()
        others = os.path.islink(uh / "apm-atomic-lnk12345") and (uh / "apm-atomic-dir12345").is_dir()
        recs0 = sorted(p.name for p in (uh / "verdicts").glob("*")) if (uh / "verdicts").exists() else []
        r2 = w.run(b, "install", "-g", cwd=home)
        recs1 = sorted(p.name for p in (uh / "verdicts").glob("*")) if (uh / "verdicts").exists() else []
        norm = lambda o: re.sub(r"in \d+\.\ds", "in Xs", o)
        # The repass record is not armed in this sandbox on main or the PR (no file is ever written); info only.
        replay_ok = r2.rc == 0 and norm(r2.out) == norm(base.out)
        ok = r1.rc == 0 and aged_gone and fresh_kept and look_kept and others and replay_ok and not has_tb(r1.out + r2.out)
        return ok, (
            f"[{variant}] rc={r1.rc} aged-0600-cleared={aged_gone} fresh-kept={fresh_kept} 0644-kept={look_kept} "
            f"link/dir-kept={others} repass: rc={r2.rc} same-output={norm(r2.out) == norm(base.out)} "
            f"records={[n[:14] for n in recs1][:3]} {r2.secs:.2f}s"
        )


def d9_7223gf(b):
    rows = [_gf_variant(b, v) for v in ("plain", "home-symlink", "apmhome-parent-symlink", "apmhome-relative")]
    return all(r[0] for r in rows), "-", " | ".join(r[1] for r in rows)


CELLS["D9-7223gf"] = d9_7223gf


def d9_7235d(b):
    """Dense window 0.100-0.170s at 0.4 ms (176 points): 0 'Exception ignored' lines and 0 swallows."""
    sw = []
    with link_world() as w:
        for i in range(176):
            at = round(0.10 + 0.0004 * i, 4)
            for p in ("apm_modules", ".claude", ".github"):
                w.rm_in(w.proj / p)
            w.rm_in(w.proj / "apm.lock.yaml")
            r = w.run(b, "install", sigint_at=at)
            if "Exception ignored" in r.out or has_tb(r.out) or "PYI-" in r.out or (r.rc == 0 and r.signalled):
                where = re.findall(r"Exception ignored in: <function ([^ >]+)", r.out)
                sw.append((at, r.rc, where[:1] or (["completed-after-SIGINT"] if r.rc == 0 and r.signalled else [])))
    swallows = [s for s in sw if s[1] == 0]
    return not sw, "-", f"176 points 0.100-0.170s: exception-ignored/traceback={len(sw)} swallows(rc 0)={len(swallows)} points={sw}"


CELLS["D9-7235d"] = d9_7235d


def d9_7223p(b):
    """Project-scope install cleanup never touches APM home: an aged 0600 stray in ~/.apm survives an
    interrupted project install and its converging rerun (only `install -g` may clear APM home)."""
    w, bundle = _bundle_world(b)
    with w:
        uh = w.root / "home/.apm"
        uh.mkdir(parents=True, exist_ok=True)
        _stray(w, "apm-atomic-home0001", uh)
        _stray(w, "apm-atomic-proj0001")
        time.sleep(11)
        r1 = w.run(b, "install", bundle, sigint_at=0.5)
        r2 = w.run(b, "install", bundle)
        home_kept = (uh / "apm-atomic-home0001").is_file()
        proj_gone = not (w.proj / "apm-atomic-proj0001").exists()
        ok = r2.rc == 0 and home_kept and proj_gone
        return ok, f"{r1.rc}/{r2.rc}", f"project stray cleared={proj_gone}; APM-home stray untouched by project install={home_kept}"


CELLS["D9-7223p"] = d9_7223p


# ----------------------------------------------------------------- symlinked APM_HOME (QL: IN for 1.0.1)

def _ah_world(variant):
    w = World("ah")
    home = w.root / "home"
    pg = w.root / "pkgg"
    w.write("apm.yml", "name: pg\nversion: 1.0.0\n", pg)
    w.write(".apm/instructions/pg.instructions.md", "---\ndescription: pg\napplyTo: '**'\n---\npg rules.\n", pg)
    link = None
    if variant == "A":
        os.symlink("home/.apm", w.root / "apmlink"); link = w.root / "apmlink"
    elif variant in ("B", "C", "D", "E", "F"):
        w.rm_in(home / ".apm"); (home / "dotfiles/apm").mkdir(parents=True)
        if variant == "C":
            os.symlink(str(home / "dotfiles/apm"), home / ".apm"); link = home / ".apm"
        elif variant == "D":
            (home / ".apm").mkdir(); os.symlink("dotfiles/apm", home / "apmlink"); link = home / "apmlink"
        else:
            os.symlink("dotfiles/apm", home / ".apm"); link = home / ".apm"
    elif variant == "home-symlink":
        os.rename(home, w.root / "realhome"); os.symlink("realhome", home)
    elif variant == "parent-symlink":
        os.symlink("home", w.root / "homelink"); w.env["APM_HOME"] = str(w.root / "homelink/.apm")
    if link is not None:
        w.env["APM_HOME"] = str(link)
    if variant == "E":
        w.env.pop("APM_HOME")
    if variant == "F":
        w.write("apm.yml", "name: p\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n    - ./pk\n")
        w.write("pk/apm.yml", "name: pk\nversion: 1.0.0\n")
        w.write("pk/.apm/instructions/k.instructions.md", "---\ndescription: k\napplyTo: '**'\n---\nk\n")
    subprocess.run(["chown", "-hR", "vscode:vscode", str(w.root)])
    return w, link, pg


def _ah_one(b, variant):
    w, link, pg = _ah_world(variant)
    with w:
        home = w.root / "home"
        args, cwd = (("install",), w.proj) if variant == "F" else (("install", "-g", str(pg)), home)
        r = w.run(b, *args, cwd=cwd)
        apm_home = Path(os.path.realpath(link if link is not None else (w.env.get("APM_HOME") or home / ".apm")))
        still_link = link is None or os.path.islink(link)
        if variant == "F":
            landed = (w.proj / ".claude/rules/k.md").is_file() and (w.proj / "apm.lock.yaml").is_file()
        else:
            landed = (apm_home / "apm.yml").is_file() and (apm_home / "apm.lock.yaml").is_file()
        root = w.proj if variant == "F" else apm_home
        internal = SKIP + ("verdicts", "deployment-receipts", "previous")  # APM-home bookkeeping, not deployed state
        s = snapshot(root, internal)
        r2 = w.run(b, *args, cwd=cwd)
        d = diff(s, snapshot(root, internal))
        # 2nd -> 3rd install: NO byte diff, bookkeeping included (verdicts/, deployment-receipts/, previous/).
        full = SKIP if variant == "F" else SKIP
        s2 = snapshot(root, full)
        s2h = snapshot(apm_home, SKIP) if apm_home != root and apm_home.is_dir() else {}
        r3 = w.run(b, *args, cwd=cwd)
        d3 = diff(s2, snapshot(root, full)) + (diff(s2h, snapshot(apm_home, SKIP)) if s2h else [])
        if variant == "F":  # the project install also keeps APM-home bookkeeping
            pass
        ok = r.rc == 0 and r2.rc == 0 and r3.rc == 0 and landed and still_link and not d and not d3
        msg = short(" ".join(xlines(r.out)) or (r.out.strip().splitlines() or [""])[-1], 110).replace(str(w.root), "<W>")
        return ok, f"{variant}: rc={r.rc} landed-in-target={landed} link-kept={still_link} repeat rc={r2.rc} diff={d[:2]} 3rd rc={r3.rc} 2nd->3rd diff incl. bookkeeping={d3[:3]}" + ("" if r.rc == 0 else f" '{msg}'")


def d9_apmhome(b):
    rows = [_ah_one(b, v) for v in ("A", "B", "C", "D", "E", "F", "home-symlink", "parent-symlink")]
    return all(r[0] for r in rows), "-", " | ".join(r[1] for r in rows)


CELLS["D9-APMHOME"] = d9_apmhome
_conf("apmhome_guard")


# ----------------------------------------------------------------- #7283 / #7262: nothing APM made is left behind

MARK = ".apm-install-unfinished"


_PACKED_AT = re.compile(rb"(?m)^(\s*packed_at:\s*).*$")


def mask_packed_ok(rel: str) -> bool:
    """The ONE exempt line (QL 21:29): packed_at inside a DEPLOYED BUNDLE's own apm.lock.yaml
    (.agents/plugins/<name>/, apm_modules/_local/<bundle>/, ...), never the consumer's root apm.lock.yaml."""
    return rel != "apm.lock.yaml" and rel.endswith("/apm.lock.yaml")


def nsnap(root, wroot, skip=(), mask_packed=False):
    """Snapshot with the world path normalised out of file bytes (cross-world comparable).
    mask_packed: blank exactly the packed_at line of deployed bundle locks (mask_packed_ok); nothing else."""
    out = {}
    root = Path(root)
    for k, v in snapshot(root, SKIP + tuple(skip)).items():
        if v.startswith("F:"):
            b = (root / k).read_bytes().replace(str(wroot).encode(), b"<W>")
            b = re.sub(rb"apm-u-[0-9a-f]{8}", b"apm-u-X", b)
            if mask_packed and mask_packed_ok(k):
                b = _PACKED_AT.sub(rb"\1<packed_at>", b)
            out[k] = "F:" + hashlib.sha256(b).hexdigest()[:16]
        else:
            out[k] = v.replace(str(wroot), "<W>")
    return out


def seam_run(w, b, args, pred, delay_ms, cwd=None, limit=30):
    w.own()
    p = subprocess.Popen([b, *args], cwd=str(cwd or w.proj), env=w.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True, user="vscode", group="vscode", extra_groups=[])
    hit, t0 = False, time.time()
    while p.poll() is None and time.time() - t0 < limit:
        if pred():
            hit = True
            if delay_ms:
                time.sleep(delay_ms / 1000)
            try:
                os.killpg(p.pid, signal.SIGINT)
            except ProcessLookupError:
                pass
            break
        time.sleep(0.0003)
    out = p.communicate()[0].decode("utf-8", "replace")
    return hit, p.returncode, out


_PACK_CACHE = {}


def _pack_cache_dir():
    """One owner-marked dir per process (safe_rm), removed at exit: the producer bundle is packed ONCE per
    (binary, name, variant) and copied into every world, because the default pack path stamps packed_at with the
    current time (bundle/packer.py) and, since #7186, that lock is deployed and covered by the consumer lock's
    content_hash -- two separate packs of identical content would never compare equal."""
    if "dir" not in _PACK_CACHE:
        import atexit, safe_rm
        d = safe_rm.new(safe_rm.OWNER_ID, True, prefix="ver-pack-")
        os.chmod(d, 0o755)
        _PACK_CACHE["dir"] = d
        atexit.register(lambda: safe_rm.rm(safe_rm.OWNER_ID, d))
    return Path(_PACK_CACHE["dir"])


SHARED_PACK = [False]  # True only inside the *-samepack cells


def _producer(w, name="producer", variant=1):
    key = (BUILD_BIN[0], name, variant)
    dest = w.root / f"dist{variant}"
    if not SHARED_PACK[0] or key not in _PACK_CACHE:
        prod = w.root / name
        w.write("apm.yml", f"name: {name}\nversion: {variant}.0.0\nlicense: MIT\ntargets: [claude, copilot]\ndependencies:\n  apm: []\n", prod)
        n = 6 if variant == 1 else 5
        for i in range(n):
            body = f"rule {i}" + (" v2" if variant == 2 and i == 0 else "")
            w.write(f".apm/instructions/i{i}.instructions.md", f"---\ndescription: i{i}\napplyTo: '**'\n---\n{body}\n", prod)
            w.write(f".apm/skills/s{i}/SKILL.md", f"---\nname: s{i}\ndescription: s{i}\n---\nskill {i}\n", prod)
        if variant == 2:
            w.write(".apm/skills/snew/SKILL.md", "---\nname: snew\ndescription: n\n---\nnew\n", prod)
        w.run(BUILD_BIN[0], "install", cwd=prod)
        w.run(BUILD_BIN[0], "pack", "-o", str(dest), cwd=prod)
        if SHARED_PACK[0]:
            cached = _pack_cache_dir() / f"{len(_PACK_CACHE)}-{name}-{variant}"
            shutil.copytree(dest / f"{name}-{variant}.0.0", cached / f"{name}-{variant}.0.0", symlinks=True)
            _PACK_CACHE[key] = cached
    else:
        shutil.copytree(_PACK_CACHE[key] / f"{name}-{variant}.0.0", dest / f"{name}-{variant}.0.0", symlinks=True)
    return str(dest / f"{name}-{variant}.0.0")


BUILD_BIN = [None]


def _consumer(w, extra_dep=False, user_file=False):
    deps = "dependencies:\n  apm:\n    - ./pk\n" if extra_dep else ""
    w.write("apm.yml", f"name: cons\nversion: 1.0.0\ntargets: [claude, copilot]\n{deps}")
    if extra_dep:
        w.write("pk/apm.yml", "name: pk\nversion: 1.0.0\n")
        instr(w, w.proj / "pk", "pk")
    if user_file:
        w.write("apm_modules/README-user.txt", "my notes\n")


def _seams_bundle(w):
    am = w.proj / "apm_modules"
    rules = w.proj / ".claude/rules/i0.md"
    lk = w.proj / "apm.lock.yaml"
    st = {"rules": rules.stat().st_mtime_ns if rules.exists() else None, "lock": lk.stat().st_mtime_ns if lk.exists() else None}
    return {
        "apm_modules": lambda: am.exists(),
        "marker": lambda: (am / MARK).exists(),
        "deployed-write": lambda: (rules.exists() and rules.stat().st_mtime_ns != st["rules"]) or bool(glob.glob(str(w.proj / ".claude/rules/apm-atomic-*"))),
        "lock-write": lambda: bool(glob.glob(str(w.proj / "apm-atomic-*"))) or (lk.exists() and lk.stat().st_mtime_ns != st["lock"]),
    }


PLAN = [("seam", s, d) for s in ("apm_modules", "marker") for d in (0, 0, 0, 1, 3)] + \
       [("seam", s, d) for s in ("deployed-write", "lock-write") for d in (0, 0, 2)] + \
       [("time", None, round(0.30 + 0.06 * i, 2)) for i in range(8)]


def _interrupt(w, b, args, kind, seam, v, seams, cwd=None):
    if kind == "seam":
        hit, rc, out = seam_run(w, b, args, seams[seam], v, cwd=cwd)
        return hit, rc, out
    r = w.run(b, *args, sigint_at=v, cwd=cwd)
    return None, r.rc, r.out


def d9_7262_res(b):
    """Reinstall and first install of a bundle, interrupted at seams: the rerun equals a clean install."""
    BUILD_BIN[0] = b
    res = {"reinstall": [], "first": []}
    hits = 0
    marker_only_left = 0
    # reference: clean first install, and clean reinstall (same state)
    ref = None
    with World("r62ref") as w:
        bundle = _producer(w)
        _consumer(w)
        w.run(b, "install", bundle)
        ref = nsnap(w.proj, w.root)
    for mode in ("reinstall", "first"):
        for kind, seam, v in PLAN:
            with World("r62") as w:
                bundle = _producer(w)
                _consumer(w)
                if mode == "reinstall":
                    w.run(b, "install", bundle)
                seams = _seams_bundle(w)
                hit, rc, out = _interrupt(w, b, ("install", bundle), kind, seam, v, seams)
                hits += bool(hit)
                am = w.proj / "apm_modules"
                if am.is_dir() and sorted(os.listdir(am)) == [MARK]:
                    marker_only_left += 1
                r2 = w.run(b, "install", bundle)
                d = diff(ref, nsnap(w.proj, w.root))
                if r2.rc != 0 or d or has_tb(out + r2.out):
                    res[mode].append((kind, seam, v, rc, r2.rc, d[:2]))
    n = len(PLAN)
    ok = not res["reinstall"] and not res["first"]
    return ok, "-", (f"{2 * n} interrupted bundle installs ({n} reinstall + {n} first; seam hits={hits}): "
                     f"rerun != clean install: reinstall={len(res['reinstall'])} e.g. {res['reinstall'][:2]}; first={len(res['first'])} e.g. {res['first'][:2]}; "
                     f"info: marker-only apm_modules/ left right after an interrupt={marker_only_left}")


def d9_7262_journal(b):
    """v1 bundle installed; install of v2 interrupted at seams. Rerun == uninterrupted v1->v2; frozen == audit."""
    BUILD_BIN[0] = b
    with World("j62ref") as w:
        b1 = _producer(w, variant=1)
        b2 = _producer(w, variant=2)
        _consumer(w)
        w.run(b, "install", b1)
        ref1 = nsnap(w.proj, w.root)
        w.run(b, "install", b2)
        ref2 = nsnap(w.proj, w.root)
    bad, mixed, hits = [], [], 0
    for kind, seam, v in PLAN:
        with World("j62") as w:
            b1 = _producer(w, variant=1)
            b2 = _producer(w, variant=2)
            _consumer(w)
            w.run(b, "install", b1)
            seams = _seams_bundle(w)
            hit, rc, out = _interrupt(w, b, ("install", b2), kind, seam, v, seams)
            hits += bool(hit)
            mid = nsnap(w.proj, w.root, (MARK,))
            dep = {k: x for k, x in mid.items() if k.startswith((".claude/", ".github/", ".agents/"))}
            is1 = all(ref1.get(k) == x for k, x in dep.items()) and all(k in dep for k in ref1 if k.startswith((".claude/", ".github/", ".agents/")))
            is2 = all(ref2.get(k) == x for k, x in dep.items()) and all(k in dep for k in ref2 if k.startswith((".claude/", ".github/", ".agents/")))
            if not is1 and not is2:
                mixed.append((kind, seam, v))
            r2 = w.run(b, "install", b2)
            d = diff(ref2, nsnap(w.proj, w.root))
            p = invariants(w, b, None)
            if r2.rc != 0 or d or p or has_tb(out + r2.out):
                bad.append((kind, seam, v, rc, r2.rc, d[:2], p))
    return not bad, "-", (f"{len(PLAN)} interrupted v1->v2 bundle installs (seam hits={hits}): rerun != uninterrupted v2 or frozen!=audit={len(bad)} e.g. {bad[:2]}; "
                          f"info: deployed tree mixed v1/v2 right after the interrupt (before any rerun)={len(mixed)} e.g. {mixed[:3]}")


def d9_7262_own(b):
    """A pre-existing apm_modules/ (user file / another package) is never removed by an interrupted run or its rerun."""
    BUILD_BIN[0] = b
    lost = []
    for shape in ("user-file", "other-package"):
        for kind, seam, v in PLAN[:10] + PLAN[-4:]:
            with World("o62") as w:
                bundle = _producer(w)
                _consumer(w, extra_dep=shape == "other-package", user_file=shape == "user-file")
                if shape == "other-package":
                    w.run(b, "install")
                w.run(b, "install", bundle)
                keep = w.proj / ("apm_modules/README-user.txt" if shape == "user-file" else "apm_modules/_local/pk/apm.yml")
                seams = _seams_bundle(w)
                hit, rc, out = _interrupt(w, b, ("install", bundle), kind, seam, v, seams)
                after_int = keep.is_file()
                r2 = w.run(b, "install", bundle)
                if not after_int or not keep.is_file() or r2.rc != 0:
                    lost.append((shape, kind, seam, v, after_int, keep.is_file(), r2.rc))
    return not lost, "-", f"28 interrupted bundle installs over a pre-existing apm_modules/ (user file; another package): kept={28 - len(lost)} lost={lost[:3]}"


def d9_7262_g(b):
    """-g: interrupted `install -g <local pkg>` at the ~/.apm/apm_modules and marker seams; rerun == clean -g;
    a pre-existing ~/.apm/apm_modules/ user file is never removed."""
    def gworld(user_file):
        w = World("g62")
        pg = w.root / "pkgg"
        w.write("apm.yml", "name: pg\nversion: 1.0.0\n", pg)
        for i in range(4):
            instr(w, pg, f"g{i}")
        if user_file:
            w.write("apm_modules/README-user.txt", "my notes\n", w.root / "home/.apm")
        return w, pg
    with gworld(False)[0] as w0:
        pass
    w, pg = gworld(False)
    with w:
        w.run(b, "install", "-g", str(pg), cwd=w.root / "home")
        ref = nsnap(w.root / "home/.apm", w.root, ("verdicts", "deployment-receipts", "previous"))
    bad, lost, hits = [], [], 0
    for user_file in (False, True):
        for kind, seam, v in [("seam", "apm_modules", 0), ("seam", "apm_modules", 0), ("seam", "apm_modules", 2), ("seam", "marker", 0), ("seam", "marker", 0), ("seam", "marker", 2)] + [("time", None, round(0.3 + 0.08 * i, 2)) for i in range(6)]:
            w, pg = gworld(user_file)
            with w:
                uh = w.root / "home/.apm"
                seams = {"apm_modules": lambda: (uh / "apm_modules").exists() and not user_file or (uh / "apm_modules/_local").exists(),
                         "marker": lambda: (uh / "apm_modules" / MARK).exists()}
                hit, rc, out = _interrupt(w, b, ("install", "-g", str(pg)), kind, seam, v, seams, cwd=w.root / "home")
                hits += bool(hit)
                r2 = w.run(b, "install", "-g", str(pg), cwd=w.root / "home")
                if user_file:
                    if not (uh / "apm_modules/README-user.txt").is_file():
                        lost.append((kind, seam, v))
                else:
                    d = diff(ref, nsnap(uh, w.root, ("verdicts", "deployment-receipts", "previous")))
                    if r2.rc != 0 or d or has_tb(out + r2.out):
                        bad.append((kind, seam, v, rc, r2.rc, d[:2]))
    return not bad and not lost, "-", f"-g: 24 interrupted `install -g` (seam hits={hits}): rerun != clean -g={len(bad)} e.g. {bad[:2]}; pre-existing ~/.apm/apm_modules user file lost={lost[:3]}"


CELLS.update({"D9-7262-res": d9_7262_res, "D9-7262-journal": d9_7262_journal, "D9-7262-own": d9_7262_own, "D9-7262-g": d9_7262_g})


# ----------------------------------------------------------------- #7275 / #7270 Gemini hook tool matchers

_conf("hooks7270")


_conf("apmhome_guard2")


# Pack-once variants (harness-artifact isolation only): one bundle copied into every world. Binding are the
# per-world-pack D9-7262-res/-journal cells (VER 21:0x): identical content packed twice must compare equal.
# D14 (QL): two packs of identical content are different content (packed_at is in the digest), so the binding
# reference is a clean install of the SAME pack, compared raw. Fresh pack per world = INFO only.
CELLS["D9-7262-res"] = _samepack(d9_7262_res)
CELLS["D9-7262-journal"] = _samepack(d9_7262_journal)
CELLS["D9-7262-res-freshpack"] = d9_7262_res
CELLS["D9-7262-journal-freshpack"] = d9_7262_journal
