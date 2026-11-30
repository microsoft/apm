"""#5609 (#5596) delta: an unparseable or special user-owned config APM merges into is refused by name.

Hook merge configs (_MERGE_HOOK_TARGETS: claude, cursor, codex, gemini, antigravity, windsurf) and MCP configs
(cursor, codex TOML, copilot, claude, vscode) x scopes {project, -g, HOME root} x shapes
{malformed, truncated, array_root (TOML: wrong_type), dir}. Hook phases: install, reinstall, drop_hooks,
uninstall. MCP phases: install, remove.
Oracle: exit 1; the config path named on a [!]/[x] line; config, sidecar and lock bytes unchanged; no hang;
no Traceback / AttributeError / NoneType leak. The config path is discovered by a probe install per
(scope, target), so -g paths are whatever the CLI writes.
Promise: P-LAW-ownership.preserve_unowned (+ P-LAW-transaction.failed_command_preserves_state).
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hkmcp import SRV, _manifest, _world

PROMISE = "P-LAW-ownership.preserve_unowned"
USER = {"model": "x", "permissions": {"allow": ["Bash(ls)"]}}
JSON_SHAPES = {
    "malformed": b'{"model": "x",}\n',
    "truncated": b'{"model": "x", "permissions": {"allow": ["Ba',
    "array_root": b'[{"model": "x"}]\n',
}
TOML_SHAPES = {
    "malformed": b"[mcp_servers.user_srv\ncommand = \n",
    "truncated": b'[mcp_servers.user_srv]\ncommand = "user-c',
    "array_root": b"mcp_servers = 5\n",
}
SHAPES = ("malformed", "truncated", "array_root", "dir")
HOOK_TARGETS = ("claude", "cursor", "codex", "gemini", "antigravity", "windsurf")
MCP_TARGETS = ("cursor", "codex", "copilot", "claude", "vscode")
LEAKS = ("Traceback", "AttributeError", "NoneType")
_CACHE: dict = {}


def _hook_probe(tmp: Path, scope: str, target: str):
    key = ("hook", scope, target)
    if key not in _CACHE:
        w = World(tmp / "probe", scope, targets=(target,))
        w.hooked()
        w.manifest()
        r = w.install()
        found = None
        for dp, dn, fn in os.walk(w.base):
            dn[:] = [d for d in dn if d not in (".apm", "apm_modules", ".cache", "hooks", "scripts")]
            for f in fn:
                p = Path(dp) / f
                b = read_bytes(p)
                if b and b"pkga.py" in b and p.suffix == ".json" and p.name != "apm-hooks.json":
                    found = p.relative_to(w.base)
        _CACHE[key] = (found, r.rc)
    return _CACHE[key]


def _mcp_probe(tmp: Path, scope: str, target: str):
    key = ("mcp", scope, target)
    if key not in _CACHE:
        w = _world(tmp / "probe", scope, target)
        _manifest(w, target)
        r = w.install()
        found = None
        for dp, dn, fn in os.walk(w.base):
            dn[:] = [d for d in dn if d not in (".apm", "apm_modules", ".cache")]
            for f in fn:
                p = Path(dp) / f
                b = read_bytes(p)
                if b and SRV.encode() in b and p.suffix in (".json", ".toml") and "lock" not in p.name:
                    found = p.relative_to(w.base)
        _CACHE[key] = (found, r.rc)
    return _CACHE[key]


def _break(cfg: Path, shape: str, toml: bool) -> None:
    if cfg.is_dir() and not cfg.is_symlink():
        shutil.rmtree(cfg)
    elif cfg.exists() or cfg.is_symlink():
        cfg.unlink()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if shape == "dir":
        cfg.mkdir()
        (cfg / "keep.txt").write_text("user\n")
    else:
        cfg.write_bytes((TOML_SHAPES if toml else JSON_SHAPES)[shape])


def _state(cfg: Path, extra: list[Path]) -> dict:
    out = {}
    for p in [cfg, *extra]:
        if p.is_dir() and not p.is_symlink():
            out[str(p)] = sorted((str(q.relative_to(p)), q.read_bytes()) for q in p.rglob("*") if q.is_file())
        else:
            out[str(p)] = read_bytes(p)
    return out


def _named(r, cfg: Path, rel: Path) -> tuple[bool, bool]:
    lines = [ln for ln in r.text.splitlines() if "[!]" in ln or "[x]" in ln or "Refusing" in ln or "Error" in ln]
    on_line = any(str(rel) in ln or str(cfg) in ln for ln in lines)
    absolute = str(cfg) in r.text
    return on_line, absolute


def _judge(cell: str, r, cfg: Path, rel: Path, before: dict, after: dict) -> None:
    on_line, absolute = _named(r, cfg, rel)
    leak = [x for x in LEAKS if x in r.text]
    evidence(cell, PROMISE, "gate", rc=r.rc, hang=r.hang, named=on_line, absolute=absolute,
             unchanged=after == before, leak=leak, warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert not leak, f"internal error text leaked: {leak}\n" + r.tail()
    assert after == before, "config / sidecar / lock state changed\n" + r.tail()
    assert r.rc == 1, f"expected exit 1, got {r.rc}\n" + r.tail()
    assert on_line, f"{rel} not named on a refusal line\n" + r.tail()


@pytest.mark.parametrize("phase", ["install", "reinstall", "drop_hooks", "uninstall"])
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("target", HOOK_TARGETS)
@pytest.mark.parametrize("scope", ["project", "user", "home_root"])
def test_HK09_hook_config(tmp_path, scope, target, shape, phase):
    rel, prc = _hook_probe(tmp_path, scope, target)
    if rel is None:
        pytest.skip(f"N/A: no {target} hook config deployed at {scope} (probe rc={prc})")
    w = World(tmp_path, scope, targets=(target,))
    w.hooked()
    w.manifest()
    cfg = w.base / rel
    if phase != "install":
        cfg.parent.mkdir(parents=True, exist_ok=True)
        doc = {"version": 1, "hooks": {}} if target == "cursor" else USER
        cfg.write_text(json.dumps(doc, indent=2) + "\n")
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
    _break(cfg, shape, toml=False)
    extra = [w.lock(), cfg.parent / "apm-hooks.json"]
    before = _state(cfg, extra)
    if phase == "reinstall":
        w.pkg(["python3 ${CLAUDE_PLUGIN_ROOT}/hooks/scripts/pkga.py --v2"], version="1.1.0")
        r = w.install()
    elif phase == "drop_hooks":
        w.pkg(None, version="1.1.0")
        r = w.install()
    elif phase == "uninstall":
        r = w.uninstall()
    else:
        r = w.install()
    _judge(f"5609/hook/{scope}/{target}/{shape}/{phase}", r, cfg, rel, before, _state(cfg, extra))


@pytest.mark.parametrize("phase", ["install", "remove"])
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("target", MCP_TARGETS)
@pytest.mark.parametrize("scope", ["project", "user", "home_root"])
def test_HK09_mcp_config(tmp_path, scope, target, shape, phase):
    rel, prc = _mcp_probe(tmp_path, scope, target)
    if rel is None:
        pytest.skip(f"N/A: no {target} MCP config at {scope} (probe rc={prc})")
    toml = rel.suffix == ".toml"
    w = _world(tmp_path, scope, target)
    cfg = w.base / rel
    _manifest(w, target)
    if phase == "remove":
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
        _manifest(w, target, with_server=False)
    _break(cfg, shape, toml)
    extra = [w.lock()]
    before = _state(cfg, extra)
    r = w.install()
    _judge(f"5609/mcp/{scope}/{target}/{shape}/{phase}", r, cfg, rel, before, _state(cfg, extra))
