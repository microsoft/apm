"""Uninstall's package-root refusal, run in-process (#7372).

The lifecycle cells in test_user_scope_linked_root_uninstall_lifecycle.py drive the
packaged binary, which the integration lane's coverage does not measure. These build
the same worlds (install through the binary) and run the refused ``uninstall -g``
through the in-process CLI, so the owner's attribution branches are measured too. The
promises and the printed-step convergence live in the lifecycle module.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from apm_cli.cli import cli
from tests.integration._install_audit_replay_kit import ReplayWorld
from tests.integration._install_audit_replay_kit import write as _write
from tests.integration.test_user_scope_linked_root_uninstall_lifecycle import (
    _COMMON,
    _NAME,
    _POLICY,
    _ROOT_PLACED,
    _USER_HANDLER,
    _claude_root,
    _default_claude_root_codex_links_to,
    _hooked_bundle,
    _recorded,
    _snapshot,
    _world,
)

pytestmark = [
    pytest.mark.component,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I7"),
]

_RELOCATIONS = ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")


def _uninstall_here(world, monkeypatch: pytest.MonkeyPatch, *args: str):
    """``apm uninstall -g ARGS`` in this process, under the world's environment."""
    from apm_cli.models.apm_package import clear_apm_yml_cache

    for key in _RELOCATIONS:
        monkeypatch.delenv(key, raising=False)
    for key, value in world.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(world.env["HOME"])
    clear_apm_yml_cache()
    return CliRunner().invoke(cli, ["uninstall", "-g", *args])


def _unproven(output: str) -> list[str]:
    return [line for line in output.splitlines() if "cannot prove which local bundle" in line]


@pytest.mark.parametrize(
    "command",
    [
        "cd {home}/hk && ./{name}/scripts/start.sh",
        "{home}/bin/wrap.sh",
        "source ./hk/{name}/scripts/start.sh",
    ],
)
def test_a_shared_default_root_with_an_edited_claude_entry_keeps_every_file(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    world, home, real = _default_claude_root_codex_links_to(tmp_path, apm_binary_path, True)
    (home / "hk").symlink_to(real / "hooks")
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = command.format(home=home, name=_NAME)
    settings.write_text(json.dumps(data), encoding="utf-8")
    _write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)

    result = _uninstall_here(world, monkeypatch, _NAME)

    assert result.exit_code == 1, result.output
    assert _snapshot(home, real) == before
    unproven = _unproven(result.output)
    assert len(unproven) == 1 and "start.sh" in unproven[0], result.output


@pytest.mark.parametrize(
    "command",
    [
        "bash -e -c 'cd ~/hk && ./{name}/scripts/start.sh'",
        "find {real}/hooks/{name}/scripts -name start.sh -execdir ./start.sh +",
        "run-parts {real}/hooks/{name}/scripts",
    ],
)
def test_a_users_own_hook_file_running_a_placed_script_keeps_it(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    _write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, codex]\n")
    world.apm("config", "set", "policy-source", str(_write(tmp_path / "org-policy.yml", _POLICY)))
    real = home / ".claude"
    real.mkdir()
    world.env.pop("CLAUDE_CONFIG_DIR", None)
    (home / "codex-link").symlink_to(real)
    world.env["CODEX_HOME"] = str(home / "codex-link")
    world.apm("install", "-g", "--target", "claude", str(_hooked_bundle(world, tmp_path)))
    (home / "hk").symlink_to(real / "hooks")
    users = {"type": "command", "command": command.format(real=real, name=_NAME)}
    _write(real / "hooks.json", json.dumps({"hooks": {"SessionStart": [{"hooks": [users]}]}}))
    _write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = _snapshot(home, real)

    result = _uninstall_here(world, monkeypatch, _NAME)

    assert result.exit_code == 1, result.output
    assert _snapshot(home, real) == before
    unproven = _unproven(result.output)
    assert len(unproven) == 1 and f"{real / 'hooks.json'} SessionStart entry 1" in unproven[0]


