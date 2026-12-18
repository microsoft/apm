"""A destination that leaves its root through a symlink is refused plainly (#5156).

PROMISE: P-INV-I7 -- a deploy destination reached through a symlinked path
component is refused, as before, with the standard message naming the link and
the next step instead of an internal-error text; a path outside the root keeps
its existing refusal (source: #5156 scope record).
owner: install/deployed_paths.py deployed_path_entry, through
utils/path_security.py first_symlink_component (has_symlink_component's walk)
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from apm_cli.install.deployed_paths import deployed_path_entry
from apm_cli.integration.cleanup import refused_link
from apm_cli.utils.path_security import SymlinkedDeployError, strip_extended_prefix_text

pytestmark = [pytest.mark.component, pytest.mark.promise("P-INV-I7")]


def test_a_symlinked_component_is_refused_with_the_standard_message(tmp_path: Path) -> None:
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    (outside / "demo").mkdir(parents=True)
    try:
        (root / "skills").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    with pytest.raises(SymlinkedDeployError) as refused:
        deployed_path_entry(root / "skills" / "demo" / "SKILL.md", root, [])

    message = str(refused.value)
    assert message == (
        f"Refusing deployment through a symlinked path component: skills -> {strip_extended_prefix_text(os.readlink(root / 'skills'))}. "
        "Replace the symlink with a regular directory or remove it, then retry."
    )


def test_a_path_outside_the_root_keeps_its_refusal(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()

    with pytest.raises(RuntimeError, match="Cannot translate"):
        deployed_path_entry(tmp_path / "elsewhere" / "SKILL.md", root, [])


def test_the_message_names_the_first_linked_component_at_any_depth(tmp_path: Path) -> None:
    # The owner's walk (first_symlink_component) picks the component; a deeper
    # link below it is never the one reported.
    root, outside = tmp_path / "root", tmp_path / "outside"
    (root / "plain").mkdir(parents=True)
    (outside / "inner").mkdir(parents=True)
    try:
        (root / "plain" / "linked").symlink_to(outside, target_is_directory=True)
        (outside / "deeper").symlink_to(outside / "inner", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable")

    with pytest.raises(SymlinkedDeployError) as refused:
        deployed_path_entry(root / "plain" / "linked" / "deeper" / "SKILL.md", root, [])

    assert str(refused.value).startswith(
        f"Refusing deployment through a symlinked path component: plain/linked -> {strip_extended_prefix_text(os.readlink(root / 'plain' / 'linked'))}. "
    )


def test_a_linked_directory_name_with_an_escape_byte_is_rendered_inert(tmp_path: Path) -> None:
    """#5215: the refusal never carries control bytes from a package's directory name."""
    root, outside = tmp_path / "root", tmp_path / "outside"
    root.mkdir()
    (outside / "demo").mkdir(parents=True)
    try:
        (root / "sk\x1b[2Jills").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError, ValueError):
        pytest.skip("symbolic links or control bytes in names are unavailable")

    with pytest.raises(SymlinkedDeployError) as refused:
        deployed_path_entry(root / "sk\x1b[2Jills" / "demo" / "SKILL.md", root, [])

    message = str(refused.value)
    pointer = strip_extended_prefix_text(os.readlink(root / "sk\x1b[2Jills"))
    assert "\x1b" not in message
    assert message.startswith(
        f"Refusing deployment through a symlinked path component: sk?[2Jills -> {pointer}. "
    )


@pytest.mark.parametrize(
    ("pointer", "shown"),
    [
        ("../outside\x1b[2Jdir", "../outside?[2Jdir"),
        ("\\\\?\\C:\\work\\outside", "C:\\work\\outside"),
        ("\\\\?\\UNC\\srv\\share\\outside", "\\\\srv\\share\\outside"),
    ],
    ids=["escape-byte", "windows-drive", "windows-unc"],
)
def test_the_refusal_names_the_readlink_target_as_shown_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pointer: str, shown: str
) -> None:
    """#5657: <link> -> <target>, printable ASCII, without a Windows long-path prefix."""
    monkeypatch.setattr(os, "readlink", lambda _path: pointer)
    # Only Windows readlink adds the \\?\ prefix; on POSIX it is part of a name.
    if os.name != "nt" and pointer.startswith("\\\\?\\"):
        shown = pointer
    expected = (
        f"Refusing deployment through a symlinked path component: .claude/skills -> {shown}. "
        "Replace the symlink with a regular directory or remove it, then retry."
    )

    with pytest.raises(SymlinkedDeployError) as refused:
        raise SymlinkedDeployError(".claude/skills", tmp_path)

    assert str(refused.value) == expected
    assert str(refused.value).isascii()
    assert refused_link(refused.value) == ".claude/skills"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation needs privileges on Windows")
def test_a_home_link_refusal_names_a_link_whose_name_holds_the_arrow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5657: ' -> ' is legal in a POSIX name, so the -g refusal carries the raw link."""
    from apm_cli.utils.path_security import (
        PathTraversalError,
        ensure_path_within_resolved,
        following_user_links,
    )

    home, outside = tmp_path / "home", tmp_path / "outside"
    home.mkdir()
    outside.mkdir()
    monkeypatch.setenv("HOME", str(home))
    link = home / "skills -> old"
    link.symlink_to(outside, target_is_directory=True)

    with following_user_links([home / ".claude"]), pytest.raises(PathTraversalError) as refused:
        ensure_path_within_resolved(link / "demo" / "SKILL.md", home.resolve())

    assert str(refused.value).startswith(
        f"Refusing deployment through a symlinked path component: skills -> old -> {outside}. "
    )
    assert refused_link(refused.value) == "skills -> old"


@pytest.mark.skipif(os.name == "nt", reason="a POSIX file name may start with \\\\?\\")
def test_a_posix_link_target_keeps_a_literal_extended_prefix(tmp_path: Path) -> None:
    """On POSIX ``\\\\?\\C:\\x`` is a name, not a Windows prefix: it is shown as written."""
    literal = "\\\\?\\C:\\work\\outside"
    (tmp_path / "skills").symlink_to(literal, target_is_directory=True)

    with pytest.raises(SymlinkedDeployError) as refused:
        raise SymlinkedDeployError("skills", tmp_path)

    assert f"component: skills -> {literal}. " in str(refused.value), refused.value
