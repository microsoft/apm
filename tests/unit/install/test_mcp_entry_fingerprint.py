"""The fingerprint APM records for a written MCP entry has one owner (#5911).

``MCPClientAdapter.managed_fingerprint`` (final) asks
``install.mcp.fingerprint.managed_fingerprint_of``; the (target, scope) row in
``mcp_env_reference`` decides what the fingerprint covers. These cells pin the
contract the lockfile and the write receipts rely on.
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

from apm_cli.adapters.client.base import MCPClientAdapter
from apm_cli.adapters.client.claude import ClaudeClientAdapter
from apm_cli.factory import ClientFactory
from apm_cli.mcp_env_reference import ENV_REFERENCES, masks_resolved_values

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-mcp-env-reference")]

_SRC = Path(__file__).resolve().parents[3] / "src" / "apm_cli"

ENTRY = {
    "command": "npx",
    "args": ["-y", "pkg", "--token=${HC_TOKEN}"],
    "env": {"API_KEY": "${HC_KEY}"},
}
# The digest an earlier release recorded for ENTRY on a row that writes references.
ENTRY_DIGEST = "sha256:3f0e8d716d637fce3afdc318a9519d5d2a6f05581d01086d630d89e478bf992e"


def _exact(entry: dict) -> str:
    encoded = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _adapters(tmp_path: Path, monkeypatch) -> list:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    adapters = []
    for target, scope in sorted(ENV_REFERENCES):
        try:
            adapter = ClientFactory.create_client(
                target, project_root=tmp_path, user_scope=scope == "user"
            )
        except ValueError:
            continue
        adapters.append(adapter)
    return adapters


def _masking(tmp_path: Path, monkeypatch) -> list:
    found = [a for a in _adapters(tmp_path, monkeypatch) if masks_resolved_values(a)]
    assert found, "the registry has a row whose entries a fingerprint masks"
    return found


@pytest.mark.parametrize("final", ["managed_fingerprint", "proves_managed_fingerprint"])
def test_an_adapter_cannot_redefine_the_fingerprint(final: str) -> None:
    with pytest.raises(TypeError, match=final):
        type("Override", (ClaudeClientAdapter,), {final: lambda self, *a: "sha256:" + "0" * 64})


def test_a_reference_row_fingerprint_is_the_exact_digest(tmp_path: Path) -> None:
    client = ClaudeClientAdapter(project_root=tmp_path)

    assert client.managed_fingerprint(ENTRY) == ENTRY_DIGEST
    edited = {**ENTRY, "args": ["-y", "pkg", "--token=${HC_OTHER}"]}
    assert client.managed_fingerprint(edited) != ENTRY_DIGEST


def test_a_masked_fingerprint_covers_shape_not_values(tmp_path: Path, monkeypatch) -> None:
    remote = {"serverUrl": "https://a.invalid/mcp?k=1", "headers": {"x-key": "one"}}
    for client in _masking(tmp_path, monkeypatch):
        base = client.managed_fingerprint(ENTRY)
        assert base.startswith("sha256r:") and base != _exact(ENTRY), client.target_name
        values = {
            "command": "uvx",
            "args": ["-x", "other", "--token=resolved"],
            "env": {"API_KEY": "resolved"},
        }
        assert client.managed_fingerprint(values) == base, client.target_name
        url = client.managed_fingerprint(remote)
        assert (
            client.managed_fingerprint(
                {"serverUrl": "https://b.invalid/mcp?k=2", "headers": {"x-key": "two"}}
            )
            == url
        ), client.target_name
        for structural in (
            {**ENTRY, "args": [*ENTRY["args"], "--extra"]},
            {**ENTRY, "env": {**ENTRY["env"], "EXTRA": "x"}},
            {**ENTRY, "type": "stdio"},
        ):
            assert client.managed_fingerprint(structural) != base, (client.target_name, structural)
        assert (
            client.managed_fingerprint({**remote, "headers": {"x-key": "one", "x-more": "1"}})
            != url
        ), client.target_name


def test_an_earlier_exact_fingerprint_proves_the_entry_once(tmp_path: Path, monkeypatch) -> None:
    for client in _masking(tmp_path, monkeypatch):
        legacy = _exact(ENTRY)

        assert client.proves_managed_fingerprint(ENTRY, legacy) is True
        assert client.proves_managed_fingerprint(ENTRY, client.managed_fingerprint(ENTRY)) is True
        assert client.managed_fingerprint(ENTRY) != legacy
        edited = {**ENTRY, "env": {"API_KEY": "edited"}}
        assert client.proves_managed_fingerprint(edited, legacy) is False


# -- one owner: no other module digests a native MCP entry ---------------------

_OWNER = "install/mcp/fingerprint.py"
# (module, function) pairs allowed to call the exact digest or sha256 directly.
_ALLOWED_DIGEST_CALLS = {
    (_OWNER, "_digest"),
    (_OWNER, "mcp_native_hash"),
    (_OWNER, "managed_fingerprint_of"),
    (_OWNER, "_legacy_fingerprint_proof"),
    # Kept claims in the retired Copilot / VS Code project files.
    ("install/mcp/retired_destinations.py", "_retired_receipt"),
    ("install/mcp/retired_destinations.py", "split_mcp_claims"),
    # A server-name digest for VS Code input ids, not an entry.
    ("adapters/client/vscode.py", "_vscode_argument_secret_input_id"),
    # A file-content digest for `apm list` copy comparison, not an entry.
    ("lens/inventory.py", "hash_at"),
}
_SCANNED = ("install/mcp/*.py", "integration/mcp_*.py", "adapters/client/*.py", "lens/*.py")


def _digest_calls() -> set[tuple[str, str]]:
    found = set()
    for pattern in _SCANNED:
        for path in sorted(_SRC.glob(pattern)):
            rel = path.relative_to(_SRC).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for func in ast.walk(tree):
                if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for node in ast.walk(func):
                    if isinstance(node, ast.Call):
                        callee = node.func
                        name = (
                            callee.attr
                            if isinstance(callee, ast.Attribute)
                            else getattr(callee, "id", "")
                        )
                        if name in {"sha256", "mcp_native_hash"}:
                            found.add((rel, func.name))
    return found


def test_only_the_fingerprint_owner_digests_an_entry() -> None:
    calls = _digest_calls()

    assert calls <= _ALLOWED_DIGEST_CALLS, sorted(calls - _ALLOWED_DIGEST_CALLS)
    assert (
        MCPClientAdapter.managed_fingerprint.__qualname__ == "FinalFingerprint.managed_fingerprint"
    )
