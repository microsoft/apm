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
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.integration.user_root_paths import USER_ROOT_VARIABLES
from tests.lifecycle import driver
from tests.lifecycle.world import World, spaced_home, use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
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


def _package(
    world: World,
    events: tuple[str, ...] = ("SessionStart", "PreToolUse"),
    command: str = f"./scripts/{_SCRIPT}",
) -> Path:
    """A local package with a skill and one hook per *events* entry that runs
    *command*; the script appends one line to the marker file."""
    src = world.root / "authored-7711" / _LEAF
    (src / ".apm" / "hooks").mkdir(parents=True)
    (src / ".apm" / "skills" / "s").mkdir(parents=True)
    (src / ".apm" / "skills" / "s" / "SKILL.md").write_text(
        "---\nname: s\ndescription: marker\n---\nHi.\n", encoding="ascii"
    )
    run = [{"hooks": [{"type": "command", "command": command}]}]
    hooks = {"hooks": dict.fromkeys(events, run)}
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


def _deploy(world: World, target: str, *events: str) -> tuple[Path, Path]:
    use_policy(world, "allow")
    world.apm_home.mkdir(parents=True, exist_ok=True)
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii"
    )
    package = _package(world, events) if events else _package(world)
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


# The author's own spelling of the script path: wrapped in double quotes, or run as an
# argument of ``sh``. Each stays one word under a spaced folder.
_AUTHORED = {"author-quoted": f'"./scripts/{_SCRIPT}"', "sh-argument": f"sh ./scripts/{_SCRIPT}"}


@pytest.mark.parametrize("form", sorted(_AUTHORED))
@pytest.mark.parametrize(("target", "layout"), _SPACED)
def test_an_authored_spelling_under_a_spaced_folder_runs_its_script(
    lifecycle_world: World, tmp_path: Path, target: str, layout: str, form: str
) -> None:
    world = _layout(lifecycle_world, target, layout)
    use_policy(world, "allow")
    world.apm_home.mkdir(parents=True, exist_ok=True)
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii"
    )
    _run(world, "install", str(_package(world, command=_AUTHORED[form])))

    _assert_every_hook_runs(world, _root(world, target), tmp_path)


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


def _earlier_install(world: World, target: str, *events: str) -> tuple[Path, Path]:
    """Install with the 1.0.1 render, so files, sidecar and lock hold the 1.0.1 bytes."""
    use_policy(world, "allow")
    world.apm_home.mkdir(parents=True, exist_ok=True)
    (world.apm_home / "apm.yml").write_text(
        f"name: user\nversion: 1.0.0\ntargets: [{target}]\n", encoding="ascii"
    )
    package = _package(world, events) if events else _package(world)
    earlier = driver.run(world, ("install", str(package)), scope="user", preload=_EARLIER_RELEASE)
    assert earlier.returncode == 0, _said(earlier)
    return package, _root(world, target)


def _bytes(world: World, root: Path) -> dict[Path, bytes]:
    files = [*_hook_files(world, root), world.apm_home / "apm.lock.yaml"]
    return {path: path.read_bytes() for path in files}


@pytest.mark.parametrize(
    ("target", "layout"),
    [(target, "plain-home") for target in _HOOK_TARGETS]
    + [(target, "moved-plain") for target in _MOVED_TARGETS],
)
def test_a_plain_folder_install_is_byte_equal_to_the_1_0_1_render(
    lifecycle_world: World, target: str, layout: str
) -> None:
    """N4: with nothing to escape, the fix writes exactly what 1.0.1 wrote."""
    world = lifecycle_world
    if layout == "moved-plain":
        world = _moved(world, target, "toolhome")
    package, root = _earlier_install(world, target)
    earlier = _bytes(world, root)
    assert _entries(world, root), f"the earlier release wrote no hook under {root}"

    _run(world, "install")
    assert _bytes(world, root) == earlier

    _run(world, "uninstall", str(package))
    assert _entries(world, root) == []
    _run(world, "install", str(package))
    assert _bytes(world, root) == earlier
    assert [p for p in root.rglob(_SCRIPT) if world.apm_home not in p.parents]


def _edit_entry(world: World, root: Path, edit: str = " --verbose", before: str = "") -> str:
    """Wrap the deployed command naming the script in *before* and *edit*; return it."""

    def walk(node) -> str | None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in _SHELL_FIELDS and _SCRIPT in str(value):
                    node[key] = f"{before}{value}{edit}"
                    return node[key]
                if found := walk(value):
                    return found
        elif isinstance(node, list):
            for value in node:
                if found := walk(value):
                    return found
        return None

    for path in _hook_files(world, root):
        if path.name == "apm-hooks.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if edited := walk(data):
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            return edited
    raise AssertionError(f"no command naming {_SCRIPT} under {root}")


