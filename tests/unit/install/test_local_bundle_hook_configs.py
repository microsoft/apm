"""The set-aside owner for local-bundle hook configs (#5667).

A moved-aside config never overwrites an earlier one, and the caller's scope,
not the lockfile's location, decides where it goes and which restore command
is named (``APM_HOME`` may be ``$HOME``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest

from apm_cli.install import local_bundle_hook_configs as hook_configs
from apm_cli.install.local_bundle_hook_configs import (
    config_key,
    disabled_hooks_root,
    move_aside,
    moved_aside_notice,
    set_aside_edited_scripts,
    settle_edited_configs,
)
from apm_cli.utils.path_security import PathTraversalError

pytestmark = [
    pytest.mark.unit,
    pytest.mark.promise("P-OWN-local-bundle-hook-trust", "P-LAW-ownership.preserve_unowned"),
]

_VALUE = ".github/hooks/b.json"


def _config(root: Path, text: str) -> Path:
    path = root / _VALUE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_move_aside_never_overwrites_an_earlier_aside(tmp_path: Path) -> None:
    root = tmp_path / ".apm" / "disabled-hooks"
    earlier = {}
    for n in range(100):  # every same-second name an earlier move could take
        folder = root / ("S" if n == 0 else f"S-{n}")
        aside = folder / f"{_VALUE}.disabled"
        aside.parent.mkdir(parents=True)
        aside.write_text(f"earlier {n}", encoding="utf-8")
        earlier[aside] = f"earlier {n}"
    config = _config(tmp_path, "mine")

    moved = move_aside(tmp_path, config, _VALUE, lock_dir=tmp_path, stamp="S")

    assert moved not in earlier
    assert moved.read_text(encoding="utf-8") == "mine"
    assert not config.exists()
    assert {path: path.read_text(encoding="utf-8") for path in earlier} == earlier


def test_move_aside_keeps_an_absolute_row_below_its_own_folder(tmp_path: Path) -> None:
    """A tool folder outside the deploy root records absolute rows. On Windows, joining
    ``C:/...`` as it is replaced the new folder and wrote over ``<file>.disabled`` (#7838)."""
    config = _config(tmp_path / "tool", "edited")
    own = config.with_name(f"{config.name}.disabled")
    own.write_text("mine", encoding="utf-8")
    home = tmp_path / "home"

    moved = move_aside(home, config, config.as_posix(), lock_dir=home / ".apm", stamp="S")

    folder = home / ".apm" / "disabled-hooks" / "S"
    assert moved == folder / f"{config.relative_to(config.anchor).as_posix()}.disabled"
    assert moved.read_text(encoding="utf-8") == "edited"
    assert own.read_text(encoding="utf-8") == "mine"
    assert not config.exists()


def test_move_aside_refuses_a_row_that_leaves_its_folder(tmp_path: Path) -> None:
    config = _config(tmp_path, "mine")
    before = sorted(path for path in tmp_path.rglob("*") if path.is_file())

    with pytest.raises(PathTraversalError):
        move_aside(tmp_path, config, "../../outside.json", lock_dir=tmp_path, stamp="S")

    assert sorted(path for path in tmp_path.rglob("*") if path.is_file()) == before


def test_user_scope_decides_the_aside_root_when_apm_home_is_home(tmp_path: Path) -> None:
    home = tmp_path  # APM_HOME == $HOME: the lockfile lives in the deploy root
    assert disabled_hooks_root(home, home, True) == home / "disabled-hooks"
    assert disabled_hooks_root(home, home, False) == home / ".apm" / "disabled-hooks"
    config = _config(home, "mine")

    moved = move_aside(home, config, _VALUE, lock_dir=home, stamp="S", user_scope=True)

    assert moved == home / "disabled-hooks" / "S" / f"{_VALUE}.disabled"
    assert moved.read_text(encoding="utf-8") == "mine"
    notice = moved_aside_notice(home, _VALUE, moved, "b", "why", revoked=True, user_scope=True)
    assert "'apm install -g <bundle>'" in notice, notice
    project = moved_aside_notice(home, _VALUE, moved, "b", "why", revoked=True, user_scope=False)
    assert "'apm install <bundle>'" in project, project


def test_config_key_collapses_spellings_of_one_file_only(tmp_path: Path) -> None:
    """One key per file: relative, absolute, ``./`` and a linked parent agree; a linked
    config file never merges with its target, and two files never share a key."""
    config = _config(tmp_path, "x")
    key = config_key(tmp_path, _VALUE)
    assert config_key(tmp_path, config.as_posix()) == key
    assert config_key(tmp_path, f"./{_VALUE}") == key
    assert config_key(tmp_path, _VALUE.replace("/", "\\")) == key
    assert config_key(tmp_path, ".github/hooks/other.json") != key
    if sys.platform == "win32":
        return
    (tmp_path / "linked").symlink_to(tmp_path / ".github", target_is_directory=True)
    assert config_key(tmp_path, "linked/hooks/b.json") == key
    (config.parent / "link.json").symlink_to(config)
    assert config_key(tmp_path, ".github/hooks/link.json") != key


def test_a_completed_move_stays_moved_when_the_mode_cannot_be_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path, "mine")

    def refuse(path, mode, *args, **kwargs):
        raise PermissionError("mode")

    monkeypatch.setattr(os, "chmod", refuse)  # the I/O boundary the seam calls
    moved = move_aside(tmp_path, config, _VALUE, lock_dir=tmp_path, stamp="S")

    assert moved.read_text(encoding="utf-8") == "mine"
    assert not config.exists()


