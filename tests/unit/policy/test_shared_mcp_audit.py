"""Owner cells for the shared user-wide MCP audit check (#4864)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.lockfile import LockFile
from apm_cli.factory import ClientFactory
from apm_cli.install.mcp.write_receipts import McpWrite, McpWriteReceipts, _ident
from apm_cli.models.apm_package import APMPackage
from apm_cli.policy.shared_mcp_audit import CHECK_NAME, check_shared_mcp_entries
from apm_cli.utils.yaml_io import dump_yaml

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-OWN-legacy-mcp-ownership-key-migration"),
]

_DECLARED = {"name": "notes", "registry": False, "transport": "http", "url": "http://x/y"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("APM_HOME", raising=False)
    return home


def _wrote(project: Path, runtime: str) -> Path:
    """Record on this machine that *project*'s install wrote ``notes`` for *runtime*."""
    project.mkdir(exist_ok=True)
    config = Path(ClientFactory.create_client(runtime, project_root=project).get_config_path())
    store = McpWriteReceipts.open(project, user_scope=False)
    # Spelled as install records it: the absolute POSIX path (backslash-free on Windows).
    write = McpWrite(runtime, "notes", config.absolute().as_posix(), "notes", "sha256:" + "0" * 64)
    store.writes[_ident(write)] = write
    store._dirty = True
    store.save()
    return config


def _lock(*, omitted: bool = False) -> LockFile:
    lock = LockFile()
    lock.mcp_servers = ["notes"]
    lock.mcp_configs = {"notes": dict(_DECLARED)}
    if omitted:
        lock.mcp_omissions = {"notes": {"reason": "deliberate"}}
    return lock


def _check(project: Path, lock: LockFile, target: str, user_scope: bool = False) -> tuple:
    """Run the check on a project whose apm.yml declares ``notes`` for *target*."""
    project.mkdir(exist_ok=True)
    dump_yaml(
        {
            "name": "p",
            "version": "1.0.0",
            "targets": [target],
            "dependencies": {"mcp": [_DECLARED]},
        },
        project / "apm.yml",
    )
    manifest = APMPackage.from_apm_yml(project / "apm.yml")
    return check_shared_mcp_entries(manifest, lock, [target], user_scope, True)


def test_a_declared_entry_missing_from_the_shared_config_is_reported(
    home: Path, tmp_path: Path
) -> None:
    shared = home / ".codeium" / "windsurf" / "mcp_config.json"
    shared.parent.mkdir(parents=True)
    shared.write_text(json.dumps({"mcpServers": {"other": {"url": "http://o"}}}))
    _wrote(tmp_path / "project", "windsurf")

    (result,) = _check(tmp_path / "project", _lock(), "windsurf")

    assert result.name == CHECK_NAME and result.passed and result.warned
    assert result.details == [
        f"MCP server 'notes' (windsurf): this project declares it, but it is missing from "
        f"{shared.as_posix()}"
    ]
    assert shared.read_text() == json.dumps({"mcpServers": {"other": {"url": "http://o"}}})


def test_an_entry_this_machine_never_wrote_is_never_judged(home: Path, tmp_path: Path) -> None:
    """A fresh clone or CI runner holds no write record: a missing entry proves nothing."""
    shared = home / ".codeium" / "windsurf" / "mcp_config.json"
    shared.parent.mkdir(parents=True)
    shared.write_text(json.dumps({"mcpServers": {}}))

    assert _check(tmp_path / "project", _lock(), "windsurf") == ()


def test_an_absent_shared_config_is_never_judged(home: Path, tmp_path: Path) -> None:
    config = _wrote(tmp_path / "project", "windsurf")

    assert _check(tmp_path / "project", _lock(), "windsurf") == ()
    assert not config.exists()


def test_a_looping_shared_config_link_is_unverifiable_not_an_error(
    home: Path, tmp_path: Path
) -> None:
    """A shared config that is a symlink to itself makes ``Path.resolve`` raise
    RuntimeError before Python 3.13; the check reports it as unverifiable instead."""
    config = _wrote(tmp_path / "project", "windsurf")
    config.parent.mkdir(parents=True)
    try:
        config.symlink_to(config)
    except OSError:
        pytest.skip("symbolic links are not available")

    (result,) = _check(tmp_path / "project", _lock(), "windsurf")

    assert result.name == CHECK_NAME and result.passed and result.warned
    assert result.details == [
        f"windsurf MCP config {config.as_posix()} cannot be read, so the 1 MCP server(s) "
        "this project declares there cannot be verified"
    ]
    assert config.is_symlink()


def _unusable(config: Path) -> list[str]:
    return [
        f"windsurf MCP config {config.as_posix()} cannot be read, so the 1 MCP server(s) "
        "this project declares there cannot be verified"
    ]


