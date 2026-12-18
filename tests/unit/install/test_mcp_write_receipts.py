"""MCP write evidence: record, bind, load, reject unusable records, retire (#4737)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from apm_cli.core.null_logger import NullCommandLogger
from apm_cli.install.mcp.adopted_entries import note_mcp_adoption
from apm_cli.install.mcp.cleanup_evidence import forget_removed_mcp_writes
from apm_cli.install.mcp.ownership import mcp_native_hash
from apm_cli.install.mcp.unowned_writes import (
    mark_unowned_mcp_writes,
    retire_unclaimed_mcp_writes,
    unclaimed_mcp_writes,
)
from apm_cli.install.mcp.write_receipts import (
    McpWriteReceipts,
    _parses,
    journal_mcp_writes,
    kept_mcp_writes,
    note_mcp_write,
    retire_undeclared_mcp_writes,
)
from apm_cli.utils.path_security import PathTraversalError

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-legacy-mcp-ownership-key-migration"),
]

SERVER = "demo-mcp"
ENTRY = {"type": "stdio", "command": "demo", "args": ["--stdio"]}


class _Logger(NullCommandLogger):
    def __init__(self) -> None:
        super().__init__()
        self.warnings: list[str] = []
        self.removed: set[str] = set()

    def warning(self, message: str, symbol: str = "warning") -> None:
        self.warnings.append(message)

    def record_mcp_removed(self, names) -> None:
        self.removed.update(names)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    root = tmp_path / "consumer"
    root.mkdir()
    return root


def _config(root: Path) -> Path:
    return root / ".mcp.json"


def _write_entries(root: Path, servers: dict) -> None:
    _config(root).write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")


def _servers(root: Path) -> dict:
    return json.loads(_config(root).read_text())["mcpServers"]


def _install_write(root: Path, logger: _Logger, entry: dict = ENTRY) -> None:
    """What an install does: write the entry, then note it inside the journal."""
    with journal_mcp_writes(root, user_scope=False, logger=logger):
        _write_entries(root, {**_existing(root), SERVER: entry})
        note_mcp_write("copilot", SERVER, mcp_native_hash(entry))


def _existing(root: Path) -> dict:
    return _servers(root) if _config(root).is_file() else {}


def _retire(root: Path, logger: _Logger) -> None:
    retire_undeclared_mcp_writes(
        set(), project_root=root, user_scope=False, exclude=None, logger=logger
    )


# -- Codex server table that is not a table (#6393) ------------------------------

_CODEX_TEXT = '[mcp_servers.demo-mcp]\ncommand = "demo"\nargs = ["--stdio"]\n'


def _codex_install(project: Path) -> Path:
    """Write and note the entry in the project Codex config; return the config."""
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.factory import ClientFactory

    client = ClientFactory.create_client("codex", project_root=project, user_scope=False)
    config = Path(client.get_config_path())
    config.parent.mkdir(parents=True, exist_ok=True)
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        config.write_text(_CODEX_TEXT, encoding="utf-8")
        native = MCPConflictDetector(client).get_existing_server_configs()[SERVER]
        note_mcp_write("codex", SERVER, mcp_native_hash(client.managed_server_config(native)))
    return config


@pytest.mark.parametrize(
    "document",
    ["mcp_servers = 3\n", "mcp_servers = []\n", 'mcp_servers = "x"\n'],
    ids=["integer", "array", "string"],
)
def test_a_codex_config_whose_server_table_is_not_a_table_keeps_its_receipt(
    project: Path, document: str
) -> None:
    """A parseable config.toml whose mcp_servers is not a table is unusable, not empty.

    Receipt pruning and lockless retirement keep the record and the file; once
    the file is repaired, update proves the entry and retirement removes it.
    """
    config = _codex_install(project)
    config.write_text(document, encoding="utf-8")

    store = McpWriteReceipts.open(project, user_scope=False)
    (write,) = store.writes.values()
    assert store._presence(write) is None, "an unusable config proves nothing"
    store.forget_absent()
    store.save()
    logger = _Logger()
    _retire(project, logger)
    forget_removed_mcp_writes(project, user_scope=False)

    assert config.read_text(encoding="utf-8") == document, "the user's file is never rewritten"
    assert [w for w in logger.warnings if f"Kept MCP server '{SERVER}'" in w]
    assert [w.name for w, _ in kept_mcp_writes(project, user_scope=False, managed=())] == [SERVER]

    config.write_text(_CODEX_TEXT, encoding="utf-8")
    repaired = McpWriteReceipts.open(project, user_scope=False)
    (write,) = repaired.writes.values()
    assert repaired.proven(write), "update still recognises the entry APM owns"
    _retire(project, _Logger())
    assert "demo-mcp" not in config.read_text(encoding="utf-8")


@pytest.mark.parametrize("state", ["missing", "empty", "table-without-entry"])
def test_a_usable_codex_config_without_the_entry_forgets_its_receipt(
    project: Path, state: str
) -> None:
    """A missing or empty config.toml, or a table without the entry, is confirmed absence."""
    config = _codex_install(project)
    if state == "missing":
        config.unlink()
    else:
        config.write_text("" if state == "empty" else "[mcp_servers]\n", encoding="utf-8")

    store = McpWriteReceipts.open(project, user_scope=False)
    (write,) = store.writes.values()
    assert store._presence(write) is False
    store.forget_absent()
    store.save()
    assert McpWriteReceipts.open(project, user_scope=False).writes == {}


def test_install_records_only_the_entries_it_wrote(project: Path) -> None:
    _write_entries(project, {"user-mcp": {"type": "stdio", "command": "mine", "args": []}})
    _install_write(project, _Logger())

    (write,) = McpWriteReceipts.open(project, user_scope=False).writes.values()
    assert (write.runtime, write.name, write.key) == ("copilot", SERVER, SERVER)
    assert write.config == _config(project).absolute().as_posix()
    assert write.content_hash == mcp_native_hash(ENTRY)
    assert write.usable and not write.kept


def test_evidence_outside_a_journal_is_not_recorded(project: Path) -> None:
    _write_entries(project, {SERVER: ENTRY})
    note_mcp_write("copilot", SERVER, mcp_native_hash(ENTRY))

    assert McpWriteReceipts.open(project, user_scope=False).writes == {}


def test_a_proven_entry_no_longer_declared_is_retired(project: Path) -> None:
    _write_entries(project, {"user-mcp": {"type": "stdio", "command": "mine", "args": []}})
    _install_write(project, _Logger())
    logger = _Logger()

    _retire(project, logger)

    assert set(_servers(project)) == {"user-mcp"}
    assert logger.removed == {SERVER} and not logger.warnings
    assert McpWriteReceipts.open(project, user_scope=False).writes == {}


def test_a_declared_server_is_never_retired(project: Path) -> None:
    _install_write(project, _Logger())
    before = _config(project).read_bytes()

    retire_undeclared_mcp_writes(
        {SERVER}, project_root=project, user_scope=False, exclude=None, logger=_Logger()
    )

    assert _config(project).read_bytes() == before


def _reconcile(
    root: Path,
    logger: _Logger,
    admitted: dict[str, set[str]] | None,
    *,
    declared: set[str] = frozenset({SERVER}),
    retire: bool = True,
) -> None:
    retire_undeclared_mcp_writes(
        set(declared),
        project_root=root,
        user_scope=False,
        exclude=None,
        logger=logger,
        retire=retire,
        admitted=admitted,
    )


_UNTARGETED = (
    f"Kept MCP server '{SERVER}' in .mcp.json: APM no longer deploys it for copilot. "
    "Remove the entry if you no longer use it, or check targets: in apm.yml and in the "
    "server's declaration."
)


@pytest.mark.parametrize(
    ("admitted", "reported"),
    [
        ({"cursor": {SERVER}}, True),
        ({"copilot": set()}, True),
        ({"claude": {SERVER}}, False),
        ({"copilot": {SERVER}}, False),
        (None, False),
    ],
    ids=["untargeted", "not-admitted", "shared-destination", "targeted", "no-manifest-targets"],
)
def test_a_declared_entry_no_targeted_runtime_deploys_is_kept_and_reported(
    project: Path, admitted: dict[str, set[str]] | None, reported: bool
) -> None:
    """Never removed; reported until a targeted runtime deploys there again (#4784)."""
    _install_write(project, _Logger())
    before = _config(project).read_bytes()
    logger = _Logger()

    _reconcile(project, logger, admitted)

    assert _config(project).read_bytes() == before
    assert not logger.removed
    kept = kept_mcp_writes(project, user_scope=False, managed={SERVER})
    if not reported:
        assert not logger.warnings and kept == []
        return
    assert logger.warnings == [_UNTARGETED]
    assert [(write.name, config) for write, config in kept] == [(SERVER, ".mcp.json")]
    # Later installs announce it, with a lockfile or with --runtime (no admitted set).
    for retire, again in ((False, admitted), (True, None)):
        announced = _Logger()
        _reconcile(project, announced, again, retire=retire)
        assert announced.warnings == [_UNTARGETED]
    assert _config(project).read_bytes() == before


@pytest.mark.parametrize("retire", [True, False])
def test_a_runtime_sharing_the_destination_clears_the_keep(project: Path, retire: bool) -> None:
    """Claude reuses copilot's .mcp.json entry without a write: it is in use again."""
    _install_write(project, _Logger())
    before = _config(project).read_bytes()
    _reconcile(project, _Logger(), {"cursor": {SERVER}})
    logger = _Logger()

    _reconcile(project, logger, {"claude": {SERVER}}, retire=retire)

    assert _config(project).read_bytes() == before
    assert not logger.warnings
    assert kept_mcp_writes(project, user_scope=False, managed={SERVER}) == []


@pytest.mark.parametrize(("flag", "reported"), [("copilot", False), (None, True)])
def test_a_runtime_the_target_flag_selects_is_not_reported(
    project: Path, flag: str | None, reported: bool
) -> None:
    """apm.yml targets cursor; `--target copilot` selects copilot for this run."""
    from types import SimpleNamespace

    from apm_cli.core.target_detection import FLAG_TARGET_SOURCE, EffectiveTargetDecision

    _install_write(project, _Logger())
    before = _config(project).read_bytes()
    logger = _Logger()

    retire_undeclared_mcp_writes(
        {SERVER},
        project_root=project,
        user_scope=False,
        exclude=None,
        logger=logger,
        manifest=SimpleNamespace(targets=["cursor"]),
        dependencies=[SERVER],
        target_decision=EffectiveTargetDecision([flag], FLAG_TARGET_SOURCE) if flag else None,
    )

    assert _config(project).read_bytes() == before
    assert logger.warnings == ([_UNTARGETED] if reported else [])


def test_a_kept_entry_whose_server_is_no_longer_declared_stays_reported(project: Path) -> None:
    """Restoring copilot does not adopt an entry the lockfile no longer manages."""
    _install_write(project, _Logger())
    before = _config(project).read_bytes()
    _reconcile(project, _Logger(), {"cursor": {SERVER}})
    logger = _Logger()

    _reconcile(project, logger, {"copilot": set()}, declared=set(), retire=False)

    assert _config(project).read_bytes() == before
    assert logger.warnings == [_UNTARGETED]
    assert [
        write.name for write, _ in kept_mcp_writes(project, user_scope=False, managed=set())
    ] == [SERVER]


def test_an_unrecorded_identical_entry_is_never_retired(project: Path) -> None:
    _write_entries(project, {SERVER: ENTRY})
    before = _config(project).read_bytes()
    logger = _Logger()

    _retire(project, logger)

    assert _config(project).read_bytes() == before
    assert not logger.warnings and not logger.removed


@pytest.mark.parametrize("change", ["edited", "unusable-hash"])
def test_an_unproven_entry_is_kept_marked_and_reported(project: Path, change: str) -> None:
    _install_write(project, _Logger())
    if change == "edited":
        _write_entries(project, {SERVER: {**ENTRY, "args": ["--edited"]}})
    else:
        path = McpWriteReceipts.open(project, user_scope=False).path
        data = json.loads(path.read_text())
        data["writes"][0]["hash"] = "sha256:bad"
        path.write_text(json.dumps(data))
    before = _config(project).read_bytes()
    logger = _Logger()

    _retire(project, logger)

    assert _config(project).read_bytes() == before
    assert not logger.removed
    assert [w for w in logger.warnings if f"Kept MCP server '{SERVER}' in .mcp.json" in w]
    kept = kept_mcp_writes(project, user_scope=False, managed=())
    assert [(write.name, config) for write, config in kept] == [(SERVER, ".mcp.json")]
    assert kept_mcp_writes(project, user_scope=False, managed={SERVER}) == []


def test_a_kept_record_is_forgotten_once_its_entry_is_removed(project: Path) -> None:
    _install_write(project, _Logger())
    _write_entries(project, {SERVER: {**ENTRY, "args": ["--edited"]}})
    _retire(project, _Logger())
    _write_entries(project, {})

    forget_removed_mcp_writes(project, user_scope=False)

    assert McpWriteReceipts.open(project, user_scope=False).writes == {}
    assert kept_mcp_writes(project, user_scope=False, managed=()) == []


def test_evidence_bound_to_another_installation_is_set_aside_once(project: Path) -> None:
    """#5396: evidence another installation wrote is renamed once, never trusted or deleted."""
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    old = path.read_bytes()
    identity = project / ".apm-local" / "installation"
    identity.write_text("0" * 32 + "\n")
    logger = _Logger()

    with pytest.raises(ValueError, match="Invalid MCP write evidence"):
        McpWriteReceipts.open(project, user_scope=False)
    _retire(project, logger)
    _retire(project, again := _Logger())

    assert SERVER in _servers(project), "set-aside evidence must not remove anything"
    _assert_set_aside(logger.warnings, path, old)
    assert again.warnings == [], "the set-aside is reported once"
    assert kept_mcp_writes(project, user_scope=False, managed=()) == []


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_both_scopes_bind_mcp_evidence_to_the_installation_identity(
    project: Path, user_scope: bool
) -> None:
    """#4864 U2: project and user scope take one binding decision in McpWriteReceipts.open.

    At user scope the root is the home directory and its identity is
    ``$HOME/.apm-local/installation``. Evidence another installation wrote is set
    aside at both scopes and the entry it lists stays; none is retired.
    """
    from apm_cli.factory import ClientFactory

    root = Path.home() if user_scope else project
    config = Path(
        ClientFactory.create_client(
            "copilot", project_root=root, user_scope=user_scope
        ).get_config_path()
    )
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcpServers": {SERVER: ENTRY}}, indent=2) + "\n")
    with journal_mcp_writes(root, user_scope=user_scope, logger=_Logger()):
        note_mcp_write("copilot", SERVER, mcp_native_hash(ENTRY))
    path = McpWriteReceipts.open(root, user_scope=user_scope).path
    old = path.read_bytes()
    before = config.read_bytes()
    (root / ".apm-local" / "installation").write_text("0" * 32 + "\n")
    logger = _Logger()

    retire_undeclared_mcp_writes(
        set(), project_root=root, user_scope=user_scope, exclude=None, logger=logger
    )

    assert config.read_bytes() == before, "another installation's entry was changed"
    assert logger.removed == set()
    _assert_set_aside(logger.warnings, path, old)
    assert not path.exists()


def test_the_mcp_evidence_binding_is_decided_once_for_both_scopes() -> None:
    """#4864 U2: one ``session.binds`` call, in McpWriteReceipts.open, with no scope bypass."""
    import ast

    import apm_cli.install.mcp.write_receipts as owner

    tree = ast.parse(Path(owner.__file__).read_text(encoding="utf-8"))
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "binds"
    ]

    assert len(calls) == 1, "MCP evidence binding must be decided in one place"
    chain, node = [], calls[0]
    while node in parents:
        node = parents[node]
        chain.append(node)
    function = next(n for n in chain if isinstance(n, ast.FunctionDef))
    klass = next(n for n in chain if isinstance(n, ast.ClassDef))
    condition = next(n for n in chain if isinstance(n, ast.If)).test
    names = {n.id for n in ast.walk(condition) if isinstance(n, ast.Name)}
    assert (klass.name, function.name) == ("McpWriteReceipts", "open")
    assert names == {"session", "data"}, f"the binding check is conditioned on {names}"


