"""Install retires the merged hooks a still-declared package stops shipping (#5541).

PROMISE: P-LAW-ownership.preserve_unowned -- when a declared dependency stops
shipping a hook file, or drops a hook event it shipped before, the next
``apm install`` removes that package's earlier entries (by ``_apm_source``)
from every merged hook config it wrote, in the same install that cleans its
deployed scripts; entries of other packages and of the user stay
(source: #5541 apm-scope:v1 record).
CELL: OP=install SRC=local|git PRIM=hook(merged) SCOPE=project TGT=claude
DEPLOYED=hooks UPDATE=package-content-changed
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.install.fast_entry import DECIDE_EXIT
from apm_cli.integration.cleanup_verdict import KEPT_FILE_NEXT_STEP
from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, lock_bytes, write
from tests.integration.test_hook_command_display_owner_e2e import _FORMS as _SENTINEL_FORMS
from tests.utils.lifecycle_evidence import expect_output_violation

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-links.scope_policy",
        "P-OWN-neutral-hook-contract",
        "P-INV-I1",
        "P-INV-I2",
    ),
]

_TARGETS = sorted(_MERGE_HOOK_TARGETS)  # antigravity's scripts retire too (#5570)
_USER_ENTRY = {"matcher": "Mine", "hooks": [{"type": "command", "command": "true"}]}
_CLAUDE_FILES = (".claude/settings.json", ".claude/apm-hooks.json")


def _hook_package(
    root: Path, name: str, events: tuple[str, ...] = ("PreToolUse",), matcher: str = ""
) -> None:
    """A package whose Claude hooks run a packaged script, one entry per event."""
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    hooks = {
        event: [
            {
                "matcher": matcher or f"{name}-{event}",
                "hooks": [{"type": "command", "command": f"bash ./scripts/{name}.sh"}],
            }
        ]
        for event in events
    }
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")


def _drop_hooks(root: Path, *, keep_rule: bool = True) -> None:
    """The package's next release: no hook file, but still an APM package."""
    shutil.rmtree(root / ".apm" / "hooks")
    if keep_rule:
        write(root / ".apm" / "instructions" / "keep.instructions.md", "---\n---\nKeep.\n")


def _manifest(
    world: ReplayWorld, deps: list[str], allow: list[str], targets: tuple[str, ...] = ("claude",)
) -> None:
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": list(targets),
            "dependencies": {"apm": deps},
            "executables": {"allow": {key: {"hooks": True} for key in allow}},
        },
        world.project / "apm.yml",
    )


def _matchers(world: ReplayWorld) -> dict[str, list[str]]:
    path = world.project / ".claude" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {
        event: sorted(entry.get("matcher") for entry in entries)
        for event, entries in data.get("hooks", {}).items()
    }


def _mentions(world: ReplayWorld, name: str) -> list[str]:
    """Claude files that still deploy, run or record package *name*'s hook."""
    script = f"{name}.sh"
    hits = [
        rel
        for rel in _CLAUDE_FILES
        if (world.project / rel).exists()
        and (
            script in (text := (world.project / rel).read_text(encoding="utf-8"))
            or f'/{name}"' in text
        )
    ]
    hits += sorted(
        path.relative_to(world.project).as_posix()
        for path in (world.project / ".claude").rglob(script)
    )
    return hits


def _settled(world: ReplayWorld) -> tuple[bytes | None, ...]:
    files = (world.project / rel for rel in _CLAUDE_FILES)
    return (*(f.read_bytes() if f.exists() else None for f in files), lock_bytes(world.project))


def _assert_converged(world: ReplayWorld) -> None:
    before = _settled(world)
    world.apm("install")
    assert _settled(world) == before


def test_install_retires_hooks_a_local_package_stops_shipping(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """One install after the hook file goes leaves no entry, sidecar row or script of p."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p, k = world.project / "vendor" / "p", world.project / "vendor" / "k"
    _hook_package(p, "p")
    _hook_package(k, "k")
    write(
        world.project / ".claude" / "settings.json",
        json.dumps({"hooks": {"Stop": [_USER_ENTRY]}}),
    )
    deps = ["./vendor/p", "./vendor/k"]
    _manifest(world, deps, deps)
    world.apm("install")
    assert _matchers(world) == {"Stop": ["Mine"], "PreToolUse": ["k-PreToolUse", "p-PreToolUse"]}
    assert _mentions(world, "p")

    _drop_hooks(p)
    world.apm("install")

    assert _matchers(world) == {"Stop": ["Mine"], "PreToolUse": ["k-PreToolUse"]}
    assert _mentions(world, "p") == []
    assert "_local/k" in (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    _assert_converged(world)


def test_install_retires_hooks_a_git_release_stops_shipping(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Moving the ref to a release without hooks retires the package's entries."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, name: write(root / "README.md", "p\n"))
    repo = world.repos["p"]
    _hook_package(repo.worktree, "p")
    world.factory.tag(repo, "v1", world.factory.commit(repo, message="ship hooks"))
    _drop_hooks(repo.worktree)
    world.factory.tag(repo, "v2", world.factory.commit(repo, message="drop hooks"))
    _manifest(world, [f"{spec}#v1"], [spec])
    (world.project / ".claude").mkdir()
    world.apm("install")
    assert _matchers(world) == {"PreToolUse": ["p-PreToolUse"]}

    _manifest(world, [f"{spec}#v2"], [spec])
    world.apm("install")

    assert _matchers(world) == {}
    assert _mentions(world, "p") == []
    _assert_converged(world)


def test_install_retires_an_event_a_package_drops(tmp_path: Path, apm_binary_path: Path) -> None:
    """A package that keeps PreToolUse but drops PostToolUse loses only that entry."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", ("PreToolUse", "PostToolUse"))
    write(
        world.project / ".claude" / "settings.json",
        json.dumps({"hooks": {"PostToolUse": [_USER_ENTRY]}}),
    )
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    assert _matchers(world) == {
        "PostToolUse": ["Mine", "p-PostToolUse"],
        "PreToolUse": ["p-PreToolUse"],
    }

    _hook_package(p, "p", ("PreToolUse",))
    result = world.apm("install")

    assert _matchers(world) == {"PostToolUse": ["Mine"], "PreToolUse": ["p-PreToolUse"]}
    assert _retired_block(result.stdout) == [  # the normal merge names it too (#5541)
        "[i] Retired 1 hook entry that ./vendor/p no longer ships:",
        "  - .claude/settings.json: PostToolUse (matcher p-PostToolUse)",
    ], result.stdout
    # A run that changed something never reads as converged or compact (S7).
    assert not _UP_TO_DATE.search(result.stdout), result.stdout
    assert "(lockfile unchanged)" not in result.stdout, result.stdout
    sidecar = (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    assert "PostToolUse" not in sidecar, sidecar
    _assert_converged(world)


@pytest.mark.parametrize("target", _TARGETS)
def test_install_retires_hooks_in_every_merged_target(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Every target that merges hooks into a shared config retires the dropped entry."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root = world.project / KNOWN_TARGETS[target].root_dir
    root.mkdir(parents=True, exist_ok=True)
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", matcher="Bash")
    _manifest(world, ["./vendor/p"], ["./vendor/p"], (target,))
    world.apm("install")
    config = root / _MERGE_HOOK_TARGETS[target].config_filename
    sidecar = root / "apm-hooks.json"
    assert "p.sh" in config.read_text(encoding="utf-8"), "the hook did not deploy"
    assert '_local/p"' in sidecar.read_text(encoding="utf-8")

    _drop_hooks(p)
    world.apm("install")

    for path in (config, sidecar):
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        assert "p.sh" not in text and '_local/p"' not in text, (path, text)
    scripts = sorted(path.relative_to(world.project).as_posix() for path in root.rglob("p.sh"))
    assert scripts == [], f"stale hook scripts: {scripts}"


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_cleanup_applies_the_merge_link_policy(tmp_path: Path, apm_binary_path: Path) -> None:
    """Cleanup never rewrites a linked settings.json; it keeps the entry and names the file."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    _hook_package(p, "p")
    (world.project / ".claude").mkdir()
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    outside = tmp_path / "outside-settings.json"
    settings.rename(outside)
    os.symlink(outside, settings)
    external = outside.read_bytes()

    _drop_hooks(p)
    result = world.apm("install", expect=None)

    # Cleanup refuses the link exactly as merge does (#5587): exit 1, named.
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert settings.is_symlink()
    assert outside.read_bytes() == external
    assert f"symlinked config file: .claude/settings.json -> {outside}" in text, text


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
@pytest.mark.parametrize("linked", ["dir", "file"])
def test_user_scope_cleanup_follows_links_as_merge_does(
    tmp_path: Path, apm_binary_path: Path, linked: str
) -> None:
    """A dotfiles-managed ~/.claude (linked dir or settings file) is cleaned as -g merge writes it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, dotfiles = world.isolated.home, tmp_path / "dotfiles"
    p = world.isolated.package_root / "p"
    _hook_package(p, "p")
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(p)]},
            "executables": {"allow": {str(p): {"hooks": True}}},
        },
        world.isolated.config_root / "apm.yml",
    )
    world.apm("install", "-g", cwd=home)
    claude, settings = home / ".claude", home / ".claude" / "settings.json"
    assert "p.sh" in settings.read_text(encoding="utf-8")
    dotfiles.mkdir()
    if linked == "dir":
        claude.rename(dotfiles / "claude")
        os.symlink(dotfiles / "claude", claude, target_is_directory=True)
        link, real = claude, dotfiles / "claude" / "settings.json"
    else:
        settings.rename(dotfiles / "settings.json")
        os.symlink(dotfiles / "settings.json", settings)
        link, real = settings, dotfiles / "settings.json"
    pointer = os.readlink(link)

    _drop_hooks(p, keep_rule=False)
    world.apm("install", "-g", cwd=home)

    # The user's link stays a link to the same place; its target is cleaned in place.
    assert link.is_symlink() and os.readlink(link) == pointer
    assert "p.sh" not in (real.read_text(encoding="utf-8") if real.exists() else "")
    assert "p.sh" not in (settings.read_text(encoding="utf-8") if settings.exists() else "")
    sidecar = claude / "apm-hooks.json"
    assert not sidecar.exists() or "p.sh" not in sidecar.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="needs a FIFO and an unprivileged symlink")