def test_a_looping_shared_config_parent_is_unverifiable_not_absent(
    home: Path, tmp_path: Path
) -> None:
    """The shared config's folder is a symlink to itself (#6472): ``lexists`` reads the
    config as absent, but a path that cannot be walked is unverifiable, not missing."""
    config = _wrote(tmp_path / "project", "windsurf")
    folder = config.parent
    folder.parent.mkdir(parents=True)
    try:
        folder.symlink_to(folder, target_is_directory=True)
    except OSError:
        pytest.skip("symbolic links are not available")

    (result,) = _check(tmp_path / "project", _lock(), "windsurf")

    assert result.name == CHECK_NAME and result.passed and result.warned
    assert result.details == _unusable(config)
    assert folder.is_symlink()


def test_a_shared_config_lstat_permission_error_is_unverifiable_not_absent(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``lstat`` of the shared config fails with a permission error (an unreadable
    folder, #6472): only a missing path is absent, so the config is unverifiable."""
    config = _wrote(tmp_path / "project", "windsurf")
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"mcpServers": {"notes": {"url": "http://x/y"}}}))
    real_lstat = os.lstat

    def lstat(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(config):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)

    (result,) = _check(tmp_path / "project", _lock(), "windsurf")

    assert result.name == CHECK_NAME and result.passed and result.warned
    assert result.details == _unusable(config)


@pytest.mark.parametrize("loop", ["file", "folder"])
def test_profile_entries_of_a_looping_config_path_are_unusable(
    home: Path, tmp_path: Path, loop: str
) -> None:
    """Control (#6472): the shared config reader opens without following links, so a
    looping file or folder is unusable (None), never an empty server table."""
    from apm_cli.core.receipt_root import profile_mcp_entries

    config = _wrote(tmp_path / "project", "windsurf")
    link = config if loop == "file" else config.parent
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(link)
    except OSError:
        pytest.skip("symbolic links are not available")
    client = ClientFactory.create_client("windsurf", project_root=tmp_path / "project")

    assert profile_mcp_entries(client, config) is None
    assert link.is_symlink() and os.readlink(link).removeprefix("\\\\?\\") == str(link)


def test_a_deliberately_omitted_server_is_never_judged(home: Path, tmp_path: Path) -> None:
    _wrote(tmp_path / "project", "windsurf")
    assert _check(tmp_path / "project", _lock(omitted=True), "windsurf") == ()


def test_a_workspace_config_is_never_judged_as_shared(home: Path, tmp_path: Path) -> None:
    """Claude's project config lives in the project: a missing entry there is not this
    check's to report, even with the file absent."""
    project = tmp_path / "project"

    assert _check(project, _lock(), "claude") == ()
    assert not (project / ".mcp.json").exists()


def test_a_user_scope_audit_is_not_judged(home: Path, tmp_path: Path) -> None:
    assert _check(tmp_path / "project", _lock(), "windsurf", user_scope=True) == ()


def test_a_claimed_mcp_only_runtime_is_judged_beyond_the_profiles(
    home: Path, tmp_path: Path
) -> None:
    """IntelliJ resolves to the copilot profile, so only the lock's claim names it."""
    lock = _lock()
    lock.mcp_target_servers = {"intellij": ["notes"]}
    config = _wrote(tmp_path / "project", "intellij")
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"servers": {}}))

    results = _check(tmp_path / "project", lock, "copilot")

    details = [detail for result in results for detail in result.details]
    assert any(
        detail.startswith(
            "MCP server 'notes' (intellij): this project declares it, but it is missing from "
        )
        for detail in details
    ), details


def test_a_dependency_server_is_read_from_the_prepared_replay_modules(
    home: Path, tmp_path: Path
) -> None:
    """A cold checkout has no apm_modules: a dependency's server comes from the replay."""
    project = tmp_path / "project"
    project.mkdir()
    dump_yaml(
        {
            "name": "p",
            "version": "1.0.0",
            "targets": ["windsurf"],
            "dependencies": {"apm": ["owner/repo"]},
        },
        project / "apm.yml",
    )
    modules = tmp_path / "scratch" / "apm_modules"
    package = modules / "owner" / "repo"
    package.mkdir(parents=True)
    dump_yaml(
        {"name": "repo", "version": "1.0.0", "dependencies": {"mcp": [_DECLARED]}},
        package / "apm.yml",
    )
    lock = _lock()
    lock.dependencies = LockFile.from_yaml(
        "lockfile_version: '1'\ndependencies:\n  - repo_url: owner/repo\n    deployed_files: []\n"
    ).dependencies
    shared = _wrote(project, "windsurf")
    shared.parent.mkdir(parents=True)
    shared.write_text(json.dumps({"mcpServers": {}}))
    manifest = APMPackage.from_apm_yml(project / "apm.yml")

    live = check_shared_mcp_entries(manifest, lock, ["windsurf"], False, True)
    replayed = check_shared_mcp_entries(
        manifest, lock, ["windsurf"], False, True, SimpleNamespace(modules_root=modules)
    )

    assert live == ()
    assert [detail for result in replayed for detail in result.details] == [
        f"MCP server 'notes' (windsurf): this project declares it, but it is missing from "
        f"{shared.as_posix()}"
    ]
    assert all(result.passed and result.warned for result in replayed)