@pytest.mark.parametrize("user_scope", [False, True])
def test_a_dropped_bundle_config_names_the_reinstall_before_the_copy_back(
    tmp_path: Path, user_scope: bool
) -> None:
    """Its scripts left with the hooks, so copying the config back alone runs nothing."""
    aside = tmp_path / ".apm" / "disabled-hooks" / "S" / f"{_VALUE}.disabled"
    notice = moved_aside_notice(
        tmp_path, _VALUE, aside, "b", "why", revoked=False, user_scope=user_scope
    )
    command = "apm install -g <bundle>" if user_scope else "apm install <bundle>"
    shown = f".apm/disabled-hooks/S/{_VALUE}.disabled"
    assert (
        f"If you still need it, reinstall a version of local bundle 'b' that ships its hooks "
        f"('{command}'), then copy {shown} back to {_VALUE}."
    ) in notice, notice


@pytest.mark.parametrize(
    "raw_value",
    [
        "C:/tools/copilot/hooks/b.json",
        "C:\\tools\\copilot\\hooks\\b.json",
    ],
    ids=["forward-slash-drive", "backslash-drive"],
)
def test_move_aside_strips_windows_drive_for_pure_windows_path_on_any_os(
    tmp_path: Path, raw_value: str
) -> None:
    """Proves the Windows drive case on Linux CI with PureWindowsPath (#7886):
    dropping the drive keeps the saved copy inside APM's stamp folder."""
    config = _config(tmp_path / "tool", "edited")
    home = tmp_path / "home"

    moved = move_aside(home, config, raw_value, lock_dir=home / ".apm", stamp="S")

    folder = home / ".apm" / "disabled-hooks" / "S"
    rel = moved.relative_to(folder).as_posix()
    assert not PureWindowsPath(rel).anchor
    win_folder = PureWindowsPath("C:/Users/me/.apm/disabled-hooks/S")
    win_aside = win_folder / PureWindowsPath(rel)
    assert win_aside.is_relative_to(win_folder)
    assert moved.read_text(encoding="utf-8") == "edited"
    assert not config.exists()


def test_settle_edited_configs_names_and_skips_traversal_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lockfile hook config path that would leave APM's folder is named and skipped,
    not fatal, and nothing is written outside APM's folder (#7886)."""
    config = _config(tmp_path, "edited")
    bad_row = "../../outside.json"
    state = SimpleNamespace(hook_files={bad_row})
    warnings: list[str] = []
    logger = SimpleNamespace(warning=warnings.append)
    monkeypatch.setattr(hook_configs, "bundle_config_path", lambda _root, _val, _t: config)

    retirable, retained, unmoved = settle_edited_configs(
        tmp_path,
        (),
        state,
        [bad_row],
        {bad_row: "sha256:0000"},
        tmp_path,
        "b",
        True,
        "denied",
        (None, logger, False),
    )

    assert retirable == ()
    assert retained == set()
    assert unmoved == {bad_row}
    assert len(warnings) == 1
    assert bad_row in warnings[0]
    assert warnings[0].isascii()
    assert config.exists()
    assert not (tmp_path.parent.parent / "outside.json.disabled").exists()


def test_set_aside_edited_scripts_names_and_skips_traversal_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lockfile hook script path that would leave APM's folder is named and skipped,
    not fatal, and nothing is written outside APM's folder (#7886)."""
    script = tmp_path / ".github" / "hooks" / "b" / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_text("echo edited\n", encoding="utf-8")
    bad_row = "../../outside.sh"
    warnings: list[str] = []
    logger = SimpleNamespace(warning=warnings.append)
    from apm_cli.install import local_bundle_hook_trust

    monkeypatch.setattr(
        local_bundle_hook_trust, "_script_path", lambda _root, _val, _t: (script, tmp_path)
    )

    failed = set_aside_edited_scripts(
        tmp_path,
        [bad_row],
        {bad_row: "sha256:0000"},
        (),
        tmp_path,
        ("b", "denied", None, logger, False),
    )

    assert failed == {bad_row}
    assert len(warnings) == 1
    assert bad_row in warnings[0]
    assert warnings[0].isascii()
    assert script.exists()
    assert not (tmp_path.parent.parent / "outside.sh.disabled").exists()
