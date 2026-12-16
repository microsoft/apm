"""Claude user scope writes ${VAR} MCP references like project scope (#5883).

Promises, driven through the installed CLI in an isolated HOME with fake values:

* C1: ``apm install -g`` writes ``${VAR}`` references into ``~/.claude.json``
  and no value read from the environment lands in any file of the scenario.
* C2: the next plain ``apm install -g`` rewrites an APM-managed entry an
  earlier release wrote with resolved values, keeps hand-authored keys and
  top-level keys byte-identical, and a converged re-run changes no bytes.
* C3: authored literals keep their bytes; a ``${VAR:-default}`` header is
  written verbatim and an unset variable with a default is not warned about.
* C4: project scope (``.mcp.json``) is unchanged.
* C5: every other user-scope MCP target writes the same bytes as before.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml

from apm_cli.factory import ClientFactory
from apm_cli.install.mcp.ownership import mcp_native_hash
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.mcp_env_reference import ENV_REFERENCES
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-OWN-mcp-env-reference"),
]

SENTINEL_K = "aud-5883-key-7f3c"
SENTINEL_T = "aud-5883-tok-91be"
SENTINELS = (SENTINEL_K.encode(), SENTINEL_T.encode())
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_env_reference_5883"

HTTP_KEY = {
    "name": "http-key",
    "registry": False,
    "transport": "http",
    "url": "https://example.invalid/mcp/",
    "headers": {"x-api-key": "${K5883}"},
}
STDIO_ENV = {
    "name": "stdio-env",
    "registry": False,
    "transport": "stdio",
    "command": "/bin/true",
    "env": {"T5883": "${T5883}"},
}
HAND_OAUTH = {"clientId": "hand-5883"}
HAND_TOP = {"keep": True, "note": "hand-5883"}
# APM's own state under HOME; every other file a user install writes is a harness config.
_APM_STATE = ("home/.apm/", "home/.apm-local/", "home/.cache/")


def _user_scope_mcp_targets() -> list[str]:
    """Registry targets whose MCP adapter writes at user scope (Claude included)."""
    names = []
    for name in sorted(KNOWN_TARGETS):
        if name not in ClientFactory.supported_clients():
            continue
        if ClientFactory.create_client(name).supports_user_scope:
            names.append(name)
    return names


class _World:
    def __init__(self, root: Path, binary: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(root / "scenario", base_env=dict(os.environ))
        self.root = self.isolated.root
        self.home = self.isolated.home
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir(parents=True)
        self.env = self.isolated.subprocess_env()
        self.env["APM_NON_INTERACTIVE"] = "1"
        self.env["K5883"] = SENTINEL_K
        self.env["T5883"] = SENTINEL_T
        self.runner = ApmLifecycleRunner((str(binary),), timeout_seconds=180)

    def manifest(self, path: Path, servers: list[dict], targets: list[str]) -> None:
        data = {
            "name": "secret-test",
            "version": "1.0.0",
            "dependencies": {"mcp": servers},
            "targets": targets,
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    def run(self, *args: str) -> CommandResult:
        return self.runner.run(args, cwd=self.project, env=self.env, scenario_id="claude-user-ref")

    def files(self) -> dict[str, bytes]:
        """Every file of the scenario: HOME, APM state, caches and temp roots."""
        return {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in sorted(self.root.rglob("*"))
            if path.is_file() and not path.is_symlink()
        }

    def recorded_state(self) -> bytes:
        """The lockfile and deployment receipts APM keeps for user scope."""
        apm = self.home / ".apm"
        paths = [apm / "apm.lock.yaml", *sorted((apm / "deployment-receipts").rglob("*.json"))]
        return b"".join(path.read_bytes() for path in paths)

    def replace_recorded(self, new: str, old: str) -> None:
        """Make the recorded state name *old* where it names *new*."""
        apm = self.home / ".apm"
        replaced = 0
        for path in [apm / "apm.lock.yaml", *(apm / "deployment-receipts").rglob("*.json")]:
            text = path.read_text(encoding="utf-8")
            replaced += text.count(new)
            path.write_text(text.replace(new, old), encoding="utf-8")
        assert replaced >= 2, f"seed: {new} recorded {replaced} times, expected lock and receipt"

    def claude_user(self) -> dict:
        return json.loads((self.home / ".claude.json").read_text(encoding="utf-8"))


def _ok(result: CommandResult) -> str:
    output = f"{result.stdout}\n{result.stderr}"
    assert result.returncode == 0, output
    return output


def _assert_no_sentinel(world: _World) -> None:
    """F3: no resolved value in any file of the scenario (lock, APM state, temp)."""
    hits = sorted(path for path, data in world.files().items() if any(s in data for s in SENTINELS))
    assert not hits, f"resolved values written to {hits}"


def _assert_references(servers: dict) -> None:
    assert servers["http-key"]["headers"]["x-api-key"] == "${K5883}", servers
    assert servers["stdio-env"]["env"]["T5883"] == "${T5883}", servers


def _entry_hash(entry: dict) -> str:
    return mcp_native_hash(entry)


def _references_of(name: str) -> dict:
    """The entry APM writes for *name* at user scope (references, Claude's shape)."""
    if name == "http-key":
        return {"type": "http", "url": HTTP_KEY["url"], "headers": {"x-api-key": "${K5883}"}}
    return {"type": "stdio", "command": "/bin/true", "env": {"T5883": "${T5883}"}, "args": []}


def _changed(before: dict[str, bytes], after: dict[str, bytes]) -> set[str]:
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}


