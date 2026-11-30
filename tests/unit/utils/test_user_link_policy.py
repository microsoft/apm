"""The user-scope link allowance of the shared link walk (#5578).

PROMISE: P-LAW-links.scope_policy -- only a user-scope command enters the
allowance; inside it, a healthy link the user owns at or below a harness root
is followed, while a dangling or looping link, or a link outside every root,
stays refused.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.utils.path_security import (
    PathTraversalError,
    ensure_path_within,
    first_symlink_component,
    following_user_links,
    user_link_logical_path,
)

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-LAW-links.scope_policy"),
    pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    (tmp_path / "dotfiles" / "claude").mkdir(parents=True)
    root.mkdir()
    (root / ".claude").symlink_to(tmp_path / "dotfiles" / "claude", target_is_directory=True)
    return root


def test_a_link_is_refused_outside_a_user_scope_command(home: Path) -> None:
    assert first_symlink_component(home, home / ".claude" / "settings.json") == home / ".claude"
    assert user_link_logical_path(home / ".claude" / "settings.json") is None


def test_a_healthy_link_under_a_harness_root_is_followed(home: Path, tmp_path: Path) -> None:
    deployed = home / ".claude" / "hooks" / "p.sh"
    with following_user_links([home / ".claude"]):
        assert first_symlink_component(home, deployed) is None
        assert (
            ensure_path_within(deployed, home)
            == (tmp_path / "dotfiles" / "claude" / "hooks" / "p.sh").resolve()
        )
        logical = user_link_logical_path(deployed)
    assert logical == home.resolve() / ".claude" / "hooks" / "p.sh"


@pytest.mark.parametrize("kind", ["dangling", "loop", "outside-roots"])
def test_other_links_stay_refused(home: Path, tmp_path: Path, kind: str) -> None:
    if kind == "dangling":
        link = home / ".cursor"
        link.symlink_to(tmp_path / "missing", target_is_directory=True)
    elif kind == "loop":
        link = home / ".cursor"
        link.symlink_to(link)
    else:
        link = home / "elsewhere"
        link.symlink_to(tmp_path / "dotfiles", target_is_directory=True)
    with following_user_links([home / ".claude", home / ".cursor"]):
        assert first_symlink_component(home, link / "x") == link
        with pytest.raises((PathTraversalError, OSError, RuntimeError)):
            ensure_path_within(link / "x", home)


def test_a_home_harness_root_follows_only_its_deployment_destinations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apm_cli.integration.targets import user_scope_link_policy

    home = tmp_path / "home"
    (tmp_path / "out").mkdir()
    (home / ".apm" / "apm_modules").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    skills = home / "skills"
    skills.symlink_to(tmp_path / "out", target_is_directory=True)
    source = home / ".apm" / "apm_modules" / "pkg"
    source.symlink_to(tmp_path / "out", target_is_directory=True)

    with user_scope_link_policy(True):
        assert first_symlink_component(home, skills / "demo" / "SKILL.md") is None
        assert first_symlink_component(home, source / "SKILL.md") == source


def test_a_tree_removal_never_goes_through_a_user_link(home: Path) -> None:
    """Writing through a -g user link is allowed; deleting through one never is (S113)."""
    from apm_cli.utils.user_link_policy import strict_user_links

    probe = home / ".claude" / "skills"
    with following_user_links([home / ".claude"]):
        assert first_symlink_component(home, probe) is None
        strict = strict_user_links(lambda: first_symlink_component(home, probe))
        assert strict() == home / ".claude"
        assert first_symlink_component(home, probe) is None


def _guarded_retry():
    """#5601's link-guarded rmtree callback, present once that PR is merged."""
    import inspect

    from apm_cli.utils import file_ops

    if "root" not in inspect.signature(file_ops._on_readonly_retry).parameters:
        pytest.skip("needs #5601's _reached_through_link guard (runs on the train tree)")
    return file_ops


@pytest.fixture
def linked_tree(tmp_path: Path) -> tuple[Path, Path, dict[str, tuple[bytes, int]]]:
    """root/sub is a user-owned link to an outside dir holding a read-only d/file."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    (outside / "d").mkdir(parents=True)
    (outside / "d" / "file").write_bytes(b"keep")
    os.chmod(outside / "d" / "file", 0o400)
    os.chmod(outside / "d", 0o500)
    root.mkdir()
    (root / "sub").symlink_to(outside, target_is_directory=True)
    state = {
        str(p): (p.read_bytes() if p.is_file() else b"", p.stat().st_mode)
        for p in (outside / "d", outside / "d" / "file")
    }
    yield root, outside, state
    os.chmod(outside / "d", 0o700)


def test_tree_removal_leaves_a_user_links_target_untouched(linked_tree) -> None:
    file_ops = _guarded_retry()
    root, outside, state = linked_tree
    with following_user_links([root]):
        file_ops.robust_rmtree(root, ignore_errors=True)
    assert {
        str(p): (p.read_bytes() if p.is_file() else b"", p.stat().st_mode)
        for p in (outside / "d", outside / "d" / "file")
    } == state


def test_the_rmtree_callback_refuses_a_path_through_a_user_link(linked_tree) -> None:
    import errno

    file_ops = _guarded_retry()
    root, _outside, _state = linked_tree
    with following_user_links([root]), pytest.raises(OSError) as raised:
        file_ops._on_readonly_retry(
            os.unlink, str(root / "sub" / "d" / "file"), None, root=str(root)
        )
    assert raised.value.errno == errno.ELOOP
