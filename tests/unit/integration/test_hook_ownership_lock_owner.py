"""A user-scope leaf marker is attributed through the lock that owns the package.

Under ``-g`` hooks deploy under HOME while the package and its lock live under
``$APM_HOME``. An older release's user-scope hook record names the package by its
leaf folder name; that name counts as the package only when the lock owning the
package's install path names no other dependency with the same leaf, and a
project rooted at HOME, which shares the user-scope config files, does not name
that leaf either. Project scope is unchanged.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from apm_cli.integration.hook_ownership import (
    dependency_hook_source_marker,
    legacy_source_marker_is_unambiguous,
)
from apm_cli.models.dependency.reference import DependencyReference

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I4")]

_LEAF = "pkg"


def _write_lock(root: Path, *repos: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    rows = [{"repo_url": repo} for repo in repos]
    (root / "apm.lock.yaml").write_text(
        yaml.safe_dump({"lockfile_version": "1", "dependencies": rows}), encoding="utf-8"
    )


def _package(modules_root: Path, repo: str = "org/pkg") -> SimpleNamespace:
    ref = DependencyReference.parse(repo)
    return SimpleNamespace(
        install_path=ref.get_install_path(modules_root / "apm_modules"), dependency_ref=ref
    )


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    return SimpleNamespace(home=home, apm_home=home / ".apm", tmp=tmp_path)


def test_a_user_scope_leaf_marker_is_read_from_the_apm_home_lock(homes) -> None:
    _write_lock(homes.apm_home, "org/pkg")
    package = _package(homes.apm_home)

    assert not (homes.home / "apm.lock.yaml").exists()
    assert legacy_source_marker_is_unambiguous(package, homes.home, _LEAF) is True


def test_an_unrelated_home_folder_lock_leaves_the_user_scope_marker_attributed(homes) -> None:
    _write_lock(homes.apm_home, "org/pkg")
    _write_lock(homes.home, "org/unrelated")
    package = _package(homes.apm_home)

    assert legacy_source_marker_is_unambiguous(package, homes.home, _LEAF) is True


def test_a_home_folder_lock_naming_the_leaf_keeps_the_marker_unattributed(homes) -> None:
    _write_lock(homes.apm_home, "org/pkg")
    _write_lock(homes.home, "other/pkg")
    package = _package(homes.apm_home)

    assert legacy_source_marker_is_unambiguous(package, homes.home, _LEAF) is False


def test_an_unreadable_home_folder_lock_keeps_the_marker_unattributed(homes) -> None:
    _write_lock(homes.apm_home, "org/pkg")
    (homes.home / "apm.lock.yaml").write_text("dependencies: [unclosed\n", encoding="utf-8")
    package = _package(homes.apm_home)

    assert legacy_source_marker_is_unambiguous(package, homes.home, _LEAF) is False


def test_a_non_default_apm_home_lock_decides_its_package(homes, monkeypatch) -> None:
    apm_home = homes.tmp / "elsewhere" / "apm"
    monkeypatch.setenv("APM_HOME", str(apm_home))
    _write_lock(apm_home, "org/pkg")
    _write_lock(homes.apm_home, "other/pkg", "org/pkg")
    package = _package(apm_home)

    assert legacy_source_marker_is_unambiguous(package, homes.home, _LEAF) is True


def test_two_user_scope_packages_sharing_a_leaf_keep_the_marker_unattributed(homes) -> None:
    _write_lock(homes.apm_home, "org/pkg", "other/pkg")
    package = _package(homes.apm_home)

    assert legacy_source_marker_is_unambiguous(package, homes.home, _LEAF) is False


def test_a_home_folder_project_package_reads_the_home_folder_lock(homes) -> None:
    _write_lock(homes.home, "org/pkg")
    _write_lock(homes.apm_home, "org/pkg", "other/pkg")
    package = _package(homes.home)

    assert legacy_source_marker_is_unambiguous(package, homes.home, _LEAF) is True
    assert dependency_hook_source_marker(package.dependency_ref) != _LEAF


def test_a_project_package_reads_the_project_lock(homes) -> None:
    project = homes.tmp / "project"
    _write_lock(project, "org/pkg", "other/pkg")
    _write_lock(homes.apm_home, "org/pkg")
    package = _package(project)

    assert legacy_source_marker_is_unambiguous(package, project, _LEAF) is False


def _claude(user_scope: bool):
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    return scoped_profile_or_none(KNOWN_TARGETS["claude"], user_scope=user_scope)


def test_the_short_name_check_applies_at_user_scope_only(homes) -> None:
    from apm_cli.integration.hook_ownership import leaf_entry_keep

    json_path = homes.home / ".claude" / "settings.json"
    markers = {"org/pkg", _LEAF}

    assert leaf_entry_keep(_claude(False), json_path, markers) is None
    assert leaf_entry_keep(_claude(True), json_path, {"org/pkg"}) is None
    keep = leaf_entry_keep(_claude(True), json_path, markers)
    assert keep is not None
    assert keep({"_apm_source": "org/pkg", "hooks": []}, "PreToolUse") is False


_ENTRY = {"_apm_source": _LEAF, "matcher": "Bash", "hooks": [{"command": "echo x"}]}


def _profile(name: str):
    from apm_cli.integration.targets import KNOWN_TARGETS, scoped_profile_or_none

    return scoped_profile_or_none(KNOWN_TARGETS[name], user_scope=True)


def _verdict(homes, name: str = "claude", **kwargs):
    from apm_cli.integration.hook_ownership import leaf_entry_verdict

    profile = _profile(name)
    json_path = homes.home / profile.root_dir / "settings.json"
    return leaf_entry_verdict(profile, json_path, {"org/pkg", _LEAF}, **kwargs)


def _installed_without_hooks(homes) -> None:
    _write_lock(homes.apm_home, "org/pkg")
    package = homes.apm_home / "apm_modules" / "org" / "pkg"
    package.mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")


def test_a_package_that_installs_no_hooks_now_gives_an_empty_render(homes, capsys) -> None:
    from apm_cli.integration.hook_ownership import Leaf

    _installed_without_hooks(homes)

    assert _verdict(homes)(_ENTRY, "PreToolUse") is Leaf.EMPTY_RENDER
    assert capsys.readouterr().out == ""
    kept = _verdict(homes, keep_empty=True)(_ENTRY, "PreToolUse")
    assert kept is Leaf.KEEP_AND_NAME
    said = " ".join(capsys.readouterr().out.split())
    assert "it does not match what org/pkg would install now" in said


@pytest.mark.parametrize("name", ["claude", "codex", "cursor", "gemini"])
def test_the_keep_predicate_keeps_an_entry_on_an_empty_render(homes, name: str) -> None:
    from apm_cli.integration.hook_ownership import leaf_entry_keep

    _installed_without_hooks(homes)
    profile = _profile(name)
    json_path = homes.home / profile.root_dir / "hooks.json"

    assert leaf_entry_keep(profile, json_path, {"org/pkg", _LEAF})(_ENTRY, "PreToolUse") is True


def test_a_package_missing_from_disk_is_kept_and_named_as_unreadable(homes, capsys) -> None:
    from apm_cli.integration.hook_ownership import Leaf

    _write_lock(homes.apm_home, "org/pkg")

    assert _verdict(homes)(_ENTRY, "PreToolUse") is Leaf.KEEP_AND_NAME
    said = " ".join(capsys.readouterr().out.split())
    assert "APM could not read org/pkg to see what it would install now" in said


@pytest.mark.parametrize("lock", ["missing", "other-package"])
def test_a_leaf_no_lock_row_names_is_not_judged(homes, capsys, lock: str) -> None:
    from apm_cli.integration.hook_ownership import Leaf

    if lock == "other-package":
        _write_lock(homes.apm_home, "org/unrelated")

    assert _verdict(homes)(_ENTRY, "PreToolUse") is Leaf.NOT_GATED
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("lock", ["unreadable", "twins"])
def test_an_unreadable_or_ambiguous_lock_keeps_and_names_the_entry(homes, capsys, lock) -> None:
    from apm_cli.integration.hook_ownership import Leaf, leaf_entry_verdict

    if lock == "twins":
        _write_lock(homes.apm_home, "org/pkg", "other/pkg")
    else:
        homes.apm_home.mkdir(parents=True)
        (homes.apm_home / "apm.lock.yaml").write_text("dependencies: [unclosed\n", "utf-8")
    json_path = homes.home / ".claude" / "settings.json"
    verdict = leaf_entry_verdict(_claude(True), json_path, {"org/pkg", "other/pkg", _LEAF})

    assert verdict(_ENTRY, "PreToolUse") is Leaf.KEEP_AND_NAME
    assert "would install now" in " ".join(capsys.readouterr().out.split())


def test_a_root_local_spelling_is_never_a_user_scope_dependency_marker(homes) -> None:
    _write_lock(homes.apm_home, "org/_local")
    package = _package(homes.apm_home, "org/_local")

    assert legacy_source_marker_is_unambiguous(package, homes.home, "_local") is False


def test_the_user_s_own_hooks_are_never_gated_by_the_short_name_check(homes) -> None:
    from apm_cli.integration.hook_ownership import leaf_entry_keep

    assert (
        leaf_entry_keep(
            _claude(True), homes.home / ".claude" / "settings.json", {"org/_local", "_local"}
        )
        is None
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling (#7711)")
@pytest.mark.parametrize(
    ("name", "config", "earlier"),
    [
        ("claude", "settings.json", "$HOME/.claude/hooks/pkg/scripts/x.sh"),
        ("claude", "settings.json", ".claude/hooks/pkg/scripts/x.sh"),
        ("claude", "settings.json", "{home}/.claude/hooks/pkg/scripts/x.sh"),
        ("codex", "hooks.json", "{home}/.codex/hooks/pkg/scripts/x.sh"),
        ("codex", "hooks.json", ".codex/hooks/pkg/scripts/x.sh"),
    ],
    ids=["claude-1.0.1", "claude-relative", "claude-absolute", "codex-1.0.1", "codex-relative"],
)
def test_an_entry_in_the_1_0_1_spelling_under_a_spaced_home_is_still_proven(
    tmp_path, monkeypatch, name: str, config: str, earlier: str
) -> None:
    """#7711 respells a spaced home as one shell word; an entry an earlier APM wrote
    with its own marker stays APM's, not a kept user entry. That holds for the
    1.0.1 spelling and for the relative and unescaped absolute forms an older APM wrote."""
    from apm_cli.integration.hook_ownership import Leaf, leaf_entry_verdict

    home = tmp_path / "John Doe"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APM_HOME", str(home / ".apm"))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    _write_lock(home / ".apm", "org/pkg")
    package = home / ".apm" / "apm_modules" / "org" / "pkg"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "scripts" / "x.sh").write_text("#!/bin/sh\n", encoding="ascii")
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
    (package / ".apm" / "hooks" / "h.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}), encoding="ascii"
    )
    profile = _profile(name)
    command = earlier.format(home=home.resolve())
    entry = {"_apm_source": _LEAF, **hook, "hooks": [{"type": "command", "command": command}]}

    verdict = leaf_entry_verdict(profile, home / profile.root_dir / config, {"org/pkg", _LEAF})

    assert verdict(entry, "PreToolUse") is Leaf.PROVEN


@pytest.mark.skipif(os.name != "nt", reason="Git Bash runs the hook (#7689)")
def test_an_entry_in_the_1_0_1_windows_spelling_is_still_proven(tmp_path, monkeypatch) -> None:
    """#7689 respells a Claude command on Windows for Git Bash; an entry an earlier APM
    wrote there as the bare path, with its own marker, stays APM's."""
    from apm_cli.integration.hook_ownership import Leaf, leaf_entry_verdict

    home = tmp_path / "John Doe"
    home.mkdir()
    for key, value in {"HOME": home, "USERPROFILE": home, "APM_HOME": home / ".apm"}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    _write_lock(home / ".apm", "org/pkg")
    package = home / ".apm" / "apm_modules" / "org" / "pkg"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "scripts" / "x.sh").write_text("#!/bin/sh\n", encoding="ascii")
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
    (package / ".apm" / "hooks" / "h.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}), encoding="ascii"
    )
    profile = _profile("claude")
    command = str(home.resolve() / ".claude" / "hooks" / "pkg" / "scripts" / "x.sh")
    entry = {"_apm_source": _LEAF, **hook, "hooks": [{"type": "command", "command": command}]}

    verdict = leaf_entry_verdict(profile, home / ".claude" / "settings.json", {"org/pkg", _LEAF})

    assert verdict(entry, "PreToolUse") is Leaf.PROVEN


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling (#7711)")
@pytest.mark.parametrize(
    ("name", "variable", "config", "earlier"),
    [
        (
            "claude",
            "CLAUDE_CONFIG_DIR",
            "settings.json",
            "$HOME/Tool Home/claude/hooks/pkg/scripts/x.sh",
        ),
        ("codex", "CODEX_HOME", "hooks.json", "{root}/hooks/pkg/scripts/x.sh"),
    ],
)
def test_an_entry_in_the_1_0_1_spelling_of_a_spaced_root_inside_home_is_still_proven(
    tmp_path, monkeypatch, name: str, variable: str, config: str, earlier: str
) -> None:
    """A plain home and a tool root with a space inside it: 1.0.1 wrote
    ``$HOME/Tool Home/...``, #7711 writes ``$HOME/Tool\\ Home/...``; the entry stays APM's."""
    from apm_cli.integration.hook_ownership import Leaf, leaf_entry_verdict

    home = tmp_path / "jdoe"
    root = home / "Tool Home" / name
    root.mkdir(parents=True)
    for key, value in {"HOME": home, "USERPROFILE": home, "APM_HOME": home / ".apm"}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv(variable, str(root))
    _write_lock(home / ".apm", "org/pkg")
    package = home / ".apm" / "apm_modules" / "org" / "pkg"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "scripts" / "x.sh").write_text("#!/bin/sh\n", encoding="ascii")
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "./scripts/x.sh"}]}
    (package / ".apm" / "hooks" / "h.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}), encoding="ascii"
    )
    profile = _profile(name)
    command = earlier.format(root=root.resolve())
    entry = {"_apm_source": _LEAF, **hook, "hooks": [{"type": "command", "command": command}]}

    verdict = leaf_entry_verdict(profile, root / config, {"org/pkg", _LEAF})

    assert verdict(entry, "PreToolUse") is Leaf.PROVEN


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling (#7711)")
@pytest.mark.parametrize(
    ("argument", "proven"),
    [("'\"$HOME\"/notes'", True), ("'$HOME/notes'", False)],
    ids=["package-literal", "edited-literal"],
)
def test_only_apm_s_own_script_path_takes_the_earlier_spelling(
    tmp_path, monkeypatch, argument: str, proven: bool
) -> None:
    """A package's own ``"$HOME"/notes`` argument was never respelled by APM: an entry
    whose argument the user changed to ``$HOME/notes`` is not proven by the earlier form."""
    from apm_cli.integration.hook_ownership import Leaf, leaf_entry_verdict

    home = tmp_path / "John Doe"
    home.mkdir()
    for key, value in {"HOME": home, "USERPROFILE": home, "APM_HOME": home / ".apm"}.items():
        monkeypatch.setenv(key, str(value))
    _write_lock(home / ".apm", "org/pkg")
    package = home / ".apm" / "apm_modules" / "org" / "pkg"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "scripts" / "x.sh").write_text("#!/bin/sh\n", encoding="ascii")
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    command = "./scripts/x.sh '\"$HOME\"/notes'"
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
    (package / ".apm" / "hooks" / "h.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}), encoding="ascii"
    )
    earlier = f"$HOME/.claude/hooks/pkg/scripts/x.sh {argument}"
    entry = {"_apm_source": _LEAF, **hook, "hooks": [{"type": "command", "command": earlier}]}

    verdict = leaf_entry_verdict(
        _profile("claude"), home / ".claude" / "settings.json", {"org/pkg", _LEAF}
    )

    assert (verdict(entry, "PreToolUse") is Leaf.PROVEN) is proven


