"""MCP config links (REGENT ruling for #5598 next head).

At -g, a user-owned dotfiles link at an MCP config (~/.cursor/mcp.json, ~/.codex/config.toml,
~/.copilot/mcp-config.json, ~/.claude.json, VS Code when -g supports it) is written THROUGH: the
link object stays (lstat ino + readlink), the target gains APM's server, the user's own server is
kept, and uninstall removes only APM's server. Never os.replace onto the link.
Project twin: a committed link at the project MCP config is refused by name, exit != 0, no write.
Layouts: file link, chain (link -> link -> file), relative link.
Promise: P-LAW-links.preserve_user_links (with P-LAW-links.scope_policy at head).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from hk_harness import World, evidence, lstate, read_bytes

PROMISE = "P-LAW-links.preserve_user_links"
SRV = "hkmcp-srv"
TARGETS = ("cursor", "codex", "copilot", "claude", "vscode")
LAYOUTS = ("file", "chain", "relative")
USER_JSON = b'{\n  "mcpServers": {\n    "user-srv": {\n      "command": "user-cmd"\n    }\n  }\n}\n'
USER_TOML = b'[mcp_servers.user_srv]\ncommand = "user-cmd"\n'


def _manifest(w: World, target: str, with_server: bool = True) -> None:
    lines = ["name: p", "version: 1.0.0", f"targets: [{target}]", "dependencies:"]
    if with_server:
        lines += ["  mcp:", f"    - name: {SRV}", "      registry: false", "      transport: stdio",
                  "      command: hkmcp-cmd"]
    else:
        lines += ["  mcp: []"]
    w.mroot.mkdir(parents=True, exist_ok=True)
    (w.mroot / "apm.yml").write_text("\n".join(lines) + "\n")


def _world(tmp: Path, scope: str, target: str) -> World:
    w = World(tmp, scope, targets=(), mkdirs=False)
    for d in (".cursor", ".codex", ".copilot", ".vscode", ".claude"):
        (w.base / d).mkdir(exist_ok=True)
    w.env["CODEX_HOME"] = str(w.home / ".codex")
    w.env["COPILOT_HOME"] = str(w.home / ".copilot")
    return w


def _find(w: World, needle: str) -> Path | None:
    for dp, dn, fn in os.walk(w.base):
        dn[:] = [d for d in dn if d not in (".apm", "apm_modules", ".cache")]
        for f in fn:
            p = Path(dp) / f
            b = read_bytes(p)
            if b is not None and needle.encode() in b and p.suffix in (".json", ".toml"):
                return p
    return None


def _probe(tmp: Path, scope: str, target: str):
    w = _world(tmp / "probe", scope, target)
    _manifest(w, target)
    r = w.install()
    cfg = _find(w, SRV)
    return (cfg.relative_to(w.base) if cfg else None), r


def _link(w: World, rel: Path, layout: str):
    cfg = w.base / rel
    real = w.dot / f"real{rel.suffix}"
    real.write_bytes(USER_TOML if rel.suffix == ".toml" else USER_JSON)
    cfg.parent.mkdir(parents=True, exist_ok=True)
    if cfg.exists() or cfg.is_symlink():
        cfg.unlink()
    if layout == "file":
        os.symlink(real, cfg)
    elif layout == "chain":
        os.symlink(real, w.dot / f"hop{rel.suffix}")
        os.symlink(w.dot / f"hop{rel.suffix}", cfg)
    else:
        os.symlink(os.path.relpath(real, cfg.parent), cfg)
    return cfg, real


def _user_kept(b: bytes | None) -> bool:
    return b is not None and (b"user-srv" in b or b"user_srv" in b)


@pytest.mark.parametrize("phase", ["install", "uninstall"])
@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("target", TARGETS)
def test_HKMCP_user_link_write_through(tmp_path, target, layout, phase):
    rel, rp = _probe(tmp_path, "user", target)
    if rel is None:
        pytest.skip(f"N/A: install -g wrote no MCP config for {target} (rc={rp.rc})")
    w = _world(tmp_path, "user", target)
    _manifest(w, target)
    cfg, real = _link(w, rel, layout)
    before = lstate(cfg)
    r = w.install()
    steps = [r]
    if phase == "uninstall":
        _manifest(w, target, with_server=False)
        steps.append(w.install())
    last = steps[-1]
    body = read_bytes(real)
    has_srv = body is not None and SRV.encode() in body
    evidence(f"mcp/user/{target}/{layout}/{phase}", PROMISE, "gate", rel=str(rel), rcs=[s.rc for s in steps],
             link_before=before, link_after=lstate(cfg), real=lstate(real), has_srv=has_srv,
             user_kept=_user_kept(body), warns=last.warns()[:3])
    for s in steps:
        assert not s.hang and s.rc == 0, s.tail()
    assert lstate(cfg) == before, f"MCP config link replaced: {before} -> {lstate(cfg)}\n" + last.tail()
    assert lstate(real)["kind"] == "file", f"link target is not a regular file: {lstate(real)}"
    assert _user_kept(body), "user's own MCP server lost\n" + last.tail()
    if phase == "install":
        assert has_srv, "APM's server was not written through the link\n" + last.tail()
    else:
        assert not has_srv, "APM's server left after it was removed from apm.yml\n" + last.tail()


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("target", TARGETS)
def test_HKMCP_project_link_refused(tmp_path, target, layout):
    rel, rp = _probe(tmp_path, "project", target)
    if rel is None:
        pytest.skip(f"N/A: project install wrote no MCP config for {target} (rc={rp.rc})")
    w = _world(tmp_path, "project", target)
    _manifest(w, target)
    cfg, real = _link(w, rel, layout)
    before, real_before = lstate(cfg), read_bytes(real)
    r = w.install()
    named = r.rc not in (0, None) and str(rel) in r.text or any(str(rel) in x for x in r.warns())
    evidence(f"mcp/project/{target}/{layout}", PROMISE, "gate", rel=str(rel), rc=r.rc, hang=r.hang,
             link_after=lstate(cfg), changed=read_bytes(real) != real_before, named=named, warns=r.warns()[:3])
    assert not r.hang, r.tail()
    assert lstate(cfg) == before, "committed MCP config link replaced\n" + r.tail()
    assert read_bytes(real) == real_before, "wrote through a committed MCP config link\n" + r.tail()
    assert r.rc not in (0, None) and named, "project MCP config link not refused by name\n" + r.tail()
