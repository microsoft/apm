"""Every MCP entry fingerprint APM records covers the reference form (#5911).

For each (target, scope) row of the env-reference registry
(``src/apm_cli/mcp_env_reference.py``), one install per scope writes the same
declared server for every target. The lock row and the write receipt hold the
fingerprint of the entry's row hash input, and neither the digest of the entry
with its environment values in place nor those values reach an APM-owned file.

Values are fake sentinels; nothing here reads a real credential.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

import pytest
import yaml

from apm_cli.factory import ClientFactory
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.mcp_env_reference import ENV_REFERENCES, EnvKind
from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.clone import clone
from tests.lifecycle.world.contract import World

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I2", "P-INV-I5", "P-LAW-auth.credentials_isolated"),
]

NAME = "hc-fp"
ARG_VAR, ARG_VALUE = "HC_FP_ARG", "hc-fake-arg-sentinel"
KEY_VAR, KEY_VALUE = "HC_FP_KEY", "hc-fake-key-sentinel"
SENTINELS = {ARG_VAR: ARG_VALUE, KEY_VAR: KEY_VALUE}
SERVER = {
    "name": NAME,
    "registry": False,
    "transport": "stdio",
    "command": "/bin/true",
    "args": ["--token=${" + ARG_VAR + "}"],
    "env": {"HC_KEY": "${" + KEY_VAR + "}"},
}
ROWS = sorted(ENV_REFERENCES)
# Rows whose target an apm.yml can name; the others write nothing in this world.
TARGETS = sorted({target for target, _ in ROWS} & set(KNOWN_TARGETS))
_FIELDS = ("command", "args", "env", "url", "headers")
_PLACEHOLDER = "<value>"
_REFERENCE = re.compile(r"\$\{(?:env:)?(\w+)\}|\{env:(\w+)\}")


def _digest(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _masked(value):
    if isinstance(value, dict):
        return {key: _masked(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_masked(item) for item in value]
    return _PLACEHOLDER


def _hash_input_fingerprint(client, managed: dict) -> str:
    """The fingerprint of *managed* under its row's hash input."""
    row = ENV_REFERENCES[(client.target_name, "user" if client.user_scope else "project")]
    if row.kind is not EnvKind.RESOLVES_AT_INSTALL or getattr(
        type(client), "writes_own_env_references", False
    ):
        return "sha256:" + _digest(managed)
    form = {
        key: _masked(value) if key in _FIELDS or key.lower().endswith("url") else value
        for key, value in managed.items()
    }
    return "sha256r:" + _digest(form)