def test_a_reclone_sets_aside_the_sibling_receipt_its_new_identity_cannot_bind(
    project: Path,
) -> None:
    """Copilot #5403: fresh MCP evidence creates this checkout's identity; the old
    checkout's materialization receipt beside it must not then fail every ledger load."""
    import shutil

    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.scope import InstallScope

    _install_write(project, _Logger())
    session = DeploymentMaterializationSession(project, InstallScope.PROJECT, None)
    sibling = session.state_path
    sibling.write_text(
        json.dumps({**session.binding(), "records": [], "destinations": {}, "bindings": {}}),
        encoding="utf-8",
    )
    shutil.rmtree(project / ".apm-local")  # a re-clone: the identity is not committed

    _install_write(project, _Logger())

    DeploymentMaterializationSession(project, InstallScope.PROJECT, None)  # loads, no raise
    assert sibling.with_name(sibling.name + ".superseded").is_file(), "kept, never deleted"
    assert not sibling.exists()


@pytest.mark.parametrize("shape", ["not-json", "malformed-records"])
def test_an_unusable_sibling_receipt_stays_while_the_evidence_is_set_aside(
    project: Path, shape: str
) -> None:
    """Copilot #5403: a sibling receipt that is not well-formed is never archived (the
    ledger keeps reporting it), and it never undoes the evidence set-aside or its warning."""
    import shutil

    from apm_cli.core.deployment_ledger import DeploymentMaterializationSession
    from apm_cli.core.scope import InstallScope

    _install_write(project, _Logger())
    session = DeploymentMaterializationSession(project, InstallScope.PROJECT, None)
    evidence, sibling = session.mcp_state_path, session.state_path
    old = evidence.read_bytes()
    body = {**session.binding(), "records": [{"bad": 1}], "destinations": {}, "bindings": {}}
    sibling.write_text("{not json" if shape == "not-json" else json.dumps(body), encoding="utf-8")
    before = sibling.read_bytes()
    shutil.rmtree(project / ".apm-local")
    logger = _Logger()

    _install_write(project, logger)

    _assert_set_aside(logger.warnings, evidence, old)
    assert sibling.read_bytes() == before, "an unusable sibling stays in place"


def _null_root_identity(data: dict) -> None:
    data["root_identity"] = None


def _string_root_identity(data: dict) -> None:
    data["root_identity"] = "corrupt"


def _device_only_change(data: dict) -> None:
    """Same UUID and inode, another device and no matching birth time: ambiguous."""
    data["root_identity"][0] += 1
    data["root_birth_time"] = 1.0


def _another_uuid_no_writes(data: dict) -> None:
    data["installation"] = "0" * 32
    del data["writes"]


