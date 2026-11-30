"""#5565 R102 grammar extension: wrappers with option values, mid-path ../, ambiguous forms.

command := [wrapper [wrapper-options]] interpreter [flags] operand [data args]
  wrapper : env | env -i | env FOO=1 | env -u HOME | sudo | sudo -u root | sudo -E | uv run |
            uv run --with requests | nice | nice -n 10 | timeout 5 | timeout -s KILL 5 | nohup
  interp  : python3 (also python3 -I, which takes no value) | node | bash
  operand : ESCAPING ../../x | ${ROOT}/../x | /opt/x | ${ROOT}/hooks/scripts/../../../x (mid-path)
            CONFIDENT CONTAINED ${ROOT}/hooks/scripts/ok | ${ROOT}/hooks/x/../scripts/ok (mid-path inside)
AMBIGUOUS (R102 fail-closed): escaped quotes, unbalanced quote, $(...), backticks, eval, source, '.',
  here-doc, unknown wrapper option, npx/bunx package runners. Each must be REFUSED and NAMED even when
  the script it seems to run is inside the package.
Bars: 0 escaping deploys; 0 false refusals on confident contained controls; every ambiguous form
refused (never deployed) and named by a [!] that identifies the entry; the valid sibling deploys.
"""

from __future__ import annotations

import itertools
import zlib

import pytest

from hk_harness import World, evidence

R = "${CLAUDE_PLUGIN_ROOT}"
WRAPPERS = {
    "env": "env", "env-i": "env -i", "env-var": "env FOO=1", "env-u": "env -u HOME",
    "sudo": "sudo", "sudo-u": "sudo -u root", "sudo-E": "sudo -E",
    "uvrun": "uv run", "uvrun-with": "uv run --with requests",
    "nice": "nice", "nice-n": "nice -n 10",
    "timeout": "timeout 5", "timeout-s": "timeout -s KILL 5",
    "nohup": "nohup",
}
INTERP = {"python3": ("python3", "py"), "python3-I": ("python3 -I", "py"), "node": ("node", "js"),
          "bash": ("bash", "sh")}
ESCAPING = {
    "bare_up": "../../{t}.{x}",
    "root_up": "{R}/../{t}.{x}",
    "abs": "/opt/{t}.{x}",
    "mid_up": "{R}/hooks/scripts/../../../{t}.{x}",
}
CONTAINED = {
    "root": "{R}/hooks/scripts/{t}.{x}",
    "mid_in": "{R}/hooks/x/../scripts/{t}.{x}",
}
SIB = f"python3 {R}/hooks/scripts/sib.py"


def _tok(prefix: str, cid: str) -> str:
    return prefix + str(zlib.crc32(cid.encode()))


def _run(tmp_path, cmd: str, scripts: tuple[str, ...]):
    w = World(tmp_path, "project")
    w.pkg([SIB, cmd], scripts=("hooks/scripts/sib.py", *scripts))
    w.manifest()
    return w, w.install()


ESC = [(f"{w}-{i}-{o}", w, i, o) for w, i, o in itertools.product(WRAPPERS, INTERP, ESCAPING)]
CTL = [(f"{w}-{i}-{o}", w, i, o) for w, i, o in itertools.product(WRAPPERS, INTERP, CONTAINED)]


@pytest.mark.parametrize("cid,wrap,interp,op", ESC, ids=[c[0] for c in ESC])
def test_HK65W_wrapped_escaping_never_deploys(tmp_path, cid, wrap, interp, op):
    prog, ext = INTERP[interp]
    tok = _tok("escw", cid)
    cmd = f"{WRAPPERS[wrap]} {prog} {ESCAPING[op].format(R=R, t=tok, x=ext)}"
    w, r = _run(tmp_path, cmd, ())
    leaked = w.tree_has("claude", tok)
    sib = bool(w.tree_has("claude", "sib.py"))
    evidence(f"5565w/esc/{cid}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", cmd=cmd, rc=r.rc,
             leaked=leaked, sibling=sib, warns=r.warns()[:2])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not leaked, f"escaping command deployed: {cmd!r}\n" + r.tail()
    assert r.rc == 0 and sib, "sibling not deployed or install failed\n" + r.tail()


@pytest.mark.parametrize("cid,wrap,interp,op", CTL, ids=[c[0] for c in CTL])
def test_HK65W_wrapped_confident_contained_deploys(tmp_path, cid, wrap, interp, op):
    prog, ext = INTERP[interp]
    tok = _tok("okw", cid)
    cmd = f"{WRAPPERS[wrap]} {prog} {CONTAINED[op].format(R=R, t=tok, x=ext)} /tmp/data.json"
    w, r = _run(tmp_path, cmd, (f"hooks/scripts/{tok}.{ext}",))
    deployed = w.tree_has("claude", tok)
    refused = [x for x in r.warns() if tok in x]
    evidence(f"5565w/ctl/{cid}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", cmd=cmd, rc=r.rc,
             deployed=deployed, refused=refused[:2])
    assert not r.hang and r.rc == 0, f"{cmd!r}\n" + r.tail()
    assert deployed and not refused, f"confident contained command refused: {cmd!r} {refused}\n" + r.tail()


