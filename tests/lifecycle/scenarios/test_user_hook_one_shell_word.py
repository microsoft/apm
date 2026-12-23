"""A user-scope hook command is one shell word under a home or tool folder with a space (#7711).

PROMISE: P-OWN-user-root-scoped-instruction-eligibility -- the per-target hook-path
spelling capability writes each user-scope hook command that a POSIX shell runs as
one word, so the hook runs its script when HOME, CLAUDE_CONFIG_DIR, CODEX_HOME or
COPILOT_HOME holds a space; a path with nothing to escape keeps its 1.0.1 bytes
(source: src/apm_cli/integration/targets.py, UserHookHomeReference.anchor; #7711).
PROMISE: P-INV-I2 -- an install over the 1.0.0 or 1.0.1 spelling replaces each entry in
place (one entry per hook), a repeat install changes no bytes, and uninstall leaves
no entry and no script.

CELL: OP=install,uninstall SCOPE=user SRC=local PRIM=hook,skill TGT=every user-hook
target x ROOT={spaced HOME, moved spaced root, moved plain root outside HOME, plain HOME}
DEPLOYED={none, 1.0.1 spelling}.

The 1.0.0 and 1.0.1 bytes: both releases render ``$HOME/<relative>`` or the bare
absolute path (src/apm_cli/integration/targets.py:156-171 at 0bed940a and 9e2e36cb),
so a spaced path splits into two words and the shell exits 127. ``sh -c`` stands in
for each tool's shell: every tool documents a POSIX shell run of the ``command``
(Copilot ``bash``) field; the evidence URLs sit on each target's capability.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from tests.lifecycle import driver
from tests.lifecycle.world import World, spaced_home, use_policy

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="POSIX shell spelling; Windows bytes are pinned"),
    pytest.mark.promise("P-OWN-user-root-scoped-instruction-eligibility", "P-INV-I2"),
]

_LEAF = "spaced"
_SCRIPT = "start.sh"
_MARK_ENV = "APM_T7711_MARK"
_SHELL_FIELDS = ("command", "bash")
_HOOK_TARGETS = sorted(
    name for name, profile in KNOWN_TARGETS.items() if profile.supports_at_user_scope("hooks")
)
_MOVED_TARGETS = sorted(name for name in _HOOK_TARGETS if name in USER_ROOT_VARIABLES)


def _package(world: World) -> Path:
    """A local package with a skill and two hooks (SessionStart, PreToolUse) that run
    ``./scripts/start.sh``; the script appends one line to the marker file."""
    src = world.root / "authored-7711" / _LEAF
    (src / ".apm" / "hooks").mkdir(parents=True)
    (src / ".apm" / "skills" / "s").mkdir(parents=True)
    (src / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nHi.\n", encoding="ascii"
    )
    run = [{"hooks": [{"type": "command", "command": f"./scripts/{_SCRIPT}"}]}]
    hooks = {"hooks": {"SessionStart": run, "PreToolUse": run}}
    (src / ".apm" / "hooks" / "start.json").write_text(json.dumps(hooks), encoding="ascii")
    (src / "scripts").mkdir()
    script = src / "scripts" / _SCRIPT
    script.write_text(f'#!/bin/sh\nprintf "ran\\n" >> "${_MARK_ENV}"\n', encoding="ascii")
    script.chmod(0o755)
    (src / "apm.yml").write_text(f"name: {_LEAF}\nversion: 1.0.0\n", encoding="ascii")
    return src


def _said(result) -> str:
    return f"rc={result.returncode}\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def _run(world: World, *argv: str):
    result = driver.run(world, argv, scope="user")
    assert result.returncode == 0, _said(result)
    return result


def _hook_files(world: World, root: Path) -> list[Path]:
    """Every JSON hook file APM manages under *root*, live entries and sidecar."""
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix in (".json", ".hook")
        and world.apm_home not in path.parents
    )


def _entries(world: World, root: Path) -> list[tuple[str, str, str]]:
    """(file, key path, command) of every live shell command naming the script."""
    found: list[tuple[str, str, str]] = []

    def walk(node, keys: tuple[str, ...], file: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in _SHELL_FIELDS and isinstance(value, str) and _SCRIPT in value:
                    found.append((file, "/".join(keys), value))
                else:
                    walk(value, (*keys, key), file)
        elif isinstance(node, list):
            for value in node:
                walk(value, keys, file)

    for path in _hook_files(world, root):
        if path.name == "apm-hooks.json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        walk(data, (), path.name)
    return found


def _runs(world: World, command: str, tmp: Path) -> tuple[int, str]:
    """Run *command* as the tool would (a POSIX shell, the user's HOME); return its rc
    and what the script appended to the marker file."""
    mark = tmp / "ran.txt"
    mark.unlink(missing_ok=True)
    env = {**world.env, _MARK_ENV: str(mark)}
    done = subprocess.run(
        ["sh", "-c", command], env=env, cwd=world.root, capture_output=True, check=False
    )
    return done.returncode, mark.read_text(encoding="ascii") if mark.exists() else ""


def _deploy(world: World, target: str) -> tuple[Path, Path]:
    use_policy(world, "allow")
    world.apm_home.mkdir(parents=True, exist_ok=True)
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii"
    )
    package = _package(world)
    _run(world, "install", str(package))
    return package, _root(world, target)


def _root(world: World, target: str) -> Path:
    variable = USER_ROOT_VARIABLES.get(target)
    if variable is not None and variable.env_var in world.env:
        return Path(world.env[variable.env_var])
    profile = KNOWN_TARGETS[target]
    return world.home / (profile.user_root_dir or profile.root_dir)


def _moved(world: World, target: str, folder: str) -> World:
    root = world.root / folder / target
    root.mkdir(parents=True)
    env = {**world.env, USER_ROOT_VARIABLES[target].env_var: str(root)}
    return replace(world, env=env)


def _assert_every_hook_runs(world: World, root: Path, tmp: Path) -> list[tuple[str, str, str]]:
    entries = _entries(world, root)
    assert entries, f"no hook command naming {_SCRIPT} under {root}"
    for file, keys, command in entries:
        rc, ran = _runs(world, command, tmp)
        assert (rc, ran) == (0, "ran\n"), f"{file} {keys}: {command!r} -> rc={rc}"
    return entries


def _layout(world: World, target: str, layout: str) -> World:
    if layout == "spaced-home":
        return spaced_home(world)
    return _moved(world, target, "Tool Home")


_SPACED = [(target, "spaced-home") for target in _HOOK_TARGETS] + [
    (target, "moved-spaced") for target in _MOVED_TARGETS
]


@pytest.mark.parametrize(("target", "layout"), _SPACED)
def test_a_user_hook_under_a_spaced_folder_runs_its_script(
    lifecycle_world: World, tmp_path: Path, target: str, layout: str
) -> None:
    world = _layout(lifecycle_world, target, layout)
    assert " " in str(_root(world, target))

    _, root = _deploy(world, target)

    entries = _assert_every_hook_runs(world, root, tmp_path)
    if target == "copilot":
        events = {keys.rsplit("/", 1)[-1] for _, keys, _ in entries}
        assert {"preToolUse", "sessionStart"} <= events, entries
    skills = [
        path
        for base in (world.home, root)
        for path in base.rglob("SKILL.md")
        if world.apm_home not in path.parents
    ]
    assert skills, "the package's skill is deployed beside its hooks"
    converged = {path: path.read_bytes() for path in _hook_files(world, root)}
    _run(world, "install")
    assert {path: path.read_bytes() for path in _hook_files(world, root)} == converged


@pytest.mark.parametrize(
    ("target", "layout"),
    [(target, "plain-home") for target in _HOOK_TARGETS]
    + [(target, "moved-plain") for target in _MOVED_TARGETS],
)
def test_a_user_hook_under_a_plain_folder_keeps_its_bytes(
    lifecycle_world: World, tmp_path: Path, target: str, layout: str
) -> None:
    world = lifecycle_world
    if layout == "moved-plain":
        world = _moved(world, target, "toolhome")
    _, root = _deploy(world, target)

    for _, _, command in _assert_every_hook_runs(world, root, tmp_path):
        assert not set(command) & {'"', "'", "\\"}, command


# The 1.0.0 and 1.0.1 render rule, verbatim from targets.py:156-171 at 0bed940a and
# 9e2e36cb: the first install runs it, so files, sidecar and lock hold those bytes.
_EARLIER_RELEASE = """
from pathlib import Path as _Path
import apm_cli.integration.targets as _targets
def _anchor(self, path, selector, *, quote):
    reference = self.reference_for(selector or "command", quote=quote)
    if reference is None:
        return str(path)
    try:
        relative = path.relative_to(_Path.home().resolve())
    except ValueError:
        return str(path)
    return f"{reference}/{relative.as_posix()}"
_targets.UserHookHomeReference.anchor = _anchor
"""


@pytest.mark.parametrize(("target", "layout"), _SPACED)
def test_an_install_over_the_1_0_1_spelling_leaves_one_entry_per_hook(
    lifecycle_world: World, tmp_path: Path, target: str, layout: str
) -> None:
    world = _layout(lifecycle_world, target, layout)
    use_policy(world, "allow")
    world.apm_home.mkdir(parents=True, exist_ok=True)
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii"
    )
    package = _package(world)
    earlier = driver.run(world, ("install", str(package)), scope="user", preload=_EARLIER_RELEASE)
    assert earlier.returncode == 0, _said(earlier)
    root = _root(world, target)
    before = _entries(world, root)
    assert before, f"the earlier release wrote no hook under {root}"
    assert all(_runs(world, command, tmp_path)[0] == 127 for *_, command in before), before

    _run(world, "install")

    after = _entries(world, root)
    assert [(file, keys) for file, keys, _ in after] == [(f, k) for f, k, _ in before], after
    _assert_every_hook_runs(world, root, tmp_path)

    _run(world, "uninstall", str(package))
    assert _entries(world, root) == []
    assert not [p for p in root.rglob(_SCRIPT) if world.apm_home not in p.parents]