@pytest.mark.parametrize(
    "corrupt",
    [
        "text",
        _null_root_identity,
        _string_root_identity,
        _device_only_change,
        _another_uuid_no_writes,
    ],
    ids=[
        "not-json",
        "null-root-identity",
        "string-root-identity",
        "device-only-change",
        "another-uuid-no-writes",
    ],
)
def test_corrupt_evidence_is_never_set_aside_by_an_install(project: Path, corrupt) -> None:
    """Only well-formed evidence with positive proof of another installation rotates."""
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    if corrupt == "text":
        path.write_text("{not json")
    else:
        data = json.loads(path.read_text())
        corrupt(data)
        path.write_text(json.dumps(data))
    before = path.read_bytes()
    logger = _Logger()

    _retire(project, logger)

    assert SERVER in _servers(project)
    assert path.read_bytes() == before, "corrupt evidence stays in place"
    assert not path.with_name(path.name + ".superseded").exists()
    assert logger.warnings and "Kept every MCP entry" in logger.warnings[0]


def _assert_set_aside(warnings: list[str], path: Path, old: bytes) -> None:
    aside = path.with_name(path.name + ".superseded")
    assert len(warnings) == 1 and "Set aside MCP write evidence" in warnings[0], warnings
    assert aside.read_bytes() == old, "the old evidence is kept byte for byte"


def test_a_corrupt_evidence_file_is_rejected(project: Path) -> None:
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    path.write_text("{not json")

    with pytest.raises(ValueError, match="remove that file to start a new record"):
        McpWriteReceipts.open(project, user_scope=False)


def test_a_symlinked_evidence_file_is_refused(project: Path, tmp_path: Path) -> None:
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(path.read_text())
    path.unlink()
    path.symlink_to(elsewhere)

    with pytest.raises(PathTraversalError):
        McpWriteReceipts.open(project, user_scope=False)


def test_the_exact_written_key_is_recorded_not_an_identical_user_entry(project: Path) -> None:
    """A registry server written under its short key never claims the user's full-name entry."""
    full = "owner/demo"
    _write_entries(project, {full: ENTRY})
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        _write_entries(project, {**_existing(project), "demo": ENTRY})
        note_mcp_write("copilot", full, mcp_native_hash(ENTRY), None)
    logger = _Logger()

    _retire(project, logger)

    assert set(json.loads(_config(project).read_text())["mcpServers"]) == {full}
    assert logger.removed == {full}


def test_a_declared_server_on_the_same_native_key_keeps_its_entry(project: Path) -> None:
    """Replacing registry ``owner/demo`` with a self-defined ``demo`` keeps the shared entry."""
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        _write_entries(project, {"demo": ENTRY})
        note_mcp_write("copilot", "owner/demo", mcp_native_hash(ENTRY), None)
    before = _config(project).read_bytes()

    retire_undeclared_mcp_writes(
        {"demo"}, project_root=project, user_scope=False, exclude=None, logger=_Logger()
    )

    assert _config(project).read_bytes() == before


@pytest.mark.parametrize("exclude", ["Copilot", "copilot"])
def test_an_excluded_runtime_is_never_retired(project: Path, exclude: str) -> None:
    _install_write(project, _Logger())
    before = _config(project).read_bytes()

    retire_undeclared_mcp_writes(
        set(), project_root=project, user_scope=False, exclude=exclude, logger=_Logger()
    )

    assert _config(project).read_bytes() == before


# The entry is still there, but Claude's strict JSON reader cannot parse a comment.
_COMMENTED = '{ // note\n "mcpServers": ' + json.dumps({SERVER: ENTRY}) + "}"


@pytest.mark.parametrize(
    "document",
    ["{not json", "[]", "3", _COMMENTED],
    ids=["truncated", "list-root", "scalar", "commented-strict-json"],
)
def test_an_unreadable_config_keeps_its_evidence_and_reports_it(
    project: Path, document: str
) -> None:
    """A config that is not a JSON object can hold no entry APM wrote: pruning keeps the
    receipt (never deletes evidence on it) and the retirement names the kept server."""
    _install_write(project, _Logger())
    _config(project).write_text(document)
    logger = _Logger()

    _retire(project, logger)
    forget_removed_mcp_writes(project, user_scope=False)

    assert _config(project).read_text() == document
    assert [w for w in logger.warnings if f"Kept MCP server '{SERVER}'" in w]
    kept = kept_mcp_writes(project, user_scope=False, managed=())
    assert [write.name for write, _ in kept] == [SERVER]
    _write_entries(project, {SERVER: ENTRY})
    _retire(project, _Logger())
    assert _config(project).read_text().count(SERVER) == 0, "repaired: the entry is retired"


