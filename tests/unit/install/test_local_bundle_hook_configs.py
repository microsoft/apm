"""The set-aside owner for local-bundle hook configs (#5667).

A moved-aside config never overwrites an earlier one, and the caller's scope,
not the lockfile's location, decides where it goes and which restore command
is named (``APM_HOME`` may be ``$HOME``).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from apm_cli.install.local_bundle_hook_configs import (
    config_key,
    disabled_hooks_root,
    move_aside,
    moved_aside_notice,
)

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


def test_a_skipped_hook_masks_a_credential_env_value_the_shaping_keeps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#6872 review (#6868 FYebK): the command's leading word survives shaping, so the
    credential env value written there is masked by value (mask_known_values) on the
    skip line itself, never relying on the CLI's process-wide output masker."""
    import json

    from apm_cli.install.local_bundle_hook_roots import skip_unrewritable_hooks

    monkeypatch.setenv("GITHUB_APM_PAT", "customrunner")
    command = "customrunner ${CLAUDE_PLUGIN_ROOT}/bin/absent.sh"
    hooks = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}}
    (tmp_path / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    warned: list[str] = []

    class _Logger:
        def warning(self, message: str) -> None:
            warned.append(message)

    skip_unrewritable_hooks(tmp_path, "bundle.zip", "fix", _Logger())

    assert len(warned) == 1 and "(SessionStart in hooks.json)" in warned[0], warned
    assert "customrunner" not in warned[0], warned


def test_the_skip_line_masks_a_credential_env_value_by_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#6872 FY_Bp: by-value masking proven on its own. An ordinary word is a credential
    only because the run's PAT holds it; shaping keeps 'ordinaryword.sh' as written,
    so only the by-value step (mask_known_values) can hide it."""
    from apm_cli.hook_contract import display_hook_command
    from apm_cli.install.local_bundle_hook_roots import _shown

    monkeypatch.setenv("GITHUB_APM_PAT", "ordinaryword")
    assert "ordinaryword" in display_hook_command("ordinaryword.sh")  # shaping keeps it

    assert "ordinaryword" not in _shown("ordinaryword.sh")


def test_the_skip_line_masks_a_short_credential_value_as_a_whole_word(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#6872 :68 (QL FOLD, SEC): a credential env value under 8 characters is still
    masked when it stands as a whole word, and an unrelated word that merely contains
    it is left alone (control)."""
    from apm_cli.install.local_bundle_hook_roots import _shown

    monkeypatch.setenv("API_PASSWORD", "letmein")

    assert "letmein" not in _shown("letmein ${CLAUDE_PLUGIN_ROOT}/hooks/run.sh")
    assert "letmeinside" in _shown("letmeinside.sh")
