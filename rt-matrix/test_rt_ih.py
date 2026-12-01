"""QL 11:2x (S27-B probe): a recorded hook (E, M); the user deletes it and adds an INDEPENDENT hook with the same E+M
and a different command. audit (text, json), uninstall, prune, reinstall, at project and -g, for claude and cursor.
Bar: the user's hook is byte-identical after every command; audit never calls it APM-owned; JSON valid; rc defined."""

from __future__ import annotations

import copy
import json
import re

import pytest
from test_rt5541 import P, out

USER_CMD = "echo user-independent-hook"
TARGETS = {"claude": (".claude", "settings.json", "hooks-claude.json"), "cursor": (".cursor", "hooks.json", "hooks.json")}


RUNS_MARK = "--user-variant"


def _swap(o, runs_script=False):
    if isinstance(o, dict):
        return {k: _swap(v, runs_script) for k, v in o.items()}
    if isinstance(o, list):
        return [_swap(v, runs_script) for v in o]
    if isinstance(o, str) and "guard.py" in o:
        return f"{o} {RUNS_MARK}" if runs_script else USER_CMD
    return o


def _find(o, path=()):
    """(parent list, index) of every entry whose JSON mentions guard.py, at the deepest list level holding dicts."""
    hits = []
    if isinstance(o, list):
        for i, v in enumerate(o):
            if isinstance(v, dict) and "guard.py" in json.dumps(v) and ("matcher" in v or "command" in v or "hooks" in v):
                hits.append((o, i))
            else:
                hits += _find(v)
    elif isinstance(o, dict):
        for v in o.values():
            hits += _find(v)
    return hits


def _user_entries(cfg, mark=USER_CMD):
    if not cfg.exists():
        return None
    try:
        doc = json.loads(cfg.read_text(encoding="utf-8"))
    except ValueError:
        return "INVALID"
    found = []

    def walk(o):
        if isinstance(o, dict):
            if mark in json.dumps(o) and ("matcher" in o or "hooks" in o or "command" in o) and \
                    not any(isinstance(v, (dict, list)) and mark in json.dumps(v) and isinstance(v, dict) for v in o.values()):
                found.append(json.dumps(o, sort_keys=True))
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(doc)
    return found


@pytest.mark.parametrize("cmd", ["audit_text", "audit_json", "uninstall", "prune", "reinstall", "uninstall_runs_script"])
@pytest.mark.parametrize("scope", ["project", "global"])
@pytest.mark.parametrize("target", list(TARGETS))
def test_IH_independent_same_slot_hook(tmp_path, target, scope, cmd):
    runs = cmd == "uninstall_runs_script"
    mark = RUNS_MARK if runs else USER_CMD
    root, fname, hookfile = TARGETS[target]
    p = P(tmp_path)
    p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]}, filename=hookfile)
    g = ("-g",) if scope == "global" else ()
    base = p.iso.home if g else p.proj
    mroot = p.iso.config_root if g else p.proj
    dep = str(p.pk / "pkga") if g else "../../packages/pkga"
    p.manifest([dep], targets=(target,), root=mroot)
    (base / root).mkdir(parents=True, exist_ok=True)
    if g and cmd in ("audit_text", "audit_json", "prune"):
        pytest.skip("N/A: this command has no -g")
    first = p.install(*g, cwd=base)
    cfg = base / root / fname
    doc = json.loads(cfg.read_text()) if cfg.exists() else {}
    hits = _find(doc)
    if first.returncode != 0 or not hits:
        pytest.skip(f"LIMITATION: {target}/{scope} did not deploy the fixture hook: {out(first)[-300:]}")
    lst, i = hits[0]
    user = _swap(copy.deepcopy(lst[i]), runs)
    lst[i] = user  # delete the recorded entry, add the user's own hook in the same E+M slot
    cfg.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    before = _user_entries(cfg, mark)
    if cmd == "audit_text":
        res = p.apm("audit", *g, cwd=base)
    elif cmd == "audit_json":
        res = p.apm("audit", *g, "--format", "json", cwd=base)
    elif cmd in ("uninstall", "uninstall_runs_script"):
        res = p.apm("uninstall", *g, dep, cwd=base)
    elif cmd == "prune":
        p.manifest([], targets=(target,), root=mroot)
        res = p.apm("prune", *g, cwd=base)
    else:
        res = p.install(*g, cwd=base)
    text = res.stdout + res.stderr
    after = _user_entries(cfg, mark)
    json_ok = None
    owned_hits = []
    if cmd == "audit_json":
        try:
            data = json.loads(res.stdout)
            json_ok = True
            blob = json.dumps(data)
            owned_hits = [m.group(0)[:200] for m in re.finditer(r'[^{}]{0,160}user-independent-hook[^{}]{0,160}', blob)
                          if re.search(r"apm[-_ ]owned|apm-owned-entry", m.group(0), re.I)]
        except ValueError:
            json_ok = False
    else:
        owned_hits = [ln.strip()[:200] for ln in text.splitlines()
                      if "user-independent-hook" in ln and re.search(r"apm[-_ ]owned", ln, re.I)]
    print("EVIDENCE " + json.dumps({"cell": f"IH-{target}-{scope}-{cmd}", "exit": res.returncode, "before": len(before or []),
                                    "after": after if after == "INVALID" else len(after or []),
                                    "identical": after == before, "json_ok": json_ok, "owned_hits": owned_hits[:3],
                                    "lines": [ln.strip()[:200] for ln in text.splitlines()
                                              if ln.lstrip().startswith(("[x]", "[!]")) and "Policy" not in ln][:3]}))
    assert "Traceback" not in text, text[-800:]
    assert res.returncode is not None and res.returncode >= 0
    assert before and after == before, f"USER HOOK CHANGED/DELETED by {cmd}: before={before} after={after}"
    named = [ln for ln in text.splitlines() if ln.lstrip().startswith(("[!]", "[x]")) and mark in ln]
    print("EVIDENCE " + json.dumps({"cell": f"IH-{target}-{scope}-{cmd}-named", "named": len(named),
                                    "edited_word": any("edited" in ln.lower() for ln in named), "lines": [n.strip()[:220] for n in named][:3]}))
    if cmd == "uninstall":
        assert res.returncode == 0, "push 2: an independent user hook must not block uninstall\n" + text[-600:]
        assert len(named) == 1, f"the kept independent hook must be named once, got {len(named)}"
    if cmd == "uninstall_runs_script":
        assert res.returncode == 1, "a user entry running the package's script must still refuse\n" + text[-600:]
        assert len(named) == 1, f"expected the refused entry named once, got {len(named)}"
    if cmd == "reinstall":
        assert not any("edited" in ln.lower() for ln in named), f"reinstall still calls the independent hook edited: {named}"
    assert not owned_hits, f"audit classified the user's hook as APM-owned: {owned_hits}"
    if cmd == "audit_json":
        assert json_ok, "audit --format json emitted invalid JSON:\n" + res.stdout[:400]
