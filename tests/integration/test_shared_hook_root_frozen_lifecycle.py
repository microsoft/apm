"""Hook records on a folder Claude Code and Copilot CLI share (#7493).

PROMISE: P-INV-I2 / I5 / I7 -- with ``CLAUDE_CONFIG_DIR`` and ``COPILOT_HOME`` on one
folder, each hook record there belongs to the harness that wrote it: ``apm install -g
--frozen`` on an untouched folder writes nothing and refuses nothing, a normal install
keeps the Copilot hooks, and a real edit is still reported with a tip that converges.
(source: #7493 record; docs/src/content/docs/reference/cli/install.md, --frozen)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.integration._install_audit_replay_kit import ReplayWorld, tree_digest, write

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-INV-I2", "P-INV-I5", "P-INV-I7", "P-LAW-outcome.status_matches_state"),
    pytest.mark.skipif(os.name == "nt", reason="the bundle ships a POSIX hook script"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_NAME = "nb-hookonly"


def _bundle(world: ReplayWorld, tmp_path: Path, event: str = "SessionStart") -> Path:
    """A packed claude-plugin bundle whose one hook runs scripts/start.sh."""
    source = world.sources / _NAME
    hook = {"type": "command", "command": "${CLAUDE_PLUGIN_ROOT}/scripts/start.sh"}
    write(source / ".apm/hooks/start.json", json.dumps({"hooks": {event: [{"hooks": [hook]}]}}))
    write(source / "scripts/start.sh", "#!/bin/sh\necho hi\n").chmod(0o755)
    write(
        source / "apm.yml",
        f"name: {_NAME}\nversion: 1.0.0\nlicense: MIT\ndescription: d\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
    )
    world.apm("install", "--no-policy", cwd=source)
    dist = tmp_path / "dist"
    world.apm("pack", "--format", "claude-plugin", "-o", str(dist), cwd=source)
    (bundle,) = sorted(dist.iterdir())
    return bundle


def _shared_world(tmp_path: Path, apm_binary_path: Path, targets: str, user_settings: bool):
    """HOME with one folder for both harnesses, policy on, and the user's own settings."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = Path(world.env["HOME"])
    write(home / ".apm/apm.yml", f"name: user\nversion: 1.0.0\ntargets: [{targets}]\n")
    world.apm("config", "set", "policy-source", str(write(tmp_path / "org-policy.yml", _POLICY)))
    shared = home / "agent-shared"
    shared.mkdir()
    if user_settings:
        write(shared / "settings.json", '{"model": "mine"}\n')
    world.env["CLAUDE_CONFIG_DIR"] = world.env["COPILOT_HOME"] = str(shared)
    return world, home, shared


def _frozen_twice_writes_nothing(world: ReplayWorld, home: Path) -> None:
    before = tree_digest(home)
    for _ in range(2):
        frozen = world.apm("install", "-g", "--frozen", expect=None)
        said = frozen.stdout + frozen.stderr
        assert frozen.returncode == 0, said
        assert "Disabled APM's hooks" not in said and "edited or removed" not in said, said
        assert said.isascii(), said
        after = tree_digest(home)
        assert after == before, sorted(
            k for k in set(after) | set(before) if after.get(k) != before.get(k)
        )


