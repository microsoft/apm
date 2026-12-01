"""Diagnostic (no oracle change): why -g uninstall keeps an entry running p's script at #5717 push 3 on Linux.
Prints other_scope_owner / executed_paths in-process at the head, then runs uninstall -g from HOME and from a
neutral cwd. Separates N1 (executed_paths) from N2 (shared-scope skip). Head-only."""

from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest
from test_rt5541 import P, out
from test_rt_ih import RUNS_MARK, _find, _swap

DIAG = r"""
import json, sys
from pathlib import Path
res = {}
try:
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none
    from apm_cli.integration import hook_shared_scope as h
    ut = scoped_profile_or_none(KNOWN_TARGETS["claude"], user_scope=True)
    cfg = Path(sys.argv[1])
    res["home"] = str(Path.home())
    res["cwd"] = str(Path.cwd())
    try:
        res["other_cfg"] = str(h._other_scope_config(ut, cfg, user_scope=True))
    except Exception as e:
        res["other_cfg"] = repr(e)
    o = h.other_scope_owner(ut, cfg, user_scope=True)
    res["shared"] = o is not h.NO_SHARED_OWNER
    res["owner"] = repr(o)[:700]
    try:
        res["other_lock_owner"] = repr(h._lockfile_owner(h._other_scope_root(user_scope=True)))[:500]
    except Exception as e:
        res["other_lock_owner"] = repr(e)
except Exception as e:
    res["err"] = repr(e)
try:
    from apm_cli.install.hook_script_refs import executed_paths
    res["exec"] = sorted(executed_paths(sys.argv[2]))
except Exception as e:
    res["exec_err"] = repr(e)
print(json.dumps(res))
"""


@pytest.mark.parametrize("cwd_kind", ["home", "neutral"])
def test_IHD_global_runs_script(tmp_path, cwd_kind):
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    base, mroot, dep = p.iso.home, p.iso.config_root, str(p.pk / "pkga")
    p.manifest([dep], targets=("claude",), root=mroot)
    (base / ".claude").mkdir(parents=True, exist_ok=True)
    first = p.install("-g", cwd=base)
    assert first.returncode == 0, out(first)
    cfg = base / ".claude" / "settings.json"
    doc = json.loads(cfg.read_text())
    lst, i = _find(doc)[0]
    lst[i] = _swap(copy.deepcopy(lst[i]), True)
    cfg.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    command = next(h["command"] for h in lst[i]["hooks"])
    run_cwd = base if cwd_kind == "home" else p.proj
    diag = subprocess.run([sys.executable, "-c", DIAG, str(cfg), command], cwd=run_cwd, env=p.env,
                          capture_output=True, text=True, timeout=60)
    res = p.apm("uninstall", "-g", dep, cwd=run_cwd)
    text = res.stdout + res.stderr
    named = [ln.strip()[:260] for ln in text.splitlines() if ln.lstrip().startswith(("[!]", "[x]")) and RUNS_MARK in ln]
    print("EVIDENCE " + json.dumps({"cell": f"IHD-{cwd_kind}", "platform": sys.platform, "command": command,
                                    "diag": diag.stdout.strip()[-1500:] or diag.stderr[-600:],
                                    "exit": res.returncode, "named": named[:2]}))
    assert "Traceback" not in text, text[-800:]
    assert res.returncode == 1, "a user entry running the package's script must still refuse\n" + text[-600:]