def _with_values(value):
    """*value* with every sentinel reference replaced by its environment value."""
    if isinstance(value, dict):
        return {key: _with_values(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_with_values(item) for item in value]
    if isinstance(value, str):
        return _REFERENCE.sub(lambda m: SENTINELS.get(m.group(1) or m.group(2), m.group(0)), value)
    return value


def _declare(manifest: Path, servers: list[dict], targets: list[str]) -> None:
    manifest.parent.mkdir(parents=True, exist_ok=True)
    data = {"name": "hc-consumer", "version": "1.0.0", "targets": targets}
    data["dependencies"] = {"mcp": servers}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _install(world: World, scope: str):
    result = driver.run(world, ("install",), scope=scope)
    if "Parked" in f"{result.stdout}{result.stderr}":
        driver.run(world, ("approve", "--all"), scope=scope)
        result = driver.run(world, ("install",), scope=scope)
    return result


def _warnings_about(result, name: str) -> list[str]:
    lines = f"{result.stdout}\n{result.stderr}".splitlines()
    return [line for line in lines if "[!]" in line and name in line]


def _flat(result) -> str:
    return " ".join(f"{result.stdout}\n{result.stderr}".split())


def _prepare(world: World, scope: str) -> World:
    use_policy(world, "allow")
    world.env.update(SENTINELS)
    _declare(_manifest(world, scope), [SERVER], TARGETS)
    return world


def _manifest(world: World, scope: str) -> Path:
    return (world.project if scope == "project" else world.apm_home) / "apm.yml"


def _files(*roots: Path) -> dict[Path, bytes]:
    return {
        path: path.read_bytes()
        for root in roots
        for path in root.rglob("*")
        if path.is_file() and not path.is_symlink() and ".git" not in path.parts
    }


def _lock_hashes(world: World, scope: str, runtime: str) -> list:
    lock = _manifest(world, scope).with_name("apm.lock.yaml")
    data = yaml.safe_load(lock.read_text(encoding="utf-8")) if lock.is_file() else {}
    return [
        row.get("content_hash")
        for row in (data or {}).get("deployments") or []
        if row.get("target") == "mcp" and row.get("runtime") == runtime
    ]


def _receipt_hashes(world: World, runtime: str) -> list:
    found = []
    for path, data in _files(world.home, world.project).items():
        if path.suffix != ".json":
            continue
        try:
            document = json.loads(data)
        except ValueError:
            continue
        writes = document.get("writes") if isinstance(document, dict) else None
        found += [
            row.get("hash")
            for row in writes or []
            if isinstance(row, dict) and row.get("runtime") == runtime and row.get("name") == NAME
        ]
    return found


class _Home:
    """Give adapters the world's HOME and config locations while they read native files."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, world: World) -> None:
        for key, value in world.env.items():
            if key not in ("PATH", "PYTHONPATH"):
                monkeypatch.setenv(key, value)


def _client(world: World, target: str, scope: str):
    try:
        return ClientFactory.create_client(
            target, project_root=world.project, user_scope=scope == "user"
        )
    except ValueError:
        return None


def _native(client) -> dict | None:
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.install.mcp.ownership import _native_config_key

    existing = MCPConflictDetector(client).get_existing_server_configs()
    entry = existing.get(_native_config_key(client, NAME, stored_config={"registry": False}))
    return entry if isinstance(entry, dict) else None


def _config_path(client) -> Path:
    return Path(str(client.get_config_path())).resolve()


def _config_paths(world: World, scope: str) -> list[Path]:
    clients = (_client(world, target, row_scope) for target, row_scope in ROWS)
    return [
        _config_path(client)
        for client in clients
        if client is not None
        and client.target_name in TARGETS
        and client.user_scope == (scope == "user")
    ]


@pytest.fixture(scope="module")
def installed(lifecycle_template: World, tmp_path_factory: pytest.TempPathFactory):
    """One world per scope, each with one install that writes every target."""
    worlds = {}
    for scope in ("project", "user"):
        world = clone(lifecycle_template, tmp_path_factory.mktemp(scope) / "world")
        world.services.reset()
        _prepare(world, scope)
        result = _install(world, scope)
        assert result.returncode == 0, (scope, _flat(result))
        worlds[scope] = world
    return worlds


def _assert_row_fingerprint(world: World, client, scope: str, target: str) -> None:
    """The row's lock and receipt fingerprints, and no value or value digest elsewhere."""
    native = _native(client) if client is not None else None
    locked = _lock_hashes(world, scope, target)
    receipts = _receipt_hashes(world, target)

    if native is None:
        assert not locked, f"a lock row without an entry: {locked}"
        assert not receipts, f"a receipt without an entry: {receipts}"
        return

    managed = client.managed_server_config(native)
    expected = _hash_input_fingerprint(client, managed)
    configs = _config_paths(world, scope)
    if configs.count(_config_path(client)) == 1:
        assert locked == [expected], (locked, expected)
        assert expected in receipts, (receipts, expected)
    else:
        # A file several targets write holds the last writer's form; the hash
        # input contract (its prefix) still holds for this row's own record.
        assert len(locked) == 1 and locked[0].split(":")[0] == expected.split(":")[0], locked
    assert set(receipts) <= set(locked), (receipts, locked)
    with_values = _digest(_with_values(managed))
    for path, data in _files(world.home, world.project).items():
        assert with_values.encode("ascii") not in data, f"{path} holds the entry's value digest"
        if path.resolve() not in set(configs):
            for value in SENTINELS.values():
                assert value.encode("ascii") not in data, f"{path} holds an environment value"
        assert _PLACEHOLDER.encode("ascii") not in data, f"{path} holds a fingerprint token"


@pytest.mark.parametrize(("target", "scope"), ROWS, ids=[f"{t}-{s}" for t, s in ROWS])
def test_mcp_entry_hash_covers_reference_form(
    installed: dict, monkeypatch: pytest.MonkeyPatch, target: str, scope: str
) -> None:
    world = installed[scope]
    _Home(monkeypatch, world)
    client = _client(world, target, scope)
    _assert_row_fingerprint(world, client, scope, target)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_converged_install_writes_no_bytes(installed: dict, scope: str) -> None:
    world = installed[scope]
    before = _files(world.home, world.project)

    result = _install(world, scope)

    assert result.returncode == 0, _flat(result)
    after = _files(world.home, world.project)
    changed = sorted(
        str(path)
        for path in before.keys() | after.keys()
        if before.get(path) != after.get(path) and "logs" not in path.parts
    )
    assert not changed, changed


# -- one masked row at user scope: edits, an earlier fingerprint form ------------


def _masked_user_target() -> str:
    for target, scope in ROWS:
        row = ENV_REFERENCES[(target, scope)]
        adapter = ClientFactory.adapter_class(target)
        if (
            scope == "user"
            and target in TARGETS
            and row.kind is EnvKind.RESOLVES_AT_INSTALL
            and not getattr(adapter, "writes_own_env_references", False)
        ):
            return target
    raise AssertionError("the registry has a masked row at user scope")


MASKED = _masked_user_target()
_SRC = Path(__file__).resolve().parents[3] / "src"
# Runs the CLI with the fingerprint form an earlier release recorded (the exact
# digest of the entry). Used only to seed an earlier-version state.
_EARLIER_RELEASE = (
    "import sys; sys.path.insert(0, sys.argv.pop(1)); "
    "import apm_cli.install.mcp.fingerprint as o; "
    "o.managed_fingerprint_of = lambda client, managed: o.mcp_native_hash(managed); "
    "from apm_cli.cli import main; sys.argv[0] = 'apm'; main()"
)


def _user_world(world: World, monkeypatch: pytest.MonkeyPatch):
    use_policy(world, "allow")
    world.env.update(SENTINELS)
    _declare(_manifest(world, "user"), [SERVER], [MASKED])
    _Home(monkeypatch, world)
    return world


def _entry_file(world: World) -> tuple[object, Path]:
    client = _client(world, MASKED, "user")
    return client, _config_path(client)


def _rewrite_entry(world: World, change) -> None:
    client, path = _entry_file(world)
    text = path.read_text(encoding="utf-8")
    native = _native(client)
    assert native is not None, "precondition: the entry was written"
    edited = change(json.loads(json.dumps(native)))
    old = json.dumps(native)
    document = yaml.safe_load(text) if path.suffix in (".yaml", ".yml") else json.loads(text)

    def swap(node):
        if isinstance(node, dict):
            return {k: (edited if json.dumps(v) == old else swap(v)) for k, v in node.items()}
        return node

    document = swap(document)
    if path.suffix in (".yaml", ".yml"):
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    else:
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def test_a_hand_key_beside_a_masked_entry_is_kept_and_reported(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _user_world(lifecycle_world, monkeypatch)
    assert _install(world, "user").returncode == 0
    _rewrite_entry(world, lambda entry: {**entry, "hcHand": "kept"})
    client, path = _entry_file(world)
    edited = path.read_bytes()

    result = _install(world, "user")

    # A structural edit changes the fingerprint: the entry is no longer proven
    # APM's, so it is preserved as edited and the conflict is reported.
    assert result.returncode == 1, _flat(result)
    assert path.read_bytes() == edited, "the edited entry was rewritten"
    assert f"MCP server '{NAME}' conflicts with the existing" in _flat(result), _flat(result)
    assert _PLACEHOLDER not in json.dumps(_native(client)), "a fingerprint token reached the entry"


def test_a_changed_environment_value_keeps_the_entry(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _user_world(lifecycle_world, monkeypatch)
    assert _install(world, "user").returncode == 0
    _, path = _entry_file(world)
    before = path.read_bytes()
    recorded = _lock_hashes(world, "user", MASKED)
    world.env[KEY_VAR] = "hc-fake-rotated-sentinel"

    result = _install(world, "user")

    assert result.returncode == 0, _flat(result)
    assert path.read_bytes() == before, "the entry was rewritten"
    assert not _warnings_about(result, NAME), _flat(result)
    assert _lock_hashes(world, "user", MASKED) == recorded


def test_a_hand_value_edit_is_kept_and_removing_the_server_removes_it(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _user_world(lifecycle_world, monkeypatch)
    assert _install(world, "user").returncode == 0
    client, path = _entry_file(world)
    recorded = _lock_hashes(world, "user", MASKED)
    _rewrite_entry(world, lambda entry: {**entry, "env": {"HC_KEY": "hand-edited"}})
    edited = path.read_bytes()

    result = _install(world, "user")

    # The fingerprint covers the shape, so a value-only edit still proves the
    # entry is APM's: install keeps it as edited and reports nothing.
    assert result.returncode == 0, _flat(result)
    assert path.read_bytes() == edited, "the edited entry was rewritten"
    assert not _warnings_about(result, NAME), _flat(result)
    assert _lock_hashes(world, "user", MASKED) == recorded

    # The way to remove an MCP server: drop it from apm.yml, then install.
    _declare(_manifest(world, "user"), [], [MASKED])
    removed = _install(world, "user")

    assert removed.returncode == 0, _flat(removed)
    assert _native(client) is None, _native(client)
    assert not _lock_hashes(world, "user", MASKED)


def test_an_unedited_entry_with_a_host_argument_reference_is_removed(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _user_world(lifecycle_world, monkeypatch)
    assert _install(world, "user").returncode == 0
    client, _ = _entry_file(world)
    assert ARG_VALUE in json.dumps(_native(client)), "precondition: the argument was resolved"

    # The lock replays the declaration without the root grant, so its baseline
    # cannot render HC_FP_ARG; the recorded fingerprint proves the entry (#5881).
    _declare(_manifest(world, "user"), [], [MASKED])
    removed = _install(world, "user")

    assert removed.returncode == 0, _flat(removed)
    assert _native(client) is None, _native(client)
    assert not _lock_hashes(world, "user", MASKED)


def test_a_literal_reference_entry_with_no_fingerprint_survives_removal(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _user_world(lifecycle_world, monkeypatch)
    assert _install(world, "user").returncode == 0
    # A lock that recorded no fingerprint, and an entry holding the reference as
    # text: nothing proves APM wrote it, so it never matches by equality.
    lock = _manifest(world, "user").with_name("apm.lock.yaml")
    data = yaml.safe_load(lock.read_text(encoding="utf-8"))
    for row in data.get("deployments") or []:
        if row.get("target") == "mcp" and row.get("runtime") == MASKED:
            row.pop("content_hash", None)
    lock.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _rewrite_entry(world, lambda entry: {**entry, "args": ["--token=${" + ARG_VAR + "}"]})
    _, path = _entry_file(world)
    edited = path.read_bytes()

    _declare(_manifest(world, "user"), [], [MASKED])
    removed = _install(world, "user")

    assert removed.returncode == 1, _flat(removed)
    assert path.read_bytes() == edited, "the unproven entry was removed or rewritten"
    assert f"Preserved MCP connection(s) {NAME} in" in _flat(removed), _flat(removed)


def test_an_earlier_fingerprint_form_is_recorded_once(
    lifecycle_world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = _user_world(lifecycle_world, monkeypatch)
    earlier = (sys.executable, "-c", _EARLIER_RELEASE, str(_SRC))
    seeded = driver.run(world, ("install",), scope="user", entry_point=earlier)
    assert seeded.returncode == 0, _flat(seeded)
    assert [h.split(":")[0] for h in _lock_hashes(world, "user", MASKED)] == ["sha256"]

    result = _install(world, "user")

    assert result.returncode == 0, _flat(result)
    client, _ = _entry_file(world)
    managed = client.managed_server_config(_native(client))
    assert _lock_hashes(world, "user", MASKED) == [_hash_input_fingerprint(client, managed)]
    before = _files(world.home, world.project)
    assert _install(world, "user").returncode == 0
    after = _files(world.home, world.project)
    changed = [p for p in before.keys() | after.keys() if before.get(p) != after.get(p)]
    assert not [p for p in changed if "logs" not in p.parts], changed