@pytest.mark.parametrize(
    ("user_settings", "target_flag", "event"),
    [
        (False, None, "SessionStart"),
        (True, None, "SessionStart"),
        (False, "copilot", "SessionStart"),
        (False, None, "PreToolUse"),
    ],
    ids=["no-settings", "user-settings", "target-flag", "pre-tool-use"],
)
def test_copilot_only_targets_on_a_shared_folder_frozen_writes_nothing(
    tmp_path: Path,
    apm_binary_path: Path,
    user_settings: bool,
    target_flag: str | None,
    event: str,
) -> None:
    """World T: targets [copilot] on the shared folder. `install -g --frozen` keeps the
    Copilot hook record and every receipt (main: deletes apm-hooks.json and two receipts,
    "Disabled APM's hooks ... its harness is no longer in targets"); a normal install
    converges with the Copilot hooks still enabled."""
    world, home, shared = _shared_world(tmp_path, apm_binary_path, "copilot", user_settings)
    flag = ["--target", target_flag] if target_flag else []
    installed = world.apm("install", "-g", *flag, str(_bundle(world, tmp_path, event)))
    assert "enforcement=block" in installed.stdout + installed.stderr
    hook_file = shared / f"hooks/{_NAME}-hooks.json"
    assert hook_file.is_file() and (shared / "apm-hooks.json").is_file()

    _frozen_twice_writes_nothing(world, home)

    again = world.apm("install", "-g")
    said = again.stdout + again.stderr
    assert "Disabled APM's hooks" not in said, said
    assert hook_file.is_file(), "the Copilot hooks were disabled"
    assert _NAME in (shared / "apm-hooks.json").read_text(encoding="utf-8")
    _frozen_twice_writes_nothing(world, home)


_DROPPED = [("copilot", "settings.json"), ("claude", "hooks/hooked-pkg-guard.json")]


def _narrowed(tmp_path: Path, apm_binary_path: Path, kept: str):
    """Both harnesses on the shared folder with a hooked dependency, then one dropped."""
    world, home, shared = _shared_world(tmp_path, apm_binary_path, "claude, copilot", False)
    _hooked_dependency(tmp_path, home, "claude, copilot")
    world.apm("install", "-g")
    _hooked_dependency(tmp_path, home, kept)
    return world, home, shared, world.apm("install", "-g")


@pytest.mark.parametrize(
    ("kept", "dropped_file"), _DROPPED, ids=["claude-dropped", "copilot-dropped"]
)
def test_a_harness_really_dropped_from_the_shared_folders_targets_still_loses_its_hooks(
    tmp_path: Path, apm_binary_path: Path, kept: str, dropped_file: str
) -> None:
    """Negative control for world T: when a harness really leaves the targets, the next
    install takes its hooks off the shared folder and leaves the kept harness's hooks,
    as on main."""
    _world, home, shared, narrowed = _narrowed(tmp_path, apm_binary_path, kept)
    said = narrowed.stdout + narrowed.stderr
    assert narrowed.returncode == 0 and said.isascii(), said
    gone = shared / dropped_file
    assert not gone.exists() or "echo guard" not in gone.read_text(encoding="utf-8"), said
    kept_file = "settings.json" if kept == "claude" else "hooks/hooked-pkg-guard.json"
    assert "echo guard" in (shared / kept_file).read_text(encoding="utf-8"), said
    if kept == "copilot":
        shown = f"~/{gone.relative_to(home).as_posix()}"
        assert f"Disabled APM's hooks in {shown}: its harness is no longer in targets" in said


@pytest.mark.parametrize(
    "kept",
    [
        pytest.param(
            "copilot",
            id="claude-dropped",
            marks=pytest.mark.xfail(
                strict=True,
                reason="#7537: on the shared folder the first frozen after dropping claude "
                "rewrites a deployment receipt (as on main)",
            ),
        ),
        pytest.param("claude", id="copilot-dropped"),
    ],
)
def test_frozen_right_after_narrowing_the_shared_folder_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, kept: str
) -> None:
    """I2 after the narrowing install: `install -g --frozen` run directly writes 0 bytes."""
    world, home, _shared, narrowed = _narrowed(tmp_path, apm_binary_path, kept)
    assert narrowed.returncode == 0, narrowed.stdout + narrowed.stderr
    _frozen_twice_writes_nothing(world, home)


def _bundle_hook_problems(said: str) -> list[str]:
    """The lines audit lists under its local-bundle-hooks details."""
    _head, _found, rest = said.partition("local-bundle-hooks details:\n")
    lines = []
    for line in rest.splitlines():
        if not line.startswith("    - "):
            break
        lines.append(line.removeprefix("    - "))
    return lines


