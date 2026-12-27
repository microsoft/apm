"""A receipt batch resolves each HOME-rebased root once (#7488).

With HOME reached through a symlink, a skill under a linked ``~/.agents`` misses
its skills root as the ledger spells it (the resolved HOME) and is found only
after the root is rebased to the configured HOME. The rebased roots go through
the batch's ``CallRoots``, so a batch of N files resolves each root once.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.core._deployment_queries import CallRoots, locator_path, write_locator
from apm_cli.utils.path_security import following_user_links

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-PERF-count-budgets"),
    # The user-link allowance (and so the HOME rebase) is POSIX-only.
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
]


class _CountingRoots(CallRoots):
    """``CallRoots`` that lists every root it resolves (a cache miss)."""

    def __init__(self) -> None:
        super().__init__()
        self.resolved: list[str] = []

    def __call__(self, root: Path) -> Path:
        if str(root) not in self._resolved:
            self.resolved.append(str(root))
        return super().__call__(root)


def _target(name: str, root_dir: str) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        supports=lambda primitive: primitive == "skills",
        skills_deploy_path=lambda root: Path(root) / root_dir / "skills",
        deploy_path=lambda root: Path(root) / root_dir,
        resolved_deploy_root=Path(root_dir),
        primitives={},
    )


@pytest.mark.parametrize("files", [1, 5])
def test_a_miss_batch_resolves_each_rebased_root_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: int
) -> None:
    real_home = tmp_path / "real-home"
    (real_home / ".claude" / "skills").mkdir(parents=True)
    sym_home = tmp_path / "sym-home"
    sym_home.symlink_to(real_home)
    dotfiles = tmp_path / "dotfiles-agents"
    (dotfiles / "skills" / "pl").mkdir(parents=True)
    (real_home / ".agents").symlink_to(dotfiles, target_is_directory=True)
    paths = []
    for index in range(files):
        (dotfiles / "skills" / "pl" / f"f{index}.md").write_text("x\n", encoding="utf-8")
        paths.append(sym_home / ".agents" / "skills" / "pl" / f"f{index}.md")
    monkeypatch.setenv("HOME", str(sym_home))
    ledger = SimpleNamespace(
        root=real_home.resolve(), _encode=lambda _candidate, target, _root: target.name
    )
    targets = [_target("claude", ".claude"), _target("copilot", ".agents")]
    roots = _CountingRoots()

    with following_user_links([sym_home / ".agents"]):
        owners = [write_locator(ledger, path, targets, roots, locator_path(path)) for path in paths]

    assert owners == ["copilot"] * files
    rebased = str(sym_home / ".agents" / "skills")
    assert roots.resolved.count(rebased) == 1, roots.resolved
    assert len(roots.resolved) == len(set(roots.resolved)), roots.resolved


def test_a_skill_the_rebase_finds_is_never_claimed_by_a_general_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7488 T1: the skills lookup, its HOME rebase included, completes before any general
    root. Claude's general root (HOME at CLAUDE_CONFIG_DIR=$HOME) holds the Copilot skill
    too (the candidate keeps the resolved HOME spelling, so HOME holds it); the skill
    stays Copilot's."""
    real_home = tmp_path / "real-home"
    (real_home / "skills").mkdir(parents=True)
    sym_home = tmp_path / "sym-home"
    sym_home.symlink_to(real_home)
    dotfiles = tmp_path / "dotfiles-agents"
    (dotfiles / "skills" / "pl").mkdir(parents=True)
    (real_home / ".agents").symlink_to(dotfiles, target_is_directory=True)
    (dotfiles / "skills" / "pl" / "SKILL.md").write_text("x\n", encoding="utf-8")
    path = sym_home / ".agents" / "skills" / "pl" / "SKILL.md"
    monkeypatch.setenv("HOME", str(sym_home))
    resolved_home = real_home.resolve()
    ledger = SimpleNamespace(
        root=resolved_home, _encode=lambda _candidate, target, _root: target.name
    )
    claude = _target("claude", "")  # CLAUDE_CONFIG_DIR=$HOME: its root is HOME itself
    claude.deploy_path = lambda root: Path(root)
    targets = [claude, _target("copilot", ".agents")]

    with following_user_links([sym_home / ".agents"]):
        roots = _CountingRoots()
        owner = write_locator(ledger, path, targets, roots, locator_path(path))

    assert owner == "copilot"
    assert path.read_text(encoding="utf-8") == "x\n"
