"""hook-integration owner: the user-scope plan and the hook writers share one root rule (#5488)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from apm_cli.install.local_bundle_hooks import _planned_user_hook_configs
from apm_cli.integration.hook_root_rule import hook_writer_reaches
from apm_cli.integration.targets import KNOWN_TARGETS

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-install-commit-order")]


@pytest.mark.parametrize("name", ["claude", "cursor", "codex", "gemini", "kiro", "copilot"])
@pytest.mark.parametrize("state", ["absent", "directory", "link"])
def test_the_plan_and_the_writers_share_one_root_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, state: str
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for variable in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "COPILOT_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(variable, raising=False)
    target = KNOWN_TARGETS[name].for_scope(user_scope=True)
    root = home / str(target.root_dir)
    if state == "directory":
        root.mkdir(parents=True)
    elif state == "link":
        (tmp_path / "dotfiles").mkdir()
        root.parent.mkdir(parents=True, exist_ok=True)
        root.symlink_to(tmp_path / "dotfiles", target_is_directory=True)
    reaches = hook_writer_reaches(
        name, root, auto_create=bool(getattr(target, "auto_create", False))
    )

    planned = _planned_user_hook_configs(home, [target], frozenset())

    assert bool(planned) == reaches
    assert reaches == (state != "absent" or name not in ("cursor", "codex", "gemini", "kiro"))


def test_only_the_root_rule_reads_a_hook_target_require_dir() -> None:
    """Boundary: no writer or planner re-derives the root rule from ``require_dir``."""
    src = Path(__file__).resolve().parents[3] / "src" / "apm_cli"
    readers = sorted(
        path.relative_to(src).as_posix()
        for path in src.rglob("*.py")
        if any(
            isinstance(node, ast.Attribute) and node.attr == "require_dir"
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        )
    )

    assert readers == ["integration/hook_root_rule.py"]
