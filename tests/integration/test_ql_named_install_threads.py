"""QL probe only (never merged): Copilot threads T1/T2 on train A #5614 (#5562, #5555)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.integration._mcp_chain_kit import Chain, stdio_server

pytestmark = [pytest.mark.integration, pytest.mark.requires_apm_binary]

_POLICY = (
    "name: acme\nversion: 1.0.0\nenforcement: block\n"
    "mcp:\n  deny: ['root-*']\n  transport:\n    allow: [stdio]\n  self_defined: allow\n"
)


def _skill_package(root: Path, name: str, mcp: list[dict] | None = None) -> Path:
    manifest: dict = {"name": name, "version": "1.0.0"}
    if mcp:
        manifest["dependencies"] = {"mcp": mcp}
    skill = root / ".apm" / "skills" / name / "SKILL.md"
    skill.parent.mkdir(parents=True, exist_ok=True)
    (root / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    skill.write_text(f"---\nname: {name}\ndescription: {name} skill\n---\n\nTest.\n", "utf-8")
    return root


def _tree(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and not p.is_symlink()
    }


def _changed(before, after) -> list[str]:
    return sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))


def _evidence(cell, args, result, before, after, chain) -> str:
    out = " ".join((result.stdout + result.stderr).split())
    codex = chain.project / ".codex" / "config.toml"
    line = (
        f"EVIDENCE cell={cell} args={list(args)} exit={result.returncode} "
        f"changed={_changed(before, after)} codex={codex.read_text('utf-8') if codex.exists() else None!r} "
        f"lock_mcp={chain.lock().get('mcp_servers') if (chain.project / 'apm.lock.yaml').exists() else None} "
        f"out={out[:1500]}"
    )
    print(line)
    return line


@pytest.mark.parametrize("dry_run", [False, True], ids=["install", "dry-run"])
def test_t1_named_skill_install_ignores_a_policy_denied_deferred_root_server(
    tmp_path: Path, apm_binary_path: Path, dry_run: bool
) -> None:
    """T1: root declares root-srv (unlocked, denied by policy); `apm install <skill-pkg>` must not judge it."""
    chain = Chain(tmp_path / "t1", apm_binary_path, dirs=(".codex",))
    chain.seed_org_policy(_POLICY)
    chain.write_manifest([stdio_server("root-srv", "root")])
    plain = _skill_package(chain.isolated.work_root / "pkgs" / "plain", "plain")
    args = ("install", str(plain), "--target", "codex", *(("--dry-run",) if dry_run else ()))
    before = _tree(chain.project)
    result = chain.run(*args)
    after = _tree(chain.project)
    line = _evidence("T1-dry" if dry_run else "T1", args, result, before, after, chain)
    out = result.stdout + result.stderr
    assert result.returncode == 0, line
    assert "root-srv" not in out, line
    if not dry_run:
        assert (chain.project / ".agents" / "skills" / "plain" / "SKILL.md").is_file(), line


@pytest.mark.parametrize("trust", [False, True], ids=["parked", "admitted-control"])
def test_t2_named_install_keeps_root_first_for_a_server_the_package_also_declares(
    tmp_path: Path, apm_binary_path: Path, trust: bool
) -> None:
    """T2: root and the named package both declare `shared`; root-first writes the root config.

    Parked (no --trust-transitive-mcp) must behave like the admitted control.
    """
    chain = Chain(tmp_path / ("t2-trust" if trust else "t2"), apm_binary_path, dirs=(".codex",))
    chain.write_manifest([stdio_server("shared", "root-cfg")])
    owned = _skill_package(
        chain.isolated.work_root / "pkgs" / "owned", "owned", [stdio_server("shared", "pkg-cfg")]
    )
    args = ("install", str(owned), "--target", "codex", "--no-policy",
            *(("--trust-transitive-mcp",) if trust else ()))
    before = _tree(chain.project)
    result = chain.run(*args)
    after = _tree(chain.project)
    line = _evidence("T2-trust" if trust else "T2-parked", args, result, before, after, chain)
    codex = chain.project / ".codex" / "config.toml"
    text = codex.read_text("utf-8") if codex.exists() else ""
    assert result.returncode == 0, line
    assert "[mcp_servers.shared]" in text, line
    assert "root-cfg" in text and "pkg-cfg" not in text, line
