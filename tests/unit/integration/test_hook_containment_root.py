"""The containment-root decision for Claude and Copilot hook bundles (#4772, #7229)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.integration.hook_bundle import hook_containment_root

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I5")]


@pytest.mark.parametrize(
    ("name", "root", "contained_by_root"),
    [
        ("claude", "outside", True),
        ("claude", None, False),
        ("claude", "/", False),
        ("claude", "home-parent", False),
        ("copilot", "outside", True),
        ("copilot", None, False),
        ("copilot", "/", False),
        ("copilot", "home-parent", False),
        ("codex", "outside", True),
        ("hermes", "outside", False),
    ],
    ids=[
        "claude-outside-home",
        "claude-default",
        "filesystem-root",
        "home-parent",
        "copilot-outside-home",
        "copilot-default",
        "copilot-filesystem-root",
        "copilot-home-parent",
        "codex-outside-home",
        "other",
    ],
)
def test_containment_root_is_an_absolute_claude_root_outside_home_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    root: str | None,
    contained_by_root: bool,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    roots = {"outside": tmp_path / "claude-profile", "/": Path("/"), "home-parent": tmp_path}
    target = SimpleNamespace(name=name, managed_deploy_root=roots.get(root) if root else None)

    expected = target.managed_deploy_root if contained_by_root else home
    assert hook_containment_root(target, home) == expected


@pytest.mark.parametrize(
    ("user_key", "swapped"),
    [(False, False), (True, False), (False, True)],
    ids=["apm-created", "user-file", "profile-swapped-for-a-symlink"],
)
def test_retiring_hooks_under_an_outside_home_claude_root_deletes_an_emptied_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_key: bool, swapped: bool
) -> None:
    """Retirement checks symlinks from the Claude root, not HOME (#4945).

    A profile redirected through a symlink is only rewritten, never deleted from.
    """
    import json
    from dataclasses import replace

    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_ownership import local_bundle_hook_source_marker
    from apm_cli.integration.targets import KNOWN_TARGETS

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    profile = tmp_path / "claude-profile"
    if swapped:
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        profile.symlink_to(elsewhere, target_is_directory=True)
    else:
        profile.mkdir()
    target = replace(KNOWN_TARGETS["claude"], root_dir=str(profile))
    entry = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "echo guard"}],
        "_apm_source": local_bundle_hook_source_marker("bun"),
    }
    data: dict = {"hooks": {"PreToolUse": [entry]}}
    if user_key:
        data["theme"] = "dark"
    settings = profile / "settings.json"
    monkeypatch.setenv("APM_HOME", str(tmp_path / "apm-home"))
    if user_key:
        settings.write_text(json.dumps(data), encoding="utf-8")
    else:
        from apm_cli.integration.config_file_provenance import recorded_config_write

        # Only a record that APM created the file lets cleanup delete it (#4962).
        with recorded_config_write(settings, manifest_root=home):
            settings.write_text(json.dumps(data), encoding="utf-8")

    stats = HookIntegrator().retire_local_bundle_hooks("bun", home, [target])

    assert stats["errors"] == 0
    if user_key:
        assert json.loads(settings.read_text(encoding="utf-8")) == {"theme": "dark"}
    elif swapped:
        assert json.loads((tmp_path / "elsewhere" / "settings.json").read_text("utf-8")) == {}
    else:
        assert not settings.exists(), settings.read_text(encoding="utf-8")


def _alias(real: Path, tmp_path: Path) -> Path | None:
    """Another spelling of *real*: its 8.3 short name on Windows, a linked parent elsewhere."""
    import os

    if os.name == "nt":
        import ctypes

        buffer = ctypes.create_unicode_buffer(1024)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(real), buffer, 1024)
        short = Path(buffer.value) if length else None
        return short if short is not None and str(short) != str(real) else None
    link = tmp_path / "alias"
    link.symlink_to(real.parent, target_is_directory=True)
    return link / real.name


def test_a_relocated_root_contains_its_files_however_the_root_is_spelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both sides are resolved before they are compared (#7229)."""
    from apm_cli.utils.path_security import ensure_path_within

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    real = tmp_path / "copilot-profile-long-name"
    (real / "hooks" / "scripts").mkdir(parents=True)
    alias = _alias(real, tmp_path)
    if alias is None:
        pytest.skip("this volume keeps no short names")
    for root, spelled in ((real, alias), (alias, real)):
        target = SimpleNamespace(name="copilot", managed_deploy_root=root)
        containment = hook_containment_root(target, home)
        assert containment == root
        script = spelled / "hooks" / "scripts" / "x.sh"
        assert ensure_path_within(script, containment) == script.resolve()


def test_the_relocated_hook_roots_are_every_user_root_variable_with_user_hooks() -> None:
    """The set comes from the user-root variable list and the target registry (#7267)."""
    from apm_cli.integration.hook_bundle import relocatable_hook_targets
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES

    for name in USER_ROOT_VARIABLES:
        hooks = name in KNOWN_TARGETS and KNOWN_TARGETS[name].supports_at_user_scope("hooks")
        assert (name in relocatable_hook_targets()) == hooks, name
    assert relocatable_hook_targets() <= set(USER_ROOT_VARIABLES)
    # Pinned: a new user-root variable on a hook target widens containment; review it here.
    assert relocatable_hook_targets() == frozenset({"claude", "codex", "copilot"})
