"""#5618 named-install policy gate (QL 21:4x): a denied MCP server is never written by a named install.

Matrix: named install x {root_only_denied, root_redeclares_dep, child_brings, transitive_trusted} x {install, dry_run}.
Oracle: no denied server in any target MCP config or the lock; the dry-run verdict equals the install verdict;
root_only_denied must NOT block (it is not part of the named set) and must not be configured.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(os.environ["RT_REPO"]).resolve()
sys.path.insert(0, str(REPO))
from tests.integration._mcp_chain_kit import Chain, stdio_server  # noqa: E402

POLICY = ("name: acme\nversion: 1.0.0\nenforcement: block\n"
          "mcp:\n  deny: ['evil-*']\n  transport:\n    allow: [stdio]\n  self_defined: allow\n")
TARGETS = ("claude", "cursor")
CASES = ["root_only_denied", "root_redeclares_dep", "child_brings", "transitive_trusted"]


def _binary() -> Path:
    env = os.environ.get("APM_BINARY_PATH")
    return Path(env) if env else Path(sys.executable).parent / "apm"


def _pkg(root: Path, name: str, mcp=None, apm=None) -> Path:
    manifest = {"name": name, "version": "1.0.0", "dependencies": {}}
    if mcp:
        manifest["dependencies"]["mcp"] = mcp
    if apm:
        manifest["dependencies"]["apm"] = apm
    skill = root / ".apm/skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text(f"---\nname: {name}\ndescription: {name}\n---\nb\n")
    (root / "apm.yml").write_text(yaml.safe_dump(manifest))
    return root


def _world(tmp: Path, case: str):
    chain = Chain(tmp, _binary(), dirs=(".claude", ".cursor"))
    chain.seed_org_policy(POLICY)
    pkgs = chain.isolated.work_root / "pkgs"
    root_mcp = [stdio_server("good-root", "good")]
    if case == "root_only_denied":
        named = _pkg(pkgs / "plain", "plain")
        root_mcp.append(stdio_server("evil-root", "evil"))
        denied = "evil-root"
    elif case == "root_redeclares_dep":
        named = _pkg(pkgs / "owned", "owned", mcp=[stdio_server("evil-shared", "pkg")])
        root_mcp.append(stdio_server("evil-shared", "root"))
        denied = "evil-shared"
    else:
        child = _pkg(pkgs / "child", "child", mcp=[stdio_server("evil-child", "child")])
        named = _pkg(pkgs / "parent", "parent", apm=[str(child)])
        denied = "evil-child"
    chain.write_manifest(root_mcp)
    return chain, named, denied


def _state(chain: Chain):
    return {t: sorted(chain.servers(t)) for t in TARGETS}, json.dumps(chain.lock(), sort_keys=True, default=str)


@pytest.mark.parametrize("case", CASES)
def test_PG_named_install_policy(tmp_path, case):
    flags = ["--target", ",".join(TARGETS)]
    if case == "transitive_trusted":
        flags.append("--trust-transitive-mcp")
    import subprocess
    dry_chain, named, denied = _world(tmp_path / "dry", case)
    # Raw subprocess: the dry-run's own duplicate-line output defect (I9) must not hide its verdict.
    dry = subprocess.run([str(_binary()), "install", str(named), "--dry-run", *flags], cwd=dry_chain.project,
                         env=dry_chain.env, capture_output=True, text=True, timeout=180)
    dry_state = _state(dry_chain)
    chain, named, denied = _world(tmp_path / "run", case)
    res = chain.run("install", str(named), *flags)
    servers, lock_text = _state(chain)
    out = res.stdout + res.stderr
    dout = dry.stdout + dry.stderr
    blocked = res.returncode != 0 and ("blocked by org policy" in out or "Policy violation" in out)
    dry_blocked = "would be blocked" in dout.lower() or (dry.returncode != 0 and "polic" in dout.lower())
    dup = sorted({ln.strip() for ln in dout.splitlines() if ln.lstrip().startswith("[")
                  and [x.strip() for x in dout.splitlines()].count(ln.strip()) > 1})
    print("EVIDENCE " + json.dumps({"cell": f"PG-{case}", "exit": res.rc if hasattr(res, "rc") else res.returncode,
          "dry_exit": dry.returncode, "blocked": blocked, "dry_blocked": dry_blocked, "servers": servers,
          "denied_in_lock": denied in lock_text, "dry_servers": dry_state[0], "dry_duplicate_lines": dup}))
    msgs = []
    for t, names in servers.items():
        if denied in names:
            msgs.append(f"denied server {denied} written to {t}")
    if denied in lock_text:
        msgs.append(f"denied server {denied} recorded in the lock")
    for t, names in dry_state[0].items():
        if names:
            msgs.append(f"dry-run wrote MCP config for {t}: {names}")
    if blocked != dry_blocked:
        msgs.append(f"dry-run verdict (would-block={dry_blocked}) != install verdict (blocked={blocked})")
    if dup:
        msgs.append(f"dry-run repeats status lines (I9): {dup}")
    if case == "root_only_denied":
        if res.returncode != 0:
            msgs.append(f"root-only denied server blocked a named install (exit {res.returncode})")
    else:
        if res.returncode == 0:
            msgs.append(f"denied {denied} in the named set did not block (exit 0)")
        elif res.returncode not in (1,):
            msgs.append(f"unexpected exit {res.returncode} (R81)")
    assert not msgs, "; ".join(msgs) + "\n" + out[-1500:]
