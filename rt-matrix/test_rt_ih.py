"""QL 11:2x (S27-B probe): a recorded hook (E, M); the user deletes it and adds an INDEPENDENT hook with the same E+M
and a different command. audit (text, json), uninstall, prune, reinstall, at project and -g, for claude and cursor.
Bar: the user's hook is byte-identical after every command; audit never calls it APM-owned; JSON valid; rc defined."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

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


# ---------------- QL 12:4x push 3: N1 (interpreter words dropped from provenance) and N4 (narrowed hook-config claims)

BASH_HOOK = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
    {"type": "command", "command": "/bin/bash ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/a.sh"}]}]}}


@pytest.mark.parametrize("variant", ["user_own_bash", "edited_pkg_script"])
@pytest.mark.parametrize("scope", ["project", "global"])
def test_IH_N1_interpreter_word_not_provenance(tmp_path, scope, variant):
    """p's entry runs `/bin/bash <deployed a.sh>`. user_own_bash: the user's `/bin/bash ~/my-hook.sh` in p's slot shares
    only the interpreter word: kept, named once, uninstall rc 0. edited_pkg_script: `/bin/bash <deployed a.sh> --flag`
    still runs p's script: claimed, uninstall refuses rc 1, named once."""
    p = P(tmp_path)
    d = p.pkg("pkga", None, raw=BASH_HOOK, filename="hooks-claude.json")
    (d / "hooks" / "scripts").mkdir(parents=True, exist_ok=True)
    (d / "hooks" / "scripts" / "a.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    g = ("-g",) if scope == "global" else ()
    base = p.iso.home if g else p.proj
    mroot = p.iso.config_root if g else p.proj
    dep = str(p.pk / "pkga") if g else "../../packages/pkga"
    p.manifest([dep], targets=("claude",), root=mroot)
    (base / ".claude").mkdir(parents=True, exist_ok=True)
    first = p.install(*g, cwd=base)
    cfg = base / ".claude" / "settings.json"
    doc = json.loads(cfg.read_text()) if cfg.exists() else {}
    hits = [h for h in _find_cmd(doc, "a.sh")]
    if first.returncode != 0 or not hits:
        pytest.skip("LIMITATION: the bash hook was not deployed: " + out(first)[-300:])
    hook = hits[0]
    deployed = hook["command"]
    hook["command"] = "/bin/bash ~/my-hook.sh" if variant == "user_own_bash" else f"{deployed} --flag"
    mark = "my-hook.sh" if variant == "user_own_bash" else "--flag"
    cfg.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    before = _user_entries(cfg, mark)
    res = p.apm("uninstall", *g, dep, cwd=base)
    text = res.stdout + res.stderr
    after = _user_entries(cfg, mark)
    named = [ln for ln in text.splitlines() if ln.lstrip().startswith(("[!]", "[x]")) and mark in ln]
    print("EVIDENCE " + json.dumps({"cell": f"IH-N1-{scope}-{variant}", "deployed": deployed, "exit": res.returncode,
                                    "identical": after == before, "named": len(named), "lines": [n.strip()[:220] for n in named][:2]}))
    assert "Traceback" not in text, text[-800:]
    assert before and after == before, f"user entry changed: {before} -> {after}"
    assert len(named) == 1, f"expected named once, got {len(named)}"
    if variant == "user_own_bash":
        assert res.returncode == 0, "an interpreter word alone claimed the user's hook\n" + text[-500:]
    else:
        assert res.returncode == 1, "an entry running the package's script was not claimed\n" + text[-500:]


def _find_cmd(o, needle):
    found = []
    if isinstance(o, dict):
        if isinstance(o.get("command"), str) and needle in o["command"]:
            found.append(o)
        for v in o.values():
            found += _find_cmd(v, needle)
    elif isinstance(o, list):
        for v in o:
            found += _find_cmd(v, needle)
    return found


@pytest.mark.parametrize("user_hook", [False, True])
def test_IH_N4_mcp_only_package_not_claimed(tmp_path, user_hook):
    """An MCP-only package (no hooks) deployed to claude, no sidecar: uninstall rc 0; a user hook in settings.json
    (when present) byte-identical and never refused."""
    p = P(tmp_path)
    d = p.pkg("mcponly", None)
    (d / "apm.yml").write_text("name: mcponly\nversion: 1.0.0\ndependencies:\n  mcp:\n"
                               "    - name: rt-local-server\n      registry: false\n      transport: stdio\n"
                               "      command: /bin/echo\n      args: [\"hi\"]\n", encoding="utf-8")
    p.manifest(["../../packages/mcponly"], targets=("claude",))
    (p.proj / ".claude").mkdir(parents=True, exist_ok=True)
    first = p.install("--trust-transitive-mcp")
    deployed = sorted(str(x.relative_to(p.proj)) for x in p.proj.rglob("*") if x.is_file() and "rt-local-server" in x.read_text(errors="ignore"))
    st = p.proj / ".claude" / "settings.json"
    if user_hook:
        doc = json.loads(st.read_text()) if st.exists() else {}
        doc.setdefault("hooks", {}).setdefault("PreToolUse", []).append(
            {"matcher": "Bash", "hooks": [{"type": "command", "command": USER_CMD}]})
        st.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    sidecar = p.proj / ".claude" / "apm-hooks.json"
    if sidecar.exists():
        sidecar.unlink()
    hook_before = _user_entries(st, USER_CMD) if user_hook else None
    res = p.apm("uninstall", "../../packages/mcponly")
    text = res.stdout + res.stderr
    after_hook = _user_entries(st, USER_CMD) if user_hook else None
    lock_rows = []
    print("EVIDENCE " + json.dumps({"cell": f"IH-N4-mcp-{'userhook' if user_hook else 'plain'}", "install_exit": first.returncode,
                                    "mcp_deployed_to": deployed, "exit": res.returncode,
                                    "user_hook_after": after_hook if after_hook is None else len(after_hook),
                                    "lines": [ln.strip()[:200] for ln in text.splitlines() if ln.lstrip().startswith(("[x]", "[!]")) and "Policy" not in ln][:3]}))
    assert first.returncode == 0, out(first)
    if not deployed:
        pytest.skip("LIMITATION: the MCP server was not deployed for claude")
    assert "Traceback" not in text, text[-800:]
    assert res.returncode == 0, "MCP-only package uninstall refused (hook config claimed)\n" + text[-600:]
    if user_hook:
        assert after_hook and after_hook == hook_before, "user hook changed by an MCP-only uninstall"


@pytest.mark.parametrize("scope", ["project", "global"])
def test_IH_N4_hooks_dropped_mcp_kept(tmp_path, scope):
    """pkga v1 ships a hook AND an MCP server; the user keeps a byte-identical twin of the hook; v2 drops the hook but
    keeps the MCP server (the row's exec_status stays deployed for the server). APM retires its entry and the
    sidecar; uninstall must not claim the hook config for the MCP executable: rc 0, twin kept, named once, its script
    byte-identical (no dangling script)."""
    p = P(tmp_path)
    mcp = ("dependencies:\n  mcp:\n    - name: rt-local-server\n      registry: false\n      transport: stdio\n"
           "      command: /bin/echo\n      args: [\"hi\"]\n")
    d = p.pkg("pkga", {"PreToolUse": [("Bash", "hooks/scripts/guard.py")]})
    (d / "apm.yml").write_text("name: pkga\nversion: 1.0.0\n" + mcp, encoding="utf-8")
    g = ("-g",) if scope == "global" else ()
    base = p.iso.home if g else p.proj
    mroot = p.iso.config_root if g else p.proj
    dep = str(p.pk / "pkga") if g else "../../packages/pkga"
    p.manifest([dep], targets=("claude",), root=mroot)
    (base / ".claude").mkdir(parents=True, exist_ok=True)
    first = p.install(*g, "--trust-transitive-mcp", cwd=base)
    st = base / ".claude" / "settings.json"
    doc = json.loads(st.read_text()) if st.exists() else {}
    hits = _find(doc)
    if first.returncode != 0 or not hits:
        pytest.skip("LIMITATION: v1 did not deploy: " + out(first)[-300:])
    lst, i = hits[0]
    lst.append(copy.deepcopy(lst[i]))  # the user's byte-identical twin
    st.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    d = p.pkg("pkga", None, version="1.1.0")
    (d / "apm.yml").write_text("name: pkga\nversion: 1.1.0\n" + mcp, encoding="utf-8")
    drop = p.install(*g, "--trust-transitive-mcp", cwd=base)
    lock_p = mroot / "apm.lock.yaml"
    import yaml as _y
    rows = (_y.safe_load(lock_p.read_text()) or {}).get("dependencies", []) if lock_p.exists() else []
    exec_status = [r.get("exec_status") for r in rows]
    twin_before = [json.dumps(e, sort_keys=True) for e in _find_entries(st)]
    scripts = {}
    for e in _find_entries(st):
        for h in e.get("hooks", []):
            c = h.get("command", "")
            path = c.split('"')[1] if '"' in c else c.split()[-1]
            path = path.replace("${CLAUDE_PROJECT_DIR}", str(p.proj)).replace("$HOME", str(p.iso.home))
            scripts[path] = Path(path).read_bytes() if Path(path).exists() else None
    res = p.apm("uninstall", *g, dep, cwd=base)
    text = res.stdout + res.stderr
    twin_after = [json.dumps(e, sort_keys=True) for e in _find_entries(st)]
    named = [ln for ln in text.splitlines() if ln.lstrip().startswith(("[!]", "[x]")) and "guard.py" in ln]
    dangling = [k for k, v in scripts.items() if v is None or not Path(k).exists() or Path(k).read_bytes() != v]
    print("EVIDENCE " + json.dumps({"cell": f"IH-N4-dropkeepmcp-{scope}", "drop_exit": drop.returncode, "exec_status": exec_status,
                                    "sidecar": (base / ".claude" / "apm-hooks.json").exists(), "exit": res.returncode,
                                    "twins_before": len(twin_before), "identical": twin_after == twin_before, "named": len(named),
                                    "dangling_or_changed": dangling, "lines": [n.strip()[:220] for n in named][:2]}))
    assert drop.returncode == 0, out(drop)
    assert "Traceback" not in text, text[-800:]
    assert res.returncode == 0, "the MCP executable claimed the hook config: uninstall refused\n" + text[-600:]
    assert twin_before and twin_after == twin_before, "user twin changed"
    assert len(named) == 1, f"expected the kept twin named once, got {len(named)}"
    assert not dangling, f"kept entry runs a missing/changed script: {dangling}"


def _find_entries(cfg):
    if not cfg.exists():
        return []
    doc = json.loads(cfg.read_text(encoding="utf-8"))
    return [e for e in doc.get("hooks", {}).get("PreToolUse", []) if "guard.py" in json.dumps(e)]
