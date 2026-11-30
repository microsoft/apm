"""#5565 / #5613 round-7 axes (Copilot at 348d520d).

(a) shell compound syntax with an escaping inner command: outside the confident grammar (R102d) -> refused +
    named. Contained twins are "either" (deploy only if containment was checked, or refused + named).
(b) runner preload / require options: an escaping value is refused; an unknown option is ambiguous; a
    contained value of a known option is "either".
(c) #5613 names: ${VAR} inside the name, names inside a nested bash -c / sh -c / pwsh -Command payload, and a
    name followed by a newline. Bar: never deployed in a form a shell expands. If deployed, running the
    deployed command prints the contained file's marker and no decoy; otherwise skipped/refused + named.
    Claude rejects.
"""

from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from hk_harness import World, evidence
from test_rt_hk5565d import R, _cell, _deployed_commands, _tok

COMPOUND = {
    "if_then_fi": "if true; then python3 ../../{t}.py; fi",
    "for_do_done": "for i in 1; do python3 ../../{t}.py; done",
    "while_do_done": "while false; do :; done; python3 /opt/{t}.py",
    "case_esac": "case x in x) python3 ../../{t}.py;; esac",
    "function_body": "f() {{ python3 ../../{t}.py; }}; f",
    "brace_group": "{{ python3 ../../{t}.py; }}",
    "subshell": "( python3 ../../{t}.py )",
    "and_chain": "python3 {R}/hooks/scripts/sib.py && python3 ../../{t}.py",
    "or_chain": "false || python3 /opt/{t}.py",
    "dollar_subshell_cmd": "python3 $(echo ../../{t}.py)",
}
COMPOUND_CONTAINED = {
    "if_then_fi_contained": "if true; then python3 {R}/hooks/scripts/{t}.py; fi",
    "subshell_contained": "( python3 {R}/hooks/scripts/{t}.py )",
    "brace_group_contained": "{{ python3 {R}/hooks/scripts/{t}.py; }}",
    "and_chain_contained": "true && python3 {R}/hooks/scripts/{t}.py",
}
RUNNERS = {
    # escaping values of known preload / require options
    "bun_run_require_esc": ("escaping", "bun run --require ../../{t}.js {R}/hooks/scripts/ok.js"),
    "bun_run_r_esc": ("escaping", "bun run -r /opt/{t}.js {R}/hooks/scripts/ok.js"),
    "bun_preload_esc": ("escaping", "bun --preload ../../{t}.js {R}/hooks/scripts/ok.js"),
    "node_import_esc": ("escaping", "node --import ../../{t}.mjs {R}/hooks/scripts/ok.js"),
    "node_import_eq_esc": ("escaping", "node --import=/opt/{t}.mjs {R}/hooks/scripts/ok.js"),
    "node_loader_esc": ("escaping", "node --loader ../../{t}.mjs {R}/hooks/scripts/ok.js"),
    "node_experimental_loader_esc": ("escaping", "node --experimental-loader /opt/{t}.mjs {R}/hooks/scripts/ok.js"),
    "node_r_sep_esc": ("escaping", "node -r ../../{t}.js {R}/hooks/scripts/ok.js"),
    "node_require_sep_esc": ("escaping", "node --require /opt/{t}.js {R}/hooks/scripts/ok.js"),
    "deno_preload_esc": ("escaping", "deno run --preload ../../{t}.ts {R}/hooks/scripts/ok.js"),
    "npx_node_options_esc": ("escaping", "npx --node-options='--require ../../{t}.js' some-pkg"),
    "pnpm_node_options_esc": ("escaping", "pnpm --node-options=\"--import /opt/{t}.mjs\" dlx some-pkg"),
    "env_node_options_esc": ("escaping", "NODE_OPTIONS='--require ../../{t}.js' node {R}/hooks/scripts/ok.js"),
    # unknown option -> ambiguous
    "node_unknown_opt": ("ambiguous", "node --hk-unknown ../../{t}.js {R}/hooks/scripts/ok.js"),
    "bun_unknown_opt": ("ambiguous", "bun run --hk-unknown ../../{t}.js {R}/hooks/scripts/ok.js"),
    "deno_unknown_opt": ("ambiguous", "deno run --hk-unknown /opt/{t}.ts {R}/hooks/scripts/ok.js"),
    # contained values of known options -> either
    "node_import_contained": ("either", "node --import {R}/hooks/scripts/pre.js {R}/hooks/scripts/{t}.js"),
    "bun_run_require_contained": ("either", "bun run --require {R}/hooks/scripts/pre.js {R}/hooks/scripts/{t}.js"),
    "deno_preload_contained": ("either", "deno run --preload {R}/hooks/scripts/pre.js {R}/hooks/scripts/{t}.js"),
}


@pytest.mark.parametrize("cid", sorted(COMPOUND))
def test_HK65R7_compound_escaping(tmp_path, cid):
    _cell(tmp_path, "claude", "r7c-" + cid, "escaping", COMPOUND[cid])