class _Issue7524(AssertionError):
    """The one known failure of the #7524 cell: audit --ci exits 1 where frozen passes."""


@pytest.mark.xfail(
    strict=True,
    raises=_Issue7524,
    reason="#7524: on a folder Claude and Copilot share, audit --ci re-checks the Copilot "
    "bundle's hooks as Claude's and fails local-bundle-hooks while frozen passes (as on main)",
)
def test_audit_ci_agrees_with_frozen_on_a_copilot_only_shared_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I3 for world T: `apm audit --ci` in the user workspace passes where frozen does.

    Until #7524, audit lists exactly main's two local-bundle-hooks problems; any other
    line set fails this cell outright instead of hiding behind the known failure."""
    world, home, _shared = _shared_world(tmp_path, apm_binary_path, "copilot", False)
    world.apm("install", "-g", "--target", "copilot", str(_bundle(world, tmp_path)))
    _frozen_twice_writes_nothing(world, home)

    audit = world.apm("audit", "--ci", cwd=home / ".apm", expect=None)
    said = audit.stdout + audit.stderr
    if audit.returncode != 0:
        assert _bundle_hook_problems(said) == [
            f"{_NAME}: a deployed hook entry was changed outside APM",
            "scripts: agent-shared/settings.json has no ownership record for the bundle's "
            "deployed hooks",
        ], said
        raise _Issue7524(said)


def test_a_copilot_bundle_beside_the_users_claude_settings_is_not_a_claude_edit(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """World L (Cloud D's pinned argv): targets [claude, copilot], the user's own
    settings.json in the shared folder, a Claude plugin bundle installed with
    `--target copilot`. Frozen exits 0 twice with nothing written (main: rc 1 "an
    APM-managed hook entry was edited or removed", and its tip does not converge)."""
    world, home, _shared = _shared_world(tmp_path, apm_binary_path, "claude, copilot", True)
    installed = world.apm("install", "-g", "--target", "copilot", str(_bundle(world, tmp_path)))
    assert "enforcement=block" in installed.stdout + installed.stderr

    _frozen_twice_writes_nothing(world, home)


def _hooked_dependency(tmp_path: Path, home: Path, targets: str) -> None:
    """A local-path dependency with one Claude-mergeable PreToolUse hook in ~/.apm/apm.yml."""
    pkg = tmp_path / "hooked-pkg"
    write(pkg / "apm.yml", "name: hooked-pkg\nversion: 1.0.0\n")
    hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo guard"}]}
    write(pkg / ".apm/hooks/guard.json", json.dumps({"hooks": {"PreToolUse": [hook]}}))
    write(
        home / ".apm/apm.yml",
        f"name: user\nversion: 1.0.0\ntargets: [{targets}]\ndependencies:\n  apm:\n    - {pkg}\n",
    )


def test_an_edited_claude_entry_on_a_shared_folder_still_refuses_and_its_tip_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control (Claude): world L plus a dependency whose hook merges into the
    shared settings.json. Editing that entry is still refused by frozen, naming it; the
    printed tip, run verbatim (remove the edited entry, then `apm install -g`), restores
    it and frozen is clean again; the Copilot bundle's hooks stay throughout."""
    world, home, shared = _shared_world(tmp_path, apm_binary_path, "claude, copilot", True)
    _hooked_dependency(tmp_path, home, "claude, copilot")
    world.apm("install", "-g")
    world.apm("install", "-g", "--target", "copilot", str(_bundle(world, tmp_path)))
    copilot_hooks = (shared / f"hooks/{_NAME}-hooks.json").read_bytes()
    settings = shared / "settings.json"
    settings.write_text(settings.read_text(encoding="utf-8").replace("echo guard", "echo edited"))

    refused = world.apm("install", "-g", "--frozen", expect=1)

    said = refused.stdout + refused.stderr
    assert "an APM-managed hook entry was edited or removed" in said, said
    assert "Remove or restore the entry _local/hooked-pkg in that file yourself" in said, said
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"] = [
        e for e in data["hooks"]["PreToolUse"] if "echo edited" not in json.dumps(e)
    ]
    settings.write_text(json.dumps(data), encoding="utf-8")
    assert "'apm install -g'" in said, said
    world.apm("install", "-g")
    assert "echo guard" in settings.read_text(encoding="utf-8")
    _frozen_twice_writes_nothing(world, home)
    assert (shared / f"hooks/{_NAME}-hooks.json").read_bytes() == copilot_hooks


def test_an_edited_copilot_hook_file_on_a_shared_folder_still_refuses(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control (Copilot): world T with its hook file edited. Frozen still refuses,
    naming the file; the printed tip, run verbatim (move the edited file aside, then
    `apm install -g`), restores the locked content and frozen is clean again."""
    world, _home, shared = _shared_world(tmp_path, apm_binary_path, "copilot", False)
    world.apm("install", "-g", str(_bundle(world, tmp_path)))
    hook_file = shared / f"hooks/{_NAME}-hooks.json"
    locked = hook_file.read_bytes()
    hook_file.write_bytes(locked.replace(b"start.sh", b"start.sh # edited"))

    refused = world.apm("install", "-g", "--frozen", expect=1)

    said = refused.stdout + refused.stderr
    assert f"agent-shared/hooks/{_NAME}-hooks.json: expected sha256:" in said, said
    assert "Move the edited files aside, then run 'apm install -g'" in said, said
    assert hook_file.read_bytes() != locked  # the refusal changed nothing


@pytest.mark.xfail(
    strict=True,
    reason="#7522: `apm install -g` does not restore an edited local-bundle hook file, so "
    "frozen's printed tip does not converge (as on main)",
)
def test_the_copilot_hook_file_tip_converges(tmp_path: Path, apm_binary_path: Path) -> None:
    """The tip of the Copilot negative control above, run verbatim: move the edited file
    aside, then `apm install -g`, restores the locked content and frozen is clean."""
    world, home, shared = _shared_world(tmp_path, apm_binary_path, "copilot", False)
    world.apm("install", "-g", str(_bundle(world, tmp_path)))
    hook_file = shared / f"hooks/{_NAME}-hooks.json"
    locked = hook_file.read_bytes()
    hook_file.write_bytes(locked.replace(b"start.sh", b"start.sh # edited"))
    world.apm("install", "-g", "--frozen", expect=1)
    hook_file.rename(tmp_path / "edited-aside.json")
    world.apm("install", "-g")
    assert hook_file.is_file() and hook_file.read_bytes() == locked
    _frozen_twice_writes_nothing(world, home)


@pytest.mark.parametrize(
    ("targets", "shared_root", "user_settings", "target_flag", "event"),
    [
        ("copilot", False, False, None, "SessionStart"),
        ("claude, copilot", True, False, "copilot", "SessionStart"),
        ("claude, copilot", True, True, None, "SessionStart"),
        ("claude, copilot", True, True, None, "PreToolUse"),
    ],
    ids=["separate-folders", "no-user-settings", "no-target-flag", "both-targets"],
)
def test_single_factor_controls_stay_clean_under_frozen(
    tmp_path: Path,
    apm_binary_path: Path,
    targets: str,
    shared_root: bool,
    user_settings: bool,
    target_flag: str | None,
    event: str,
) -> None:
    """Cloud D's single-factor controls (each removes one factor of #7493's worlds): the
    install converges and frozen, run twice, writes nothing and refuses nothing, as on
    main."""
    world, home, shared = _shared_world(tmp_path, apm_binary_path, targets, user_settings)
    if not shared_root:
        world.env["CLAUDE_CONFIG_DIR"] = str(home / ".claude-own")
    flag = ["--target", target_flag] if target_flag else []
    world.apm("install", "-g", *flag, str(_bundle(world, tmp_path, event)))
    assert any(
        p.name.endswith("-hooks.json") or p.name == "settings.json" for p in shared.rglob("*")
    )

    _frozen_twice_writes_nothing(world, home)