@pytest.mark.parametrize("special", ["fifo", "loop"])
def test_user_scope_cleanup_skips_a_link_to_a_special_file(
    tmp_path: Path, apm_binary_path: Path, special: str
) -> None:
    """A -g settings link to a FIFO or a link loop is named and skipped; install never blocks."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    p = world.isolated.package_root / "p"
    _hook_package(p, "p")
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(p)]},
            "executables": {"allow": {str(p): {"hooks": True}}},
        },
        world.isolated.config_root / "apm.yml",
    )
    world.apm("install", "-g", cwd=home)
    settings = home / ".claude" / "settings.json"
    settings.unlink()
    if special == "fifo":
        os.mkfifo(tmp_path / "pipe")
        os.symlink(tmp_path / "pipe", settings)
    else:
        os.symlink(settings, settings)
    pointer = os.readlink(settings)

    _drop_hooks(p, keep_rule=False)
    result = world.apm("install", "-g", cwd=home, expect=None)

    # R94 S6: a refused write changes nothing, is named once and exits 1.
    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert settings.is_symlink() and os.readlink(settings) == pointer
    if special == "loop":  # R126: the same fact, now worded as a loop (#5648)
        refusal = (
            f"[x] Refusing deployment through a symlinked path component: .claude/settings.json -> {pointer}. "
            "It is a symlink loop: point it at a real directory or file, or remove it, then retry."
        )
        assert text.count(refusal) == 1, text
    else:
        assert f".claude/settings.json -> {pointer}" in text, text


def _user_manifest(root: Path, package: Path, name: str = "user") -> None:
    dump_yaml(
        {
            "name": name,
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
            "executables": {"allow": {str(package): {"hooks": True}}},
        },
        root / "apm.yml",
    )


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_user_scope_cleanup_keeps_a_linked_target_apm_created(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A -g config linked to a file APM created is emptied in place, never deleted (#5541)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    p = world.isolated.package_root / "p"
    _hook_package(p, "p")
    _user_manifest(world.isolated.config_root, p)
    dotfiles = home / "dotfiles-claude"
    dotfiles.mkdir(parents=True)
    env = world.env
    world.env = {**env, "CLAUDE_CONFIG_DIR": str(dotfiles)}
    world.apm("install", "-g", cwd=home)  # APM creates the target and records it
    world.env = env
    target = dotfiles / "settings.json"
    assert "p.sh" in target.read_text(encoding="utf-8")
    claude = home / ".claude"
    claude.mkdir(exist_ok=True)
    (claude / "settings.json").symlink_to(target)
    shutil.copyfile(dotfiles / "apm-hooks.json", claude / "apm-hooks.json")

    _drop_hooks(p, keep_rule=False)
    world.apm("install", "-g", cwd=home)

    link = claude / "settings.json"
    assert link.is_symlink() and os.path.samefile(os.readlink(link), target)
    assert target.is_file()
    assert "p.sh" not in target.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_home_rooted_project_cleanup_refuses_a_linked_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A project at HOME (no -g) is project scope: cleanup refuses a linked config as merge does (#5587).

    The run's real scope decides, not whether the project root is HOME: the
    link and its target stay byte-for-byte and the kept entry is named.
    """
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home = world.isolated.home
    p = world.isolated.package_root / "p"
    _hook_package(p, "p")
    other = home / "dot"
    for root in (home, other):
        (root / ".claude").mkdir(parents=True, exist_ok=True)
        _user_manifest(root, p, "proj")
        world.apm("install", cwd=root)  # each install creates and records its config
    target = other / ".claude" / "settings.json"
    link = home / ".claude" / "settings.json"
    assert link.read_bytes() == target.read_bytes()
    link.unlink()
    link.symlink_to(target)
    kept = target.read_bytes()
    user_lock = world.isolated.config_root / "apm.lock.yaml"
    user_lock_before = user_lock.read_bytes() if user_lock.exists() else None

    result = world.apm("uninstall", str(p), cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert link.is_symlink() and os.path.samefile(os.readlink(link), target)
    assert target.read_bytes() == kept
    assert (user_lock.read_bytes() if user_lock.exists() else None) == user_lock_before
    assert f".claude/settings.json -> {os.readlink(link)}" in text, text
    assert "Preserved managed hook path:" in text, text
    assert "managed hook cleanup is incomplete" in text, text


def _entries(node: object, needle: str) -> list:
    """The outermost list items under *node* whose JSON mentions *needle* (hook entries)."""
    found: list = []
    if isinstance(node, dict):
        for value in node.values():
            found += _entries(value, needle)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, dict) and needle in json.dumps(item):
                found.append(item)
            else:
                found += _entries(item, needle)
    return found