def test_a_removal_that_does_not_happen_keeps_the_record(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_write(project, _Logger())
    monkeypatch.setattr(
        "apm_cli.integration.mcp_integrator._clean_json_mcp_config", lambda *a, **k: 0
    )
    logger = _Logger()

    _retire(project, logger)

    assert SERVER in _config(project).read_text() and not logger.removed
    assert [w for w in logger.warnings if f"Kept MCP server '{SERVER}'" in w]
    kept = kept_mcp_writes(project, user_scope=False, managed=())
    assert [write.name for write, _ in kept] == [SERVER]


def test_exact_key_removal_handles_hermes_yaml_and_opencode_v2(project: Path) -> None:
    import yaml

    from apm_cli.factory import ClientFactory
    from apm_cli.integration.mcp_integrator_install import _remove_native_entry

    hermes = ClientFactory.create_client("hermes", project_root=project, user_scope=True)
    hermes_cfg = Path(hermes.get_config_path())
    hermes_cfg.parent.mkdir(parents=True)
    hermes_cfg.write_text("mcp_servers:\n  demo:\n    command: x\n  keep:\n    command: y\n")
    opencode = ClientFactory.create_client("opencode", project_root=project, user_scope=False)
    opencode_cfg = Path(opencode.get_config_path())
    v2 = {"mcp": {"servers": {"demo": {"command": ["x"]}, "keep": {"command": ["y"]}}}}
    opencode_cfg.write_text(json.dumps(v2))

    _remove_native_entry(hermes, "demo", NullCommandLogger())
    _remove_native_entry(opencode, "demo", NullCommandLogger())

    assert set(yaml.safe_load(hermes_cfg.read_text())["mcp_servers"]) == {"keep"}
    assert set(json.loads(opencode_cfg.read_text())["mcp"]["servers"]) == {"keep"}


def test_audit_reports_unusable_evidence(project: Path) -> None:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.policy.ci_checks import _kept_mcp_entries

    _install_write(project, _Logger())
    McpWriteReceipts.open(project, user_scope=False).path.write_text("{not json")
    before = _config(project).read_bytes()

    (check,) = _kept_mcp_entries(project, LockFile(), user_scope=False, lockless=True)

    assert check.name == "kept-mcp-entries" and not check.passed
    assert any("Invalid MCP write evidence" in detail for detail in check.details)
    assert _config(project).read_bytes() == before, "audit must not change the config"
    locked = _kept_mcp_entries(project, LockFile(), user_scope=False)
    assert locked == () and _config(project).read_bytes() == before, "a lockfile governs"


def test_audit_reads_user_scope_evidence_from_the_deployment_root(project: Path) -> None:
    from apm_cli.factory import ClientFactory
    from apm_cli.policy.ci_checks import run_baseline_checks

    home = Path.home()
    config = Path(
        ClientFactory.create_client("copilot", project_root=home, user_scope=True).get_config_path()
    )
    config.parent.mkdir(parents=True, exist_ok=True)
    with journal_mcp_writes(home, user_scope=True, logger=_Logger()):
        config.write_text(json.dumps({"mcpServers": {SERVER: ENTRY}}))
        note_mcp_write("copilot", SERVER, mcp_native_hash(ENTRY))
    config.write_text(json.dumps({"mcpServers": {SERVER: {**ENTRY, "args": ["--edited"]}}}))
    retire_undeclared_mcp_writes(
        set(), project_root=home, user_scope=True, exclude=None, logger=_Logger()
    )
    apm_home = home / ".apm"
    apm_home.mkdir(exist_ok=True)
    (apm_home / "apm.yml").write_text("name: user\nversion: 1.0.0\n")

    result = run_baseline_checks(apm_home, ci_mode=True)

    kept = [check for check in result.checks if check.name == "kept-mcp-entries"]
    assert kept and not kept[0].passed, [check.name for check in result.checks]
    assert SERVER in config.read_text(), "the kept user-scope entry stays configured"


def test_a_self_defined_server_with_a_full_name_does_not_protect_the_short_key(
    project: Path,
) -> None:
    """``owner/demo`` (under ``demo``) replaced by self-defined ``other/demo``: ``demo`` retires."""
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        _write_entries(project, {"demo": ENTRY, "other/demo": ENTRY})
        note_mcp_write("copilot", "owner/demo", mcp_native_hash(ENTRY), None)

    retire_undeclared_mcp_writes(
        {"other/demo"},
        declared_configs={"other/demo": {"name": "other/demo", "registry": False}},
        project_root=project,
        user_scope=False,
        exclude=None,
        logger=_Logger(),
    )

    assert set(json.loads(_config(project).read_text())["mcpServers"]) == {"other/demo"}


def test_audit_reports_symlinked_evidence_without_following_it(
    project: Path, tmp_path: Path
) -> None:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.policy.ci_checks import _kept_mcp_entries

    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(path.read_text())
    path.unlink()
    path.symlink_to(elsewhere)
    before = elsewhere.read_bytes()

    (check,) = _kept_mcp_entries(project, LockFile(), user_scope=False, lockless=True)

    assert not check.passed
    assert any("Unusable MCP write evidence" in detail for detail in check.details)
    assert elsewhere.read_bytes() == before


@pytest.mark.parametrize("writes", [{}, ""])
def test_a_receipt_whose_writes_is_not_a_list_is_unusable(project: Path, writes) -> None:
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    data = json.loads(path.read_text())
    data["writes"] = writes
    path.write_text(json.dumps(data))
    before = _config(project).read_bytes()

    _retire(project, _Logger())

    assert _config(project).read_bytes() == before
    with pytest.raises(ValueError, match="Invalid MCP write evidence"):
        McpWriteReceipts.open(project, user_scope=False)


def test_a_config_the_remover_cannot_rewrite_keeps_the_entry(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.install.errors import RequiredIntegrationError

    def refuse(*_args, **_kwargs):
        raise RequiredIntegrationError("cannot rewrite")

    _install_write(project, _Logger())
    monkeypatch.setattr("apm_cli.integration.mcp_integrator._clean_json_mcp_config", refuse)
    logger = _Logger()

    _retire(project, logger)

    assert SERVER in _config(project).read_text() and not logger.removed
    assert [w for w in logger.warnings if f"Kept MCP server '{SERVER}'" in w]


# -- follow-ups (#4801) --------------------------------------------------------


def _user_write(home: Path, profile: str, logger: _Logger) -> Path:
    """A user-scope install with ``COPILOT_HOME`` set to *profile*: write and note the entry."""
    from apm_cli.factory import ClientFactory

    config = Path(
        ClientFactory.create_client("copilot", project_root=home, user_scope=True).get_config_path()
    )
    assert config.parent == home / profile
    config.parent.mkdir(parents=True, exist_ok=True)
    with journal_mcp_writes(home, user_scope=True, logger=logger):
        config.write_text(json.dumps({"mcpServers": {SERVER: ENTRY}}))
        note_mcp_write("copilot", SERVER, mcp_native_hash(ENTRY))
    return config


def test_each_runtime_profile_keeps_its_own_record(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Path.home()
    monkeypatch.setenv("COPILOT_HOME", str(home / "a"))
    first = _user_write(home, "a", _Logger())
    monkeypatch.setenv("COPILOT_HOME", str(home / "b"))
    second = _user_write(home, "b", _Logger())

    configs = {w.config for w in McpWriteReceipts.open(home, user_scope=True).writes.values()}
    assert configs == {first.absolute().as_posix(), second.absolute().as_posix()}

    logger = _Logger()
    retire_undeclared_mcp_writes(
        set(), project_root=home, user_scope=True, exclude=None, logger=logger
    )

    assert SERVER not in json.loads(second.read_text())["mcpServers"]
    assert SERVER in json.loads(first.read_text())["mcpServers"], "another profile changed"
    assert not logger.warnings, "another profile's record is not this install's to report"
    monkeypatch.setenv("COPILOT_HOME", str(home / "a"))
    retire_undeclared_mcp_writes(
        set(), project_root=home, user_scope=True, exclude=None, logger=_Logger()
    )
    assert SERVER not in json.loads(first.read_text())["mcpServers"]
    assert McpWriteReceipts.open(home, user_scope=True).writes == {}


def test_a_record_of_another_config_is_left_untouched(project: Path) -> None:
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    data = json.loads(path.read_text())
    data["writes"][0]["config"] = "/elsewhere/mcp.json"
    path.write_text(json.dumps(data))
    before = _config(project).read_bytes()
    logger = _Logger()

    _retire(project, logger)

    assert _config(project).read_bytes() == before
    assert not logger.warnings and not logger.removed
    (write,) = McpWriteReceipts.open(project, user_scope=False).writes.values()
    assert write.config == "/elsewhere/mcp.json" and not write.kept
    assert kept_mcp_writes(project, user_scope=False, managed=()) == []


def test_a_kept_entry_is_announced_while_a_lockfile_governs(project: Path) -> None:
    _install_write(project, _Logger())
    _write_entries(project, {SERVER: {**ENTRY, "args": ["--edited"]}})
    _retire(project, _Logger())
    before = _config(project).read_bytes()
    logger = _Logger()

    retire_undeclared_mcp_writes(
        set(), project_root=project, user_scope=False, exclude=None, logger=logger, retire=False
    )

    assert _config(project).read_bytes() == before
    assert [w for w in logger.warnings if f"Kept MCP server '{SERVER}' in .mcp.json" in w]
    declared = _Logger()
    retire_undeclared_mcp_writes(
        {SERVER},
        project_root=project,
        user_scope=False,
        exclude=None,
        logger=declared,
        retire=False,
    )
    assert not declared.warnings, "a declared server is not announced as kept"


def test_unusable_evidence_met_without_a_lockfile_stays_reported(project: Path) -> None:
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.policy.ci_checks import _kept_mcp_entries

    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    path.write_text("{not json")
    assert _kept_mcp_entries(project, LockFile(), user_scope=False) == (), "not yet met"

    _retire(project, _Logger())

    (check,) = _kept_mcp_entries(project, LockFile(), user_scope=False)
    assert any("Invalid MCP write evidence" in detail for detail in check.details)
    logger = _Logger()
    retire_undeclared_mcp_writes(
        set(), project_root=project, user_scope=False, exclude=None, logger=logger, retire=False
    )
    assert [w for w in logger.warnings if "Kept every MCP entry" in w]
    assert path.read_text() == "{not json", "the unusable evidence itself is left as is"

    path.unlink()
    assert _kept_mcp_entries(project, LockFile(), user_scope=False) == ()
    _retire(project, _Logger())
    assert not list(path.parent.glob("*.unusable")), "the note is cleared once evidence is usable"


def test_the_unusable_note_is_never_written_through_a_linked_directory(
    project: Path, tmp_path: Path
) -> None:
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    receipts = path.parent.parent
    elsewhere = tmp_path / "elsewhere"
    receipts.rename(elsewhere)
    receipts.symlink_to(elsewhere, target_is_directory=True)

    _retire(project, _Logger())

    assert SERVER in _servers(project), "unusable evidence must not remove anything"
    assert not list(elsewhere.rglob("*.unusable")), "nothing is written outside APM_HOME"


def test_a_located_rewrite_supersedes_the_key_less_record(project: Path) -> None:
    """#4861: ``owner/demo`` recorded key-less, then rewritten under ``demo``: one record."""
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        note_mcp_write("copilot", "owner/demo", mcp_native_hash(ENTRY), None)
    assert [w.key for w in McpWriteReceipts.open(project, user_scope=False).writes.values()] == [
        None
    ]
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        _write_entries(project, {"demo": ENTRY})
        note_mcp_write("copilot", "owner/demo", mcp_native_hash(ENTRY), None)
    _retire(project, _Logger())
    logger = _Logger()

    retire_undeclared_mcp_writes(
        set(), project_root=project, user_scope=False, exclude=None, logger=logger, retire=False
    )

    assert "demo" not in _existing(project), "the proven rewrite retires"
    assert McpWriteReceipts.open(project, user_scope=False).writes == {}
    assert not logger.warnings, "no stale key-less record is announced"
    assert kept_mcp_writes(project, user_scope=False, managed=()) == []


def test_announce_only_skips_a_server_redeclared_on_the_same_native_key(project: Path) -> None:
    """#4861: a kept ``owner/demo`` (key ``demo``) redeclared as self-defined ``demo``."""
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        _write_entries(project, {"demo": ENTRY})
        note_mcp_write("copilot", "owner/demo", mcp_native_hash(ENTRY), None)
    _write_entries(project, {"demo": {**ENTRY, "args": ["--edited"]}})
    _retire(project, _Logger())
    before = _config(project).read_bytes()
    logger = _Logger()

    retire_undeclared_mcp_writes(
        {"demo"}, project_root=project, user_scope=False, exclude=None, logger=logger, retire=False
    )

    assert _config(project).read_bytes() == before, "announce-only never edits the config"
    assert not logger.warnings, logger.warnings
    assert kept_mcp_writes(project, user_scope=False, managed={"demo"}) == [], "audit agrees"


def test_symlinked_evidence_is_reported_on_a_lockless_install(
    project: Path, tmp_path: Path
) -> None:
    """#4861: unusable evidence that is not McpWriteEvidenceError is still announced."""
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text(path.read_text())
    path.unlink()
    path.symlink_to(elsewhere)
    before = _config(project).read_bytes()
    logger = _Logger()

    _retire(project, logger)

    assert _config(project).read_bytes() == before, "unusable evidence must not remove anything"
    assert [w for w in logger.warnings if "Kept every MCP entry APM no longer deploys" in w]


# -- #5611: a recreated root (same path, scope and identity, another inode) ----


def _recreate_root(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Report *root* at another inode, as a container started from a rebuilt image does."""
    import os

    real_stat, resolved = Path.stat, root.resolve()

    def stat(self: Path, *args, **kwargs) -> os.stat_result:
        result = real_stat(self, *args, **kwargs)
        if self != resolved:
            return result
        fields = list(result)
        fields[1] += 1  # st_ino
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "stat", stat)


def test_a_recreated_root_rebinds_evidence_its_entries_prove(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    recorded = json.loads(path.read_text())
    _recreate_root(monkeypatch, project)

    store = McpWriteReceipts.open_for_install(project, user_scope=False, logger=_Logger())
    assert [write.name for write in store.writes.values()] == [SERVER]
    store.save()

    rebound = json.loads(path.read_text())
    assert rebound["root_identity"] == [
        recorded["root_identity"][0],
        recorded["root_identity"][1] + 1,
    ]
    assert rebound["writes"] == recorded["writes"]
    assert _servers(project) == {SERVER: ENTRY}


def _record_other_profile(project: Path, evidence: Path, entry: dict = ENTRY) -> Path:
    """Record the entry for a second profile's config too, holding *entry* (#5633)."""
    other = project / "profile-b" / ".mcp.json"
    other.parent.mkdir()
    other.write_text(json.dumps({"mcpServers": {SERVER: entry}}, indent=2) + "\n")
    data = json.loads(evidence.read_text())
    data["writes"].append({**data["writes"][0], "config": other.absolute().as_posix()})
    evidence.write_text(json.dumps(data))
    return other


def test_a_recreated_root_rebinds_evidence_every_profile_proves(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5633: entries recorded for two profiles, both untouched, rebind; nothing is rewritten."""
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    other = _record_other_profile(project, path)
    recorded = json.loads(path.read_text())
    entries = {config: config.read_bytes() for config in (_config(project), other)}
    _recreate_root(monkeypatch, project)

    store = McpWriteReceipts.open_for_install(project, user_scope=False, logger=_Logger())
    store.save()

    rebound = json.loads(path.read_text())
    assert rebound["root_identity"][1] == recorded["root_identity"][1] + 1
    assert sorted(w["config"] for w in rebound["writes"]) == sorted(
        w["config"] for w in recorded["writes"]
    )
    assert {config: config.read_bytes() for config in entries} == entries


@pytest.mark.parametrize(
    "change", ["edited", "removed", "no-writes", "other-profile-edited", "array-table"]
)
def test_a_recreated_root_without_entry_proof_is_refused_not_set_aside(
    project: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from apm_cli.install.mcp.write_receipts import McpRecreatedRootError

    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    if change == "edited":
        _write_entries(project, {SERVER: {**ENTRY, "args": ["--edited"]}})
    elif change == "removed":
        _write_entries(project, {})
    elif change == "array-table":
        # A list the extraction would coerce back into the entry proves nothing (#5653).
        _config(project).write_text(json.dumps({"mcpServers": [[SERVER, ENTRY]]}))
    elif change == "other-profile-edited":
        # The entry recorded for another profile's config was edited (#5633).
        _record_other_profile(project, path, {**ENTRY, "args": ["--edited"]})
    else:
        data = json.loads(path.read_text())
        data["writes"] = []
        path.write_text(json.dumps(data))
    config, evidence = _config(project).read_bytes(), path.read_bytes()
    _recreate_root(monkeypatch, project)

    with pytest.raises(McpRecreatedRootError) as refused:
        McpWriteReceipts.open_for_install(project, user_scope=False, logger=_Logger())

    message = str(refused.value)
    assert "appears to have been recreated" in message
    assert f"remove {path}, then run 'apm install' to write new receipts" in message
    assert _config(project).read_bytes() == config
    assert path.read_bytes() == evidence
    assert not path.with_name(path.name + ".superseded").exists()


# -- #5649: every MCP harness's profile re-verifies through its own adapter ------

_STDIO = '{"type": "stdio", "command": "demo", "args": ["--stdio"]}'
_MCP_SERVERS = '{"mcpServers": {"demo": {"command": "demo", "args": ["--stdio"]}}}\n'
_HARNESS_CONFIGS = {
    "antigravity": _MCP_SERVERS,
    "claude": _MCP_SERVERS,
    "codex": '[mcp_servers.demo]\ncommand = "demo"\nargs = ["--stdio"]\n',
    "cursor": _MCP_SERVERS,
    "gemini": _MCP_SERVERS,
    "hermes": 'model: kept\nmcp_servers:\n  demo:\n    command: demo\n    args: ["--stdio"]\n',
    "intellij": '// JetBrains Copilot\n{"servers": {"demo": ' + _STDIO + ",}}\n",
    "kiro": _MCP_SERVERS,
    "opencode": (
        '{"mcp": {"servers": {"demo": '
        '{"type": "local", "command": ["demo", "--stdio"], "enabled": true}}}}\n'
    ),
    "vscode": '{"servers": {"demo": ' + _STDIO + "}}\n",
    "windsurf": _MCP_SERVERS,
}


_JSON_HARNESSES = ("antigravity", "claude", "cursor", "gemini", "kiro", "opencode", "vscode")
_CHANGES = ("unchanged", "edited", "malformed")
_HARNESS_CASES = [
    *[(runtime, change) for runtime in sorted(_HARNESS_CONFIGS) for change in _CHANGES],
    # A leading BOM is valid input to these harnesses' own reads (#5596).
    *[(runtime, "bom") for runtime in _JSON_HARNESSES],
]


@pytest.mark.promise("P-OWN-deployment-provenance-state", "P-LAW-ownership.preserve_unowned")
@pytest.mark.parametrize(("runtime", "change"), _HARNESS_CASES)
def test_a_recreated_root_reverifies_another_profile_through_its_harness_adapter(
    project: Path, monkeypatch: pytest.MonkeyPatch, runtime: str, change: str
) -> None:
    """#5649: an entry recorded in another profile's config, in that harness's own format.

    The recorded hash is what the harness adapter fingerprints from its selected
    config. The same entry in another profile rebinds (with a leading BOM too);
    an edited entry or a truncated, unparsable config is refused.
    """
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.factory import _MCP_CLIENT_REGISTRY, ClientFactory
    from apm_cli.install.mcp.write_receipts import McpRecreatedRootError

    assert set(_HARNESS_CONFIGS) == set(_MCP_CLIENT_REGISTRY) - {"copilot"}
    monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg"))
    for variable in ("HERMES_HOME", "CODEX_HOME", "COPILOT_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(variable, raising=False)
    client = ClientFactory.create_client(runtime, project_root=project, user_scope=False)
    text = _HARNESS_CONFIGS[runtime]
    selected = Path(client.get_config_path())
    selected.parent.mkdir(parents=True, exist_ok=True)
    selected.write_text(text, encoding="utf-8")
    native = MCPConflictDetector(client).get_existing_server_configs()["demo"]
    recorded = mcp_native_hash(client.managed_server_config(native))
    other = project / "other-profile" / selected.name
    other.parent.mkdir()
    other.write_text(
        {
            "unchanged": text,
            "bom": "\ufeff" + text,
            "edited": text.replace("--stdio", "--edited"),
            "malformed": text[: len(text) // 2],
        }[change],
        encoding="utf-8",
    )
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    data = json.loads(path.read_text())
    row = {"runtime": runtime, "name": "demo", "key": "demo", "hash": recorded}
    data["writes"].append({**row, "config": other.absolute().as_posix(), "kept": False})
    path.write_text(json.dumps(data))
    evidence, config = path.read_bytes(), other.read_bytes()
    _recreate_root(monkeypatch, project)

    if change in ("unchanged", "bom"):
        store = McpWriteReceipts.open_for_install(project, user_scope=False, logger=_Logger())
        store.save()
        rebound = json.loads(path.read_text())
        assert rebound["root_identity"][1] == data["root_identity"][1] + 1
        assert other.read_bytes() == config
        return
    with pytest.raises(McpRecreatedRootError) as refused:
        McpWriteReceipts.open_for_install(project, user_scope=False, logger=_Logger())
    assert f"remove {path}, then run 'apm install' to write new receipts" in str(refused.value)
    assert path.read_bytes() == evidence
    assert other.read_bytes() == config


@pytest.mark.parametrize("runtime", ["codex", "intellij"])
def test_a_malformed_other_profile_never_logs_its_content(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    runtime: str,
) -> None:
    """#5653: a parse failure logs the error type and position only, never config content.

    TOML: a duplicate key named by the secret makes tomlkit's error echo it
    (``KeyAlreadyPresent``). JSONC: the JSON error names no content; the cell
    guards that it stays so.
    """
    import logging

    from apm_cli.core.receipt_root import profile_mcp_entries
    from apm_cli.factory import ClientFactory

    monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg"))
    secret = "^SENTINEL-x9yz"
    text = {
        "codex": f'[mcp_servers.demo]\ncommand = "demo"\n"{secret}" = "a"\n"{secret}" = "b"\n',
        "intellij": '// JetBrains Copilot\n{"servers": {"demo": {"token": "' + secret + "\x01\n",
    }[runtime]
    config = project / "other-profile" / "mcp-config"
    config.parent.mkdir()
    config.write_text(text, encoding="utf-8")
    client = ClientFactory.create_client(runtime, project_root=project, user_scope=False)
    source = logging.getLogger("apm_cli.core.receipt_root")
    level = source.level
    source.setLevel(logging.DEBUG)
    source.addHandler(caplog.handler)
    caplog.handler.setLevel(logging.DEBUG)
    try:
        assert profile_mcp_entries(client, config) is None
    finally:
        source.removeHandler(caplog.handler)
        source.setLevel(level)

    assert "Unproven MCP profile" in caplog.text  # the proof's own debug line was captured
    captured = capsys.readouterr()
    for stream in (caplog.text, captured.out, captured.err):
        assert "SENTINEL" not in stream
        assert secret[0] not in stream
    assert config.read_text(encoding="utf-8") == text


def test_a_recreated_root_whose_selected_config_is_a_fifo_is_refused_without_blocking(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5653: the selected profile is read through the hardened reader too."""
    import os
    import sys

    from apm_cli.install.mcp.write_receipts import McpRecreatedRootError

    if sys.platform == "win32":
        pytest.skip("no FIFOs on Windows")
    _install_write(project, _Logger())
    path = McpWriteReceipts.open(project, user_scope=False).path
    evidence = path.read_bytes()
    _config(project).unlink()
    os.mkfifo(_config(project))
    _recreate_root(monkeypatch, project)

    with pytest.raises(McpRecreatedRootError):
        McpWriteReceipts.open_for_install(project, user_scope=False, logger=_Logger())

    assert path.read_bytes() == evidence
    assert _config(project).is_fifo()


def test_an_array_server_table_is_never_retired_through(project: Path) -> None:
    """#5653: a list never coerces into the entry APM wrote, so nothing is removed from it."""
    _install_write(project, _Logger())
    _config(project).write_text(json.dumps({"mcpServers": [[SERVER, ENTRY]]}) + "\n")
    before = _config(project).read_bytes()
    logger = _Logger()

    _retire(project, logger)

    assert _config(project).read_bytes() == before
    assert not logger.removed
    # Unproven, not gone: the entry is kept and named once, its evidence retained.
    assert len(logger.warnings) == 1 and f"Kept MCP server '{SERVER}'" in logger.warnings[0]


@pytest.mark.parametrize("kind", ["fifo", "symlink", "hardlink"])
def test_the_profile_reader_refuses_a_non_singly_linked_config(project: Path, kind: str) -> None:
    """#5653: the fd path itself refuses a FIFO, a final-component link and a hard link."""
    import os
    import sys

    from apm_cli.core.receipt_root import profile_mcp_entries
    from apm_cli.factory import ClientFactory

    if sys.platform == "win32" and kind != "hardlink":
        pytest.skip("no FIFOs or unprivileged symlinks on Windows")
    real = project / "real.json"
    real.write_text(json.dumps({"mcpServers": {SERVER: ENTRY}}) + "\n")
    config = project / "profile" / "mcp-config.json"
    config.parent.mkdir()
    if kind == "fifo":
        os.mkfifo(config)
    elif kind == "symlink":
        config.symlink_to(real)
    else:
        os.link(real, config)
    before = real.read_bytes()
    client = ClientFactory.create_client("copilot", project_root=project, user_scope=False)

    assert profile_mcp_entries(client, config) is None
    assert real.read_bytes() == before


def test_the_detector_reads_a_non_object_server_table_as_no_servers(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5653: the one rule both proofs share; a list never coerces into entries.

    Every view keeps a non-object table as read (user-scope Copilot raw, the
    project-scope Claude view too), so the detector reports it as not an
    object (None) and no proof treats it as empty.
    """
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.factory import ClientFactory

    monkeypatch.setenv("COPILOT_HOME", str(project.parent / "copilot-home"))
    client = ClientFactory.create_client("copilot", project_root=project, user_scope=True)
    config = Path(client.get_config_path())
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcpServers": [[SERVER, ENTRY]]}) + "\n")
    detector = MCPConflictDetector(client)

    before = config.read_bytes()
    assert detector.server_table() is None
    assert detector.get_existing_server_configs() == {}
    view = ClientFactory.create_client("claude", project_root=project, user_scope=False)
    _config(project).write_text(json.dumps({"mcpServers": [[SERVER, ENTRY]]}) + "\n")
    shared_before = _config(project).read_bytes()
    assert MCPConflictDetector(view).server_table() is None
    # Read-only: neither config is rewritten into an object table.
    assert config.read_bytes() == before
    assert _config(project).read_bytes() == shared_before


@pytest.mark.parametrize("runtime", ["copilot", "claude"])
def test_an_adapter_reads_a_list_server_table_as_no_entries(project: Path, runtime: str) -> None:
    """#5653: adapter reads share the owner rule; a list neither crashes nor yields entries."""
    from apm_cli.factory import ClientFactory

    client = ClientFactory.create_client(runtime, project_root=project, user_scope=False)
    config = Path(client.get_config_path())
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcpServers": [[SERVER, ENTRY]]}) + "\n")
    before = config.read_bytes()

    if runtime == "copilot":
        assert client._collect_previously_baked_keys(SERVER, SERVER) == (set(), False)
    else:
        assert client.native_conflict_guidance(SERVER, ENTRY) is None
    assert config.read_bytes() == before


def test_a_jetbrains_list_server_table_never_retires_its_write_record(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5653: a JetBrains config whose server table is a list is not confirmed absence.

    Its read-only view keeps the parsed document, so the one object-table rule
    reads it as proving nothing and a lockless install keeps the record.
    """
    from apm_cli.install.mcp.write_receipts import McpWrite, _ident

    monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg-config"))
    monkeypatch.setenv("LOCALAPPDATA", str(project.parent / "localappdata"))
    store = McpWriteReceipts.open(project, user_scope=True)
    config = store._config("intellij")
    assert config is not None
    Path(config).parent.mkdir(parents=True, exist_ok=True)
    Path(config).write_text(json.dumps({"servers": [[SERVER, ENTRY]]}) + "\n")
    write = McpWrite("intellij", SERVER, config, SERVER, mcp_native_hash(ENTRY))
    store.writes[_ident(write)] = write

    store.forget_absent()

    assert _ident(write) in store.writes


# -- #4864: a refused deselection's leftover retires on its write receipt --


def _deselection_leftover(root: Path, *, runtime: str = "copilot") -> None:
    """The refusal marked *runtime*'s record of SERVER unowned (the lock dropped its claim)."""
    mark_unowned_mcp_writes(root, user_scope=False, dropped={runtime: {SERVER}}, logger=_Logger())


def _reconcile_claimed(root: Path, claimed: dict[str, set[str]], logger: _Logger) -> None:
    """A later complete install with a lockfile: *claimed* is its per-runtime claims."""
    retire_unclaimed_mcp_writes(
        claimed, configs=None, project_root=root, user_scope=False, exclude=None, logger=logger
    )


def test_an_unowned_leftover_its_record_proves_is_retired(project: Path) -> None:
    _write_entries(project, {"user-mcp": {"type": "stdio", "command": "mine", "args": []}})
    _install_write(project, _Logger())
    _deselection_leftover(project)
    logger = _Logger()

    _reconcile_claimed(project, {"codex": {SERVER}}, logger)

    assert set(_servers(project)) == {"user-mcp"}
    assert logger.removed == {SERVER} and not logger.warnings
    assert McpWriteReceipts.open(project, user_scope=False).writes == {}


def test_an_unclaimed_entry_no_refusal_left_unowned_is_never_touched(project: Path) -> None:
    """A lock that merely does not claim an entry is not a refused deselection."""
    _install_write(project, _Logger())
    before = _config(project).read_bytes()
    logger = _Logger()

    _reconcile_claimed(project, {}, logger)

    assert _config(project).read_bytes() == before
    assert not logger.removed and not logger.warnings


@pytest.mark.parametrize(
    "claimed",
    [{"copilot": {SERVER}}, {"claude": {SERVER}}],
    ids=["claimed-again", "shared-destination-claimed"],
)
def test_a_claimed_leftover_or_destination_is_never_retired(
    project: Path, claimed: dict[str, set[str]]
) -> None:
    """Its runtime claims it again, or another runtime claims the same config and key."""
    _install_write(project, _Logger())
    _deselection_leftover(project)
    before = _config(project).read_bytes()
    logger = _Logger()

    _reconcile_claimed(project, claimed, logger)

    assert _config(project).read_bytes() == before
    assert not logger.removed


def test_an_edited_unowned_leftover_is_kept_and_reported(project: Path) -> None:
    _install_write(project, _Logger())
    _deselection_leftover(project)
    _write_entries(project, {SERVER: {**ENTRY, "args": ["--edited"]}})
    logger = _Logger()

    _reconcile_claimed(project, {}, logger)

    assert "--edited" in _config(project).read_text(encoding="utf-8")
    assert not logger.removed
    (warning,) = logger.warnings
    assert f"Kept MCP server '{SERVER}'" in warning
    assert "not the one APM last wrote for copilot" in warning
    ((write, _config_shown, retirable),) = unclaimed_mcp_writes(
        project, user_scope=False, claimed={}
    )
    assert write.name == SERVER and not retirable


def test_a_masked_fingerprint_keeps_and_reports_even_a_matching_leftover(project: Path) -> None:
    """Windsurf's fingerprint masks resolved values, so a match cannot show no edit."""
    from apm_cli.adapters.client.windsurf import WindsurfClientAdapter
    from apm_cli.install.mcp.fingerprint import is_masked_fingerprint

    config = Path.home() / ".codeium" / "windsurf" / "mcp_config.json"
    config.parent.mkdir(parents=True)
    entry = {"type": "http", "url": "http://127.0.0.1:8000/company"}
    recorded = WindsurfClientAdapter().managed_fingerprint(entry)
    assert is_masked_fingerprint(recorded)
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        config.write_text(json.dumps({"mcpServers": {SERVER: entry}}) + "\n")
        note_mcp_write("windsurf", SERVER, recorded)
    _deselection_leftover(project, runtime="windsurf")
    before = config.read_bytes()
    logger = _Logger()

    _reconcile_claimed(project, {}, logger)

    assert config.read_bytes() == before
    assert not logger.removed
    (warning,) = logger.warnings
    assert "cannot confirm the entry is the one it wrote" in warning
    ((_write, _shown, retirable),) = unclaimed_mcp_writes(project, user_scope=False, claimed={})
    assert not retirable


def test_audit_names_an_unowned_leftover_the_next_install_retires(project: Path) -> None:
    _install_write(project, _Logger())
    _deselection_leftover(project)

    ((write, shown, retirable),) = unclaimed_mcp_writes(project, user_scope=False, claimed={})

    assert (write.runtime, write.name, retirable) == ("copilot", SERVER, True)
    assert shown == ".mcp.json"
    assert SERVER in _config(project).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("key", "recorded", "entry", "spelling", "removed"),
    [
        (SERVER, "written", ENTRY, "recorded", True),
        (SERVER, "written", {**ENTRY, "args": ["--edited"]}, "recorded", False),
        (SERVER, None, ENTRY, "recorded", False),
        (None, "written", ENTRY, "recorded", False),
        ("other-mcp", "written", ENTRY, "recorded", False),
        (SERVER, "written", ENTRY, "windows-style", False),
    ],
    ids=["recorded-write", "edited", "no-fingerprint", "no-key", "other-key", "other-spelling"],
)
def test_a_receipt_removes_only_a_fingerprinted_write_at_its_exact_key(
    project: Path,
    key: str | None,
    recorded: str | None,
    entry: dict,
    spelling: str,
    removed: bool,
) -> None:
    """Without a fingerprint there is no baseline: the removal owner never proves it."""
    from apm_cli.install.mcp.write_receipts import McpWrite, _ident

    _write_entries(project, {SERVER: entry})
    store = McpWriteReceipts.open_for_install(project, user_scope=False, logger=_Logger())
    client = store._client("copilot")
    fingerprint = client.managed_fingerprint(ENTRY) if recorded == "written" else None
    # The config identity the store records (a POSIX absolute path on every OS). Another
    # spelling of the same file (backslashes, drive-letter case) is another identity: it
    # fails safe, never removed, and never treated as the selected config.
    config = store._config("copilot")
    if spelling == "windows-style":
        config = config.replace("/", "\\").swapcase()
    write = McpWrite("copilot", SERVER, config, key, fingerprint)
    store.writes[_ident(write)] = write
    before = _config(project).read_bytes()

    store.retire_undeclared(set(), exclude=None, logger=_Logger())

    if removed:
        assert SERVER not in _servers(project)
    else:
        assert _config(project).read_bytes() == before


def test_a_refusal_in_one_profile_never_marks_another_profile_s_record(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused deselection under profile b marks b's record only: profile a's proven,
    unclaimed entry is never retired by a later reconcile under a (#4864)."""
    home = Path.home()
    monkeypatch.setenv("COPILOT_HOME", str(home / "a"))
    first = _user_write(home, "a", _Logger())
    monkeypatch.setenv("COPILOT_HOME", str(home / "b"))
    _user_write(home, "b", _Logger())
    mark_unowned_mcp_writes(home, user_scope=True, dropped={"copilot": {SERVER}}, logger=_Logger())
    monkeypatch.setenv("COPILOT_HOME", str(home / "a"))
    before = first.read_bytes()
    logger = _Logger()

    retire_unclaimed_mcp_writes(
        {}, configs=None, project_root=home, user_scope=True, exclude=None, logger=logger
    )

    assert first.read_bytes() == before
    assert not logger.removed and not logger.warnings


_JSONC = '// JetBrains keeps comments\n{\n  "servers": {},\n}\n'


@pytest.mark.parametrize(
    ("name", "text", "jsonc", "parses"),
    [
        ("mcp.json", "[]", False, False),
        ("mcp.json", "3", False, False),
        ("mcp.json", '{"servers": {', False, False),
        ("mcp.json", _JSONC, True, True),
        ("mcp.json", _JSONC, False, False),
        ("mcp.json", "", False, True),
        ("config.yaml", "- a\n", False, False),
        ("config.toml", "[mcp_servers]\n", False, True),
        ("mcp.json", None, False, False),
    ],
    ids=[
        "list-root",
        "scalar",
        "truncated",
        "empty-jsonc",
        "jsonc-for-a-strict-reader",
        "blank",
        "yaml-list-root",
        "toml",
        "directory",
    ],
)
def test_an_empty_server_table_proves_absence_only_for_an_object_document(
    tmp_path: Path, name: str, text: str | None, jsonc: bool, parses: bool
) -> None:
    """Gate C (d): a ``[]`` root holds no entry APM wrote, so an empty table read from it
    is not evidence of absence. A commented file is valid only in its reader's dialect:
    JSONC for IntelliJ, never for a strict JSON reader."""
    config = tmp_path / name
    if text is None:
        config.mkdir()  # a directory at the config path holds no entry APM wrote
    else:
        config.write_text(text, encoding="utf-8")
    before = config.read_bytes() if text is not None else None

    assert _parses(str(config), jsonc=jsonc) is parses
    assert config.exists(), "judging a config never removes it"
    if before is not None:
        assert config.read_bytes() == before, "judging a config never rewrites it"


@pytest.mark.parametrize("user_scope", [False, True], ids=["project", "user"])
def test_the_audit_path_never_builds_the_client_that_creates_vscode(
    project: Path, user_scope: bool
) -> None:
    """Gate C (c) reachability trap: audit builds native comparison clients only for
    KNOWN_TARGETS profiles, and none is VS Code's adapter, whose get_config_path creates
    .vscode. A "vscode" profile would make the native-entry probe reach it."""
    from apm_cli.adapters.client.vscode import VSCodeClientAdapter
    from apm_cli.install.mcp.ownership import native_comparison_clients
    from apm_cli.integration.targets import KNOWN_TARGETS

    clients = native_comparison_clients(
        sorted(profile.name for profile in KNOWN_TARGETS.values()),
        project_root=project,
        user_scope=user_scope,
    )
    for client in clients.values():
        client.peek_config_path()

    vscode = [name for name, client in clients.items() if isinstance(client, VSCodeClientAdapter)]
    assert vscode == [], vscode
    assert not (project / ".vscode").exists()


# -- adopted shared entries (#6408) -----------------------------------------------

_SHARED_RUNTIME = "windsurf"  # keeps one user-wide MCP config, never a workspace one


def _shared(project: Path) -> Path:
    from apm_cli.factory import ClientFactory

    client = ClientFactory.create_client(_SHARED_RUNTIME, project_root=project)
    return Path(client.peek_config_path())


def _plant_shared(project: Path, servers: dict) -> Path:
    config = _shared(project)
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n")
    return config


def _adopt(project: Path, runtime: str = _SHARED_RUNTIME) -> McpWriteReceipts:
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        note_mcp_adoption(runtime, SERVER)
    return McpWriteReceipts.open(project, user_scope=False)


def test_an_adopted_shared_entry_is_recorded_apart_from_the_writes(project: Path) -> None:
    config = _plant_shared(project, {SERVER: ENTRY})

    store = _adopt(project)

    (adopted,) = store.adopted.values()
    assert (adopted.runtime, adopted.name, adopted.key) == (_SHARED_RUNTIME, SERVER, SERVER)
    assert adopted.config == config.absolute().as_posix()
    assert store.writes == {}
    # On disk: an adopted row with no fingerprint, and no write row.
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert data["writes"] == []
    assert data["adopted"] == [
        {"runtime": _SHARED_RUNTIME, "name": SERVER, "config": adopted.config, "key": SERVER}
    ]


def test_an_identical_workspace_entry_is_never_adopted(project: Path) -> None:
    _write_entries(project, {SERVER: ENTRY})

    store = _adopt(project, "copilot")

    assert store.adopted == {} and store.writes == {}
    assert not store.path.exists()


def test_an_adopted_entry_is_never_retired_or_removed(project: Path) -> None:
    """No removal authority: neither retirement path touches an adopted entry."""
    config = _plant_shared(project, {SERVER: ENTRY})
    _adopt(project)
    before = config.read_bytes()
    logger = _Logger()

    retire_undeclared_mcp_writes(
        set(), project_root=project, user_scope=False, exclude=None, logger=logger
    )
    retire_unclaimed_mcp_writes({}, {}, project, False, None, logger)

    assert config.read_bytes() == before
    assert not logger.removed and not logger.warnings
    assert set(McpWriteReceipts.open(project, user_scope=False).adopted) != set()


def test_an_adoption_is_dropped_once_its_entry_is_absent(project: Path) -> None:
    _plant_shared(project, {SERVER: ENTRY})
    _adopt(project)
    _plant_shared(project, {})

    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        pass

    store = McpWriteReceipts.open(project, user_scope=False)
    assert store.adopted == {} and not store.path.exists()


def test_an_adoption_this_project_then_writes_becomes_its_write(project: Path) -> None:
    _plant_shared(project, {SERVER: ENTRY})
    _adopt(project)

    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        note_mcp_write(_SHARED_RUNTIME, SERVER, mcp_native_hash(ENTRY))

    store = McpWriteReceipts.open(project, user_scope=False)
    assert store.adopted == {}
    assert [write.name for write in store.writes.values()] == [SERVER]
    data = json.loads(store.path.read_text(encoding="utf-8"))
    assert "adopted" not in data
    assert [row["name"] for row in data["writes"]] == [SERVER]


def test_a_looping_shared_config_link_adopts_nothing_and_never_raises(project: Path) -> None:
    """A symlink loop in place of the shared config makes ``Path.resolve`` raise
    RuntimeError before Python 3.13: the install records no adoption and goes on."""
    config = _shared(project)
    config.parent.mkdir(parents=True)
    try:
        config.symlink_to(config)
    except OSError:
        pytest.skip("symbolic links are not available")

    store = _adopt(project)

    assert store.adopted == {} and store.writes == {}
    assert not store.path.exists()
    assert config.is_symlink()


def test_write_evidence_of_a_looping_project_root_is_unreadable_not_a_crash(
    tmp_path: Path,
) -> None:
    """A project root that is a symlink to itself makes ``Path.resolve`` raise
    RuntimeError before Python 3.13 (#6472): the store reports its evidence as
    unreadable (OSError, its documented contract), which every caller handles."""
    root = tmp_path / "loop"
    try:
        root.symlink_to(root)
    except OSError:
        pytest.skip("symbolic links are not available")

    with pytest.raises(OSError, match="cannot be read"):
        McpWriteReceipts.open(root, user_scope=False)

    assert root.is_symlink() and os.readlink(root).removeprefix("\\\\?\\") == str(root)


def test_opening_write_evidence_resolves_the_project_root_once(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cost (#6472): opening the evidence walks the project root once. A second
    resolve of the root showed up as a repeated os-level lstat of every component.

    Pinned on the Linux kernel resolve form; the stock fallback (macOS, other POSIX)
    also walks the root again in materialization_evidence_paths, as it does on main.
    """
    from apm_cli.utils.realpath import kernel_resolves

    if not kernel_resolves():
        pytest.skip("the root walk is pinned for the Linux kernel resolve form")
    McpWriteReceipts.open(project, user_scope=False)
    walked: list[str] = []
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        walked.append(os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)

    store = McpWriteReceipts.open(project, user_scope=False)

    root_walk = {os.fspath(path) for path in (project, *project.parents)}
    repeated = sorted({path for path in walked if path in root_walk and walked.count(path) > 1})
    assert repeated == [], walked
    assert store.writes == {}
    assert project.is_dir()


def test_a_dangling_config_link_is_unknown_not_an_absent_config(project: Path) -> None:
    """A config path that is a link to a missing target (#6265) does not parse as an
    absent config, so the receipt store never forgets the writes it records."""
    from apm_cli.integration.user_config_reader import config_parses_as_object

    config = project / ".mcp.json"
    try:
        config.symlink_to(project / "gone.json")
    except OSError:
        pytest.skip("symbolic links are not available")

    assert config_parses_as_object(str(config)) is False
    assert config_parses_as_object(str(project / "absent.json")) is True
    assert config.is_symlink() and not config.exists()


@pytest.mark.parametrize("user_scope", [False, True])
def test_an_undeclared_claim_behind_a_dangling_config_link_is_unreadable(
    project: Path, user_scope: bool
) -> None:
    """The lock claims ``notes`` for Cursor, apm.yml no longer declares it, and the
    Cursor config is a dangling link (#6265): the verdict is unreadable at project and
    user scope, never stale (project) or kept (user)."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.factory import ClientFactory
    from apm_cli.install.mcp.kept_verdict import claim_verdict

    client = ClientFactory.create_client("cursor", project_root=project, user_scope=user_scope)
    config = Path(client.peek_config_path())
    config.parent.mkdir(parents=True, exist_ok=True)
    try:
        config.symlink_to(config.parent / "gone.json")
    except OSError:
        pytest.skip("symbolic links are not available")
    lock = LockFile()
    lock.mcp_target_servers = {"cursor": ["notes"]}

    verdict = claim_verdict(lock, {}, project_root=project, user_scope=user_scope)

    assert verdict.stale == [] and verdict.kept == []
    assert [(runtime, name, reason) for runtime, name, _, reason in verdict.unreadable] == [
        ("cursor", "notes", "its path is a broken or looping link, or cannot be read")
    ]
    assert config.is_symlink()


# -- JetBrains non-object root (#6386) -------------------------------------------


def _intellij_install(project: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Path, str]:
    """Write and note the entry in the JetBrains config; return the client, config and text."""
    from apm_cli.core.conflict_detector import MCPConflictDetector
    from apm_cli.factory import ClientFactory

    monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg"))
    # Windows resolves the JetBrains config under LOCALAPPDATA, not XDG_CONFIG_HOME.
    monkeypatch.setenv("LOCALAPPDATA", str(project.parent / "localappdata"))
    client = ClientFactory.create_client("intellij", project_root=project, user_scope=False)
    config = Path(client.get_config_path())
    config.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps({"servers": {SERVER: ENTRY}}, indent=2) + "\n"
    with journal_mcp_writes(project, user_scope=False, logger=_Logger()):
        config.write_text(text, encoding="utf-8")
        native = MCPConflictDetector(client).get_existing_server_configs()[SERVER]
        note_mcp_write("intellij", SERVER, mcp_native_hash(client.managed_server_config(native)))
    return client, config, text


@pytest.mark.parametrize(
    "document", ["[]", '"servers"', "3"], ids=["list-root", "string-root", "number-root"]
)
def test_a_non_object_jetbrains_config_keeps_its_receipt_until_repaired(
    project: Path, monkeypatch: pytest.MonkeyPatch, document: str
) -> None:
    """#6386: valid JSON that is not an object is unusable, never proof the entry is gone.

    Receipt pruning and lockless retirement keep the record; once the file is
    repaired, update proves the entry and retirement removes it as APM's own.
    """
    _client, config, text = _intellij_install(project, monkeypatch)
    config.write_text(document, encoding="utf-8")

    store = McpWriteReceipts.open(project, user_scope=False)
    (write,) = store.writes.values()
    assert store._presence(write) is None, "an unusable config proves nothing"
    store.forget_absent()
    store.save()
    logger = _Logger()
    _retire(project, logger)
    forget_removed_mcp_writes(project, user_scope=False)

    assert config.read_text(encoding="utf-8") == document, "the user's file is never rewritten"
    assert [w for w in logger.warnings if f"Kept MCP server '{SERVER}'" in w]
    assert [w.name for w, _ in kept_mcp_writes(project, user_scope=False, managed=())] == [SERVER]

    config.write_text(text, encoding="utf-8")
    repaired = McpWriteReceipts.open(project, user_scope=False)
    (write,) = repaired.writes.values()
    assert repaired.proven(write), "update still recognises the entry APM owns"
    _retire(project, _Logger())
    assert SERVER not in json.loads(config.read_text(encoding="utf-8"))["servers"]


@pytest.mark.parametrize("state", ["missing", "object-without-entry"])
def test_a_usable_jetbrains_config_without_the_entry_forgets_its_receipt(
    project: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """#6386: a missing file or an object without the entry is confirmed absence, as before."""
    config = _intellij_install(project, monkeypatch)[1]
    if state == "missing":
        config.unlink()
    else:
        config.write_text('{"servers": {}}\n', encoding="utf-8")

    store = McpWriteReceipts.open(project, user_scope=False)
    (write,) = store.writes.values()
    assert store._presence(write) is False
    store.forget_absent()
    store.save()
    assert McpWriteReceipts.open(project, user_scope=False).writes == {}


@pytest.mark.parametrize("profile", ["same", "switched"])
def test_a_looping_intellij_folder_keeps_only_the_selected_profile_s_receipt(
    project: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    """IntelliJ wrote to profile A; the selected profile's IntelliJ folder then loops
    (#6472). A's receipt is the selected config's own when A itself loops (kept as
    unverifiable), but proves nothing once XDG_CONFIG_HOME/LOCALAPPDATA selects another
    profile B: path identity decides, never the refused lookup."""
    _client, config, _text = _intellij_install(project, monkeypatch)
    if profile == "switched":
        monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg-b"))
        monkeypatch.setenv("LOCALAPPDATA", str(project.parent / "localappdata-b"))
        root = "localappdata-b" if sys.platform == "win32" else "xdg-b"
        folder = project.parent / root / "github-copilot" / "intellij"
    else:
        folder = config.parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.exists():
        config.unlink()
        folder.rmdir()
    try:
        folder.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")

    written = McpWriteReceipts.open(project, user_scope=False).written_to_selected()

    expected = {"intellij": {SERVER: config.absolute().as_posix()}} if profile == "same" else {}
    assert written == expected
    assert folder.is_symlink()


@pytest.mark.parametrize("profile", ["same", "switched"])
def test_a_kept_entry_in_a_looping_selected_intellij_folder_is_still_reported(
    project: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    """Install kept an undeclared IntelliJ entry; the selected profile's folder then loops
    (#6472). With no lock claim, audit still reports the kept entry (presence unknown,
    never a silent drop), and install neither forgets nor removes it. Once another
    profile is selected, the record proves nothing there and nothing is reported."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.policy.ci_checks import _kept_mcp_entries

    _client, config, _text = _intellij_install(project, monkeypatch)
    store = McpWriteReceipts.open(project, user_scope=False)
    (write,) = store.writes.values()
    store.mark_kept(write)
    store.save()
    if profile == "switched":
        monkeypatch.setenv("XDG_CONFIG_HOME", str(project.parent / "xdg-b"))
        monkeypatch.setenv("LOCALAPPDATA", str(project.parent / "localappdata-b"))
        root = "localappdata-b" if sys.platform == "win32" else "xdg-b"
        folder = project.parent / root / "github-copilot" / "intellij"
    else:
        folder = config.parent
    folder.parent.mkdir(parents=True, exist_ok=True)
    if folder.exists():
        config.unlink()
        folder.rmdir()
    try:
        folder.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")

    found = _kept_mcp_entries(project, LockFile(), user_scope=False)
    removed = McpWriteReceipts.open(project, user_scope=False).retire_undeclared(
        set(), exclude=None, logger=_Logger()
    )

    if profile == "same":
        (check,) = found
        assert check.name == "kept-mcp-entries" and check.details == [
            f"MCP server {SERVER!a} in {config.absolute().as_posix()} (intellij)"
        ]
    else:
        assert found == ()
    assert removed == set()
    (kept,) = McpWriteReceipts.open(project, user_scope=False).writes.values()
    assert kept.kept and kept.config == config.absolute().as_posix()
    assert folder.is_symlink()
