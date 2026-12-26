"""OpenCode's XDG user root is answered once per command and re-read per command (#5844).

PROMISE: P-LAW-links.scope_policy -- an XDG_CONFIG_HOME naming the default
root keeps the default root's link policy; the per-command memo never carries
an answer for one HOME into a later command run with another HOME.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.core.invocation_memo import invocation_scope
from apm_cli.integration.targets import configured_user_root

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-LAW-links.scope_policy")]


def test_each_command_rereads_home_for_the_default_root_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    reads: list[Path] = []
    homes = iter([first, second])

    def home() -> Path:
        reads.append(current)
        return current

    monkeypatch.setattr(Path, "home", staticmethod(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(first / ".config"))

    current = next(homes)
    with invocation_scope():
        assert configured_user_root("opencode") is None
        assert configured_user_root("opencode") is None
    assert reads == [first]

    current = next(homes)
    with invocation_scope():
        assert configured_user_root("opencode") == first / ".config" / "opencode"
    assert reads == [first, second]


def test_a_dot_segment_value_is_normalised_lexically_as_opencode_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#5928 review: OpenCode joins with path.join, so ``..`` is resolved before links."""
    cfg, elsewhere = tmp_path / "cfg", tmp_path / "elsewhere" / "nested"
    cfg.mkdir()
    elsewhere.mkdir(parents=True)
    (cfg / "link").symlink_to(elsewhere, target_is_directory=True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", f"{cfg}/link/../custom")

    assert configured_user_root("opencode") == cfg / "custom" / "opencode"


def test_windows_user_root_uses_appdata_with_roaming_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Targets with ``windows_env_var`` resolve ``%APPDATA%/<subdir>`` on Windows."""
    from apm_cli.integration import user_root_paths
    from apm_cli.integration.targets import KNOWN_TARGETS

    fake_home = tmp_path / "home"
    default_roaming = fake_home / "AppData" / "Roaming"
    default_roaming.mkdir(parents=True)
    custom_appdata = tmp_path / "custom_appdata"
    custom_appdata.mkdir(parents=True)

    monkeypatch.setattr(user_root_paths, "_is_windows", lambda: True)
    monkeypatch.setattr(Path, "home", staticmethod(lambda: fake_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    monkeypatch.setenv("APPDATA", str(custom_appdata))
    assert configured_user_root("devin") == custom_appdata / "devin"
    assert user_root_paths.resolve_user_root("devin") == custom_appdata / "devin"

    monkeypatch.setenv("APPDATA", str(default_roaming))
    assert configured_user_root("devin") is None
    assert user_root_paths.resolve_user_root("devin") == default_roaming / "devin"

    monkeypatch.delenv("APPDATA", raising=False)
    assert configured_user_root("devin") is None
    assert user_root_paths.resolve_user_root("devin") == default_roaming / "devin"
    profile = KNOWN_TARGETS["devin"].for_scope(user_scope=True)
    assert profile is not None
    assert profile.root_dir == "AppData/Roaming/devin"
