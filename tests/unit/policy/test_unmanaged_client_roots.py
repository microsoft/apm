"""``unmanaged_files`` judges a client root outside the scope root by its absolute path.

Amendment 0.1.98 (#3703 slice 3): an absolute ``directories`` entry under an
env-configured client root (``CODEX_HOME``) is walked within that root and its
files are named by absolute path; any other entry outside the scope root is
still refused.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile
from apm_cli.integration.targets import USER_ROOT_VARIABLES
from apm_cli.policy.policy_checks import _check_unmanaged_files
from apm_cli.policy.schema import UnmanagedFilesPolicy

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I3")]


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    for variable in USER_ROOT_VARIABLES.values():
        monkeypatch.delenv(variable.env_var, raising=False)
    scope_root = tmp_path / "home" / ".apm"
    scope_root.mkdir(parents=True)
    codex = tmp_path / "elsewhere" / "codex"
    (codex / "agents").mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex))
    return scope_root, codex


def _lock(*deployed: str) -> LockFile:
    lock = LockFile()
    lock.add_dependency(
        LockedDependency.from_dict({"repo_url": "org/pkg", "deployed_files": list(deployed)})
    )
    return lock


def test_an_outside_entry_under_no_client_root_is_still_refused(roots, tmp_path: Path) -> None:
    scope_root, _ = roots
    other = tmp_path / "other"
    other.mkdir()
    (other / "x.md").write_text("x\n", encoding="utf-8")
    policy = UnmanagedFilesPolicy(action="deny", directories=[other.as_posix()])

    result = _check_unmanaged_files(scope_root, None, policy)

    assert not result.passed
    assert any("outside the project" in line for line in result.details), result.details


def test_a_client_root_file_the_lock_claims_is_managed(roots) -> None:
    scope_root, codex = roots
    mine, hand = codex / "agents" / "mine.toml", codex / "agents" / "hand.toml"
    mine.write_text("x\n", encoding="utf-8")
    hand.write_text("x\n", encoding="utf-8")
    policy = UnmanagedFilesPolicy(action="deny", directories=[codex.as_posix()])

    result = _check_unmanaged_files(scope_root, _lock(mine.as_posix()), policy)

    assert not result.passed
    named = [line for line in result.details if "agents/" in line]
    assert len(named) == 1 and hand.as_posix() in named[0], result.details


def test_a_link_out_of_the_client_root_is_never_followed(roots, tmp_path: Path) -> None:
    scope_root, codex = roots
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "key.md").write_text("x\n", encoding="utf-8")
    try:
        (codex / "agents" / "link").symlink_to(outside, target_is_directory=True)
        (codex / "agents" / "file-link.md").symlink_to(outside / "key.md")
    except OSError:
        pytest.skip("this host cannot create a link")
    policy = UnmanagedFilesPolicy(action="deny", directories=[codex.as_posix()])

    result = _check_unmanaged_files(scope_root, None, policy)

    assert not any("key.md" in line or "file-link" in line for line in result.details), (
        result.details
    )


def test_a_dotdot_client_root_entry_matches_the_lock_by_its_normal_path(roots) -> None:
    """#6734 (Copilot unmanaged_scan:72): ``<codex>/agents/../agents`` walks labels with
    ``..`` while the lock's claims are normalized; a claimed file must stay managed."""
    scope_root, codex = roots
    mine = codex / "agents" / "mine.toml"
    mine.write_text("x\n", encoding="utf-8")
    entry = f"{codex.as_posix()}/agents/../agents"
    policy = UnmanagedFilesPolicy(action="deny", directories=[entry])

    result = _check_unmanaged_files(scope_root, _lock(mine.as_posix()), policy)

    assert result.passed, result.details
    assert not any(".." in line for line in result.details), result.details


def test_an_absent_client_root_config_a_user_install_would_create_is_unmanaged(roots) -> None:
    """#6734 (Copilot unmanaged_scan:180): a user-scope MCP install would create
    ``<CODEX_HOME>/config.toml``. The projection keeps its absolute path and the
    governed absolute root, so a deny refuses it before the write."""
    from apm_cli.install.config_writes import mcp_config_files

    scope_root, codex = roots
    config = codex / "config.toml"
    assert not config.exists()
    projected = mcp_config_files(["codex"], project_root=scope_root, user_scope=True)
    policy = UnmanagedFilesPolicy(action="deny", directories=[codex.as_posix()])

    result = _check_unmanaged_files(scope_root, None, policy, projected_writes=projected)

    assert config.as_posix() in projected, projected
    assert not result.passed
    assert any(config.as_posix() in line for line in result.details), result.details
    assert not config.exists()