# Targets whose hooks merge into one shared config: an edited entry is kept beside the
# deployed one (R137). A per-file target keeps an edited file whole instead.
_MERGED_TARGETS = [t for t in _HOOK_TARGETS if KNOWN_TARGETS[t].hooks_config_display]


@pytest.mark.parametrize("target", _MERGED_TARGETS)
def test_an_edited_1_0_1_entry_is_kept_and_named_once(
    lifecycle_world: World, tmp_path: Path, target: str
) -> None:
    """N2: the user's edit of a 1.0.1 entry stays as written, named once (R137)."""
    world = spaced_home(lifecycle_world)
    _, root = _earlier_install(world, target, "SessionStart")
    edited = _edit_entry(world, root)

    result = _run(world, "install")

    said = result.stdout + result.stderr
    assert said.count("edited hook entry") == 1, said
    commands = [command for *_, command in _entries(world, root)]
    assert commands.count(edited) == 1, commands
    deployed = [command for command in commands if command != edited]
    assert len(deployed) == 1, commands
    assert _runs(world, deployed[0], tmp_path) == (0, "ran\n"), deployed

    settled = _bytes(world, root)
    again = _run(world, "install")
    assert (again.stdout + again.stderr).count("edited hook entry") == 1, _said(again)
    assert _bytes(world, root) == settled


@pytest.mark.parametrize("target", _HOOK_TARGETS)
def test_a_denied_hook_under_a_spaced_home_is_retired(lifecycle_world: World, target: str) -> None:
    """N1: deny retires the escaped entry and its script as uninstall does, with rc 0."""
    world = spaced_home(lifecycle_world)
    package, root = _deploy(world, target)
    assert _entries(world, root)

    _run(world, "deny", str(package))
    result = _run(world, "install", str(package))

    assert "may run" not in result.stdout + result.stderr, _said(result)
    assert _entries(world, root) == []
    assert not [p for p in root.rglob(_SCRIPT) if world.apm_home not in p.parents]


@pytest.mark.parametrize(
    "edit",
    [" --verbose", " # user's hook", " 'unbalanced"],
    ids=["flag", "comment-with-apostrophe", "unbalanced-quote"],
)
@pytest.mark.parametrize("target", _MERGED_TARGETS)
def test_an_edited_entry_keeps_its_script_when_the_package_drops_its_hook(
    lifecycle_world: World, tmp_path: Path, target: str, edit: str
) -> None:
    """The user's edited entry outlives its hook in the package; so does its script (R134).
    Under a spaced home the entry reads ``"$HOME"/...`` or an escaped absolute path; a
    shell comment the user adds may hold a lone quote, and an entry no reading parses
    keeps every script (fail safe)."""
    world = spaced_home(lifecycle_world)
    package, root = _deploy(world, target, "SessionStart")
    edited = _edit_entry(world, root, edit)
    shutil.rmtree(package / ".apm" / "hooks")

    result = _run(world, "install", str(package))

    assert [command for *_, command in _entries(world, root)] == [edited]
    assert [p for p in root.rglob(_SCRIPT) if world.apm_home not in p.parents]
    assert (result.stdout + result.stderr).count("Kept a hook entry") == 1, _said(result)
    if "unbalanced" not in edit:  # the shell cannot read that one; its script still stays
        assert _runs(world, edited, tmp_path) == (0, "ran\n"), edited


@pytest.mark.parametrize(
    "before",
    ["true&&", "false||", "true;", "true|"],
    ids=["and", "or", "semicolon", "pipe"],
)
def test_an_edited_compound_entry_keeps_its_script_when_the_package_drops_its_hook(
    lifecycle_world: World, tmp_path: Path, before: str
) -> None:
    """An operator glued before the script path (``true&&"$HOME"/...``) is its own shell
    word: the kept entry still claims the script it runs, so the entry and its script
    stay together; cleanup never keeps one without the other."""
    world = spaced_home(lifecycle_world)
    package, root = _deploy(world, "claude", "SessionStart")
    edited = _edit_entry(world, root, "", before=before)
    shutil.rmtree(package / ".apm" / "hooks")

    result = _run(world, "install", str(package))

    assert [command for *_, command in _entries(world, root)] == [edited], _said(result)
    assert [p for p in root.rglob(_SCRIPT) if world.apm_home not in p.parents], _said(result)
    assert _runs(world, edited, tmp_path) == (0, "ran\n"), edited


def _replace_in_entry(world: World, root: Path, old: str, new: str) -> str:
    """Replace *old* with *new* in the deployed command naming the script; return it."""

    def walk(node) -> str | None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in _SHELL_FIELDS and _SCRIPT in str(value) and old in str(value):
                    node[key] = str(value).replace(old, new, 1)
                    return node[key]
                if found := walk(value):
                    return found
        elif isinstance(node, list):
            for value in node:
                if found := walk(value):
                    return found
        return None

    for path in _hook_files(world, root):
        if path.name == "apm-hooks.json":
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        if edited := walk(data):
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            return edited
    raise AssertionError(f"no command naming {_SCRIPT} containing {old!r} under {root}")