def _tree(root: Path) -> dict[str, bytes]:
    """Every durable file under *root* (fetched packages excluded)."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
        and "apm_modules" not in path.relative_to(root).parts
        and path.name != ".apm-lifecycle.lock"
    }


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_uninstall_keeps_the_projects_root_local_hooks(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#5655: uninstalling a dependency retires only its entries; the project's own
    .apm/hooks entry and ownership row stay byte-identical, every other file is
    untouched but the manifest, the lock and the dependency's own output, and the
    next install changes nothing."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root = world.project / KNOWN_TARGETS[target].root_dir
    root.mkdir(parents=True, exist_ok=True)
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", matcher="Bash")
    _hook_package(world.project, "own", matcher="Bash")  # the project's root-local hook
    _manifest(world, ["./vendor/p"], ["./vendor/p"], (target,))
    world.apm("install")
    config = root / _MERGE_HOOK_TARGETS[target].config_filename
    sidecar = root / "apm-hooks.json"

    def state() -> tuple[list, list]:
        documents = [json.loads(path.read_text(encoding="utf-8")) for path in (config, sidecar)]
        return _entries(documents[0], "own.sh"), _entries(documents[1], '_local/proj"')

    own_before = state()
    assert own_before[0] and own_before[1], "the project's own hook did not deploy"
    assert "p.sh" in config.read_text(encoding="utf-8")
    tree_before = _tree(world.project)

    result = world.apm("uninstall", "./vendor/p", expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "Kept hook entry" not in output, output  # never counted as unverified (#5641)
    assert "p.sh" not in config.read_text(encoding="utf-8"), "the dependency's entry stayed"
    assert _entries(json.loads(sidecar.read_text(encoding="utf-8")), '_local/p"') == []
    assert state() == own_before, "the project's own hook entry or row changed"
    assert _missing_scripts(world.project, config) == []
    tree_after = _tree(world.project)
    expected = {
        "apm.yml",
        "apm.lock.yaml",
        config.relative_to(world.project).as_posix(),
        sidecar.relative_to(world.project).as_posix(),
    }
    changed = {
        path
        for path in tree_before.keys() | tree_after.keys()
        if tree_before.get(path) != tree_after.get(path)
    }
    assert {
        path for path in changed - expected if "p.sh" not in path and "/p/" not in path
    } == set()
    assert "own.sh" in tree_after.get("apm.lock.yaml", b"").decode(), "the root's lock row went"
    before = (config.read_bytes(), sidecar.read_bytes())

    again = world.apm("install", expect=None)

    assert again.returncode == 0, again.stdout + again.stderr
    assert (config.read_bytes(), sidecar.read_bytes()) == before, "the next install changed it"


def _missing_scripts(project: Path, config: Path) -> list[str]:
    """Script paths the merged config runs that do not exist (resolved, not by name).

    Antigravity runs a ``./`` path from its ``.agents/hooks.json`` folder (#5551).
    """
    text = config.read_text(encoding="utf-8").replace("\\\\", "/") if config.exists() else ""
    tokens = re.findall(r"(?:\$\{CLAUDE_PROJECT_DIR\}/)?[\w./-]+\.sh\b", text)
    paths = {token.replace("${CLAUDE_PROJECT_DIR}/", "") for token in tokens}
    return sorted(
        path
        for path in paths
        if not (
            (config.parent if config.name == "hooks.json" and path.startswith("./") else project)
            / path
        ).is_file()
    )


@pytest.mark.parametrize("op", ["uninstall", "prune"])
def test_a_dependency_whose_marker_and_script_name_spell_the_projects_is_retired(
    tmp_path: Path, apm_binary_path: Path, op: str
) -> None:
    """#5655 / R138: in a project named "p", ./vendor/p shares the marker _local/p and
    ships lib/own.sh, the same file name as the project's scripts/own.sh. Uninstall
    or prune retires the dependency's entry (matched by resolved path, never by
    name); the project's own entry stays byte-identical; no command runs a
    missing script."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root = world.project / ".claude"
    root.mkdir()
    p = world.project / "vendor" / "p"
    write(p / "apm.yml", "name: p\nversion: 1.0.0\n")
    dependency_hook = {
        "matcher": "Dep",
        "hooks": [{"type": "command", "command": "bash ./lib/own.sh"}],
    }
    write(p / ".apm" / "hooks" / "p.json", json.dumps({"hooks": {"PreToolUse": [dependency_hook]}}))
    write(p / ".apm" / "hooks" / "lib" / "own.sh", "#!/bin/bash\nexit 0\n")
    _hook_package(world.project, "own", matcher="Own")

    def manifest(deps: list[str]) -> None:
        dump_yaml(
            {
                "name": "p",
                "version": "1.0.0",
                "targets": ["claude"],
                "dependencies": {"apm": deps},
                "executables": {"allow": {"./vendor/p": {"hooks": True}}},
            },
            world.project / "apm.yml",
        )

    manifest(["./vendor/p"])
    world.apm("install")
    config, sidecar = root / "settings.json", root / "apm-hooks.json"
    text = config.read_text(encoding="utf-8")
    assert "lib/own.sh" in text and "scripts/own.sh" in text, text
    own_before = _entries(json.loads(text), "scripts/own.sh")

    if op == "uninstall":
        result = world.apm("uninstall", "./vendor/p", expect=None)
    else:
        manifest([])
        result = world.apm("prune", expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    after = config.read_text(encoding="utf-8")
    assert "lib/own.sh" not in after, "the dependency's entry stayed"
    assert "lib/own.sh" not in sidecar.read_text(encoding="utf-8")
    assert _entries(json.loads(after), "scripts/own.sh") == own_before
    assert _missing_scripts(world.project, config) == []


def test_an_unreadable_root_hook_file_falls_back_to_the_wipe_and_says_so(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5655 / R138: when the project's own hook file cannot be read, uninstall still
    retires the dependency, removes the project's entries with it rather than guess,
    names the file once, exits 0; fixing it and running `apm install` restores them."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", matcher="Bash")
    _hook_package(world.project, "own", matcher="Own")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    config = world.project / ".claude" / "settings.json"
    own_before = _entries(json.loads(config.read_text(encoding="utf-8")), "own.sh")
    hook_file = world.project / ".apm" / "hooks" / "own.json"
    good = hook_file.read_text(encoding="utf-8")
    hook_file.write_text("{not json", encoding="utf-8")

    result = world.apm("uninstall", "./vendor/p", expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert output.count("[!] Could not read the project hook source") == 1, output
    assert "own.json" in output and "Fix it, then run 'apm install'" in output, output
    # The wipe empties the APM-created config (no root or dependency entry is left): deleted.
    assert not config.exists(), config.read_text(encoding="utf-8")

    hook_file.write_text(good, encoding="utf-8")
    restored = world.apm("install", expect=None)  # the printed hint

    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert _entries(json.loads(config.read_text(encoding="utf-8")), "own.sh") == own_before


def test_uninstall_g_keeps_the_user_scopes_root_local_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5655 at -g: with no project at HOME, ~/.apm/hooks is user scope's own root
    content; `uninstall -g` of a dependency keeps its entry byte-identical."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    q = world.isolated.package_root / "q"
    _hook_package(q, "q", matcher="Bash")
    _hook_package(home, "mine", matcher="Mine")  # ~/.apm/hooks: user scope's root content
    (home / "apm.yml").unlink()  # no project at HOME
    dump_yaml(
        {
            "name": "user",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(q)]},
            "executables": {"allow": {str(q): {"hooks": True}}},
        },
        user_dir / "apm.yml",
    )
    world.apm("install", "-g", cwd=home)
    config = home / ".claude" / "settings.json"
    own_before = _entries(json.loads(config.read_text(encoding="utf-8")), "mine.sh")
    assert own_before and "q.sh" in config.read_text(encoding="utf-8")

    result = world.apm("uninstall", "-g", str(q), cwd=home, expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "q.sh" not in config.read_text(encoding="utf-8")
    assert _entries(json.loads(config.read_text(encoding="utf-8")), "mine.sh") == own_before


def test_prune_keeps_the_projects_root_local_hooks(tmp_path: Path, apm_binary_path: Path) -> None:
    """#5655: prune's wipe-and-rebuild of an orphaned dependency keeps the project's
    own root-local entry byte-identical."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", matcher="Bash")
    _hook_package(world.project, "own", matcher="Own")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    config = world.project / ".claude" / "settings.json"
    own_before = _entries(json.loads(config.read_text(encoding="utf-8")), "own.sh")
    assert own_before
    _manifest(world, [], [])

    result = world.apm("prune", expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _entries(json.loads(config.read_text(encoding="utf-8")), "own.sh") == own_before


_UNREADABLE_FORMS = [
    pytest.param(
        "hooks-dir-mode-000",
        marks=pytest.mark.skipif(
            sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes as non-root"
        ),
    ),
    pytest.param(
        "hook-file-mode-000",
        marks=pytest.mark.skipif(
            sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes as non-root"
        ),
    ),
    "malformed-json",
    pytest.param(
        "hook-file-fifo", marks=pytest.mark.skipif(sys.platform == "win32", reason="needs a FIFO")
    ),
    pytest.param(
        "hooks-dir-dangling-link",
        marks=pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink"),
    ),
    "hooks-dir-is-a-file",
]


def _break_root_hooks(project: Path, form: str) -> Path:
    """Make the project's own hook source unreadable in *form*; return the path APM names."""
    hooks = project / ".apm" / "hooks"
    own = hooks / "own.json"
    if form == "hooks-dir-mode-000":
        hooks.chmod(0)
        return hooks
    if form == "hook-file-mode-000":
        own.chmod(0)
        return own
    if form == "malformed-json":
        own.write_text("{not json", encoding="utf-8")
        return own
    if form == "hook-file-fifo":
        own.unlink()
        os.mkfifo(own)
        return own
    shutil.rmtree(hooks)
    if form == "hooks-dir-dangling-link":
        hooks.symlink_to(project / "missing-hooks", target_is_directory=True)
    else:
        hooks.write_text("not a directory\n", encoding="utf-8")
    return hooks


def _repair_root_hooks(project: Path, form: str, sources: dict[str, bytes]) -> None:
    """Undo :func:`_break_root_hooks`, restoring the hook sources byte for byte."""
    hooks = project / ".apm" / "hooks"
    if form == "hooks-dir-mode-000":
        hooks.chmod(0o755)
    elif form == "hook-file-mode-000":
        (hooks / "own.json").chmod(0o644)
    elif hooks.is_symlink() or hooks.is_file():
        hooks.unlink()
    elif (hooks / "own.json").exists() or os.path.lexists(hooks / "own.json"):
        (hooks / "own.json").unlink()
    for relative, data in sources.items():
        write(hooks / relative, data.decode("utf-8"))


@pytest.mark.parametrize("op", ["install", "uninstall"])
@pytest.mark.parametrize("form", _UNREADABLE_FORMS)
def test_every_unreadable_root_hook_source_is_named_once_and_never_silent(
    tmp_path: Path, apm_binary_path: Path, form: str, op: str
) -> None:
    """#5656 / R138: whatever makes the project's own .apm/hooks unreadable (a mode-000
    directory or file, malformed JSON, a FIFO, a dangling link, a file in its place),
    install and uninstall exit 0, remove the root's merged entries rather than guess,
    leave no entry running a missing script, and name the source ONCE with the catalog
    remedy. Install keeps the dependency's entry; uninstall removes it. Following the
    printed hint (repair, then `apm install`) restores the root's entry."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".claude").mkdir()
    p = world.project / "vendor" / "p"
    _hook_package(p, "p", matcher="Bash")
    _hook_package(world.project, "own", matcher="Own")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    config = world.project / ".claude" / "settings.json"
    own_before = _entries(json.loads(config.read_text(encoding="utf-8")), "own.sh")
    assert own_before and _entries(json.loads(config.read_text(encoding="utf-8")), "p.sh")
    hooks = world.project / ".apm" / "hooks"
    sources = {
        path.relative_to(hooks).as_posix(): path.read_bytes()
        for path in sorted(hooks.rglob("*"))
        if path.is_file()
    }
    named = _break_root_hooks(world.project, form)
    try:
        argv = ("install",) if op == "install" else ("uninstall", "./vendor/p")
        result = world.apm(*argv, expect=None)
    finally:
        _repair_root_hooks(world.project, form, sources)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    document = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
    assert _entries(document, "own.sh") == [], "an unreadable root's entry was kept silently"
    if op == "install":  # the dependency's entry stays, and runs a script that exists
        assert _entries(document, "p.sh"), document
        assert config.is_file() and _missing_scripts(world.project, config) == []
    else:  # both entries go, so the APM-created config is emptied and deleted
        assert not config.exists(), document
    flat = "".join(output.split())
    shown = {str(named), os.path.join(os.path.realpath(named.parent), named.name)}
    lines = [
        f"[!] Could not read the project hook source {path}, so its merged hook entries "
        "were removed. Fix it, then run 'apm install' to restore the project's own hook "
        "entries."
        for path in shown
    ]
    assert sum(flat.count("".join(line.split())) for line in lines) == 1, output
    assert output.count("Could not read the project hook source") == 1, output

    restored = world.apm("install", expect=None)  # the printed hint, after the fix

    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert _entries(json.loads(config.read_text(encoding="utf-8")), "own.sh") == own_before


def test_a_dependency_named_like_the_project_deploys_beside_its_root_hooks(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5671: in a project named "p", a local dependency at ./vendor/p (marker _local/p,
    the root's own) still gets its hook deployed beside the root's: both entries, no
    warning, no missing script, and a second install changes no byte (I2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root = world.project / ".claude"
    root.mkdir()
    p = world.project / "vendor" / "p"
    write(p / "apm.yml", "name: p\nversion: 1.0.0\n")
    dependency_hook = {
        "matcher": "Dep",
        "hooks": [{"type": "command", "command": "bash ./lib/dep.sh"}],
    }
    write(p / ".apm" / "hooks" / "p.json", json.dumps({"hooks": {"PreToolUse": [dependency_hook]}}))
    write(p / ".apm" / "hooks" / "lib" / "dep.sh", "#!/bin/bash\nexit 0\n")
    _hook_package(world.project, "own", matcher="Own")
    dump_yaml(
        {
            "name": "p",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": ["./vendor/p"]},
        },
        world.project / "apm.yml",
    )
    world.apm("install")  # the dependency's hooks wait for approval
    world.apm("approve", "./vendor/p")  # pinned to its content: no unpinned-approval notice

    result = world.apm("install", expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    config, sidecar = root / "settings.json", root / "apm-hooks.json"
    document = json.loads(config.read_text(encoding="utf-8"))
    assert _entries(document, "lib/dep.sh"), "the dependency's hook was not deployed"
    assert _entries(document, "scripts/own.sh"), "the project's own hook was not deployed"
    assert "[!]" not in output, output  # both deploy: nothing to warn about
    assert _missing_scripts(world.project, config) == []
    before = (config.read_bytes(), sidecar.read_bytes())

    again = world.apm("install", expect=None)

    again_output = " ".join((again.stdout + again.stderr).split())
    assert again.returncode == 0, again_output
    assert (config.read_bytes(), sidecar.read_bytes()) == before, "the second install changed it"
    assert again_output.count("Kept ") == 0 and again_output.count("Moved ") == 0, again_output


def _lock_paths(world: ReplayWorld) -> dict[str, str]:
    """Every deployment row's path mapped to its recorded target."""
    lock = load_yaml(world.project / "apm.lock.yaml") or {}
    return {row["value"]: row.get("target") for row in lock.get("deployments") or []}


@pytest.mark.parametrize("recorded", ["antigravity", "legacy"])
def test_antigravity_hook_scripts_are_owned_and_swept(
    tmp_path: Path, apm_binary_path: Path, recorded: str
) -> None:
    """#5570: the script is recorded under antigravity and goes when its package drops hooks."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".agents").mkdir()
    for name in ("p", "k"):
        _hook_package(world.project / "vendor" / name, name, matcher="Bash")
    deps = ["./vendor/p", "./vendor/k"]
    _manifest(world, deps, deps, ("antigravity",))
    world.apm("install")
    user_file = write(world.project / ".agents" / "hooks" / "mine.sh", "#!/bin/sh\nexit 0\n")
    script = ".agents/hooks/p/scripts/p.sh"
    assert _lock_paths(world).get(script) == "antigravity"
    if recorded == "legacy":  # a lock an earlier APM wrote
        lock_path = world.project / "apm.lock.yaml"
        lock_path.write_text(
            lock_path.read_text(encoding="utf-8").replace(
                f"target: antigravity\n  value: {script}\n", f"target: legacy\n  value: {script}\n"
            ),
            encoding="utf-8",
        )
        assert _lock_paths(world).get(script) == "legacy"

    _drop_hooks(world.project / "vendor" / "p")
    world.apm("install")

    assert not (world.project / script).exists()
    assert script not in _lock_paths(world)
    assert (world.project / ".agents/hooks/k/scripts/k.sh").is_file()
    assert _lock_paths(world).get(".agents/hooks/k/scripts/k.sh") == "antigravity"
    assert user_file.is_file()
    _assert_converged(world)
    world.apm("audit", "--ci")


@pytest.mark.parametrize(
    "state",
    [
        "edited",
        "edited-legacy",
        pytest.param(
            "linked",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="needs a symlink"),
        ),
    ],
)
def test_antigravity_sweep_keeps_a_script_apm_cannot_prove(
    tmp_path: Path, apm_binary_path: Path, state: str
) -> None:
    """#5570 / S113: the sweep keeps an edited script, or a link and its target (#5541)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".agents").mkdir()
    _hook_package(world.project / "vendor" / "p", "p", matcher="Bash")
    _manifest(world, ["./vendor/p"], ["./vendor/p"], ("antigravity",))
    world.apm("install")
    script = world.project / ".agents/hooks/p/scripts/p.sh"
    rel = script.relative_to(world.project).as_posix()
    outside = tmp_path / "mine.sh"
    if state == "linked":
        outside.write_text("#!/bin/sh\necho mine\n", encoding="utf-8")
        script.unlink()
        script.symlink_to(outside)
    else:
        script.write_text("#!/bin/sh\necho edited by me\n", encoding="utf-8")
    if state == "edited-legacy":
        lock_path = world.project / "apm.lock.yaml"
        lock_path.write_text(
            lock_path.read_text(encoding="utf-8").replace(
                f"target: antigravity\n  value: {rel}\n", f"target: legacy\n  value: {rel}\n"
            ),
            encoding="utf-8",
        )
        assert _lock_paths(world).get(rel) == "legacy"

    _drop_hooks(world.project / "vendor" / "p")
    # R132r: retiring a script the package no longer ships is housekeeping: a kept
    # one is named once with a remedy and the install exits 0.
    result = world.apm("install")

    lines = [line.strip() for line in (result.stdout + result.stderr).splitlines() if line.strip()]
    assert len(lines) == len(set(lines)), lines  # I9: no repeated line
    if state == "linked":
        assert script.is_symlink() and os.path.samefile(os.readlink(script), outside)
        assert outside.read_text(encoding="utf-8") == "#!/bin/sh\necho mine\n"
        # R132r class 3 (QL gate): one [!] names the link and its target, with a
        # remedy; exit 0 (expect=0 above) and the claim is retained (R134).
        text = " ".join((result.stdout + result.stderr).split())
        # R143 shape "Kept <path>: <reason>. <next step>", past the logger's package tag.
        linked = r"\[!\] (?:\[[^\]]+\] )?Kept " + re.escape(rel) + r": it is a link to "
        assert len(re.findall(linked, text)) == 1 and text.count(f"Kept {rel}:") == 1, text
        remedy = "that APM did not create. Remove the link yourself if it is no longer needed."
        assert text.count(remedy) == 1, text
        assert _lock_paths(world).get(rel) == "antigravity"
    else:
        assert script.read_text(encoding="utf-8") == "#!/bin/sh\necho edited by me\n"
        # An edit APM cannot prove its own is kept and named.
        text = " ".join((result.stdout + result.stderr).split())
        assert rel in text, text
        # R94b: the stale-cleanup owner names it exactly once (I9). #5604 folds the
        # logger's second line into this one: one owner wording, the path printed once.
        owner_line = r"\[!\] (?:\[[^\]]+\] )?Kept " + re.escape(rel) + ":"
        assert len(re.findall(owner_line, text)) == 1, text  # R132r: one [!] line
        assert text.count(rel) == 1 and "Skipped removing" not in text, text
        named = re.search(owner_line + r"(.*?)(?= \[[!xi+*>]\] |$)", text)
        # R143: the cleanup owner's kept_file_line owns this stale-cleanup line.
        remedy = f"edited since APM deployed it. {KEPT_FILE_NEXT_STEP}"
        assert named is not None and remedy in named.group(1), text  # on the named line
    # The kept script's claim is unchanged, for retry or review (I1).
    assert _lock_paths(world).get(rel) == "antigravity"


def test_a_sweep_never_rekeys_a_legacy_row_outside_its_own_script_dir(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R187 / R195: p's record also holds a legacy row under .agents/hooks/q/ (another
    package's script dir). p's sweep re-keys only p's own dir, so that row stays legacy
    and its file stays, even though its hash matches (red under a re-key-any-legacy rule)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".agents").mkdir()
    _hook_package(world.project / "vendor" / "p", "p", matcher="Bash")
    _manifest(world, ["./vendor/p"], ["./vendor/p"], ("antigravity",))
    world.apm("install")
    own = ".agents/hooks/p/scripts/p.sh"
    other = ".agents/hooks/q/scripts/q.sh"
    write(world.project / other, (world.project / own).read_text(encoding="utf-8"))
    lock_path = world.project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    (dep,) = [d for d in lock["dependencies"] if own in (d.get("deployed_files") or [])]
    digest = dep["deployed_file_hashes"][own]
    dep["deployed_files"] = sorted([*dep["deployed_files"], other])
    dep["deployed_file_hashes"][other] = digest
    (row,) = [r for r in lock["deployments"] if r["value"] == own]
    lock["deployments"].append({**row, "target": "legacy", "value": other})
    dump_yaml(lock, lock_path)
    assert _lock_paths(world).get(other) == "legacy"

    _drop_hooks(world.project / "vendor" / "p")
    world.apm("install")

    assert not (world.project / own).exists()  # p's own script is swept
    assert (world.project / other).is_file()  # the row outside p's dir is not re-keyed
    assert _lock_paths(world).get(other) == "legacy"


def test_a_v0392_lock_retires_an_aliased_packages_antigravity_scripts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R187 for an aliased dependency (#5660 review): hooks deploy under the alias
    (.agents/hooks/renamed/), not the dependency key's leaf (p). With a v0.39.2 lock
    recording them as "legacy", dropping p's hooks retires p's own scripts and its
    uninstall completes; another package whose install dir is named p is untouched."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    (world.project / ".agents").mkdir()
    _hook_package(world.project / "vendor" / "p", "p", matcher="Bash")
    _hook_package(world.project / "other" / "p", "q", matcher="Read")
    dump_yaml(
        {
            "name": "proj",
            "version": "1.0.0",
            "targets": ["antigravity"],
            "dependencies": {"apm": [{"path": "./vendor/p", "alias": "renamed"}, "./other/p"]},
            "executables": {"allow": {key: {"hooks": True} for key in ("./vendor/p", "./other/p")}},
        },
        world.project / "apm.yml",
    )
    world.apm("install")
    own = ".agents/hooks/renamed/scripts/p.sh"
    other = ".agents/hooks/p/scripts/q.sh"
    assert (world.project / own).is_file() and (world.project / other).is_file()
    lock_path = world.project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    for row in lock.get("deployments") or []:
        if row["value"].startswith(".agents/hooks/"):
            row["target"] = "legacy"  # the lock v0.39.2 wrote
    dump_yaml(lock, lock_path)

    _drop_hooks(world.project / "vendor" / "p")
    world.apm("install")

    rows = {r["value"]: r["target"] for r in load_yaml(lock_path).get("deployments") or []}
    assert not (world.project / own).exists(), "the aliased package's own script stayed"
    assert own not in rows, rows
    assert (world.project / other).is_file() and other in rows, rows

    result = world.apm("uninstall", "./vendor/p", expect=None)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (world.project / other).is_file()
    assert not (world.project / ".agents" / "hooks" / "renamed").exists()


# #5541: a retired merged hook entry is named (config, event, matcher; never the
# command), and an install that retired one never reports "No changes".
# The converged install's one line (command_logger.up_to_date_line, S7 #6637).
_UP_TO_DATE = re.compile(r"^\[\+\] Up to date: (?P<what>[^\n]*?)\s+\d+\.\ds$", re.M)


def _retired_block(stdout: str) -> list[str]:
    """The retirement header and its item lines, in printed order."""
    lines = stdout.splitlines()
    block: list[str] = []
    for index, line in enumerate(lines):
        if re.match(r"\[i\] Retired \d+ hook entr(y|ies) that ", line):
            block.append(line)
            for item in lines[index + 1 :]:
                if not item.startswith("  - "):
                    break
                block.append(item)
    return block


def test_install_names_every_hook_entry_it_retires_and_never_its_command(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Each retired entry is listed by config, event and matcher; a kept neighbour
    and the command text never appear; the converged rerun says No changes (I2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p, k = world.project / "vendor" / "p", world.project / "vendor" / "k"
    _hook_package(k, "k")
    write(p / "apm.yml", "name: p\nversion: 1.0.0\n")
    command = {"type": "command", "command": "bash ./scripts/p.sh --secret-token"}
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [command]}],
        "Stop": [{"hooks": [command]}],
    }
    write(p / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    write(p / ".apm" / "hooks" / "scripts" / "p.sh", "#!/bin/bash\nexit 0\n")
    deps = ["./vendor/p", "./vendor/k"]
    _manifest(world, deps, deps)
    world.apm("install")
    assert _matchers(world) == {"PreToolUse": ["Bash", "k-PreToolUse"], "Stop": ["*"]}

    _drop_hooks(p)
    result = world.apm("install")

    assert _matchers(world) == {"PreToolUse": ["k-PreToolUse"]}
    assert _retired_block(result.stdout) == [
        "[i] Retired 2 hook entries that ./vendor/p no longer ships:",
        "  - .claude/settings.json: PreToolUse (matcher Bash)",
        "  - .claude/settings.json: Stop (matcher *)",
    ], result.stdout
    assert "--secret-token" not in result.stdout + result.stderr
    assert "bash ./scripts/p.sh" not in result.stdout + result.stderr
    assert result.stdout.isascii(), result.stdout
    # A run that changed something never reads as converged or compact (S7).
    assert not _UP_TO_DATE.search(result.stdout), result.stdout
    assert "(lockfile unchanged)" not in result.stdout, result.stdout

    before = _settled(world)
    again = world.apm("install")
    assert _settled(world) == before
    # A locked replay that writes nothing keeps its held warning in the team transcript.
    assert "[+] 2 packages from apm.lock.yaml (lockfile unchanged)" in again.stdout, again.stdout
    assert "  claude  team, up to date" in again.stdout.splitlines(), again.stdout
    assert _retired_block(again.stdout) == [], again.stdout


def test_an_install_that_only_retires_a_stale_entry_never_says_no_changes(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The lock already converged; a restored config still runs the dropped hook. The
    install that retires it names it and does not claim the state was up to date."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    _hook_package(p, "p")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    stale = {rel: (world.project / rel).read_bytes() for rel in _CLAUDE_FILES}
    _drop_hooks(p)
    world.apm("install")
    lock = lock_bytes(world.project)
    for rel, data in stale.items():
        (world.project / rel).write_bytes(data)
    assert _matchers(world) == {"PreToolUse": ["p-PreToolUse"]}

    result = world.apm("install")

    assert _matchers(world) == {}
    assert lock_bytes(world.project) == lock
    assert _retired_block(result.stdout) == [
        "[i] Retired 1 hook entry that ./vendor/p no longer ships:",
        "  - .claude/settings.json: PreToolUse (matcher p-PreToolUse)",
    ], result.stdout
    # A run that changed something never reads as converged or compact (S7).
    assert not _UP_TO_DATE.search(result.stdout), result.stdout
    assert "(lockfile unchanged)" not in result.stdout, result.stdout
    assert "(files unchanged)" not in result.stdout, result.stdout
    assert "Retired 1 stale hook entry" in result.stdout, result.stdout


def test_a_sidecar_only_record_of_a_pulled_drop_still_declines_the_fast_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R-6263-HOOKFREE-FLOOR: with no settings.json, the sidecar alone still holds the
    record of a package the pulled lock no longer names (#6260). The fast path must
    probe the sidecar and decline; skipping the probe whenever the native config is
    absent would serve a no-op and leave the record."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    hooked = world.publish("p", lambda root, name: _hook_package(root, name))

    kept = world.publish("k", lambda root, name: _hook_package(root, name))
    _manifest(world, [hooked, kept], [hooked, kept])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    sidecar = world.project / ".claude" / "apm-hooks.json"
    assert "test/p" in sidecar.read_text(encoding="utf-8")

    def decide() -> str:
        with expect_output_violation("I8", reason="the decide seam exits DECIDE_EXIT by design"):
            result = world.runner.run(
                ("install",), cwd=world.project, env=dict(world.env, APM_INSTALL_FAST_PATH="decide")
            )
        assert result.returncode == DECIDE_EXIT, result.stdout + result.stderr
        return result.stderr

    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [kept]
    manifest["executables"]["allow"] = {kept: {"hooks": True}}
    _pull_without(world.project, manifest, "test/p")
    settings.unlink()  # the sidecar-only state: no native config at all (k is re-merged)

    assert "full run (unaccounted hook entry)" in decide()
    world.apm("install")
    assert not sidecar.exists() or "test/p" not in sidecar.read_text(encoding="utf-8")
    assert "install fast path: no-op" in decide()  # converged: the next run hits again


def test_install_g_names_the_user_scope_hook_entry_it_retires(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """At -g the retired entry is named under ~/, and the rerun says No changes (I2)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    q = world.isolated.package_root / "q"
    _hook_package(q, "q", matcher="Bash")
    _user_manifest(user_dir, q)
    world.apm("install", "-g", cwd=home)
    config = home / ".claude" / "settings.json"
    assert "q.sh" in config.read_text(encoding="utf-8")

    _drop_hooks(q)
    result = world.apm("install", "-g", cwd=home)

    assert "q.sh" not in (config.read_text(encoding="utf-8") if config.exists() else "")
    block = _retired_block(result.stdout)
    assert block[1:] == ["  - ~/.claude/settings.json: PreToolUse (matcher Bash)"], result.stdout
    assert re.fullmatch(r"\[i\] Retired 1 hook entry that \S+ no longer ships:", block[0])
    assert str(home) not in "\n".join(block), block
    assert "bash ./scripts/q.sh" not in result.stdout + result.stderr
    # A run that changed something never reads as converged or compact (S7).
    assert not _UP_TO_DATE.search(result.stdout), result.stdout
    assert "(lockfile unchanged)" not in result.stdout, result.stdout

    again = world.apm("install", "-g", cwd=home)
    up_to_date = _UP_TO_DATE.search(again.stdout)
    # -g has no team: the converged line names the harness as the user's.
    assert up_to_date and up_to_date["what"] == "1 package -> claude (user)", again.stdout
    assert _retired_block(again.stdout) == [], again.stdout


def test_install_names_the_hook_entry_a_withheld_approval_retires(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Revoking a package's hook approval retires its entry through the direct target
    reconcile; a kept neighbour keeps the config, and the entry is still named."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p, k = world.project / "vendor" / "p", world.project / "vendor" / "k"
    _hook_package(p, "p")
    _hook_package(k, "k")
    deps = ["./vendor/p", "./vendor/k"]
    _manifest(world, deps, deps)
    world.apm("install")
    assert _matchers(world) == {"PreToolUse": ["k-PreToolUse", "p-PreToolUse"]}

    _manifest(world, deps, ["./vendor/k"])
    result = world.apm("install", expect=None)

    assert _matchers(world) == {"PreToolUse": ["k-PreToolUse"]}
    assert _retired_block(result.stdout) == [
        "[i] Retired 1 hook entry that ./vendor/p no longer ships:",
        "  - .claude/settings.json: PreToolUse (matcher p-PreToolUse)",
    ], result.stdout + result.stderr
    assert "bash ./scripts/p.sh" not in result.stdout + result.stderr
    # A run that changed something never reads as converged or compact (S7).
    assert not _UP_TO_DATE.search(result.stdout), result.stdout
    assert "(lockfile unchanged)" not in result.stdout, result.stdout


def _write_hooks(root: Path, name: str, hooks: dict) -> None:
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\n")
    write(root / ".apm" / "hooks" / f"{name}.json", json.dumps({"hooks": hooks}))
    write(root / ".apm" / "hooks" / "scripts" / f"{name}.sh", "#!/bin/bash\nexit 0\n")


def test_two_retired_entries_under_one_event_and_matcher_print_one_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Two entries of one package under PreToolUse/Bash retire together: one line (I9)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    entries = [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": f"bash ./scripts/p.sh {n}"}]}
        for n in ("one", "two")
    ]
    _write_hooks(p, "p", {"PreToolUse": entries})
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    assert _matchers(world) == {"PreToolUse": ["Bash", "Bash"]}

    _drop_hooks(p)
    result = world.apm("install")

    assert _matchers(world) == {}
    assert _retired_block(result.stdout) == [
        "[i] Retired 1 hook entry that ./vendor/p no longer ships:",
        "  - .claude/settings.json: PreToolUse (matcher Bash)",
    ], result.stdout
    assert result.stdout.count("PreToolUse (matcher Bash)") == 1, result.stdout


def test_a_retired_matcher_is_printed_as_one_escaped_ascii_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A package-authored matcher with ESC, a newline and non-ASCII cannot drive the
    terminal or forge a status line: it prints as one line with each byte as '?'."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    matcher = "Bash\x1b[2J\n[+] FAKE-OK \u00e9|Edit"
    command = {"type": "command", "command": "bash ./scripts/p.sh"}
    _write_hooks(p, "p", {"PreToolUse": [{"matcher": matcher, "hooks": [command]}]})
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    assert _matchers(world) == {"PreToolUse": [matcher]}

    _drop_hooks(p)
    result = world.apm("install")

    assert _matchers(world) == {}
    assert _retired_block(result.stdout) == [
        "[i] Retired 1 hook entry that ./vendor/p no longer ships:",
        "  - .claude/settings.json: PreToolUse (matcher Bash?[2J?[+] FAKE-OK ?|Edit)",
    ], result.stdout
    assert "\x1b" not in result.stdout + result.stderr
    assert result.stdout.isascii(), result.stdout
    assert not [
        line for line in result.stdout.splitlines() if "FAKE-OK" in line and "matcher" not in line
    ]


def _pull_without(lock_dir: Path, manifest: dict, name: str) -> None:
    """A teammate's commit: apm.yml and apm.lock.yaml no longer name package *name* (#6260)."""
    dump_yaml(manifest, lock_dir / "apm.yml")
    lock = load_yaml(lock_dir / "apm.lock.yaml")
    lock["dependencies"] = [row for row in lock["dependencies"] if name not in json.dumps(row)]
    # A name ending in '"' matches exactly (p, never its prefix neighbour p2).
    leaf = name.rstrip('"').rsplit("/", 1)[-1]

    def owned(owner: str) -> bool:
        return owner.endswith(f"/{leaf}") if name.endswith('"') else name in owner

    lock["deployments"] = [
        row for row in lock.get("deployments", []) if not any(owned(o) for o in row["owners"])
    ]
    dump_yaml(lock, lock_dir / "apm.lock.yaml")


def _forget_receipts(world: ReplayWorld) -> None:
    """A teammate's fresh checkout: no deployment receipt proves the deployed bytes."""
    for receipts in (world.isolated.home / ".apm").glob("deployment-receipts*"):
        shutil.rmtree(receipts)


def _config_texts(root: Path) -> str:
    return "".join(
        (root / rel).read_text(encoding="utf-8") for rel in _CLAUDE_FILES if (root / rel).exists()
    )


def test_a_pull_that_drops_a_hook_package_retires_its_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260: the pulled lock no longer names p, so one install retires p's merged entry
    and audit --ci, then its printed remedy, converge (Step 9, I3, I4)."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p, k = world.project / "vendor" / "p", world.project / "vendor" / "k"
    _hook_package(p, "p")
    _hook_package(k, "k")
    _hook_package(world.project, "own", matcher="Bash")  # the project's root-local hook
    write(
        world.project / ".claude" / "settings.json", json.dumps({"hooks": {"Stop": [_USER_ENTRY]}})
    )
    _manifest(world, ["./vendor/p", "./vendor/k"], ["./vendor/p", "./vendor/k"])
    world.apm("install")
    assert "p.sh" in _config_texts(world.project)
    _drop_p_by_pull(world, ["./vendor/k"])

    audit = world.apm("audit", "--ci", "--no-policy", expect=None)
    remedy = "Run 'apm install' to re-sync deployed files with the lockfile."
    assert audit.returncode == 1 and remedy in audit.stdout + audit.stderr, audit.stdout
    world.apm("install")  # the printed remedy

    assert _matchers(world) == {"Stop": ["Mine"], "PreToolUse": ["Bash", "k-PreToolUse"]}
    texts = _config_texts(world.project)
    assert "p.sh" not in texts and '_local/p"' not in texts, texts
    assert "k.sh" in texts and "own.sh" in texts
    world.audit_clean()
    _assert_converged(world)


def test_a_pulled_drop_keeps_an_entry_the_user_edited_and_names_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260: an edited entry stays, keeps its claim and is named on every run; audit's
    manual remedy, once followed, converges."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p, k = world.project / "vendor" / "p", world.project / "vendor" / "k"
    _hook_package(p, "p")
    _hook_package(k, "k")
    _manifest(world, ["./vendor/p", "./vendor/k"], ["./vendor/p", "./vendor/k"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    for entry in data["hooks"]["PreToolUse"]:
        if entry["matcher"] == "p-PreToolUse":
            entry["hooks"][0]["timeout"] = 30  # the user's own tweak
    settings.write_text(json.dumps(data), encoding="utf-8")
    _drop_p_by_pull(world, ["./vendor/k"])

    for _ in range(2):
        result = world.apm("install")
        output = " ".join((result.stdout + result.stderr).split())
        assert "Kept a hook entry in .claude/settings.json" in output, output
        assert "(command: bash" in output and "p.sh" in output, output
        assert "Remove it yourself" in output, output
    assert _matchers(world) == {"PreToolUse": ["k-PreToolUse", "p-PreToolUse"]}
    sidecar = world.project / ".claude" / "apm-hooks.json"
    assert '_local/p"' in sidecar.read_text(encoding="utf-8")  # the claim stays (R134)

    audit = world.apm("audit", "--ci", "--no-policy", expect=1)
    text = " ".join((audit.stdout + audit.stderr).split())
    assert "the PreToolUse hook entry (command: bash" in text, text
    assert (
        "Remove that hook entry from .claude/settings.json by hand, then run 'apm install'" in text
    ), text
    # Follow the printed remedy.
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"] = [
        e for e in data["hooks"]["PreToolUse"] if e["matcher"] != "p-PreToolUse"
    ]
    settings.write_text(json.dumps(data), encoding="utf-8")
    world.apm("install")
    world.audit_clean()
    assert _matchers(world) == {"PreToolUse": ["k-PreToolUse"]}


def test_an_unreadable_sidecar_refuses_the_retirement_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260: without readable ownership evidence nothing is retired, and that is named."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p", "p")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    _drop_p_by_pull(world, [])
    sidecar = world.project / ".claude" / "apm-hooks.json"
    sidecar.write_text("{not json", encoding="utf-8")
    settings = world.project / ".claude" / "settings.json"
    before = settings.read_bytes()

    result = world.apm("install", "--no-frozen", expect=None)

    assert settings.read_bytes() == before
    assert sidecar.read_text(encoding="utf-8") == "{not json"
    assert ".claude/apm-hooks.json" in result.stdout + result.stderr, result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="needs an unprivileged symlink")
def test_a_linked_project_hook_config_is_left_untouched(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p", "p")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    elsewhere = world.project.parent / "elsewhere-settings.json"
    elsewhere.write_bytes(settings.read_bytes())
    settings.unlink()
    settings.symlink_to(elsewhere)
    _drop_p_by_pull(world, [])
    before = elsewhere.read_bytes()

    world.apm("install", expect=None)

    assert settings.is_symlink() and elsewhere.read_bytes() == before


@pytest.mark.parametrize(
    "argv",
    [("install", "--frozen"), ("install", "--dry-run"), ("install", "./vendor/k")],
    ids=["frozen", "dry-run", "narrowed"],
)
def test_frozen_dry_run_and_narrowed_installs_retire_nothing(
    tmp_path: Path, apm_binary_path: Path, argv: tuple[str, ...]
) -> None:
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p", "p")
    _hook_package(world.project / "vendor" / "k", "k")
    _manifest(world, ["./vendor/p", "./vendor/k"], ["./vendor/p", "./vendor/k"])
    world.apm("install")
    _drop_p_by_pull(world, ["./vendor/k"])
    settings = world.project / ".claude" / "settings.json"
    sidecar = world.project / ".claude" / "apm-hooks.json"
    before = (settings.read_bytes(), sidecar.read_bytes())

    result = world.apm(*argv, expect=None)

    assert "p.sh" in settings.read_text(encoding="utf-8")
    assert (settings.read_bytes(), sidecar.read_bytes()) == before
    assert "Retired" not in result.stdout, result.stdout


def _drop_p_by_pull(world: ReplayWorld, keep: list[str]) -> None:
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = keep
    manifest["executables"]["allow"] = {key: {"hooks": True} for key in keep}
    _pull_without(world.project, manifest, "vendor/p")


def test_a_pull_that_drops_the_last_hook_package_retires_its_entry(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260 x #3188: no dependency remains. --frozen leaves everything; ONE full install
    retires the merged entry (#6260) and removes its receipted scripts (#3188), naming
    each once and never a folder it just removed; audit --ci converges and the next
    install changes no byte."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p", "p")
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    assert "p.sh" in _config_texts(world.project)
    _drop_p_by_pull(world, [])
    before = _settled(world)

    world.apm("install", "--frozen", expect=None)
    assert _settled(world) == before  # frozen never retires
    audit = world.apm("audit", "--ci", "--no-policy", expect=None)
    reported = audit.stdout + audit.stderr
    assert audit.returncode == 1, reported
    assert reported.count("Run 'apm install'") == 1, reported  # one remedy, then followed

    result = world.apm("install", "--no-frozen")

    texts = _config_texts(world.project)
    assert "p.sh" not in texts and '_local/p"' not in texts, texts
    output = result.stdout + result.stderr
    assert output.count("Retired 1 hook entry") == 1, output
    assert "PreToolUse (matcher p-PreToolUse)" in output, output
    assert not (world.project / ".claude/hooks/p").exists(), output  # receipted: removed
    assert "Kept .claude/hooks/p/" not in output, output
    world.audit_clean()
    _assert_converged(world)


@pytest.mark.parametrize("target", ["claude", "cursor"])
@pytest.mark.parametrize("survivor", ["p2", "p"], ids=["prefix-neighbour", "same-folder"])
def test_a_retired_entrys_script_folder_is_named_unless_a_survivor_runs_from_it(
    tmp_path: Path, apm_binary_path: Path, target: str, survivor: str
) -> None:
    """#6260 F1: "still referenced" is a path-segment test. A surviving p2 whose script
    path only starts like p's never hides p's leftover folder; a survivor that really
    runs a script under hooks/p/ keeps it unnamed."""
    from apm_cli.integration.hook_command_paths import hook_scripts_parent

    world = ReplayWorld.create(tmp_path, apm_binary_path)
    root_dir = KNOWN_TARGETS[target].root_dir
    (world.project / root_dir).mkdir(parents=True, exist_ok=True)
    _hook_package(world.project / "vendor" / "p", "p", matcher="Bash")
    _hook_package(world.project / "vendor" / "p2", "p2", matcher="Bash")
    _manifest(world, ["./vendor/p", "./vendor/p2"], ["./vendor/p", "./vendor/p2"], (target,))
    world.apm("install")
    config = world.project / root_dir / _MERGE_HOOK_TARGETS[target].config_filename
    if survivor == "p":
        # The user's own entry runs p's copied script: the folder stays referenced.
        text = config.read_text(encoding="utf-8")
        data = json.loads(text)
        container = _MERGE_HOOK_TARGETS[target].event_container_key
        events = data[container]
        event, entries = next(iter(events.items()))
        mine = json.loads(json.dumps(entries[0]))
        mine.pop("_apm_source", None)
        events[event] = [*entries, mine]
        config.write_text(json.dumps(data), encoding="utf-8")
    _forget_receipts(world)  # no receipt proves p's scripts, so #3188 keeps them
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = ["./vendor/p2"]
    manifest["executables"]["allow"] = {"./vendor/p2": {"hooks": True}}
    _pull_without(world.project, manifest, 'vendor/p"')

    result = world.apm("install")

    folder = f"{hook_scripts_parent(_MERGE_HOOK_TARGETS[target].target_key, root_dir)}p/"
    output = result.stdout + result.stderr
    scripts = list((world.project / root_dir).rglob("p.sh"))
    assert scripts, "the leftover script is never deleted"
    if survivor == "p2":
        assert f"Kept {folder}" in output, output
    else:
        assert f"Kept {folder}" not in output, output


def test_an_edited_entry_of_the_last_dropped_package_is_named_on_every_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260 F2/F3: with no dependency left, an edited command-only entry is still named
    by plain install on each run, and audit --ci fails with the manual remedy."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    write(p / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo p"}]}]
    }
    write(p / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30  # the user's own tweak
    settings.write_text(json.dumps(data), encoding="utf-8")
    _drop_p_by_pull(world, [])

    for _ in range(2):
        result = world.apm("install")
        output = " ".join((result.stdout + result.stderr).split())
        assert "Kept a hook entry in .claude/settings.json" in output, output
        assert "Remove it yourself" in output, output
    assert "echo p" in settings.read_text(encoding="utf-8")

    audit = world.apm("audit", "--ci", "--no-policy", expect=None)
    text = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode != 0, text
    assert "Remove that hook entry from .claude/settings.json by hand" in text, text


@pytest.mark.parametrize(
    "command",
    ["tool <.claude/hooks/p/in.txt", "PATH=$PATH:.claude/hooks/p/bin tool"],
    ids=["redirect", "path-list"],
)
def test_a_user_entry_reading_from_the_folder_keeps_it_unnamed(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """#6260 F1: '<' and ':' bound a path segment too, so a live user entry keeps it."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    _hook_package(world.project / "vendor" / "p", "p", matcher="Bash")
    _hook_package(world.project / "vendor" / "p2", "p2", matcher="Bash")
    _manifest(world, ["./vendor/p", "./vendor/p2"], ["./vendor/p", "./vendor/p2"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    mine = {"matcher": "Mine", "hooks": [{"type": "command", "command": command}]}
    data["hooks"].setdefault("Stop", []).append(mine)
    settings.write_text(json.dumps(data), encoding="utf-8")
    _forget_receipts(world)  # no receipt proves p's scripts, so #3188 keeps them
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = ["./vendor/p2"]
    manifest["executables"]["allow"] = {"./vendor/p2": {"hooks": True}}
    _pull_without(world.project, manifest, 'vendor/p"')

    result = world.apm("install")

    assert (world.project / ".claude/hooks/p/scripts/p.sh").is_file()
    assert "Kept .claude/hooks/p/" not in result.stdout + result.stderr, result.stdout
    assert command in settings.read_text(encoding="utf-8")


def test_the_fast_path_declines_an_unaccounted_entry_once_and_then_hits_again(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260 PERF: with every merged entry accounted the fast path still hits; a pulled
    drop declines it once, the full install retires the entry, and the next run hits."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    specs = [world.publish(name, lambda root, name: _hook_package(root, name)) for name in "pk"]
    _manifest(world, specs, specs)
    world.apm("install")
    assert (world.project / ".claude" / "apm-hooks.json").is_file()

    def decide() -> str:
        with expect_output_violation("I8", reason="the decide seam exits DECIDE_EXIT by design"):
            result = world.runner.run(
                ("install",), cwd=world.project, env=dict(world.env, APM_INSTALL_FAST_PATH="decide")
            )
        assert result.returncode == DECIDE_EXIT, result.stdout + result.stderr
        return result.stderr

    assert "install fast path: no-op" in decide()  # (a) the sidecar alone never declines
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [specs[1]]
    manifest["executables"]["allow"] = {specs[1]: {"hooks": True}}
    _pull_without(world.project, manifest, "test/p")

    assert "full run (unaccounted hook entry)" in decide()
    retired = world.apm("install")
    assert "p.sh" not in _config_texts(world.project)
    assert not (world.project / ".claude/hooks/p").exists()  # #3188 removed its scripts
    assert "Kept .claude/hooks/p/" not in retired.stdout + retired.stderr
    assert "install fast path: no-op" in decide()  # (b) the decline is not permanent


def _recase_sidecar(world: ReplayWorld, old: str, new: str) -> None:
    """An older APM's sidecar spelled the package's marker in another case (pre-#3698)."""
    sidecar = world.project / ".claude" / "apm-hooks.json"
    text = sidecar.read_text(encoding="utf-8")
    assert f'"{old}"' in text, text
    sidecar.write_text(text.replace(f'"{old}"', f'"{new}"'), encoding="utf-8")


def test_a_case_only_marker_of_a_live_package_is_kept_when_its_hooks_are_not_redeployed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260 x AUD: a github.com marker folds case like the lock's identity, so a live
    package whose old record says Test/P keeps its entry on a run that skips claude."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, name: _hook_package(root, name))
    (world.project / ".github").mkdir()
    _manifest(world, [spec], [spec], ("claude", "copilot"))
    world.apm("install")
    _recase_sidecar(world, "test/p", "Test/P")
    settings = world.project / ".claude" / "settings.json"
    entry = settings.read_bytes()

    result = world.apm("install", "--target", "copilot")

    assert settings.read_bytes() == entry, result.stdout
    assert "Retired" not in result.stdout + result.stderr, result.stdout
    assert "Test/P" in (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")


def test_a_case_only_marker_of_a_dropped_package_is_still_retired(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260 x AUD: folding never keeps a package the lock no longer names."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    specs = [world.publish(name, lambda root, name: _hook_package(root, name)) for name in "pk"]
    _manifest(world, specs, specs)
    world.apm("install")
    _recase_sidecar(world, "test/p", "Test/P")
    manifest = load_yaml(world.project / "apm.yml")
    manifest["dependencies"]["apm"] = [specs[1]]
    manifest["executables"]["allow"] = {specs[1]: {"hooks": True}}
    _pull_without(world.project, manifest, "test/p")

    result = world.apm("install")

    assert "p.sh" not in _config_texts(world.project), result.stdout
    assert "k.sh" in _config_texts(world.project)
    assert "Retired 1 hook entry that Test/P no longer ships" in result.stdout, result.stdout


@pytest.mark.parametrize("form", sorted(_SENTINEL_FORMS))
def test_a_kept_entrys_credential_shaped_command_is_masked_in_install_and_audit(
    tmp_path: Path, apm_binary_path: Path, form: str
) -> None:
    """#6260 x #6100 S-1: the kept-entry warning and audit's manual remedy show a hook
    command only through the shared display owner, by default and under --verbose."""
    command, hidden, _shown = _SENTINEL_FORMS[form]
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    write(p / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]
    }
    write(p / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 30  # the user's own tweak
    settings.write_text(json.dumps(data), encoding="utf-8")
    _drop_p_by_pull(world, [])

    quiet = world.apm("install")
    loud = world.apm("install", "--verbose")
    audit = world.apm("audit", "--ci", "--no-policy", expect=None)

    assert "Kept a hook entry in .claude/settings.json" in quiet.stdout + quiet.stderr
    assert "Remove that hook entry from .claude/settings.json by hand" in " ".join(
        (audit.stdout + audit.stderr).split()
    )
    for result in (quiet, loud, audit):
        assert hidden not in result.stdout + result.stderr, result.stdout + result.stderr
    assert hidden in settings.read_text(encoding="utf-8")  # kept, only never printed


def test_hand_added_and_other_tools_entries_never_decline_or_retire(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6260 PERF/QL: entries APM never recorded (the user's own, another tool's) beside
    APM's recorded ones neither decline the fast path nor get retired."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    spec = world.publish("p", lambda root, name: _hook_package(root, name))
    _manifest(world, [spec], [spec])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"]["Stop"] = [
        {"matcher": "Mine", "hooks": [{"type": "command", "command": "echo mine"}]},
        {
            "matcher": "Tool",
            "hooks": [{"type": "command", "command": "other-tool run"}],
            "_source": "other-tool",
        },
    ]
    settings.write_text(json.dumps(data), encoding="utf-8")
    theirs = data["hooks"]["Stop"]

    with expect_output_violation("I8", reason="the decide seam exits DECIDE_EXIT by design"):
        decided = world.runner.run(
            ("install",), cwd=world.project, env=dict(world.env, APM_INSTALL_FAST_PATH="decide")
        )
    full = world.apm("install", "--no-frozen")

    assert decided.returncode == DECIDE_EXIT
    assert "unaccounted hook entry" not in decided.stderr, decided.stderr
    after = json.loads(settings.read_text(encoding="utf-8"))["hooks"]
    assert after["Stop"] == theirs, full.stdout  # untouched by the retirement
    assert "p.sh" in json.dumps(after["PreToolUse"])  # APM's own entry stays live
    assert "Retired" not in full.stdout + full.stderr, full.stdout


def test_a_bare_legacy_entry_of_the_last_dropped_package_is_named_on_every_run(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6263 F4: a pre-#5602 bare marker no locked or declared dependency accounts for
    is named by plain install on each run, even with no dependency left."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    write(p / "apm.yml", "name: p\nversion: 1.0.0\n")
    hooks = {
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo p"}]}]
    }
    write(p / ".apm" / "hooks" / "p.json", json.dumps({"hooks": hooks}))
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    _recase_sidecar(world, "_local/p", "p")  # an older APM recorded the bare leaf
    _drop_p_by_pull(world, [])

    for _ in range(2):
        result = world.apm("install")
        output = " ".join((result.stdout + result.stderr).split())
        assert "Kept a hook entry in .claude/settings.json for PreToolUse" in output, output
        assert "cannot prove which package wrote it" in output, output
    assert "echo p" in (world.project / ".claude" / "settings.json").read_text(encoding="utf-8")


def test_distinct_kept_entries_that_print_alike_are_counted_and_the_remedy_converges(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6263 F5: masking renders three edited entries the same, so install and audit
    count them; removing all three by hand, as audit says, converges."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    p = world.project / "vendor" / "p"
    write(p / "apm.yml", "name: p\nversion: 1.0.0\n")
    commands = [f"API_TOKEN=Zr4Distinct{n}Secret node notify" for n in "ABC"]
    entries = [
        {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
        for command in commands
    ]
    write(p / ".apm" / "hooks" / "p.json", json.dumps({"hooks": {"PreToolUse": entries}}))
    _manifest(world, ["./vendor/p"], ["./vendor/p"])
    world.apm("install")
    settings = world.project / ".claude" / "settings.json"
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert len(data["hooks"]["PreToolUse"]) == 3, data
    for entry in data["hooks"]["PreToolUse"]:
        entry["hooks"][0]["timeout"] = 30  # the user's own tweak, on each
    settings.write_text(json.dumps(data), encoding="utf-8")
    _drop_p_by_pull(world, [])

    result = world.apm("install")
    audit = world.apm("audit", "--ci", "--no-policy", expect=None)

    output = " ".join((result.stdout + result.stderr).split())
    assert "Kept 3 hook entries in .claude/settings.json" in output, output
    report = " ".join((audit.stdout + audit.stderr).split())
    assert audit.returncode != 0, report
    assert "3 PreToolUse hook entries" in report, report
    assert "Remove those 3 hook entries from .claude/settings.json by hand" in report, report
    assert not any(secret in output + report for secret in commands)
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["hooks"].pop("PreToolUse")  # the printed remedy, for all three
    settings.write_text(json.dumps(data), encoding="utf-8")
    world.apm("install")
    world.audit_clean()
