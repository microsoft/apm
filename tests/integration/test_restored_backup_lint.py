"""The restored-backup Lint step (S89) refuses a src/ or tests/ file copied from another file."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.component, pytest.mark.promise("P-OWN-ci-validation-topology")]

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "check_restored_backup.py"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "core.hooksPath=" + os.devnull, "-C", str(repo), *args],
        capture_output=True,
        check=True,
    )


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    """A repository with *files* (path -> text) committed."""
    repo = tmp_path / "repo"
    _git(tmp_path, "init", "-q", str(repo))
    for path, text in files.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="ascii")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-qm", "base")
    return repo


def _run(
    repo: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
        env=None if env is None else {**os.environ, **env},
    )


BASE = {
    "src/pkg/a.py": "A = 1\n",
    "src/pkg/b.py": "B = 2\n",
    "src/pkg/__init__.py": "",
    "tests/__init__.py": "",
    "tests/fixtures/one/apm.yml": "name: x\n",
    "tests/fixtures/two/apm.yml": "name: x\n",
    "tests/integration/fixtures/apm.yml": "name: x\n",
    ".apm/skills/s/SKILL.md": "skill\n",
    ".github/skills/s/SKILL.md": "skill\n",
}


def test_the_repository_has_no_restored_copy() -> None:
    result = _run(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[+]" in result.stdout


def test_empty_files_fixtures_and_mirrors_may_repeat(tmp_path: Path) -> None:
    result = _run(_repo(tmp_path, BASE))
    assert result.returncode == 0, result.stdout


def test_a_backup_restored_over_another_file_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path, BASE)
    # S89: a session restores a backup holding a.py's content into b.py.
    (repo / "src/pkg/b.py").write_text("A = 1\n", encoding="ascii")
    _git(repo, "add", "src/pkg/b.py")
    result = _run(repo)
    assert result.returncode == 1
    assert "[x] src/pkg/a.py is byte-identical to tracked src/pkg/b.py" in result.stdout
    assert "[x] src/pkg/b.py is byte-identical to tracked src/pkg/a.py" in result.stdout
    assert "_ALLOWED_COPIES" in result.stdout
    assert result.stdout.isascii()


def test_a_new_test_module_copied_from_src_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path, BASE)
    (repo / "tests/test_x.py").write_text("A = 1\n", encoding="ascii")
    _git(repo, "add", "tests/test_x.py")
    result = _run(repo)
    assert result.returncode == 1
    assert "tests/test_x.py is byte-identical to tracked src/pkg/a.py" in result.stdout


def test_staged_content_equal_to_a_tmp_backup_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path, BASE)
    backups = tmp_path / "tmp"
    backups.mkdir()
    # A stale backup of the SAME file, restored over a newer edit.
    (backups / "m.bak").write_text("B = 0  # stale\n", encoding="ascii")
    (backups / "notes.txt").write_text("B = 0  # stale\n", encoding="ascii")
    (repo / "src/pkg/b.py").write_text("B = 0  # stale\n", encoding="ascii")
    _git(repo, "add", "src/pkg/b.py")
    hook = _run(repo, "--staged", "--tmp-backups", "--backup-dir", str(backups))
    assert hook.returncode == 1
    assert f"[x] src/pkg/b.py is byte-identical to backup {backups / 'm.bak'}" in hook.stdout
    assert "notes.txt" not in hook.stdout
    assert _run(repo).returncode == 0


def test_staged_mode_checks_only_staged_changes(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {**BASE, "src/pkg/c.py": "A = 1\n"})
    backups = tmp_path / "tmp"
    backups.mkdir()
    (backups / "a.orig").write_text("A = 1\n", encoding="ascii")
    hook = _run(repo, "--staged", "--tmp-backups", "--backup-dir", str(backups))
    assert hook.returncode == 0, hook.stdout
    assert _run(repo).returncode == 1


def test_the_hook_refuses_while_the_shared_stash_holds_an_entry(tmp_path: Path) -> None:
    repo = _repo(tmp_path, BASE)
    assert _run(repo, "--no-stash").returncode == 0
    (repo / "src/pkg/a.py").write_text("A = 3\n", encoding="ascii")
    _git(repo, "-c", "user.name=T", "-c", "user.email=t@example.com", "stash", "-q")
    hook = _run(repo, "--no-stash")
    assert hook.returncode == 1
    assert (
        "[x] refs/stash is shared across worktrees; use git checkout <sha> -- paths" in hook.stdout
    )
    assert _run(repo).returncode == 0


STALE_MODULE = "".join(f"LINE_{n} = {n}\n" for n in range(12))


def test_a_backup_staged_as_a_rename_destination_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {**BASE, "src/pkg/big.py": STALE_MODULE.replace("= 0", "= 100")})
    backups = tmp_path / "tmp"
    backups.mkdir()
    (backups / "big.bak").write_text(STALE_MODULE, encoding="ascii")
    # Similar enough that git would report a rename (R) with detection on.
    _git(repo, "mv", "src/pkg/big.py", "src/pkg/moved.py")
    (repo / "src/pkg/moved.py").write_text(STALE_MODULE, encoding="ascii")
    _git(repo, "add", "src/pkg/moved.py")
    hook = _run(repo, "--staged", "--tmp-backups", "--backup-dir", str(backups))
    assert hook.returncode == 1
    assert "[x] src/pkg/moved.py is byte-identical to backup" in hook.stdout


def test_a_crlf_backup_restored_under_autocrlf_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path, BASE)
    _git(repo, "config", "core.autocrlf", "true")
    backups = tmp_path / "tmp"
    backups.mkdir()
    stale = b"B = 0  # stale\r\n"
    (backups / "m.bak").write_bytes(stale)
    (repo / "src/pkg/b.py").write_bytes(stale)
    _git(repo, "add", "src/pkg/b.py")
    hook = _run(repo, "--staged", "--tmp-backups", "--backup-dir", str(backups))
    assert hook.returncode == 1
    assert f"[x] src/pkg/b.py is byte-identical to backup {backups / 'm.bak'}" in hook.stdout


def test_a_non_ascii_copy_is_reported_in_ascii_on_a_cp1252_stream(tmp_path: Path) -> None:
    repo = _repo(tmp_path, {**BASE, "src/pkg/\u6d4b\u8bd5.py": "A = 1\n"})
    result = _run(repo, env={"PYTHONIOENCODING": "cp1252"})
    assert result.returncode == 1, result.stderr
    assert "Traceback" not in result.stderr
    assert (
        "[x] src/pkg/\\u6d4b\\u8bd5.py is byte-identical to tracked src/pkg/a.py" in result.stdout
    )
    assert result.stdout.isascii()