def test_an_absent_external_claude_lsp_config_a_user_install_would_create_is_unmanaged(
    roots, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6734 (Copilot config_writes:70): with an external ``CLAUDE_CONFIG_DIR`` a user-scope
    LSP install writes ``skills/apm-lsp/.claude-plugin/plugin.json`` there. The projection
    keeps its absolute path, so a deny of that root refuses it before the write."""
    from apm_cli.install.config_writes import lsp_config_files
    from apm_cli.models.dependency.lsp import LSPDependency

    scope_root, _codex = roots
    claude = tmp_path / "elsewhere" / "claude"
    claude.mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    server = LSPDependency.from_dict(
        {"name": "srv", "command": "srv-ls", "extensionToLanguage": {".x": "x"}}
    )
    projected = lsp_config_files(["claude"], [server], project_root=scope_root, user_scope=True)
    config = claude / "skills" / "apm-lsp" / ".claude-plugin" / "plugin.json"
    policy = UnmanagedFilesPolicy(action="deny", directories=[claude.as_posix()])

    result = _check_unmanaged_files(scope_root, None, policy, projected_writes=projected)

    assert config.as_posix() in projected, projected
    assert not result.passed
    assert any(config.as_posix() in line for line in result.details), result.details
    assert not config.exists()


def test_an_absent_config_under_a_symlinked_client_root_is_unmanaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6734 SECURITY (Copilot unmanaged_scan:188): ``CODEX_HOME`` reached through a
    directory link (``/alias/codex`` -> ``/real/codex``). A deny of the alias governs
    the real root too, so the absent ``config.toml`` a user install would create is
    refused before the write, under either spelling of the root."""
    from apm_cli.install.config_writes import mcp_config_files

    for variable in USER_ROOT_VARIABLES.values():
        monkeypatch.delenv(variable.env_var, raising=False)
    scope_root = tmp_path / "home" / ".apm"
    scope_root.mkdir(parents=True)
    real = tmp_path / "real" / "codex"
    (real / "agents").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.mkdir()
    (alias / "codex").symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("CODEX_HOME", str(alias / "codex"))
    config = real / "config.toml"
    projected = mcp_config_files(["codex"], project_root=scope_root, user_scope=True)

    for governed in (alias / "codex", real):
        policy = UnmanagedFilesPolicy(action="deny", directories=[governed.as_posix()])
        result = _check_unmanaged_files(scope_root, None, policy, projected_writes=projected)

        assert not result.passed, (governed, projected, result.details)
        assert any("config.toml" in line for line in result.details), result.details
    assert not config.exists()


def test_a_claimed_file_under_a_symlinked_client_root_stays_managed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6734 (Copilot unmanaged_scan:317): ``CODEX_HOME`` reached through a directory
    link (``/alias/codex`` -> ``/real/codex``). A user install records the file it wrote
    by its real path; a deny of the alias walks it under the alias. The claim must still
    match, so a converged install is not refused for APM's own file. A hand-written file
    beside it stays unmanaged (negative control)."""
    for variable in USER_ROOT_VARIABLES.values():
        monkeypatch.delenv(variable.env_var, raising=False)
    scope_root = tmp_path / "home" / ".apm"
    scope_root.mkdir(parents=True)
    real = tmp_path / "real" / "codex"
    (real / "agents").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.mkdir()
    try:
        (alias / "codex").symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this host cannot create a link")
    monkeypatch.setenv("CODEX_HOME", str(alias / "codex"))
    mine, hand = real / "agents" / "helper.toml", real / "agents" / "hand.toml"
    mine.write_text("x\n", encoding="utf-8")
    policy = UnmanagedFilesPolicy(action="deny", directories=[(alias / "codex").as_posix()])

    result = _check_unmanaged_files(scope_root, _lock(mine.as_posix()), policy)

    assert result.passed, result.details
    hand.write_text("x\n", encoding="utf-8")
    result = _check_unmanaged_files(scope_root, _lock(mine.as_posix()), policy)
    assert not result.passed
    named = [line for line in result.details if "agents/" in line]
    assert len(named) == 1 and "hand.toml" in named[0], result.details
    assert "helper.toml" not in named[0], result.details


def test_a_link_to_a_claimed_file_under_a_symlinked_client_root_stays_unmanaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control for the physical match: only a PARENT is resolved. A file in the
    governed alias that is itself a link to a claimed file is a different file of the
    client root's, so it stays unmanaged and is named; the claimed file is not."""
    for variable in USER_ROOT_VARIABLES.values():
        monkeypatch.delenv(variable.env_var, raising=False)
    scope_root = tmp_path / "home" / ".apm"
    scope_root.mkdir(parents=True)
    real = tmp_path / "real" / "codex"
    (real / "agents").mkdir(parents=True)
    alias = tmp_path / "alias"
    alias.mkdir()
    mine, link = real / "agents" / "helper.toml", real / "agents" / "copy.toml"
    mine.write_text("x\n", encoding="utf-8")
    try:
        (alias / "codex").symlink_to(real, target_is_directory=True)
        link.symlink_to(mine)
    except OSError:
        pytest.skip("this host cannot create a link")
    monkeypatch.setenv("CODEX_HOME", str(alias / "codex"))
    policy = UnmanagedFilesPolicy(action="deny", directories=[(alias / "codex").as_posix()])

    result = _check_unmanaged_files(scope_root, _lock(mine.as_posix()), policy)

    assert not result.passed, result.details
    named = [line for line in result.details if "agents/" in line]
    assert len(named) == 1 and "copy.toml" in named[0], result.details
