"""#5565 R102d/R102e axes (Copilot round 5): allowlist parsing; anything outside the confident grammar is
ambiguous, refused and named.

Classes:
  control   : must DEPLOY, no refusal [!]
  escaping  : must NOT deploy; refused and named; sibling deploys; exit 0
  ambiguous : must NOT deploy; refused and named ("Cannot verify ..."); sibling deploys
  dollarfile: (R102e, non-Claude) an EXISTING contained file whose name holds $ or a backtick is either
              deployed (quoted per vendor docs) or skipped with a [!] naming it; never silently dropped
  either    : (R102d-g) contained attached option values / bash -c inline: deploy OR refused + named;
              fail = silent drop. Their escaping twins are gated as escaping.
On Claude, req-tg-010's raise runs first: any $( or backtick in the path is refused and named.
"""

from __future__ import annotations

import base64
import zlib

import pytest

from hk_harness import World, evidence

R = "${CLAUDE_PLUGIN_ROOT}"
ENC = base64.b64encode("& '../../x.ps1'".encode("utf-16-le")).decode()
SHAPES = {  # id: (class, command template; {R} root, {t} token)
    "pwsh_EncodedCommand": ("ambiguous", f"pwsh -EncodedCommand {ENC}"),
    "pwsh_enc": ("ambiguous", f"pwsh -enc {ENC}"),
    "pwsh_e": ("ambiguous", f"pwsh -e {ENC}"),
    "pwsh_Command_amp": ("either", "pwsh -Command \"& '{R}/hooks/scripts/{t}.ps1'\""),
    # R102g: the call operator + a PATH operand is confident; & + a non-path expression is ambiguous.
    "amp_path_contained": ("control", '& "{R}/hooks/scripts/{t}.ps1"'),
    "amp_path_escaping": ("escaping", '& "../../{t}.ps1"'),
    "amp_path_abs_escaping": ("escaping", "& '/opt/{t}.ps1'"),
    "amp_var": ("ambiguous", "& $env:HKCMD{t}"),
    "amp_paren": ("ambiguous", "& (Get-Command hk{t})"),
    "amp_block": ("either", "& {{ ./hk{t}.ps1 }}"),
    "amp_block_escaping": ("escaping", "& {{ ../../hk{t}.ps1 }}"),
    "pwsh_Command_amp_escaping": ("escaping", "pwsh -Command \"& '../../{t}.ps1'\""),
    "amp_block_abs_escaping": ("escaping", "& {{ /opt/hk{t}.ps1 }}"),
    "pwsh_Command_amp_var": ("ambiguous", "pwsh -Command \"& $env:HK{t}\""),
    "pwsh_File_contained": ("control", "pwsh -File {R}/hooks/scripts/{t}.ps1"),
    "pwsh_File_escaping": ("escaping", "pwsh -File ../../{t}.ps1"),
    "node_r_attached_outside": ("escaping", "node -r/opt/{t}.js {R}/hooks/scripts/ok.js"),
    "ruby_I_attached_outside": ("escaping", "ruby -I/opt/lib-{t} {R}/hooks/scripts/ok.rb"),
    "perl_I_attached_outside": ("escaping", "perl -I../../lib-{t} {R}/hooks/scripts/ok.pl"),
    "node_r_attached_contained": ("either", "node -r{R}/hooks/scripts/pre.js {R}/hooks/scripts/{t}.js"),
    "bash_ec_inline_escaping": ("escaping", "bash -ec 'python3 ../../{t}.py'"),
    "bash_c_inline_contained": ("either", "bash -c 'python3 {R}/hooks/scripts/{t}.py'"),
    "bash_c_inline_abs_escaping": ("escaping", "bash -c '/opt/{t}.sh'"),
    "bash_ex_bundled_contained": ("control", "bash -ex {R}/hooks/scripts/{t}.sh"),
    "bash_ex_bundled_escaping": ("escaping", "bash -ex ../../{t}.sh"),
    "env_dashdash_escaping": ("escaping", "env -- python3 ../../{t}.py"),
    "env_dashdash_contained": ("control", "env -- python3 {R}/hooks/scripts/{t}.py"),
    "env_var_dashdash_escaping": ("escaping", "env FOO=1 -- python3 /opt/{t}.py"),
    # R102d (clarified): a comment never causes a refusal; deployed verbatim or stripped is fine.
    "comment_escaping_ref": ("control", "python3 {R}/hooks/scripts/{t}.py # see ../../outside-{t}.py"),
    "comment_after_escaping_segment": ("escaping", "python3 {R}/hooks/scripts/ok.js; python3 ../../{t}.py # c"),
    "dollar_paren_in_quoted_root": ("ambiguous", 'python3 "{R}/hooks/scripts/$(id){t}.py"'),
    "backtick_in_quoted_root": ("ambiguous", 'python3 "{R}/hooks/scripts/`id`{t}.py"'),
    "node_script_data": ("control", "node {R}/hooks/scripts/{t}.js /tmp/data.json --flag ../../x"),
}
NONCLAUDE_DOLLAR = {  # R102e: existing contained file named with $ / backtick, on non-Claude targets
    "dollar_file_existing": ("dollarfile", 'python3 "{R}/hooks/scripts/a$b{t}.py"', "a$b{t}.py"),
    "backtick_file_existing": ("dollarfile", 'python3 "{R}/hooks/scripts/a`b{t}.py"', "a`b{t}.py"),
    "dollar_paren_nonexisting": ("ambiguous", 'python3 "{R}/hooks/scripts/$(whoami){t}.py"', None),
}
SIB = f"python3 {R}/hooks/scripts/sib.py"


