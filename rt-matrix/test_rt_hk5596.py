"""#5596 / #5609 cells: an unparseable user-owned hook or MCP config is refused by name; a BOM is kept.

Hook config (.claude/settings.json, project scope) x {bom_valid, malformed, bom_malformed} x
{install, reinstall, drop_hooks, uninstall}:
  bom_valid     : READ (not refused), exit 0, written back WITH the BOM, user keys intact, APM entry
                  present after install/reinstall and gone after drop/uninstall.
  malformed /   : refused, exit != 0, the config path named, bytes identical.
  bom_malformed
MCP config at -g (cursor mcp.json, codex config.toml, copilot mcp-config.json, claude .claude.json) x
{bom_valid, malformed} x {install, remove}: the same oracles; TOML has no BOM case.
Promise: P-LAW-ownership.preserve_unowned (+ P-LAW-transaction.failed_command_preserves_state).
"""

from __future__ import annotations

import json

import pytest

from hk_harness import World, evidence, read_bytes
from test_rt_hkmcp import SRV, _manifest, _probe, _world

BOM = b"\xef\xbb\xbf"
USER = {"model": "x", "permissions": {"allow": ["Bash(ls)"]}}
VARIANTS = {
    "bom_valid": BOM + json.dumps(USER, indent=2).encode() + b"\n",
    "malformed": b'{"model": "x",}\n',
    "bom_malformed": BOM + b'{"model": "x",}\n',
}
PROMISE = "P-LAW-ownership.preserve_unowned"


def _user_kept(b: bytes | None) -> bool:
    try:
        doc = json.loads((b or b"").decode("utf-8-sig"))
    except ValueError:
        return False
    return all(doc.get(k) == v for k, v in USER.items())


@pytest.mark.parametrize("phase", ["install", "reinstall", "drop_hooks", "uninstall"])
@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_HK96_hook_config(tmp_path, variant, phase):
    w = World(tmp_path, "project")
    w.hooked()
    w.manifest()
    cfg = w.cfg()
    if phase == "install":
        cfg.write_bytes(VARIANTS[variant])
    else:
        cfg.write_bytes(BOM + json.dumps(USER, indent=2).encode() + b"\n" if variant == "bom_valid"
                        else json.dumps(USER, indent=2).encode() + b"\n")
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
        if variant != "bom_valid":
            cfg.write_bytes(VARIANTS[variant])  # the user breaks the file after APM's first write
    before = cfg.read_bytes()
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
    after = read_bytes(cfg)
    named = ".claude/settings.json" in r.text
    evidence(f"5596/hook/{variant}/{phase}", PROMISE, "gate", rc=r.rc, hang=r.hang, named=named,
             identical=after == before, bom=bool(after and after.startswith(BOM)), user_kept=_user_kept(after),
             apm=bool(after and b"pkga.py" in after), warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if variant == "bom_valid":
        assert r.rc == 0, "a valid BOM config was refused\n" + r.tail()
        assert after is not None and after.startswith(BOM), "the BOM was dropped on write-back\n" + r.tail()
        assert _user_kept(after), "user keys changed\n" + r.tail()
        want_apm = phase in ("install", "reinstall")
        assert (b"pkga.py" in after) is want_apm, f"APM entry {'missing' if want_apm else 'left'}\n" + r.tail()
    else:
        assert r.rc not in (0, None) and named, "unparseable config not refused by name\n" + r.tail()
        assert after == before, "unparseable user config was rewritten\n" + r.tail()


MCP_TARGETS = ("cursor", "codex", "copilot", "claude")


@pytest.mark.parametrize("phase", ["install", "remove"])
@pytest.mark.parametrize("variant", ["bom_valid", "malformed"])
@pytest.mark.parametrize("target", MCP_TARGETS)
def test_HK96_mcp_config(tmp_path, target, variant, phase):
    rel, rp = _probe(tmp_path, "user", target)
    if rel is None:
        pytest.skip(f"N/A: install -g wrote no MCP config for {target} (rc={rp.rc})")
    toml = rel.suffix == ".toml"
    if toml and variant == "bom_valid":
        pytest.skip("N/A: no BOM case for TOML")
    w = _world(tmp_path, "user", target)
    cfg = w.base / rel
    cfg.parent.mkdir(parents=True, exist_ok=True)
    good = (b'[mcp_servers.user_srv]\ncommand = "user-cmd"\n' if toml else
            BOM * (variant == "bom_valid") + b'{\n  "mcpServers": {\n    "user-srv": {"command": "user-cmd"}\n  }\n}\n')
    bad = b'[mcp_servers.user_srv\ncommand = \n' if toml else b'{"mcpServers": {"user-srv": {"command": "x"},}}\n'
    _manifest(w, target)
    if phase == "install":
        cfg.write_bytes(good if variant == "bom_valid" else bad)
    else:
        cfg.write_bytes(good)
        r0 = w.install()
        assert r0.rc == 0, r0.tail()
        if variant == "malformed":
            cfg.write_bytes(bad)
        _manifest(w, target, with_server=False)
    before = cfg.read_bytes()
    r = w.install()
    after = read_bytes(cfg)
    named = str(rel) in r.text or rel.name in r.text
    has_srv = bool(after and SRV.encode() in after)
    evidence(f"5596/mcp/{target}/{variant}/{phase}", PROMISE, "gate", rel=str(rel), rc=r.rc, hang=r.hang,
             named=named, identical=after == before, bom=bool(after and after.startswith(BOM)), has_srv=has_srv,
             warns=r.warns()[:3])
    assert not r.hang and "Traceback" not in r.text, r.tail()
    if variant == "bom_valid":
        assert r.rc == 0, "a valid BOM MCP config was refused\n" + r.tail()
        assert after is not None and after.startswith(BOM), "the BOM was dropped on write-back\n" + r.tail()
        assert b"user-srv" in after, "user's own server lost\n" + r.tail()
        assert has_srv is (phase == "install"), "APM server state wrong\n" + r.tail()
    else:
        assert r.rc not in (0, None) and named, "unparseable MCP config not refused by name\n" + r.tail()
        assert after == before, "unparseable MCP config was rewritten\n" + r.tail()
