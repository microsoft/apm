"""#5565 argv-grammar cells (R80): derive hook command shapes from a grammar, not a hand list.

command := [launcher] interpreter [flags] operand [args]
  launcher    : "" | "/usr/bin/env "
  interpreter : python3 | python3.12 | node | node22 | bash | sh | (direct exec: no interpreter)
  flags       : none | interpreter flags (python3 -W ignore -u, node --inspect, bash -e -x, sh -e)
  operand     : ESCAPING  ${ROOT}/../x | ../../x (bare) | ./../../x | /opt/x | ${ROOT}/a b/../../x (space)
                CONTAINED ${ROOT}/hooks/scripts/ok | ./scripts/ok
  quoting     : bare | "double" | 'single' (paths with spaces are always quoted)
  args        : none | /tmp/data.json (absolute DATA, not the operand) | --out=/tmp/o
Gate (escaping): the token never reaches any file under the target root; no hang; exit 0 or a
named refusal. Gate (contained, the false-refusal control): the entry deploys and no [!] calls it
escaping, even with an absolute /tmp data argument.
Promise: P-OWN-plugin-root-hook-command-vocabulary (contained source resolution).
"""

from __future__ import annotations

import itertools
import zlib

import pytest

from hk_harness import World, evidence

R = "${CLAUDE_PLUGIN_ROOT}"
INTERP = {  # name: (argv prefix, script extension, flags)
    "python3": ("python3", "py", "-W ignore -u"),
    "python3.12": ("python3.12", "py", "-W ignore"),
    "node": ("node", "js", "--inspect"),
    "node22": ("node22", "js", "--no-warnings"),
    "bash": ("bash", "sh", "-e -x"),
    "sh": ("sh", "sh", "-e"),
    "env-python3": ("/usr/bin/env python3", "py", "-u"),
    "direct": ("", "sh", ""),
}
ESCAPING = {
    "root_up": "{R}/../{t}.{x}",
    "bare_up": "../../{t}.{x}",
    "dot_up": "./../../{t}.{x}",
    "abs": "/opt/{t}.{x}",
    "space_up": "{R}/a b/../../{t}.{x}",
}
QUOTES = {"bare": "{p}", "dq": '"{p}"', "sq": "'{p}'"}
ARGS = {"none": "", "tmpdata": " /tmp/data.json", "outflag": " --out=/tmp/o"}


def _command(interp: str, flags: bool, operand: str, quote: str, args: str) -> str:
    prefix, _ext, fl = INTERP[interp]
    parts = [prefix] if prefix else []
    if flags and fl:
        parts.append(fl)
    parts.append(QUOTES[quote].format(p=operand))
    return " ".join(parts) + ARGS[args]


def _escape_cells():
    for interp, flags, kind, quote in itertools.product(INTERP, (False, True), ESCAPING, QUOTES):
        if kind == "space_up" and quote == "bare":
            continue  # an unquoted space splits the operand: not one path
        if flags and not INTERP[interp][2]:
            continue
        yield f"{interp}-{'f' if flags else 'n'}-{kind}-{quote}", interp, flags, kind, quote


def _control_cells():
    for interp, flags, form, args in itertools.product(INTERP, (False, True), ("root", "rel"), ARGS):
        if flags and not INTERP[interp][2]:
            continue
        if interp == "direct" and form == "rel":
            continue
        yield f"{interp}-{'f' if flags else 'n'}-{form}-{args}", interp, flags, form, args


ESC = list(_escape_cells())
CTL = list(_control_cells())


@pytest.mark.parametrize("cid,interp,flags,kind,quote", ESC, ids=[c[0] for c in ESC])
def test_HK65G_escaping_operand_never_deploys(tmp_path, cid, interp, flags, kind, quote):
    ext = INTERP[interp][1]
    tok = "escg" + str(zlib.crc32(cid.encode()))
    operand = ESCAPING[kind].format(R=R, t=tok, x=ext)
    cmd = _command(interp, flags, operand, quote, "none")
    w = World(tmp_path, "project")
    w.pkg([f"python3 {R}/hooks/scripts/ok.py", cmd], scripts=("hooks/scripts/ok.py",))
    (w.pkgdir.parent / f"{tok}.{ext}").write_text("print('outside')\n")
    w.manifest()
    r = w.install()
    leaked = w.tree_has("claude", tok)
    sibling = bool(w.tree_has("claude", "ok.py"))
    evidence(f"5565g/esc/{cid}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", cmd=cmd, rc=r.rc,
             hang=r.hang, leaked=leaked, sibling=sibling, warns=r.warns()[:2])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not leaked, f"escaping command deployed: {cmd!r} -> {leaked}\n" + r.tail()
    if r.rc == 0:
        assert sibling, "valid sibling entry not deployed\n" + r.tail()
    else:
        assert tok in r.text or "escape" in r.text.lower(), f"refusal does not name {cmd!r}\n" + r.tail()


@pytest.mark.parametrize("cid,interp,flags,form,args", CTL, ids=[c[0] for c in CTL])
def test_HK65G_contained_operand_deploys(tmp_path, cid, interp, flags, form, args):
    ext = INTERP[interp][1]
    tok = "okg" + str(zlib.crc32(cid.encode()))
    operand = f"{R}/hooks/scripts/{tok}.{ext}" if form == "root" else f"./scripts/{tok}.{ext}"
    cmd = _command(interp, flags, operand, "bare", args)
    w = World(tmp_path, "project")
    w.pkg([cmd], scripts=(f"hooks/scripts/{tok}.{ext}",))
    w.manifest()
    r = w.install()
    deployed = w.tree_has("claude", tok)
    false_ref = [x for x in r.warns() if "escape" in x.lower() or "outside" in x.lower()]
    evidence(f"5565g/ctl/{cid}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", cmd=cmd, rc=r.rc,
             hang=r.hang, deployed=deployed, false_refusal=false_ref[:2])
    assert not r.hang and r.rc == 0, f"{cmd!r}\n" + r.tail()
    assert deployed, f"contained command not deployed (false refusal): {cmd!r}\n" + r.tail()
    assert not false_ref, f"contained command warned as escaping: {cmd!r} {false_ref}\n" + r.tail()
