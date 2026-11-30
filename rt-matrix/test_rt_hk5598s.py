"""#5598 / #5595 shared-scope cells (QL ask at 160f110b): -g and a HOME-rooted project share ~/.claude/settings.json.

(a) self_entry: the HOME project has root-local content (.apm/hooks script or inline hook, .apm/skills), so its
    lockfile records local_deployed_files and reads back a "." self-entry. Retiring pkga at -g (uninstall or
    drop from the -g manifest) must PROCEED: rc 0, no unreadable/refusal line, pkga's -g command gone, the
    project's own hook entries and the project lock byte-identical.
(b) same_dep: pkga is declared at -g AND in the HOME project. Retiring it in one scope (uninstall or drop)
    removes exactly that scope's rendering and keeps the other's; retiring the other scope too leaves no pkga
    entry. Script and inline hooks.
Promise: P-OWN-install-scope-authority (+ P-LAW-ownership.preserve_unowned).
"""

from __future__ import annotations

import json

import pytest

from hk_harness import World, evidence, read_bytes

PROMISE = "P-OWN-install-scope-authority"
BAD = ("unreadable", "Refusing", "Traceback", "cannot be read")


def _tok(s: str) -> str:
    return "s" + str(abs(hash(s)) % 10**9)


class Shared:
    def __init__(self, tmp, hook: str, tok: str):
        self.w = World(tmp, "home_root")
        self.tok = tok
        cmd = (f"echo pkga-{tok}" if hook == "inline" else
               "python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py")
        self.w.pkg([cmd])
        self.gdir = self.w.iso.config_root
        self.needle = f"pkga-{tok}" if hook == "inline" else "pkga.py"

    def manifest(self, scope: str, deps: list[str]):
        root = self.w.home if scope == "project" else self.gdir
        self.w.manifest(deps=deps, root=root)

    def run(self, scope: str, *args):
        flag = ["-g"] if scope == "user" else []
        return self.w.apm(*args, *flag, cwd=self.w.home)

    def install(self, scope):
        return self.run(scope, "install", "--no-policy")

    def uninstall(self, scope):
        return self.run(scope, "uninstall", str(self.w.pkgdir))

    def drop(self, scope):
        self.manifest(scope, [])
        return self.install(scope)

    def entries(self, needle: str) -> list[str]:
        cfg = read_bytes(self.w.home / ".claude/settings.json") or b"{}"
        doc = json.loads(cfg.decode("utf-8-sig") or "{}")
        out = []
        for rows in (doc.get("hooks") or {}).values():
            for row in rows:
                text = json.dumps({k: v for k, v in row.items() if k != "_apm_source"}, sort_keys=True)
                if needle in text:
                    out.append(text)
        return sorted(out)


def _bad(r) -> list[str]:
    return [ln for ln in r.text.splitlines() if any(b in ln for b in BAD)]


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("own", ["script", "inline"])
def test_HK98S_a_self_entry_lock_is_readable(tmp_path, own, phase):
    tok = _tok(f"a-{own}-{phase}")
    s = Shared(tmp_path, "script", tok)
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
    (home / ".apm/skills/own").mkdir(parents=True)
    (home / ".apm/skills/own/SKILL.md").write_text("---\nname: own\ndescription: a\n---\nb\n")
    s.manifest("project", [])
    r1 = s.install("project")
    assert r1.rc == 0, r1.tail()
    lock_text = (read_bytes(home / "apm.lock.yaml") or b"").decode()
    own_before = s.entries(f"own{tok}")
    s.manifest("user", [str(s.w.pkgdir)])
    r2 = s.install("user")
    assert r2.rc == 0, r2.tail()
    pkga_before = s.entries("pkga.py")
    lock_before = read_bytes(home / "apm.lock.yaml")
    r = s.uninstall("user") if phase == "uninstall" else s.drop("user")
    evidence(f"5598s/a/{own}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang, bad=_bad(r)[:2],
             local_deployed="local_deployed_files" in lock_text, own_before=own_before,
             own_after=s.entries(f"own{tok}"), out=r.text[-1500:], pkga_before=len(pkga_before),
             pkga_after=len(s.entries("pkga.py")), lock_same=read_bytes(home / "apm.lock.yaml") == lock_before)
    assert own_before and pkga_before, "setup: entries not deployed\n" + r2.tail()
    assert not r.hang and r.rc == 0 and not _bad(r), "a valid self-entry lock was refused\n" + r.tail()
    assert s.entries("pkga.py") == [], "pkga's -g entry was not removed\n" + r.tail()
    assert s.entries(f"own{tok}") == own_before, "the project's own hook entry changed\n" + r.tail()
    assert read_bytes(home / "apm.lock.yaml") == lock_before, "the project lock changed\n" + r.tail()


@pytest.mark.parametrize("phase", ["uninstall", "drop"])
@pytest.mark.parametrize("first", ["user", "project"])
@pytest.mark.parametrize("hook", ["script", "inline"])
def test_HK98S_b_same_dep_both_scopes(tmp_path, hook, first, phase):
    tok = _tok(f"b-{hook}-{first}-{phase}")
    s = Shared(tmp_path, hook, tok)
    other = "project" if first == "user" else "user"
    s.manifest(other, [str(s.w.pkgdir)])
    r0 = s.install(other)
    assert r0.rc == 0, r0.tail()
    only_other = s.entries(s.needle)
    s.manifest(first, [str(s.w.pkgdir)])
    r1 = s.install(first)
    assert r1.rc == 0, r1.tail()
    both = s.entries(s.needle)
    r = s.uninstall(first) if phase == "uninstall" else s.drop(first)
    after_first = s.entries(s.needle)
    r2 = s.uninstall(other) if phase == "uninstall" else s.drop(other)
    after_both = s.entries(s.needle)
    evidence(f"5598s/b/{hook}/{first}/{phase}", PROMISE, "gate", rc=r.rc, rc2=r2.rc, hang=r.hang or r2.hang,
             bad=(_bad(r) + _bad(r2))[:2], only_other=only_other, both=both, after_first=after_first,
             after_both=after_both, out1=r1.text[-800:])
    assert only_other, "setup: the other scope deployed no entry\n" + r0.tail()
    assert not (r.hang or r2.hang) and r.rc == 0 and r2.rc == 0, r.tail() + r2.tail()
    assert not _bad(r) and not _bad(r2), r.tail() + r2.tail()
    assert after_first == only_other, (f"retiring {first} did not leave exactly {other}'s rendering: "
                                       f"{after_first} vs {only_other}\n" + r.tail())
    assert after_both == [], f"entries left after retiring both scopes: {after_both}\n" + r2.tail()