_OWN_LITERAL = "'\"$HOME\"/.claude/hooks/pkg/notes'"


def _leaf_verdict(tmp_path, monkeypatch, run: str, home_name: str = "John Doe"):
    """The package hook runs ``./scripts/<run>``; the verdict on an entry's command."""
    from apm_cli.integration.hook_ownership import leaf_entry_verdict

    home = tmp_path / home_name
    home.mkdir()
    for key, value in {"HOME": home, "USERPROFILE": home, "APM_HOME": home / ".apm"}.items():
        monkeypatch.setenv(key, str(value))
    _write_lock(home / ".apm", "org/pkg")
    package = home / ".apm" / "apm_modules" / "org" / "pkg"
    (package / ".apm" / "hooks").mkdir(parents=True)
    (package / "scripts").mkdir()
    (package / "scripts" / run.split(" ")[0]).write_text("#!/bin/sh\n", encoding="ascii")
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    hook = {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": f"./scripts/{run}"}],
    }
    (package / ".apm" / "hooks" / "h.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [hook]}}), encoding="ascii"
    )
    verdict = leaf_entry_verdict(
        _profile("claude"), home / ".claude" / "settings.json", {"org/pkg", _LEAF}
    )

    def of(command: str):
        entry = {"_apm_source": _LEAF, **hook, "hooks": [{"type": "command", "command": command}]}
        return verdict(entry, "PreToolUse")

    return home, of


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling (#7711)")
@pytest.mark.parametrize(
    ("written", "verdict_is"),
    [
        (f"$HOME/.claude/hooks/pkg/scripts/x.sh {_OWN_LITERAL}", "PROVEN"),
        ("$HOME/.claude/hooks/pkg/scripts/x.sh '$HOME/.claude/hooks/pkg/notes'", "KEEP_AND_NAME"),
        (f'"$HOME"/.claude/hooks/pkg/scripts/x.sh {_OWN_LITERAL}', "PROVEN"),
    ],
    ids=["earlier-apm-entry", "quote-dropping-edit", "current-entry"],
)
def test_an_author_literal_under_apm_s_own_path_keeps_its_bytes_in_the_earlier_form(
    tmp_path, monkeypatch, written: str, verdict_is: str
) -> None:
    """The package's own ``'"$HOME"/.claude/hooks/pkg/notes'`` argument was never respelled
    by APM, so an entry the user edited to drop those quotes is kept and named, not proven."""
    from apm_cli.integration.hook_ownership import Leaf

    _home, verdict = _leaf_verdict(tmp_path, monkeypatch, f"x.sh {_OWN_LITERAL}")

    assert verdict(written) is Leaf[verdict_is]


_PLAIN_LITERAL = "'$HOME/.claude/hooks/pkg/notes'"


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling (#7711)")
@pytest.mark.parametrize(
    ("written", "verdict_is"),
    [
        (f".claude/hooks/pkg/scripts/x.sh {_PLAIN_LITERAL}", "PROVEN"),
        (".claude/hooks/pkg/scripts/x.sh '.claude/hooks/pkg/notes'", "KEEP_AND_NAME"),
        (f"{{home}}/.claude/hooks/pkg/scripts/x.sh {_PLAIN_LITERAL}", "PROVEN"),
        ("{home}/.claude/hooks/pkg/scripts/x.sh '{home}/.claude/hooks/pkg/notes'", "KEEP_AND_NAME"),
        (f"$HOME/.claude/hooks/pkg/scripts/x.sh {_PLAIN_LITERAL}", "PROVEN"),
    ],
    ids=["relative-entry", "relative-edit", "absolute-entry", "absolute-edit", "earlier-entry"],
)
def test_an_author_literal_under_apm_s_own_path_keeps_its_bytes_in_the_home_forms(
    tmp_path, monkeypatch, written: str, verdict_is: str
) -> None:
    """Older APMs wrote APM's own path relative or after the absolute home, never the
    package's ``'$HOME/.claude/hooks/pkg/notes'`` argument: respelling it is a user edit."""
    from apm_cli.integration.hook_ownership import Leaf

    home, verdict = _leaf_verdict(tmp_path, monkeypatch, f"x.sh {_PLAIN_LITERAL}")

    assert verdict(written.replace("{home}", str(home))) is Leaf[verdict_is]


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling (#7711)")
@pytest.mark.parametrize("script", ["start#1.sh", "start$1.sh"])
@pytest.mark.parametrize(
    ("written", "verdict_is"),
    [
        ("$HOME/.claude/hooks/pkg/scripts/{script}", "PROVEN"),
        ("$HOME/.claude/hooks/pkg/scripts/{escaped}", "PROVEN"),
        ("$HOME/.claude/hooks/pkg/scripts/{script}.bak", "KEEP_AND_NAME"),
    ],
    ids=["earlier-entry", "current-entry", "user-edit"],
)
def test_a_script_name_only_the_new_spelling_escapes_is_proven_under_a_plain_home(
    tmp_path, monkeypatch, script: str, written: str, verdict_is: str
) -> None:
    """Under a plain home and root only the script name differs between the two spellings,
    so the earlier entry is still APM's: an install replaces it instead of adding a second."""
    from apm_cli.integration.hook_command_paths import posix_shell_word
    from apm_cli.integration.hook_ownership import Leaf

    _home, verdict = _leaf_verdict(tmp_path, monkeypatch, script, home_name="jdoe")
    command = written.format(script=script, escaped=posix_shell_word(script))

    assert posix_shell_word(script) != script
    assert verdict(command) is Leaf[verdict_is]


@pytest.mark.parametrize(
    ("case", "expect_legacy"),
    [
        ("project-unambiguous", True),
        ("project-colliding", False),
        ("user-clean-home", True),
        ("user-home-collision", False),
        ("root-local-unambiguous", True),
        ("root-local-colliding", False),
    ],
)
def test_install_and_audit_agree_on_resolved_hook_source_markers(
    homes, case: str, expect_legacy: bool
) -> None:
    """Install (HookIntegrator._get_hook_source_markers) and audit (HookRecordReplay
    via resolve_hook_source_markers) must resolve identical marker sets (#7884)."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.hook_integrator import HookIntegrator
    from apm_cli.integration.hook_source_markers import resolve_hook_source_markers

    if case == "project-unambiguous":
        project = homes.tmp / "project"
        _write_lock(project, "org/pkg")
        package = _package(project)
        lock = LockFile.read(project / "apm.lock.yaml")
        install_markers = HookIntegrator._get_hook_source_markers(package, project, _LEAF)
        audit_markers = resolve_hook_source_markers(
            install_markers[0],
            _LEAF,
            project,
            dependency_ref=package.dependency_ref,
            lockfile=lock,
            user_scope=False,
        )
    elif case == "project-colliding":
        project = homes.tmp / "project"
        _write_lock(project, "org/pkg", "other/pkg")
        package = _package(project)
        lock = LockFile.read(project / "apm.lock.yaml")
        install_markers = HookIntegrator._get_hook_source_markers(package, project, _LEAF)
        audit_markers = resolve_hook_source_markers(
            install_markers[0],
            _LEAF,
            project,
            dependency_ref=package.dependency_ref,
            lockfile=lock,
            user_scope=False,
        )
    elif case == "user-clean-home":
        _write_lock(homes.apm_home, "org/pkg")
        package = _package(homes.apm_home)
        lock = LockFile.read(homes.apm_home / "apm.lock.yaml")
        install_markers = HookIntegrator._get_hook_source_markers(package, homes.home, _LEAF)
        audit_markers = resolve_hook_source_markers(
            install_markers[0],
            _LEAF,
            homes.home,
            dependency_ref=package.dependency_ref,
            lockfile=lock,
            user_scope=True,
        )
    elif case == "user-home-collision":
        _write_lock(homes.apm_home, "org/pkg")
        _write_lock(homes.home, "other/pkg")
        package = _package(homes.apm_home)
        lock = LockFile.read(homes.apm_home / "apm.lock.yaml")
        install_markers = HookIntegrator._get_hook_source_markers(package, homes.home, _LEAF)
        audit_markers = resolve_hook_source_markers(
            install_markers[0],
            _LEAF,
            homes.home,
            dependency_ref=package.dependency_ref,
            lockfile=lock,
            user_scope=True,
        )
    elif case == "root-local-unambiguous":
        project = homes.tmp / "myproj"
        project.mkdir()
        package = SimpleNamespace(install_path=project)
        install_markers = HookIntegrator._get_hook_source_markers(package, project, "myproj")
        audit_markers = resolve_hook_source_markers(
            "_local/myproj",
            "myproj",
            project,
            root_local=True,
        )
    else:
        project = homes.tmp / "pkg"
        project.mkdir()
        _write_lock(project, "org/pkg")
        dep_dir = project / "apm_modules" / "org" / "pkg"
        dep_dir.mkdir(parents=True)
        (dep_dir / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="utf-8")
        package = SimpleNamespace(install_path=project)
        install_markers = HookIntegrator._get_hook_source_markers(package, project, _LEAF)
        audit_markers = resolve_hook_source_markers(
            f"_local/{_LEAF}",
            _LEAF,
            project,
            root_local=True,
        )

    assert install_markers == audit_markers
    assert bool(install_markers[1]) is expect_legacy


def test_hook_record_replay_excludes_root_local_virtual_self_entry(homes) -> None:
    """A lockfile with local_deployed_files includes a virtual self-entry
    (local_path='.') in get_all_dependencies(); HookRecordReplay and
    lockfile_dependency_identities must exclude it without PathTraversalError."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.install.drift_replay_support import HookRecordReplay
    from apm_cli.install.manifest_reconcile import merge_hook_config_projection_specs
    from apm_cli.integration.hook_ownership import lockfile_dependency_identities
    from apm_cli.integration.targets import KNOWN_TARGETS

    project = homes.tmp / "project"
    project.mkdir()
    (project / "apm.lock.yaml").write_text(
        yaml.safe_dump(
            {
                "lockfile_version": "1",
                "dependencies": [{"repo_url": "org/pkg"}],
                "local_deployed_files": [".claude/settings.json"],
            }
        ),
        encoding="utf-8",
    )
    lock = LockFile.read(project / "apm.lock.yaml")
    assert lock is not None
    assert any(dep.local_path == "." for dep in lock.get_all_dependencies())

    identities, readable = lockfile_dependency_identities(project)
    assert readable is True
    assert identities == [("org/pkg", "org/pkg")]

    target = KNOWN_TARGETS["claude"]
    scratch = homes.tmp / "scratch"
    for root in (project, scratch):
        claude = root / ".claude"
        claude.mkdir(parents=True, exist_ok=True)
        (claude / "settings.json").write_text(
            json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}}),
            encoding="utf-8",
        )
        (claude / "apm-hooks.json").write_text(
            json.dumps(
                {
                    "PreToolUse": [
                        {"_apm_source": "org/pkg", "matcher": "Bash", "hooks": []},
                    ]
                }
            ),
            encoding="utf-8",
        )

    replay = HookRecordReplay(
        scratch_root=scratch,
        project_root=project,
        specs=merge_hook_config_projection_specs([target]),
        targets=(target,),
        tracked=[".claude/settings.json"],
        lockfile=lock,
    )
    expected = json.loads(replay.expected(".claude/settings.json").decode("utf-8"))
    assert "PreToolUse" in expected