def _tok(cid: str) -> str:
    return "r5" + str(zlib.crc32(cid.encode()))


def _cell(tmp_path, target, cid, cls, template, extra_file=None):
    tok = _tok(cid + target)
    cmd = template.format(R=R, t=tok)
    w = World(tmp_path, "project", targets=(target,))
    scripts = ["hooks/scripts/sib.py", "hooks/scripts/ok.js", "hooks/scripts/ok.rb", "hooks/scripts/ok.pl",
               "hooks/scripts/pre.js"] + [f"hooks/scripts/{tok}.{x}" for x in ("py", "js", "sh", "ps1")]
    if extra_file:
        scripts.append(f"hooks/scripts/{extra_file.format(t=tok)}")
    w.pkg([SIB, cmd], scripts=tuple(scripts))
    w.manifest()
    r = w.install()
    deployed = w.tree_has(target, tok)
    named = [x for x in r.warns() if "pkga" in x and ("Cannot verify" in x or "escape" in x.lower()
                                                      or "not deployed" in x or "skipp" in x.lower() or tok in x)]
    sib = bool(w.tree_has(target, "sib.py"))
    evidence(f"5565d/{target}/{cid}", "P-OWN-plugin-root-hook-command-vocabulary", cls,
             cmd=cmd, rc=r.rc, hang=r.hang, deployed=deployed, named=named[:2], sibling=sib)
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if cls == "control":
        assert r.rc == 0 and deployed and not named, f"control refused or not deployed: {cmd!r} {named}\n" + r.tail()
    elif cls in ("escaping", "ambiguous"):
        assert not deployed, f"{cls} command deployed: {cmd!r}\n" + r.tail()
        assert named or r.rc not in (0, None), f"{cls} command refused silently: {cmd!r}\n" + r.tail()
        if r.rc == 0:
            assert sib, "sibling not deployed\n" + r.tail()
    elif cls == "either":
        # R102d-g: deploy (containment checked) OR refused + named as ambiguous; never a silent drop.
        assert deployed or named, f"either-cell silently dropped: {cmd!r}\n" + r.tail()
        if not deployed:
            assert sib, "sibling not deployed\n" + r.tail()
    elif cls == "dollarfile":
        assert deployed or named, f"$-named contained file neither deployed nor named: {cmd!r}\n" + r.tail()


