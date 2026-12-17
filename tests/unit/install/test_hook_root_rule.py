"""hook-integration owner: the user-scope plan and the hook writers share one root rule (#5488)."""

from __future__ import annotations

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


@pytest.mark.parametrize(
    "root", ["C:/external/claude", "C:claude", "//server/share/claude", "/abs/claude", "../out"]
)
def test_a_user_preview_never_stands_a_scratch_in_for_a_root_outside_home(root: str) -> None:
    """#6927 Fkvv2: a root a scratch dir cannot contain (any absolute flavour, or '..')
    plans no scripts, so a -g dry run never creates it on disk."""
    from apm_cli.install.local_bundle_hooks import _scratch_roots

    assert _scratch_roots([f"{root}/settings.json"]) == set()


@pytest.mark.parametrize(
    ("record", "roots", "under"),
    [
        ("hooks/p/run.sh", {"."}, True),
        (".claude/hooks/p/run.sh", {".claude"}, True),
        (".claudex/hooks/p/run.sh", {".claude"}, False),
    ],
    ids=["home-root", "harness-root", "sibling-prefix"],
)
def test_a_planned_script_is_kept_by_root_ancestry(record: str, roots: set, under: bool) -> None:
    """#6927 FkvxF: CLAUDE_CONFIG_DIR=$HOME makes the root '.', whose scripts carry no
    './' prefix; ancestry, not a string prefix, keeps them."""
    from apm_cli.install.local_bundle_hooks import _scratch_roots, _under_roots

    assert _scratch_roots(["./settings.json"]) == {"."}
    assert _under_roots(record, roots) is under
