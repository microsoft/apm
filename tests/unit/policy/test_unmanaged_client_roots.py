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
