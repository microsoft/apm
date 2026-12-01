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

from apm_cli.integration.cleanup_verdict import KEPT_FILE_NEXT_STEP
from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._install_audit_replay_kit import ReplayWorld, lock_bytes, write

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
    world.apm("install")

    assert _matchers(world) == {"PostToolUse": ["Mine"], "PreToolUse": ["p-PreToolUse"]}
    sidecar = (world.project / ".claude" / "apm-hooks.json").read_text(encoding="utf-8")
    assert "PostToolUse" not in sidecar, sidecar
    _assert_converged(world)


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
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
            "[x] Refusing deployment through a symlinked path component: .claude/settings.json. "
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
