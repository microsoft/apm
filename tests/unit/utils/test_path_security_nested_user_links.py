"""A user-scope write follows a user's link nested inside another user link (#5578).

``~/.claude`` linked into a dotfiles checkout, and ``~/.claude/hooks`` linked
on from there, are both the user's: ``apm install -g`` writes through them.
The deepest link's directory leaves HOME only through the outer user link, so
containment holds. A path that leaves the base without a user link stays refused.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.utils.path_security import escapes_through_user_link, following_user_links

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-LAW-links.scope_policy"),
    pytest.mark.skipif(os.name == "nt", reason="needs an unprivileged symlink"),
]


def _nested(tmp_path: Path) -> tuple[Path, Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    dotfiles = tmp_path / "mnt" / "dotfiles" / "claude"
    dotfiles.mkdir(parents=True)
    scripts = tmp_path / "mnt" / "scripts"
    scripts.mkdir()
    (home / ".claude").symlink_to(dotfiles)
    (dotfiles / "hooks").symlink_to(scripts)
    return home, home / ".claude", scripts


def test_a_link_nested_in_a_user_link_is_followed(tmp_path: Path) -> None:
    home, claude, scripts = _nested(tmp_path)
    path = claude / "hooks" / "p.sh"

    with following_user_links([claude]):
        assert escapes_through_user_link(path, scripts.resolve() / "p.sh", home.resolve())
    assert (claude / "hooks").is_symlink()  # the check never replaces a link


def test_a_nested_link_resolving_outside_its_own_target_is_refused(tmp_path: Path) -> None:
    home, claude, _scripts = _nested(tmp_path)
    path = claude / "hooks" / "p.sh"
    elsewhere = (tmp_path / "elsewhere").resolve() / "p.sh"

    with following_user_links([claude]):
        assert not escapes_through_user_link(path, elsewhere, home.resolve())
    assert (claude / "hooks").is_symlink()  # the check never replaces a link


def test_a_nested_link_without_user_links_active_is_refused(tmp_path: Path) -> None:
    home, claude, scripts = _nested(tmp_path)

    assert not escapes_through_user_link(
        claude / "hooks" / "p.sh", scripts.resolve() / "p.sh", home.resolve()
    )
    assert (claude / "hooks").is_symlink()  # the check never replaces a link