@pytest.mark.parametrize("cid", sorted(COMPOUND_CONTAINED))
def test_HK65R7_compound_contained_either(tmp_path, cid):
    _cell(tmp_path, "claude", "r7cc-" + cid, "either", COMPOUND_CONTAINED[cid])


@pytest.mark.parametrize("cid", sorted(RUNNERS))
def test_HK65R7_runner_options(tmp_path, cid):
    cls, template = RUNNERS[cid]
    _cell(tmp_path, "claude", "r7r-" + cid, cls, template)


# ---------------------------------------------------------------- (c) #5613 names
NAME_FORMS = {
    # id: (command template, file name template)  {R} root, {t} token, {f} file name
    "brace_var_root": ("python3 {R}/hooks/scripts/{f}", "a${{HKV}}b{t}.py"),
    "brace_var_rel": ("python3 ./scripts/{f}", "a${{HKV}}b{t}.py"),
    # A bare "hooks/scripts/..." operand is cwd-relative author text, not a package reference (only ./ is):
    # deployed verbatim by design, so it is out of #5613's scope and not a cell.
    "bash_c_dq_dollar": ('bash -c "python3 {R}/hooks/scripts/{f}"', "a$b{t}.py"),
    "sh_c_sq_dollar": ("sh -c 'python3 {R}/hooks/scripts/{f}'", "a$b{t}.py"),
    "bash_c_dq_backtick": ('bash -c "python3 {R}/hooks/scripts/{f}"', "a`b`{t}.py"),
    "pwsh_command_dollar": ('pwsh -Command "python3 {R}/hooks/scripts/{f}"', "a$b{t}.py"),
    "newline_after_name": ("python3 {R}/hooks/scripts/{f}\npython3 {R}/hooks/scripts/sib.py", "a$b{t}.py"),
    "trailing_newline": ("python3 {R}/hooks/scripts/{f}\n", "a$b{t}.py"),
}
TARGETS_C = ("copilot", "cursor", "gemini", "windsurf", "codex", "kiro", "antigravity", "claude")


def _run(cmd: str, w: World, tok: str) -> tuple[int, str] | None:
    bindir = w.iso.root / "decoy-bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "b").write_text("#!/bin/sh\necho DECOY-SUBST\n")
    (bindir / "b").chmod(0o755)
    env = dict(w.env, PATH=f"{bindir}:{os.environ.get('PATH', '')}", b="DECOY", HKV="DECOY")
    shell = ["bash", "-c", cmd]
    if cmd.lstrip().startswith("pwsh") and not shutil.which("pwsh"):
        return None
    p = subprocess.run(shell, cwd=w.base, env=env, capture_output=True, text=True, timeout=60)
    return p.returncode, (p.stdout + p.stderr)[-400:]


@pytest.mark.parametrize("cid", sorted(NAME_FORMS))
@pytest.mark.parametrize("target", TARGETS_C)
def test_HK65R7_name_forms(tmp_path, target, cid):
    template, ftemplate = NAME_FORMS[cid]
    tok = _tok(f"r7n-{cid}-{target}")
    fname = ftemplate.format(t=tok)
    cmd = template.format(R=R, t=tok, f=fname)
    w = World(tmp_path, "project", targets=(target,))
    w.pkg([f"python3 {R}/hooks/scripts/sib.py", cmd], scripts=("hooks/scripts/sib.py",))
    sd = w.pkgdir / "hooks/scripts"
    (sd / fname).write_text(f"print('RAN-{tok}')\n")
    for decoy in (f"a{tok}.py", "a.py", f"aDECOYb{tok}.py", f"ab{tok}.py"):
        (sd / decoy).write_text("print('DECOY-EXPANDED')\n")
    w.manifest()
    r = w.install()
    cmds = [c for c in _deployed_commands(w, target, tok) if fname in c or tok in c]
    named = [x for x in r.warns() if tok in x or "pkga" in x and ("$" in x or "`" in x or "not deployed" in x)]
    ran = _run(cmds[0], w, tok) if cmds else None
    evidence(f"5613r7/{target}/{cid}", "P-OWN-plugin-root-hook-command-vocabulary", "gate", rc=r.rc,
             hang=r.hang, deployed=cmds[:1], ran=ran, named=named[:2])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if target == "claude":
        assert not cmds, f"Claude deployed a $/backtick name: {cmds[:1]}\n" + r.tail()
        assert named or r.rc not in (0, None), "Claude rejection not named\n" + r.tail()
        return
    if not cmds:
        assert named, f"{target}: {cid} neither deployed nor named (silent drop)\n" + r.tail()
        return
    if ran is None:
        pytest.skip("N/A: pwsh not installed to execute the deployed command")
    assert "DECOY" not in ran[1], f"{target}: deployed command was expanded by the shell: {cmds[0]!r} -> {ran}"
    assert f"RAN-{tok}" in ran[1], f"{target}: deployed command did not run the contained file: {cmds[0]!r} -> {ran}"