def test_native_plugin_roots_with_a_looping_scratch_modules_root_never_raise(
    home: Path, tmp_path: Path
) -> None:
    """The scratch replay's ``apm_modules`` is a symlink to itself (#6472): rebinding
    plugin roots to the live tree finds nothing to rebind instead of raising."""
    from apm_cli.policy.ci_checks import _native_mcp_plugin_roots

    project = tmp_path / "project"
    project.mkdir()
    dump_yaml({"name": "p", "version": "1.0.0", "targets": ["windsurf"]}, project / "apm.yml")
    modules = tmp_path / "scratch" / "apm_modules"
    modules.parent.mkdir()
    try:
        modules.symlink_to(modules)
    except OSError:
        pytest.skip("symbolic links are not available")
    manifest = APMPackage.from_apm_yml(project / "apm.yml")

    roots = _native_mcp_plugin_roots(
        project,
        manifest,
        LockFile(),
        prepared_replay=SimpleNamespace(modules_root=modules),
        no_policy=True,
    )

    assert dict(roots) == {}
    assert modules.is_symlink() and os.readlink(modules).removeprefix("\\\\?\\") == str(modules)


def test_a_looping_workspace_config_is_unusable_not_skipped(home: Path, tmp_path: Path) -> None:
    """A recorded config whose path loops cannot be placed inside or outside the project
    (#6472): 3.13+ pathlib read it as a workspace file and skipped it, 3.12 judged it.
    It is judged, and reported unusable, on every Python."""
    project = tmp_path / "project"
    config = _wrote(project, "claude")
    try:
        config.symlink_to(config)
    except OSError:
        pytest.skip("symbolic links are not available")

    (result,) = _check(project, _lock(), "claude")

    assert result.name == CHECK_NAME and result.passed and result.warned
    assert result.details == [
        f"claude MCP config {config.as_posix()} cannot be read, so the 1 MCP server(s) "
        "this project declares there cannot be verified"
    ]
    assert config.is_symlink()


def _shared_results() -> list:
    """The two advisory shared-mcp-entries results one audit can report together."""
    from apm_cli.policy.models import CheckResult

    unusable = CheckResult(
        name=CHECK_NAME,
        passed=True,
        warned=True,
        advisory=True,
        message="1 shared MCP config(s) cannot be read",
        details=["hermes MCP config /h/config.yaml cannot be read, so the 1 MCP server(s)"],
    )
    missing = CheckResult(
        name=CHECK_NAME,
        passed=True,
        warned=True,
        advisory=True,
        message="1 MCP entr(ies) this project declares are missing",
        details=["MCP server 'notes' (windsurf): this project declares it, but it is missing"],
    )
    return [unusable, missing]


@pytest.mark.parametrize("include_warned", [False, True])
def test_shared_entry_sarif_keeps_details_and_one_rule_per_id(
    tmp_path: Path, include_warned: bool
) -> None:
    """An unreadable shared config and a missing entry are two advisory results of one
    check (#6472): SARIF keeps each result's details (runtime, file, server) and
    declares the rule once, so the document stays valid."""
    from apm_cli.policy.models import CIAuditResult

    sarif = CIAuditResult(checks=_shared_results()).to_sarif(include_warned=include_warned)
    (run,) = sarif["runs"]
    out = tmp_path / "audit.sarif"
    out.write_text(json.dumps(sarif), encoding="utf-8")

    assert [rule["id"] for rule in run["tool"]["driver"]["rules"]] == [CHECK_NAME]
    assert [(r["ruleId"], r["level"], r["message"]["text"]) for r in run["results"]] == [
        (
            CHECK_NAME,
            "warning",
            "1 shared MCP config(s) cannot be read: hermes MCP config /h/config.yaml cannot "
            "be read, so the 1 MCP server(s)",
        ),
        (
            CHECK_NAME,
            "warning",
            "1 MCP entr(ies) this project declares are missing: MCP server 'notes' "
            "(windsurf): this project declares it, but it is missing",
        ),
    ]
    assert json.loads(out.read_text(encoding="utf-8")) == sarif