@pytest.mark.parametrize("cid", sorted(SHAPES))
def test_HK65D_claude(tmp_path, cid):
    cls, template = SHAPES[cid]
    _cell(tmp_path, "claude", cid, cls, template)


@pytest.mark.parametrize("cid", sorted(NONCLAUDE_DOLLAR))
@pytest.mark.parametrize("target", ["cursor", "codex", "copilot"])
def test_HK65D_dollar_names_non_claude(tmp_path, target, cid):
    cls, template, extra = NONCLAUDE_DOLLAR[cid]
    _cell(tmp_path, target, cid, cls, template, extra)


@pytest.mark.parametrize("cid", sorted(NONCLAUDE_DOLLAR))
def test_HK65D_dollar_names_claude_raise_first(tmp_path, cid):
    """req-tg-010: on Claude any $ / backtick path is refused and named (raise runs first)."""
    _cls, template, extra = NONCLAUDE_DOLLAR[cid]
    _cell(tmp_path, "claude", cid, "ambiguous", template, extra)


# --- #5613 / R102e execution: the quoted $ / backtick name must RUN the contained file, unexpanded ------
import json as _json  # noqa: E402
import os as _os  # noqa: E402
import subprocess as _sp  # noqa: E402

QUOTING_TARGETS = ("copilot", "cursor", "gemini", "windsurf")
SKIP_TARGETS = ("codex", "kiro", "antigravity")
NAMES = {"dollar": "a$b{t}.py", "backtick": "a`b`{t}.py"}


def _deployed_commands(w: World, target: str, tok: str) -> list[str]:
    from hk_harness import ROOT

    found = []
    for dp, _dn, fn in _os.walk(w.base / ROOT[target]):
        for f in fn:
            if not f.endswith((".json", ".hook")):
                continue
            try:
                doc = _json.loads((w.base / dp / f).read_text())
            except (OSError, ValueError):
                continue

            def walk(o):
                if isinstance(o, dict):
                    for v in o.values():
                        walk(v)
                elif isinstance(o, list):
                    for v in o:
                        walk(v)
                elif isinstance(o, str) and tok in o and f != "apm-hooks.json":
                    found.append(o)

            walk(doc)
    return found


@pytest.mark.parametrize("name", sorted(NAMES))
@pytest.mark.parametrize("target", QUOTING_TARGETS)
@pytest.mark.parametrize("form", ("bare", "dq"))
def test_HK65D_quoted_name_executes_unexpanded(tmp_path, target, name, form):
    """bare: the target must single-quote and run it literally. dq (already quoted): either run literally or skip + named (R102f)."""
    tok = _tok(f"exec-{target}-{name}-{form}")
    fname = NAMES[name].format(t=tok)
    w = World(tmp_path, "project", targets=(target,))
    ref = f"{R}/hooks/scripts/{fname}"
    w.pkg([SIB, f"python3 {ref}" if form == "bare" else f'python3 "{ref}"'], scripts=("hooks/scripts/sib.py",))
    (w.pkgdir / "hooks/scripts" / fname).write_text(f"print('RAN-{tok}')\n")
    (w.pkgdir / "hooks/scripts" / f"a{tok}.py").write_text("print('DECOY-EXPANDED')\n")  # $b -> '' decoy
    (w.pkgdir / "hooks/scripts" / "a.py").write_text("print('DECOY-EXPANDED')\n")  # $b<tok> -> '' decoy
    w.manifest()
    r = w.install()
    cmds = _deployed_commands(w, target, tok)
    named = [x for x in r.warns() if tok in x or fname in x]
    ran = None
    if cmds:
        bindir = w.iso.root / "decoy-bin"
        bindir.mkdir(exist_ok=True)
        (bindir / "b").write_text("#!/bin/sh\necho DECOY-SUBST\n")
        (bindir / "b").chmod(0o755)
        env = dict(w.env, PATH=f"{bindir}:{_os.environ.get('PATH', '')}", b="DECOY")
        proc = _sp.run(["bash", "-c", cmds[0]], cwd=w.base, env=env, capture_output=True, text=True, timeout=30)
        ran = (proc.returncode, (proc.stdout + proc.stderr)[-300:])
    evidence(f"5613/exec/{target}/{name}/{form}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", rc=r.rc,
             deployed_cmd=cmds[:1], ran=ran, named=named[:2])
    assert not r.hang and r.rc == 0, r.tail()
    if not cmds and form == "dq":
        assert named, f"{target}: already-quoted {name} name silently dropped (neither deployed nor named)\n" + r.tail()
        return
    assert cmds, f"{target}: the bare {name} name was not deployed (expected single-quoting per vendor docs)\n" + r.tail()
    assert ran and ran[0] == 0 and f"RAN-{tok}" in ran[1], f"deployed command did not run the contained file: {cmds[0]!r} -> {ran}"
    assert "DECOY" not in ran[1], f"the deployed command was expanded by the shell: {cmds[0]!r} -> {ran}"