def test_an_edited_line_continuation_entry_keeps_its_script_when_the_package_drops_its_hook(
    lifecycle_world: World, tmp_path: Path
) -> None:
    """An unquoted backslash-newline inside the kept script path joins the two halves
    as a POSIX shell does (#7926): cleanup keeps the byte-identical script and the
    retained hook still executes."""
    world = spaced_home(lifecycle_world)
    package, root = _deploy(world, "claude", "SessionStart")
    scripts_before = [p for p in root.rglob(_SCRIPT) if world.apm_home not in p.parents]
    assert len(scripts_before) == 1
    script_path = scripts_before[0]
    script_bytes = script_path.read_bytes()
    edited = _replace_in_entry(world, root, "scripts/", "scri\\\npts/")
    shutil.rmtree(package / ".apm" / "hooks")

    result = _run(world, "install", str(package))

    assert result.stdout.isascii() and result.stderr.isascii(), _said(result)
    assert [command for *_, command in _entries(world, root)] == [edited], _said(result)
    assert script_path.is_file(), _said(result)
    assert script_path.read_bytes() == script_bytes
    assert _runs(world, edited, tmp_path) == (0, "ran\n"), edited


def _moved_under_home(world: World, target: str) -> World:
    root = world.home / "Tool Home" / target
    root.mkdir(parents=True)
    env = {**world.env, USER_ROOT_VARIABLES[target].env_var: str(root)}
    return replace(world, env=env)


@pytest.mark.parametrize("home", ["plain-home", "spaced-home"])
@pytest.mark.parametrize("target", _MOVED_TARGETS)
def test_an_install_over_the_1_0_1_spelling_of_a_spaced_root_inside_home_replaces_it(
    lifecycle_world: World, tmp_path: Path, target: str, home: str
) -> None:
    """A tool root with a space inside HOME: 1.0.1 wrote ``$HOME/Tool Home/...``; one entry stays."""
    world = spaced_home(lifecycle_world) if home == "spaced-home" else lifecycle_world
    world = _moved_under_home(world, target)
    _, root = _earlier_install(world, target)
    before = _entries(world, root)
    assert before, f"the earlier release wrote no hook under {root}"

    _run(world, "install")

    after = _entries(world, root)
    assert [(file, keys) for file, keys, _ in after] == [(f, k) for f, k, _ in before], after
    _assert_every_hook_runs(world, root, tmp_path)


# Merged targets that write a user hook path against the home reference (``$HOME/``).
_HOME_MERGED_TARGETS = [
    t
    for t in _MERGED_TARGETS
    if getattr(KNOWN_TARGETS[t].user_hook_home_reference, "reference", None) is not None
]


def _records(world: World, root: Path) -> list[Path]:
    return [p for p in _hook_files(world, root) if p.name == "apm-hooks.json"]


def _audit_ci(world: World) -> tuple[int, list[str]]:
    """``apm audit --ci`` from APM_HOME: its exit code and the check names it fails."""
    result = driver.run(world, ("audit", "--ci", "--format", "json"), scope="apm-home")
    checks = json.loads(result.stdout)["checks"]
    return result.returncode, sorted(check["name"] for check in checks if not check["passed"])


@pytest.mark.parametrize("home", ["plain-home", "spaced-home"])
@pytest.mark.parametrize("target", _HOME_MERGED_TARGETS)
def test_a_deleted_hook_record_is_rebuilt_under_either_home(
    lifecycle_world: World, target: str, home: str
) -> None:
    """#7907: after apm-hooks.json is deleted, a reinstall recognises the package's own
    ``"$HOME"/...`` entry (a spaced HOME) as it does ``$HOME/...`` (a plain HOME): the
    record names the hook again, ``apm audit --ci`` reports what it reports under a
    plain HOME, and uninstall removes the entry and its script. Red on beed596d under a
    spaced HOME: the entry is not the package's, so no record names it."""
    world = spaced_home(lifecycle_world) if home == "spaced-home" else lifecycle_world
    package, root = _deploy(world, target, "SessionStart")
    entries = _entries(world, root)
    assert entries and all(('"$HOME"/' in c) == (home == "spaced-home") for *_, c in entries)
    (record,) = _records(world, root)
    recorded = record.read_bytes()
    verdict = _audit_ci(world)
    record.unlink()

    result = _run(world, "install", str(package))

    assert _entries(world, root) == entries, _said(result)
    assert [p.read_bytes() for p in _records(world, root)] == [recorded], _said(result)
    assert _audit_ci(world) == verdict == (0, [])
    _run(world, "uninstall", str(package))
    assert _entries(world, root) == []
    assert not [p for p in root.rglob(_SCRIPT) if world.apm_home not in p.parents]
