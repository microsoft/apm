"""Table test at the owner: which paths are a declared local source (#6553)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockedDependency, LockFile, get_lockfile_path
from apm_cli.integration.protected_sources import forget_protected_sources, protected_source
from apm_cli.models.dependency import DependencyReference

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-OWN-file-level-deploy-sync-cleanup"),
]


@pytest.fixture(autouse=True)
def _fresh_cache():
    forget_protected_sources()
    yield
    forget_protected_sources()


def _project(tmp_path: Path, *paths: str) -> Path:
    root = tmp_path / "project"
    (root / ".claude" / "skills" / "review").mkdir(parents=True)
    entries = "".join(f"    - path: {path}\n" for path in paths)
    (root / "apm.yml").write_text(
        f"name: c\nversion: 1.0.0\ndependencies:\n  apm:\n{entries}", encoding="utf-8"
    )
    return root


@pytest.mark.parametrize(
    ("rel_path", "expected"),
    [
        (".claude/skills/review", True),
        (".claude/skills/review/SKILL.md", True),
        # One folder on a case-insensitive fs; on a case-sensitive fs a case-distinct
        # sibling also matches, so its claim is released (kept), never deleted.
        (".Claude/Skills/Review/SKILL.md", True),
        (".claude/skills/review-two/SKILL.md", False),
        (".agents/skills/review/SKILL.md", False),
        ("cowork://skills/review", False),
    ],
)
def test_a_declared_harness_local_source(tmp_path: Path, rel_path: str, expected: bool) -> None:
    root = _project(tmp_path, "./.claude/skills/review")
    assert protected_source(root, rel_path) is expected


def test_a_dotdot_reentry_declaration(tmp_path: Path) -> None:
    root = _project(tmp_path, "../project/.claude/skills/review")
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_an_absolute_declaration(tmp_path: Path) -> None:
    root = _project(tmp_path, str(tmp_path / "project" / ".claude" / "skills" / "review"))
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_a_link_alias_locked_source(tmp_path: Path) -> None:
    """The resolver canonicalizes a locked `./review` link to its real folder."""
    root = _project(tmp_path)
    (root / "review").symlink_to(root / ".claude" / "skills" / "review")
    lock = LockFile()
    lock.add_dependency(
        LockedDependency.from_dependency_ref(
            DependencyReference.parse_from_dict({"path": "./review"}),
            resolved_commit=None,
            depth=1,
            resolved_by=None,
        )
    )
    lock.save(get_lockfile_path(root))
    assert protected_source(root, ".claude/skills/review/SKILL.md")


def test_an_undeclared_project_protects_nothing(tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert not protected_source(root, ".claude/skills/review/SKILL.md")


def test_a_user_scope_home_relative_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """User scope: a ~/ key is expanded with both home variables set to one native path."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    (home / ".claude" / "skills" / "review").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    (home / ".apm" / "apm.yml").write_text(
        "name: u\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ~/.claude/skills/review\n",
        encoding="utf-8",
    )
    assert protected_source(home, ".claude/skills/review/SKILL.md", True)


def test_an_external_user_root_absolute_stale_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLAUDE_CONFIG_DIR outside HOME records absolute stale paths; they still match."""
    home = tmp_path / "home"
    (home / ".apm").mkdir(parents=True)
    external = tmp_path / "srv" / "claude" / "skills" / "review"
    external.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    (home / ".apm" / "apm.yml").write_text(
        f"name: u\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: {external.as_posix()}\n",
        encoding="utf-8",
    )
    assert protected_source(home, (external / "SKILL.md").as_posix(), True)