@pytest.mark.parametrize("shape", ["gone", "mixed"])
def test_a_users_star_matcher_entry_is_never_named(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    world, _home, real = _default_claude_root_codex_links_to(tmp_path, apm_binary_path)
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    users = {"matcher": "*", "hooks": [dict(_COMMON)]}
    if shape == "mixed":
        users["hooks"].append(_USER_HANDLER)
    data["hooks"]["SessionStart"] = [users]
    settings.write_text(json.dumps(data), encoding="utf-8")
    _write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    before = settings.read_bytes()

    result = _uninstall_here(world, monkeypatch, _NAME)

    assert result.exit_code == 1, result.output
    assert settings.read_bytes() == before
    assert len(_unproven(result.output)) == 1, result.output


def test_two_edited_entries_name_no_handler_another_bundle_may_own(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zeta_only = {"type": "command", "command": "echo zeta-only"}
    world, home, _root, real = _claude_root(
        tmp_path,
        apm_binary_path,
        ("alpha", {"SessionStart": [{"hooks": [_COMMON]}]}),
        ("zeta", {"SessionStart": [{"hooks": [_COMMON, zeta_only]}]}),
    )
    settings = real / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["SessionStart"] = [
        {**entry, "hooks": [*entry["hooks"], _USER_HANDLER]}
        for entry in data["hooks"]["SessionStart"]
    ]
    settings.write_text(json.dumps(data), encoding="utf-8")
    before = _snapshot(home, real)

    result = _uninstall_here(world, monkeypatch, "alpha")

    assert result.exit_code == 1, result.output
    assert _snapshot(home, real) == before
    assert "runs echo zeta-only" not in result.output, result.output


def test_a_proven_bundle_names_its_files_for_removal(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world, home, _root, real = _claude_root(
        tmp_path, apm_binary_path, ("alpha", {"SessionStart": [{"hooks": [_COMMON]}]})
    )
    before = _snapshot(home, real)

    result = _uninstall_here(world, monkeypatch, "alpha")

    assert result.exit_code == 1, result.output
    assert _snapshot(home, real) == before
    assert not _unproven(result.output), result.output
    assert f"Remove the entries recorded for local bundle 'alpha' from {real}" in " ".join(
        result.output.split()
    )


@pytest.mark.parametrize(
    ("claude_name", "copilot_name"), [("a-much-longer-root", "cp"), ("zz", "cp")]
)
def test_a_script_two_roots_reach_through_one_hooks_folder_stays_its_bundles(
    tmp_path: Path,
    apm_binary_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    claude_name: str,
    copilot_name: str,
) -> None:
    """#7562: uninstalling Claude bundle 'scripts' keeps Copilot bundle 'other''s script
    and its lock row, whatever the two roots are named."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    _write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(_write(tmp_path / "org-policy.yml", _POLICY)))
    shared = home / "dotfiles/hooks"
    shared.mkdir(parents=True)
    claude_root, copilot_root = tmp_path / claude_name, tmp_path / copilot_name
    for root in (claude_root, copilot_root):
        root.mkdir(parents=True)
        os.symlink(shared, root / "hooks", target_is_directory=True)
    world.env["CLAUDE_CONFIG_DIR"], world.env["COPILOT_HOME"] = str(claude_root), str(copilot_root)
    claude = _hooked_bundle(world, tmp_path, name="scripts", script_dir="bin")
    world.apm("install", "-g", "--target", "claude", str(claude))
    other = _hooked_bundle(world, tmp_path, name="other")
    world.apm("install", "-g", "--target", "copilot", str(other))
    kept = shared / "scripts/other/scripts/start.sh"
    kept_bytes = kept.read_bytes()

    result = _uninstall_here(world, monkeypatch, "scripts")

    assert result.exit_code == 0, result.output
    assert not (shared / "scripts/bin/start.sh").exists()
    assert kept.read_bytes() == kept_bytes
    assert any(p.name == "start.sh" and "other" in p.parts for p in map(Path, _recorded(home)))


def test_a_damaged_recorded_hook_file_makes_its_bundle_a_possible_runner(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7387, fail closed: bundle 'bin''s recorded hook file was edited to an unreadable
    shape. Reading which scripts it runs never crashes, and it counts as running the
    shared script, so no uninstall releases or deletes it."""
    from apm_cli.commands.uninstall.local_bundle import _resolve_scope
    from apm_cli.core.scope import InstallScope, get_apm_dir
    from apm_cli.install.local_bundle_hook_entries import bundle_script_runner
    from apm_cli.install.local_bundle_hook_trust import local_bundle_paths
    from apm_cli.models.apm_package import clear_apm_yml_cache

    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    _write(home / ".apm/apm.yml", "name: user\nversion: 1.0.0\ntargets: [claude, copilot]\n")
    world.apm("config", "set", "policy-source", str(_write(tmp_path / "org-policy.yml", _POLICY)))
    root = tmp_path / "elsewhere/shared-root"
    root.mkdir(parents=True)
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(root)
    claude = _hooked_bundle(world, tmp_path, name="scripts", script_dir="bin")
    copilot = _hooked_bundle(world, tmp_path, name="bin", script_dir="")
    world.apm("install", "-g", "--target", "claude", str(claude))
    world.apm("install", "-g", "--target", "copilot", str(copilot))
    shared = root / "hooks/scripts/bin/start.sh"
    assert shared.is_file(), sorted(root.rglob("*"))
    (root / "hooks/bin-hooks.json").write_text('{"hooks": ["damaged"]}', encoding="utf-8")
    for key in _RELOCATIONS:
        monkeypatch.delenv(key, raising=False)
    for key, value in world.env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.chdir(world.env["HOME"])
    clear_apm_yml_cache()
    apm_dir = get_apm_dir(InstallScope.USER)
    scope = _resolve_scope(InstallScope.USER, apm_dir / "apm.yml", None)
    assert not isinstance(scope, str), scope
    rows = local_bundle_paths(scope.lock_dir)
    (row,) = [value for value in rows if value.endswith("scripts/bin/start.sh")]

    runs = bundle_script_runner(scope.root, scope.targets, rows)

    assert runs("bin", row) is True
    assert shared.is_file()


def _relocated_claude_root(tmp_path: Path, apm_binary_path: Path, *, junction: bool):
    """CLAUDE_CONFIG_DIR is a regular folder outside HOME, or a link to one standing in for a
    junction; one bundle installs into it. Returns the root and the folder it reaches."""
    layout = "symroot" if junction else "plain"
    world, bundle, home, root, _links = _world(tmp_path, apm_binary_path, "claude", layout)
    world.apm("install", "-g", "--target", "claude", str(bundle))
    return world, home, root, Path(os.path.realpath(root))


def _as_junction(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """*root*, a link the OS follows (``resolve`` and ``realpath`` reach its folder, as they
    do through a junction on Windows), reports a junction's ``lstat``: a directory with a
    name-surrogate reparse tag, the shape ``Path.is_symlink()`` misses. The Windows cell
    makes a real one."""
    real_lstat = Path.lstat

    def _lstat(self: Path, *args, **kwargs):
        if self == root:
            return SimpleNamespace(
                st_mode=stat.S_IFDIR, st_file_attributes=0x400, st_reparse_tag=0xA0000003
            )
        return real_lstat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", _lstat)


def test_a_junction_root_into_a_package_is_refused_like_a_link(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#7680: CLAUDE_CONFIG_DIR is a junction whose folder became a package. Uninstall
    refuses as it does for a symlink and changes no byte."""
    world, home, root, real = _relocated_claude_root(tmp_path, apm_binary_path, junction=True)
    _write(real / "apm.yml", "name: pkg\nversion: 1.0.0\n")
    placed = [p for p in real.rglob("*") if p.is_file() and _NAME in p.as_posix()]
    before = _snapshot(home, real)
    _as_junction(monkeypatch, root)

    result = _uninstall_here(world, monkeypatch, _NAME)

    assert result.exit_code == 1, result.output
    assert _snapshot(home, real) == before
    assert placed and all(path.exists() for path in placed), placed
    found = _ROOT_PLACED.search(" ".join(result.output.split()))
    assert found, result.output
    assert (Path(found.group(1)), found.group(8)) == (real / "apm.yml", "CLAUDE_CONFIG_DIR")


@pytest.mark.parametrize("junction", [False, True], ids=["plain-root", "junction-root"])
def test_a_junction_root_outside_any_package_uninstalls_as_a_plain_root(
    tmp_path: Path, apm_binary_path: Path, monkeypatch: pytest.MonkeyPatch, junction: bool
) -> None:
    """#7680 red-team: a junction the user made to a regular folder is not refused; the
    bundle's files go and the user's stay, as for a plain root."""
    world, home, root, real = _relocated_claude_root(tmp_path, apm_binary_path, junction=junction)
    mine = (real / "user-own.txt").read_bytes()
    if junction:
        _as_junction(monkeypatch, root)

    result = _uninstall_here(world, monkeypatch, _NAME)

    assert result.exit_code == 0, result.output
    assert not [p for p in real.rglob("*") if _NAME in p.relative_to(real).as_posix()]
    assert not any(_NAME in p.read_text(errors="replace") for p in real.rglob("*.json"))
    lock = home / ".apm/apm.lock.yaml"
    assert not lock.exists() or _NAME not in lock.read_text(encoding="utf-8")
    assert (real / "user-own.txt").read_bytes() == mine
