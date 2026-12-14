"""Owner cells for the shared user-wide MCP audit check (#4864)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.deps.lockfile import LockFile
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
    return home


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

    (result,) = _check(tmp_path / "project", _lock(), "windsurf")

    assert result.name == CHECK_NAME and not result.passed
    assert result.details == [
        f"MCP server 'notes' (windsurf): this project declares it, but it is missing from "
        f"{shared.as_posix()}"
    ]
    assert shared.read_text() == json.dumps({"mcpServers": {"other": {"url": "http://o"}}})


def test_a_deliberately_omitted_server_is_never_judged(home: Path, tmp_path: Path) -> None:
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

    results = _check(tmp_path / "project", lock, "copilot")

    details = [detail for result in results for detail in result.details]
    assert any(
        detail.startswith(
            "MCP server 'notes' (intellij): this project declares it, but it is missing from "
        )
        for detail in details
    ), details


def test_the_view_is_read_from_the_prepared_replay_modules(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cold checkout has no apm_modules: dependency servers come from the replay."""
    from apm_cli.policy import ci_checks

    seen: list[Path | None] = []
    real = ci_checks.audit_mcp_view

    def spy(manifest, lock, *, modules_root=None, no_policy=False):
        seen.append(modules_root)
        return real(manifest, lock, modules_root=modules_root, no_policy=no_policy)

    monkeypatch.setattr(ci_checks, "audit_mcp_view", spy)
    scratch = tmp_path / "scratch" / "apm_modules"
    project = tmp_path / "project"
    _check(project, _lock(), "windsurf")
    manifest = APMPackage.from_apm_yml(project / "apm.yml")

    check_shared_mcp_entries(
        manifest, _lock(), ["windsurf"], False, True, SimpleNamespace(modules_root=scratch)
    )

    assert seen == [None, scratch]