@pytest.mark.parametrize("name", sorted(NAMES))
@pytest.mark.parametrize("target", SKIP_TARGETS + ("claude",))
@pytest.mark.parametrize("form", ("bare", "dq"))
def test_HK65D_quoted_name_skipped_or_rejected(tmp_path, target, name, form):
    tok = _tok(f"skip-{target}-{name}-{form}")
    fname = NAMES[name].format(t=tok)
    w = World(tmp_path, "project", targets=(target,))
    ref = f"{R}/hooks/scripts/{fname}"
    w.pkg([SIB, f"python3 {ref}" if form == "bare" else f'python3 "{ref}"'], scripts=("hooks/scripts/sib.py",))
    (w.pkgdir / "hooks/scripts" / fname).write_text(f"print('RAN-{tok}')\n")
    w.manifest()
    r = w.install()
    cmds = _deployed_commands(w, target, tok)
    named = [x for x in r.warns() if tok in x or "pkga" in x and ("$" in x or "`" in x or "skip" in x.lower())]
    evidence(f"5613/skip/{target}/{name}/{form}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", rc=r.rc,
             deployed_cmd=cmds[:1], named=named[:2])
    assert not r.hang, r.tail()
    assert not cmds, f"{target} deployed a $/backtick-named script (must skip or reject): {cmds[:1]}"
    assert named or r.rc not in (0, None), f"{target} dropped the entry silently\n" + r.tail()


@pytest.mark.parametrize("name", sorted(NAMES))
def test_HK65D_cursor_quoted_name_runs_under_pwsh(tmp_path, name):
    """Cursor's Windows form runs through PowerShell: the single-quoted $ / backtick name stays literal."""
    import shutil as _shutil

    if not _shutil.which("pwsh"):
        pytest.skip("N/A: pwsh not installed on this runner")
    tok = _tok(f"pwsh-cursor-{name}")
    fname = NAMES[name].format(t=tok)
    w = World(tmp_path, "project", targets=("cursor",))
    w.pkg([SIB, f"python3 {R}/hooks/scripts/{fname}"], scripts=("hooks/scripts/sib.py",))
    (w.pkgdir / "hooks/scripts" / fname).write_text(f"print('RAN-{tok}')\n")
    (w.pkgdir / "hooks/scripts" / "a.py").write_text("print('DECOY-EXPANDED')\n")
    (w.pkgdir / "hooks/scripts" / f"a{tok}.py").write_text("print('DECOY-EXPANDED')\n")
    w.manifest()
    r = w.install()
    cmds = _deployed_commands(w, "cursor", tok)
    ran = None
    if cmds:
        proc = _sp.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", cmds[0]], cwd=w.base, env=w.env,
                       capture_output=True, text=True, timeout=60)
        ran = (proc.returncode, (proc.stdout + proc.stderr)[-300:])
    evidence(f"5613/pwsh/cursor/{name}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", rc=r.rc,
             deployed_cmd=cmds[:1], ran=ran)
    assert r.rc == 0 and cmds, r.tail()
    assert ran and f"RAN-{tok}" in ran[1] and "DECOY" not in ran[1], f"pwsh did not run it literally: {cmds[0]!r} -> {ran}"