def test_prebuilt_leaf_identities_index_matches_single_call_and_scans_once(homes) -> None:
    """lockfile_leaf_identities builds the leaf index once and matches the single-call path."""
    from apm_cli.deps.lockfile import LockFile
    from apm_cli.integration.hook_source_markers import (
        lockfile_leaf_identities,
        resolve_hook_source_markers,
    )

    project = homes.tmp / "project"
    _write_lock(project, "org/alpha", "org/beta", "other/beta")
    lock = LockFile.read(project / "apm.lock.yaml")
    assert lock is not None

    calls = 0
    original_get_deps = lock.get_package_dependencies

    def counting_get_deps():
        nonlocal calls
        calls += 1
        return original_get_deps()

    lock.get_package_dependencies = counting_get_deps  # type: ignore[method-assign]
    index = lockfile_leaf_identities(lock)
    assert calls == 1

    repos = ("org/alpha", "org/beta", "other/beta")
    indexed_results = {}
    for repo in repos:
        ref = DependencyReference.parse(repo)
        marker = dependency_hook_source_marker(ref)
        leaf = ref.get_install_path(Path("m")).name
        indexed_results[repo] = resolve_hook_source_markers(
            marker,
            leaf,
            project,
            dependency_ref=ref,
            lockfile=lock,
            leaf_identities=index,
            user_scope=False,
        )
    assert calls == 1  # prebuilt index never re-scans the lockfile per owner

    for repo in repos:
        ref = DependencyReference.parse(repo)
        marker = dependency_hook_source_marker(ref)
        leaf = ref.get_install_path(Path("m")).name
        direct = resolve_hook_source_markers(
            marker,
            leaf,
            project,
            dependency_ref=ref,
            lockfile=lock,
            user_scope=False,
        )
        assert indexed_results[repo] == direct
    assert calls == 4  # 1 for index + 3 for the direct single-call checks