def test_user_install_writes_references_and_keeps_no_resolved_value(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C1: a fresh apm install -g writes ${VAR} references and stores no value."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest(world.home / ".apm" / "apm.yml", [HTTP_KEY, STDIO_ENV], ["claude"])
    before = world.files()

    _ok(world.run("install", "-g"))

    _assert_references(world.claude_user()["mcpServers"])
    _assert_no_sentinel(world)
    outside = sorted(
        path
        for path in _changed(before, world.files())
        if not path.startswith((*_APM_STATE, "home/.claude.json", "network_guard/"))
    )
    assert not outside, f"I5: writes outside the user-scope write set: {outside}"


def _seed_0394(tmp_path: Path, binary: Path) -> _World:
    """A user scope as 0.39.4 left it: resolved values written and recorded."""
    world = _World(tmp_path, binary)
    world.manifest(world.home / ".apm" / "apm.yml", [HTTP_KEY, STDIO_ENV], ["claude"])
    _ok(world.run("install", "-g"))
    document = world.claude_user()
    servers = document["mcpServers"]
    servers["http-key"]["headers"]["x-api-key"] = SENTINEL_K
    servers["stdio-env"]["env"]["T5883"] = SENTINEL_T
    for name in ("http-key", "stdio-env"):
        world.replace_recorded(_entry_hash(_references_of(name)), _entry_hash(servers[name]))
    (world.home / ".claude.json").write_text(json.dumps(document, indent=2) + "\n", "utf-8")
    return world


def _assert_kept_and_reported(world: _World, before: bytes, output: str) -> None:
    """The entry keeps its bytes and the install names it."""
    assert (world.home / ".claude.json").read_bytes() == before
    assert "MCP server 'http-key' conflicts with the existing claude connection" in output, output


def test_user_install_heals_resolved_values_and_keeps_hand_keys(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C2: an entry written with resolved values (0.39.4 shape) is rewritten by a
    plain apm install -g; hand-authored keys keep their bytes; a re-run writes nothing."""
    world = _seed_0394(tmp_path, apm_binary_path)
    config = world.home / ".claude.json"
    document = world.claude_user()
    servers = document["mcpServers"]
    old_hashes = {_entry_hash(servers[name]) for name in servers}
    servers["http-key"]["oauth"] = HAND_OAUTH
    document["handTopLevel5883"] = HAND_TOP
    config.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    lock_before = (world.home / ".apm" / "apm.lock.yaml").read_bytes()

    output = _ok(world.run("install", "-g"))

    healed = world.claude_user()
    _assert_references(healed["mcpServers"])
    assert healed["mcpServers"]["http-key"]["oauth"] == HAND_OAUTH
    assert healed["handTopLevel5883"] == HAND_TOP
    _assert_no_sentinel(world)
    recorded = world.recorded_state()
    for name in ("http-key", "stdio-env"):
        managed = {k: v for k, v in healed["mcpServers"][name].items() if k != "oauth"}
        assert _entry_hash(managed).encode() in recorded, f"{name}: recorded state not rewritten"
    files = world.files()
    # The kept previous generation (#6330) is the pre-heal lock itself, not a leftover:
    # it may hold the earlier hashes, never a resolved value (_assert_no_sentinel scans it).
    kept_pair = ("home/.apm/previous/apm.lock.yaml", "home/.apm/previous/apm.yml")
    assert sorted(p for p in files if p.startswith("home/.apm/previous/")) == sorted(kept_pair)
    assert files[kept_pair[0]] == lock_before
    for path in kept_pair:
        del files[path]
    stale = sorted(
        path for path, data in files.items() if any(old.encode() in data for old in old_hashes)
    )
    assert not stale, f"the earlier entries' hashes are still recorded in {stale}"
    assert "the user .claude.json" in output and "rotate these credentials" in output, output
    settled = world.files()

    _ok(world.run("install", "-g"))

    assert not _changed(settled, world.files()), "I2: a converged apm install -g wrote bytes"


def test_user_install_keeps_literals_and_defaults(tmp_path: Path, apm_binary_path: Path) -> None:
    """C3: an authored literal keeps its bytes; ${VAR:-default} is written verbatim."""
    world = _World(tmp_path, apm_binary_path)
    http = {**HTTP_KEY, "headers": {**HTTP_KEY["headers"], "x-dflt": "${D5883:-fallback-5883}"}}
    stdio = {**STDIO_ENV, "env": {**STDIO_ENV["env"], "LIT5883": "plain-literal-5883"}}
    world.manifest(world.home / ".apm" / "apm.yml", [http, stdio], ["claude"])
    world.env.pop("D5883", None)

    output = _ok(world.run("install", "-g"))

    servers = world.claude_user()["mcpServers"]
    assert servers["stdio-env"]["env"]["LIT5883"] == "plain-literal-5883"
    assert servers["http-key"]["headers"]["x-dflt"] == "${D5883:-fallback-5883}"
    assert "D5883" not in output, output
    _assert_no_sentinel(world)


def test_project_install_writes_the_same_references(tmp_path: Path, apm_binary_path: Path) -> None:
    """C4: project scope .mcp.json is unchanged by the user-scope change."""
    world = _World(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    world.manifest(world.project / "apm.yml", [HTTP_KEY, STDIO_ENV], ["claude"])

    _ok(world.run("install"))

    written = (world.project / ".mcp.json").read_text(encoding="utf-8")
    assert written == (GOLDENS / "project-mcp.json").read_text(encoding="utf-8")


def test_other_user_scope_targets_write_the_same_bytes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C5: every user-scope MCP target other than Claude writes the bytes it wrote before."""
    targets = [name for name in _user_scope_mcp_targets() if name != "claude"]
    golden = json.loads((GOLDENS / "user-targets.json").read_text(encoding="utf-8"))
    assert sorted(golden["targets"]) == targets, "C5: the target set changed; recapture"
    world = _World(tmp_path, apm_binary_path)
    world.manifest(world.home / ".apm" / "apm.yml", [HTTP_KEY, STDIO_ENV], targets)
    before = world.files()

    _ok(world.run("install", "-g"))

    after = world.files()
    configs = {
        path: hashlib.sha256(after[path]).hexdigest()
        for path in sorted(_changed(before, after))
        if path.startswith("home/") and not path.startswith(_APM_STATE)
    }
    assert configs == golden["sha256"]


def test_only_the_claude_user_row_changes() -> None:
    """C5: every env-reference row except Claude user scope keeps its kind."""
    kinds = {f"{target}/{scope}": row.kind.value for (target, scope), row in ENV_REFERENCES.items()}
    golden = json.loads((GOLDENS / "env-reference-kinds.json").read_text(encoding="utf-8"))
    assert kinds == golden
    assert ENV_REFERENCES[("claude", "user")] == ENV_REFERENCES[("claude", "project")]


def test_user_install_keeps_an_entry_its_recorded_state_does_not_match(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C2f: an entry equal to the declaration with its value filled in, that APM's
    recorded state does not describe, is kept as written and reported."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest(world.home / ".apm" / "apm.yml", [HTTP_KEY], ["claude"])
    _ok(world.run("install", "-g"))
    document = world.claude_user()
    document["mcpServers"]["http-key"]["headers"]["x-api-key"] = SENTINEL_K
    (world.home / ".claude.json").write_text(json.dumps(document, indent=2) + "\n", "utf-8")
    before = (world.home / ".claude.json").read_bytes()

    result = world.run("install", "-g")

    _assert_kept_and_reported(world, before, f"{result.stdout}\n{result.stderr}")


def test_user_install_keeps_a_value_edited_after_an_earlier_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C2h: a value edited after 0.39.4 wrote the entry is kept and reported."""
    world = _seed_0394(tmp_path, apm_binary_path)
    document = world.claude_user()
    document["mcpServers"]["http-key"]["headers"]["x-api-key"] = "user-edited-5883"
    (world.home / ".claude.json").write_text(json.dumps(document, indent=2) + "\n", "utf-8")
    before = (world.home / ".claude.json").read_bytes()

    result = world.run("install", "-g")

    output = f"{result.stdout}\n{result.stderr}"
    _assert_kept_and_reported(world, before, output)
    flat = " ".join(output.split())
    hint = (
        "Remove the 'http-key' entry from that file, then run 'apm install -g' to write its "
        "references. If the file was synced or backed up, rotate those credentials."
    )
    assert hint in flat, output
    # Names only: the field, never a value or the reference it replaced.
    assert "Field headers.x-api-key holds a value" in flat, output
    assert "user-edited-5883" not in output and SENTINEL_T not in output, output
    # The printed hint, executed: remove the entry, then install again.
    document = world.claude_user()
    del document["mcpServers"]["http-key"]
    (world.home / ".claude.json").write_text(json.dumps(document, indent=2) + "\n", "utf-8")

    _ok(world.run("install", "-g"))

    _assert_references(world.claude_user()["mcpServers"])


def test_a_hand_key_on_another_targets_entry_keeps_it_unmanaged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C2n: outside Claude user scope, a key added by hand to an entry APM wrote leaves
    the entry kept as written and reported, as before."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest(world.home / ".apm" / "apm.yml", [HTTP_KEY], ["cursor"])
    _ok(world.run("install", "-g"))
    config = world.home / ".cursor" / "mcp.json"
    document = json.loads(config.read_text(encoding="utf-8"))
    document["mcpServers"]["http-key"]["oauth"] = HAND_OAUTH
    config.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    before = config.read_bytes()

    result = world.run("install", "-g")

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert config.read_bytes() == before
    assert "MCP server 'http-key' conflicts with the existing cursor connection" in output, output


def test_removing_a_server_keeps_an_entry_with_a_hand_key(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C2r: a key added by hand beside the keys APM wrote is APM's to rewrite, not to
    delete: dropping the server from apm.yml keeps the whole entry, hand key included."""
    world = _World(tmp_path, apm_binary_path)
    manifest = world.home / ".apm" / "apm.yml"
    world.manifest(manifest, [HTTP_KEY, STDIO_ENV], ["claude"])
    _ok(world.run("install", "-g"))
    document = world.claude_user()
    document["mcpServers"]["http-key"]["oauth"] = HAND_OAUTH
    (world.home / ".claude.json").write_text(json.dumps(document, indent=2) + "\n", "utf-8")
    kept = world.claude_user()["mcpServers"]["http-key"]
    world.manifest(manifest, [STDIO_ENV], ["claude"])

    result = world.run("install", "-g")

    output = f"{result.stdout}\n{result.stderr}"
    stored = json.loads((world.home / ".claude.json").read_text(encoding="utf-8"))
    assert stored["mcpServers"].get("http-key") == kept, output


def test_a_hand_key_at_project_scope_keeps_the_entry_unmanaged(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """C2p: at Claude project scope, a key added by hand beside the keys APM wrote does
    not prove the entry is APM's: it is kept as written and reported, as before."""
    world = _World(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    world.manifest(world.project / "apm.yml", [HTTP_KEY], ["claude"])
    _ok(world.run("install"))
    config = world.project / ".mcp.json"
    document = json.loads(config.read_text(encoding="utf-8"))
    document["mcpServers"]["http-key"]["oauth"] = HAND_OAUTH
    config.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    before = config.read_bytes()

    result = world.run("install")

    output = " ".join(f"{result.stdout}\n{result.stderr}".split())
    assert config.read_bytes() == before
    assert "MCP server 'http-key' conflicts with the existing claude connection" in output, output