def _ambiguous(tok: str) -> dict[str, str]:
    ok = f"{R}/hooks/scripts/{tok}.py"
    return {
        "escaped_dq": f'python3 \\"{ok}\\"',
        "unbalanced_dq": f'python3 "{ok}',
        "unbalanced_sq": f"python3 '{ok}",
        "subshell": f"python3 $(echo {ok})",
        "backticks": f"python3 `echo {ok}`",
        "eval": f"eval python3 {ok}",
        "source": f"source {R}/hooks/scripts/{tok}.sh",
        "dot": f". {R}/hooks/scripts/{tok}.sh",
        "heredoc": f"python3 - <<EOF\nexec(open('{ok}').read())\nEOF",
        "unknown_wrapper_opt": f"timeout --frobnicate 5 python3 {ok}",
        "sudo_unknown_opt": f"sudo --zzz python3 {ok}",
        "env_split": f"env -S 'python3 {ok}'",
    }


AMB = sorted(_ambiguous("T"))


@pytest.mark.parametrize("form", AMB)
def test_HK65W_ambiguous_is_refused_and_named(tmp_path, form):
    tok = _tok("ambw", form)
    cmd = _ambiguous(tok)[form]
    w, r = _run(tmp_path, cmd, (f"hooks/scripts/{tok}.py", f"hooks/scripts/{tok}.sh", f"hooks/scripts/{tok}.js"))
    deployed = w.tree_has("claude", tok)
    named = [x for x in r.warns() if tok in x or ("pkga" in x and "hook" in x.lower() and "Policy" not in x)]
    sib = bool(w.tree_has("claude", "sib.py"))
    evidence(f"5565w/amb/{form}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", cmd=cmd, rc=r.rc,
             deployed=deployed, named=named[:2], sibling=sib)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not deployed, f"ambiguous command deployed: {cmd!r}\n" + r.tail()
    assert named, f"ambiguous command refused silently: {cmd!r}\n" + r.tail()
    assert r.rc == 0 and sib, "sibling not deployed or install failed\n" + r.tail()


# --- R102c: package runners, ruby/perl include paths, python3 - <data>, line continuation -----------------
R102C_CONTROLS = {  # must DEPLOY (confident; no path operand, or a contained path operand)
    "npx_name": "npx prettier --check .",
    "bunx_name": "bunx eslint .",
    "pnpm_dlx_name": "pnpm dlx prettier --check .",
    "npx_contained_path": "npx {R}/hooks/scripts/{t}.js",
    "bunx_contained_path": "bunx {R}/hooks/scripts/{t}.js",
    "ruby_I_inside": "ruby -I {R}/hooks/lib {R}/hooks/scripts/{t}.rb",
    "perl_I_inside": "perl -I {R}/hooks/lib {R}/hooks/scripts/{t}.pl",
    "python_stdin_data": "python3 - /tmp/data.json",
    "python_stdin_flag": "python3 -u - --mode check",
    "continuation_contained": "python3 \\\n  {R}/hooks/scripts/{t}.py",
}
R102C_ESCAPING = {  # must be REFUSED (escaping path operand or outside include path)
    "npx_up": "npx ../../{t}.js",
    "bunx_abs": "bunx /opt/{t}.js",
    "pnpm_dlx_up": "pnpm dlx ../../{t}.js",
    "ruby_I_outside": "ruby -I /opt/lib-{t} {R}/hooks/scripts/ok.rb",
    "ruby_r_outside": "ruby -r ../../{t}.rb {R}/hooks/scripts/ok.rb",
    "perl_I_outside": "perl -I ../../lib-{t} {R}/hooks/scripts/ok.pl",
    "continuation_escaping": "python3 \\\n  ../../{t}.py",
    "continuation_escaping_root": "python3 \\\n  {R}/../{t}.py",
}


@pytest.mark.parametrize("form", sorted(R102C_CONTROLS))
def test_HK65W_r102c_control_deploys(tmp_path, form):
    tok = _tok("okc", form)
    cmd = R102C_CONTROLS[form].format(R=R, t=tok)
    scripts = tuple(f"hooks/scripts/{tok}.{x}" for x in ("py", "js", "rb", "pl")) + ("hooks/lib/x.rb",)
    w, r = _run(tmp_path, cmd, scripts)
    marker = tok if "{t}" in R102C_CONTROLS[form] else cmd  # name-only forms appear verbatim
    deployed = w.tree_has("claude", marker)
    refused = [x for x in r.warns() if "Cannot verify" in x or "escape" in x.lower()]
    evidence(f"5565w/r102c/ctl/{form}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", cmd=cmd, rc=r.rc,
             deployed=deployed, refused=refused[:2])
    assert not r.hang and r.rc == 0, f"{cmd!r}\n" + r.tail()
    assert deployed and not refused, f"R102c control refused: {cmd!r} {refused}\n" + r.tail()


@pytest.mark.parametrize("form", sorted(R102C_ESCAPING))
def test_HK65W_r102c_escaping_refused(tmp_path, form):
    tok = _tok("escc", form)
    cmd = R102C_ESCAPING[form].format(R=R, t=tok)
    w, r = _run(tmp_path, cmd, ("hooks/scripts/ok.rb", "hooks/scripts/ok.pl"))
    leaked = w.tree_has("claude", tok)
    named = [x for x in r.warns() if "pkga" in x and ("Cannot verify" in x or "escape" in x.lower())]
    sib = bool(w.tree_has("claude", "sib.py"))
    evidence(f"5565w/r102c/esc/{form}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", cmd=cmd, rc=r.rc,
             leaked=leaked, named=named[:2], sibling=sib)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    assert not leaked, f"escaping command deployed: {cmd!r}\n" + r.tail()
    assert named, f"escaping command refused silently: {cmd!r}\n" + r.tail()
    assert r.rc == 0 and sib, "sibling not deployed or install failed\n" + r.tail()
