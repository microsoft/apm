"""Hook cleanup never reads or writes through a linked merged hook config (#5181, #5541).

PROMISE: P-INV-I5 -- each command writes only its declared write set: cleanup
applies the same link policy as merge, so a project config path that is a link
is kept, named and reported as incomplete cleanup, and the link's target is
unchanged (source: #5181 scope record; #5541 cleanup link policy).
PROMISE: P-LAW-transaction.failed_command_preserves_state -- a refused uninstall
keeps the package's declaration and lock row (byte-identical), so a retry after
the link is resolved completes the removal (source: #5593 scope record; #4851).
CELL: OP=uninstall SRC=local PRIM=hook(merged) SCOPE=project TGT=claude
      CONFIG=link-to-outside-file
"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration.test_hook_config_special_file_lifecycle import (
    _config_rel,
    _full_state,
    _hook_package,
    _manifest,
    _world,
)
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-INV-I5", "P-INV-I7", "P-INV-I8", "P-LAW-transaction.failed_command_preserves_state"
    ),
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
]

_INSTALL = ("install", "--parallel-downloads", "0")
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="needs a FIFO or file modes")
_USER_ENTRY = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo user"}]}


def _describe(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def _commands(config: Path) -> list[str]:
    data = json.loads(config.read_text(encoding="utf-8"))
    return [
        hook["command"]
        for entries in data.get("hooks", {}).values()
        for entry in entries
        for hook in entry.get("hooks", [])
    ]


def _tree(root: Path) -> dict[str, bytes]:
    """Every file under *root* (apm.yml, lock, apm_modules, deployed), a link as its text."""
    return {
        path.relative_to(root).as_posix(): (
            b"link:" + os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
        )
        for path in sorted(root.rglob("*"))
        if path.is_symlink() or path.is_file()
    }


def _tree_without(root: Path, rel: str) -> dict[str, bytes]:
    """:func:`_tree` minus the unreadable config itself (a FIFO or a 0-mode file)."""
    tree: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        shown = path.relative_to(root).as_posix()
        if shown == rel or shown.startswith(f"{rel}/"):
            continue
        if path.is_symlink():
            tree[shown] = b"link:" + os.readlink(path).encode()
        elif path.is_file():
            tree[shown] = path.read_bytes()
    return tree


def _state(consumer: Path) -> dict[str, bytes]:
    """The durable files a refused uninstall must not change (#5593)."""
    return {
        name: (consumer / name).read_bytes()
        for name in ("apm.yml", "apm.lock.yaml", ".claude/apm-hooks.json")
        if (consumer / name).exists()
    }


def test_refused_uninstall_keeps_the_package_and_a_retry_removes_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5593: a refused uninstall changes nothing; after fixing the link a retry completes.

    Half 1: exit 1, apm.yml and apm.lock.yaml byte-identical, the link unchanged,
    the message names the path. Half 2: replace the link with a regular file and
    run uninstall again: exit 0, declaration, lock row and entry gone, user entry
    kept, and a further install converges (I2).
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "scenario", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=("claude",))
    sources.add_hook(
        package,
        "gate",
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo pkg"}]}
                ]
            }
        },
    )
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", dependencies=({"path": str(package.root)},), targets=("claude",)
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(_INSTALL, scenario_id="install", cwd=consumer.root, env=environment)
    assert installed.returncode == 0, _describe(installed)

    config = consumer.root / ".claude" / "settings.json"
    assert "echo pkg" in _commands(config), config.read_text(encoding="utf-8")
    outside = isolated.root / "outside" / "settings.json"
    outside.parent.mkdir()
    data = json.loads(config.read_text(encoding="utf-8"))
    data["hooks"].setdefault("PostToolUse", []).append(_USER_ENTRY)
    outside.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    config.unlink()
    config.symlink_to(outside)
    pointer = os.readlink(config)
    outside_before = outside.read_bytes()
    before = _state(consumer.root)
    snapshot = LifecycleStateSnapshot.capture(consumer.root, targets=("claude",))
    tree = _tree(consumer.root)
    assert str(package.root) in before["apm.yml"].decode("utf-8")

    # The dry run asks the same question and reports the same refusal.
    preview = runner.run(
        ("uninstall", str(package.root), "--dry-run"),
        scenario_id="dry-run",
        cwd=consumer.root,
        env=environment,
    )
    assert preview.returncode == 1, _describe(preview)
    shown = " ".join(preview.stdout.split())
    assert "Preserved managed hook path:" in shown and ".claude/settings.json" in shown, shown
    assert _tree(consumer.root) == tree, _describe(preview)

    # Half 1: the refused uninstall is a no-op on durable state.
    for attempt in ("uninstall", "uninstall-again"):  # a blind retry changes nothing either
        removed = runner.run(
            ("uninstall", str(package.root)),
            scenario_id=attempt,
            cwd=consumer.root,
            env=environment,
        )
        assert removed.returncode == 1, _describe(removed)
        assert _state(consumer.root) == before, _describe(removed)
        # I7: full state -- apm.yml, lockfile, ledger and every deployed file.
        assert LifecycleStateSnapshot.capture(consumer.root, targets=("claude",)) == snapshot
        assert _tree(consumer.root) == tree, _describe(removed)
        assert config.is_symlink() and os.readlink(config) == pointer, _describe(removed)
        assert outside.read_bytes() == outside_before
        text = " ".join(removed.stdout.split())
        assert "Preserved managed hook path:" in text and ".claude/settings.json" in text, text
        assert "managed hook cleanup is incomplete" in text, text
        for stream in (removed.stdout, removed.stderr):
            assert stream.isascii(), _describe(removed)

    # Half 2: resolve the link, then the same command completes the removal.
    config.unlink()
    config.write_bytes(outside_before)
    repaired = runner.run(
        ("uninstall", str(package.root)), scenario_id="retry", cwd=consumer.root, env=environment
    )
    assert repaired.returncode == 0, _describe(repaired)
    commands = _commands(config)
    assert "echo pkg" not in commands, config.read_text(encoding="utf-8")
    assert "echo user" in commands, config.read_text(encoding="utf-8")
    assert str(package.root) not in (consumer.root / "apm.yml").read_text(encoding="utf-8")
    lock_path = consumer.root / "apm.lock.yaml"
    # The last dependency gone, uninstall may remove the emptied lockfile.
    lock = lock_path.read_text(encoding="utf-8") if lock_path.exists() else ""
    assert package.root.name not in lock, lock
    assert not config.is_symlink()
    assert outside.read_bytes() == outside_before
    converged = _state(consumer.root) | {"settings": config.read_bytes()}
    again = runner.run(_INSTALL, scenario_id="converge", cwd=consumer.root, env=environment)
    assert again.returncode == 0, _describe(again)
    assert _state(consumer.root) | {"settings": config.read_bytes()} == converged


def test_uninstall_of_a_merged_hook_package_completes_and_restores_the_config(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A regular merged hook config: uninstall exits 0 and leaves the pre-install state."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "plain", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=("claude",))
    sources.add_hook(
        package,
        "gate",
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo pkg"}]}
                ]
            }
        },
    )
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("claude",))
    config = consumer.root / ".claude" / "settings.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps({"hooks": {"PostToolUse": [_USER_ENTRY]}}, indent=2) + "\n", encoding="utf-8"
    )
    before = _tree(consumer.root)
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(
        ("install", str(package.root), "--parallel-downloads", "0"),
        scenario_id="install",
        cwd=consumer.root,
        env=environment,
    )
    assert installed.returncode == 0, _describe(installed)
    assert "echo pkg" in _commands(config)

    removed = runner.run(
        ("uninstall", str(package.root)),
        scenario_id="uninstall",
        cwd=consumer.root,
        env=environment,
    )

    assert removed.returncode == 0, _describe(removed)
    assert _commands(config) == ["echo user"], config.read_text(encoding="utf-8")
    after = _tree(consumer.root)
    # Full state: everything install added is gone; only apm.yml (its emptied
    # apm list), apm.lock.yaml, .gitignore and the rewritten config may differ.
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    sidecar = consumer.root / ".claude" / "apm-hooks.json"
    allowed = {"apm.yml", "apm.lock.yaml", ".gitignore", ".claude/settings.json"}
    if sidecar.exists():
        assert "_apm_source" not in sidecar.read_text(encoding="utf-8")
        allowed.add(".claude/apm-hooks.json")
    assert changed <= allowed, changed
    assert not [name for name in after if name.startswith(("apm_modules/", ".claude/hooks/"))]
    assert str(package.root) not in (consumer.root / "apm.yml").read_text(encoding="utf-8")
    for stream in (removed.stdout, removed.stderr):
        assert stream.isascii(), _describe(removed)


def _hooked_consumer(
    tmp_path: Path, apm_binary_path: Path, target: str = "claude", *, scripted: bool = False
):
    """A consumer with one hooked package installed for *target*: (runner, env, consumer, package).

    *scripted*: the hook runs a bundled script, so a retire must keep its claim (R94d/R134).
    """
    isolated = IsolatedApmEnvironment.create(tmp_path / "shape", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=(target,))
    command = "bash ./scripts/gate.sh" if scripted else "echo pkg"
    sources.add_hook(
        package,
        "gate",
        {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}
                ]
            }
        },
    )
    if scripted:
        script = package.root / ".apm" / "hooks" / "scripts" / "gate.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", dependencies=({"path": str(package.root)},), targets=(target,)
    )
    (consumer.root / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(_INSTALL, scenario_id="install", cwd=consumer.root, env=environment)
    assert installed.returncode == 0, _describe(installed)
    return runner, environment, consumer, package


@pytest.mark.parametrize("target", ["antigravity", "claude"])
def test_an_unreadable_hook_config_refuses_uninstall_before_any_change(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """#5663 (R93): a merged hook config that does not parse stops uninstall first.

    It used to remove the package's other files, its apm_modules copy, apm.yml's
    declaration and lock row, then exit 1 with incomplete hook cleanup. Now the
    preflight names the config once with a remedy, exits 1 (as shipped) and
    changes nothing, the dry run included; the printed next step completes it.
    """
    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    runner, environment, consumer, package = _hooked_consumer(tmp_path, apm_binary_path, target)
    rel = f"{KNOWN_TARGETS[target].root_dir}/{_MERGE_HOOK_TARGETS[target].config_filename}"
    config = consumer.root / rel
    deployed = config.read_bytes()
    assert b"echo pkg" in deployed, deployed
    config.write_text('{"hooks": {', encoding="utf-8")  # truncated: not JSON
    tree = _tree(consumer.root)

    for argv in (("uninstall", str(package.root), "--dry-run"), ("uninstall", str(package.root))):
        result = runner.run(argv, scenario_id="uninstall", cwd=consumer.root, env=environment)
        text = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 1, _describe(result)
        assert "Traceback" not in text, text
        # #5609 / I9 (R126 rebind to B2b-2's one block): the parse owner names the config
        # in one line, one remedy for the block, one refusal.
        assert text.count(f"Refusing to change {rel}: it is not valid JSON") == 1, text
        assert "Preserved managed hook path:" not in text, text
        assert text.count("Repair each hook config named above") == 1, text
        assert text.count("Uninstall refused before any change.") == 1, text
        assert _tree(consumer.root) == tree, _describe(result)  # apm_modules, apm.yml, lock

    config.write_bytes(deployed)  # the printed next step: repair it, then rerun
    removed = runner.run(
        ("uninstall", str(package.root)), scenario_id="retry", cwd=consumer.root, env=environment
    )
    assert removed.returncode == 0, _describe(removed)
    assert str(package.root) not in (consumer.root / "apm.yml").read_text(encoding="utf-8")
    # APM created the config for this one entry, so a full removal retires the file.
    assert not config.exists(), config.read_bytes()


@pytest.mark.parametrize("broken", ["apm-hooks.json", "settings.json"])
def test_a_non_object_hook_file_is_refused_by_name(
    tmp_path: Path, apm_binary_path: Path, broken: str
) -> None:
    """A `[]` sidecar or config never crashes uninstall. A user config is refused by name
    with nothing changed (#5609); APM's own `[]` record is no refusal (R-kept, QL): the
    package goes, its unprovable entry and the record stay, the record named once (I9)."""
    runner, environment, consumer, package = _hooked_consumer(tmp_path, apm_binary_path)
    (consumer.root / ".claude" / broken).write_text("[]\n", encoding="utf-8")
    tree = _tree(consumer.root)
    config_bytes = (consumer.root / ".claude" / "settings.json").read_bytes()

    for argv in (("uninstall", str(package.root), "--dry-run"), ("uninstall", str(package.root))):
        result = runner.run(argv, scenario_id="uninstall", cwd=consumer.root, env=environment)
        text = " ".join((result.stdout + result.stderr).split())
        assert "Traceback" not in text, text
        if broken == "settings.json":  # the user config's parse owner names it (R126, #5609)
            assert result.returncode == 1, _describe(result)
            refusal = (
                "Refusing to change .claude/settings.json: it is not a JSON object "
                "(root: found an array). APM left the file unchanged. Fix or remove "
                ".claude/settings.json, then re-run."
            )
            assert text.count(refusal) == 1, text
            assert "Preserved managed hook path" not in text, text
            assert _tree(consumer.root) == tree, _describe(result)
            continue
        assert result.returncode == 0, _describe(result)  # APM's own record: kept, named once
        assert "Preserved managed hook path" not in text, text
        if "--dry-run" in argv:
            assert _tree(consumer.root) == tree, _describe(result)
            continue
        warned = [part for part in text.split("[!]")[1:] if "apm-hooks.json" in part]
        assert len(warned) == 1, text
        assert str(package.root) not in (consumer.root / "apm.yml").read_text(encoding="utf-8")
        assert (consumer.root / ".claude" / "settings.json").read_bytes() == config_bytes
        assert (consumer.root / ".claude" / "apm-hooks.json").read_text("utf-8") == "[]\n"


_PRUNE_CELLS = [  # pairwise: every target and every unreadable shape once (R171a)
    ("claude", "malformed"),
    ("cursor", "directory"),
    pytest.param("gemini", "fifo", marks=_POSIX_ONLY),
    pytest.param("antigravity", "unreadable", marks=_POSIX_ONLY),
]


def _make_unreadable(config: Path, shape: str) -> None:
    if shape == "malformed":
        config.write_text('{"hooks": {', encoding="utf-8")
    elif shape == "directory":
        config.unlink()
        config.mkdir()
    elif shape == "fifo":
        config.unlink()
        os.mkfifo(config)
    else:
        config.chmod(0)


def _repair(config: Path, shape: str, deployed: bytes) -> None:
    if shape == "directory":
        config.rmdir()
    elif shape == "fifo":
        config.unlink()
    else:
        config.chmod(0o644)
    config.write_bytes(deployed)


@pytest.mark.parametrize(("target", "shape"), _PRUNE_CELLS)
def test_prune_refuses_an_unreadable_hook_config_before_any_change(
    tmp_path: Path, apm_binary_path: Path, target: str, shape: str
) -> None:
    """R171a (#5663 amendment): prune runs uninstall's hook preflight before any change.

    It used to delete the orphan's hook scripts, leave the unreadable config's
    entries pointing at them, and never retire those entries after a repair.
    Now: exit 1, the config named once with a remedy, the tree byte-identical;
    after the repair prune completes and no hook entry points at a missing script.
    """
    import yaml

    from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS

    isolated = IsolatedApmEnvironment.create(tmp_path / "prune", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=(target,))
    sources.add_hook(
        package,
        "gate",
        {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": "bash ./scripts/gate.sh"}],
                    }
                ]
            }
        },
    )
    script_source = package.root / ".apm" / "hooks" / "scripts" / "gate.sh"
    script_source.parent.mkdir(parents=True, exist_ok=True)
    script_source.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", dependencies=({"path": str(package.root)},), targets=(target,)
    )
    (consumer.root / KNOWN_TARGETS[target].root_dir).mkdir(parents=True, exist_ok=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(_INSTALL, scenario_id="install", cwd=consumer.root, env=environment)
    assert installed.returncode == 0, _describe(installed)
    rel = f"{KNOWN_TARGETS[target].root_dir}/{_MERGE_HOOK_TARGETS[target].config_filename}"
    config = consumer.root / rel
    deployed = config.read_bytes()
    assert b"gate.sh" in deployed, deployed
    scripts = sorted(path for path in consumer.root.rglob("gate.sh") if path.is_file())
    assert scripts, "the hook script was not deployed"

    manifest = consumer.root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = []  # the package is now an orphan
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    _make_unreadable(config, shape)
    try:
        tree = _tree_without(consumer.root, rel)
        for attempt in ("prune", "prune-again"):  # a blind retry changes nothing either
            refused = runner.run(
                ("prune",), scenario_id=attempt, cwd=consumer.root, env=environment
            )
            text = " ".join((refused.stdout + refused.stderr).split())
            assert refused.returncode == 1, _describe(refused)
            assert "Traceback" not in text, text
            # I9 (R126 rebind to uninstall's one block): each config named in one line
            # (#5609's parse owner for malformed JSON, R1's reason for a special file),
            # one remedy for the block, one refusal.
            if shape == "malformed":
                named = f"Refusing to change {rel}: it is not valid JSON"
                assert "Preserved managed hook path:" not in text, text
            elif shape in ("directory", "fifo"):
                named = f"Preserved managed hook path: {rel}: it is not a regular file"
            else:
                named = f"Preserved managed hook path: {rel}"
            assert text.count(named) == 1 and text.count("Preserved managed hook path:") <= 1
            assert text.count("Repair each hook config named above") == 1, text
            assert "then run 'apm prune'" in text, text
            assert text.count("Prune refused before any change.") == 1, text
            assert _tree_without(consumer.root, rel) == tree, _describe(refused)
            if shape == "fifo":  # _tree_without drops the config: pin it (QL)
                assert stat.S_ISFIFO(config.lstat().st_mode)
    finally:
        _repair(config, shape, deployed)

    pruned = runner.run(("prune",), scenario_id="retry", cwd=consumer.root, env=environment)
    assert pruned.returncode == 0, _describe(pruned)
    left = config.read_text(encoding="utf-8") if config.exists() else ""
    assert "gate.sh" not in left, left  # no entry points at a missing script
    assert not any(path.exists() for path in scripts), scripts


def test_a_no_op_prune_ignores_an_unreadable_hook_config_it_would_not_change(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R171a scope: prune judges only configs holding the packages it removes."""
    runner, environment, consumer, _package = _hooked_consumer(tmp_path, apm_binary_path)
    config = consumer.root / ".claude" / "settings.json"
    config.write_text('{"hooks": {', encoding="utf-8")
    tree = _tree(consumer.root)

    result = runner.run(("prune",), scenario_id="prune", cwd=consumer.root, env=environment)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, _describe(result)
    assert "Preserved managed hook path" not in text and "refused" not in text, text
    assert _tree(consumer.root) == tree, _describe(result)


def test_without_a_lock_a_manifest_missing_its_version_still_uninstalls(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R132r boundary: with nothing locked, v0.39.2 removed the package and exited 0."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "nolock", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    manifest = isolated.work_root / "consumer" / "apm.yml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        "# project comment\nname: consumer\ndependencies:\n  apm:\n"
        "    - acme/gone # removed\n    - acme/kept # kept comment\n",
        encoding="utf-8",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))

    result = runner.run(
        ("uninstall", "acme/gone"), scenario_id="uninstall", cwd=manifest.parent, env=environment
    )

    text = manifest.read_text(encoding="utf-8")
    assert result.returncode == 0, _describe(result)
    assert "apm.yml is not valid" not in result.stdout + result.stderr, _describe(result)
    assert "acme/gone" not in text and "# kept comment" in text and "# project comment" in text
    assert not (manifest.parent / "apm.lock.yaml").exists()


def test_with_a_lock_an_unlocked_package_still_meets_the_invalid_manifest_refusal(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """R132r control: with a lock, v0.39.2 parsed apm.yml late for any removal and exited 1.

    A declared package with no lock row still makes a removal key, so the
    refusal applies as before, now with apm.yml and the lock unchanged.
    """
    import yaml

    runner, environment, consumer, _package = _hooked_consumer(tmp_path, apm_binary_path)
    unlocked = LocalPackageFactory(tmp_path / "unlocked").create("unlocked", targets=("claude",))
    manifest = consumer.root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"].append(str(unlocked.root))
    del data["version"]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    tree = _tree(consumer.root)

    result = runner.run(
        ("uninstall", str(unlocked.root)),
        scenario_id="uninstall",
        cwd=consumer.root,
        env=environment,
    )

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, _describe(result)
    assert text.count("apm.yml is not valid:") == 1, text
    assert _tree(consumer.root) == tree, _describe(result)


def test_a_user_scope_invalid_manifest_remedy_keeps_g(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The invalid-manifest refusal at -g tells the user to rerun with -g, nothing changed."""
    from apm_cli.utils.yaml_io import dump_yaml
    from tests.integration._install_audit_replay_kit import ReplayWorld

    world = ReplayWorld.create(tmp_path, apm_binary_path)
    home, user_dir = world.isolated.home, world.isolated.config_root
    sources = LocalPackageFactory(world.isolated.package_root)
    plain = sources.create("plain", targets=("claude",))
    sources.add_instruction(plain, "plain", '---\napplyTo: "**"\n---\nPlain.\n')
    package = plain.root
    dump_yaml(
        {
            "name": "me",
            "version": "1.0.0",
            "targets": ["claude"],
            "dependencies": {"apm": [str(package)]},
        },
        user_dir / "apm.yml",
    )
    world.apm("install", "-g", cwd=home)
    manifest = user_dir / "apm.yml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "includes: 42\n", "utf-8")
    tree = _tree(user_dir)

    refused = world.apm("uninstall", "-g", str(package), cwd=home, expect=1)

    text = " ".join((refused.stdout + refused.stderr).split())
    assert text.count("apm.yml is not valid:") == 1, text
    assert f"then run 'apm uninstall -g {package}'" in text, text
    assert _tree(user_dir) == tree, _describe(refused)


_INVALID = {  # valid YAML the schema rejects, and the reason uninstall prints
    "includes": (lambda text: text + "includes: 42\n", "'includes' must be 'auto'"),
    "no-version": (
        lambda text: "".join(
            line for line in text.splitlines(True) if not line.startswith("version:")
        ),
        "Missing required field 'version'",
    ),
}


@pytest.mark.parametrize("invalid", sorted(_INVALID))
def test_a_schema_invalid_manifest_is_refused_before_any_change(
    tmp_path: Path, apm_binary_path: Path, invalid: str
) -> None:
    """AUD (#5604): a YAML-valid apm.yml the schema rejects fails closed before any write.

    It used to resolve no hook targets, refuse nothing, then raise after editing
    apm.yml and the lock. Now: exit 1, one line naming apm.yml, nothing changed.
    The dry run names it once without a write. The printed next step (fix
    apm.yml, rerun uninstall) completes the removal.
    """
    runner, environment, consumer, package = _hooked_consumer(tmp_path, apm_binary_path)
    manifest = consumer.root / "apm.yml"
    valid = manifest.read_bytes()
    mutate, reason = _INVALID[invalid]
    manifest.write_text(mutate(valid.decode("utf-8")), encoding="utf-8")
    assert manifest.read_bytes() != valid
    tree = _tree(consumer.root)

    preview = runner.run(
        ("uninstall", str(package.root), "--dry-run"),
        scenario_id="dry-run",
        cwd=consumer.root,
        env=environment,
    )
    shown = " ".join((preview.stdout + preview.stderr).split())
    assert "Traceback" not in shown and shown.count("apm.yml is not valid:") == 1, shown
    assert "Uninstall would stop before any change." in shown, shown
    assert _tree(consumer.root) == tree, _describe(preview)

    for attempt in ("uninstall", "uninstall-again"):
        refused = runner.run(
            ("uninstall", str(package.root)),
            scenario_id=attempt,
            cwd=consumer.root,
            env=environment,
        )
        text = " ".join((refused.stdout + refused.stderr).split())
        assert refused.returncode == 1, _describe(refused)
        assert "Traceback" not in text and text.count("apm.yml is not valid:") == 1, text
        assert reason in text, text
        assert "Fix apm.yml, then run" in text and "Uninstall refused before any change." in text
        assert _tree(consumer.root) == tree, _describe(refused)

    manifest.write_bytes(valid)  # the printed next step
    removed = runner.run(
        ("uninstall", str(package.root)), scenario_id="retry", cwd=consumer.root, env=environment
    )
    assert removed.returncode == 0, _describe(removed)
    assert str(package.root) not in manifest.read_text(encoding="utf-8")
    config = consumer.root / ".claude" / "settings.json"
    # APM created the config for this one entry, so a full removal retires the file.
    assert not config.exists(), config.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "link",
    [
        "readable",
        pytest.param("unreadable", marks=_POSIX_ONLY),
        pytest.param("dangling", marks=_POSIX_ONLY),
    ],
)
def test_an_unrelated_linked_config_does_not_block_a_skill_only_prune(
    tmp_path: Path, apm_binary_path: Path, link: str
) -> None:
    """#5653 review: pruning an orphan that deployed no hook never stops on a linked
    .claude/settings.json APM recorded nothing in; the link and its target stay as is.
    QL: a link prune cannot read (no permission, dangling) may hold APM's entries, so
    it fails closed: exit 1, the link named once, nothing changed."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "prune", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("plain", targets=("claude",))
    sources.add_instruction(package, "plain", '---\napplyTo: "**"\n---\nPlain.\n')
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", dependencies=({"path": str(package.root)},), targets=("claude",)
    )
    (consumer.root / ".claude").mkdir(parents=True, exist_ok=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(_INSTALL, scenario_id="install", cwd=consumer.root, env=environment)
    assert installed.returncode == 0, _describe(installed)
    outside = isolated.root / "dotfiles" / "settings.json"
    outside.parent.mkdir()
    outside.write_text(json.dumps({"hooks": {"PostToolUse": [_USER_ENTRY]}}) + "\n", "utf-8")
    config = consumer.root / ".claude" / "settings.json"
    assert not (consumer.root / ".claude" / "apm-hooks.json").exists()
    if os.path.lexists(config):
        config.unlink()
    config.symlink_to(outside)
    pointer, kept = os.readlink(config), outside.read_bytes()
    manifest = consumer.root / "apm.yml"
    import yaml

    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"] = {"apm": []}
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    if link == "dangling":
        outside.unlink()
    elif link == "unreadable":
        outside.chmod(0)
    tree = _tree(consumer.root)

    try:
        pruned = runner.run(("prune",), scenario_id="prune", cwd=consumer.root, env=environment)
    finally:
        if link == "unreadable":
            outside.chmod(0o644)

    text = " ".join((pruned.stdout + pruned.stderr).split())
    if link != "readable":
        assert pruned.returncode == 1, _describe(pruned)
        line = f"Refusing to rewrite a linked hook config: .claude/settings.json -> {pointer}"
        assert text.count(line) == 1, text
        assert "nothing was changed" in text, text
        assert config.is_symlink() and os.readlink(config) == pointer
        assert _tree(consumer.root) == tree, _describe(pruned)
        if link == "unreadable":
            assert outside.read_bytes() == kept
        return
    assert pruned.returncode == 0, _describe(pruned)
    assert "Refusing to rewrite a linked hook config" not in text, text
    assert config.is_symlink() and os.readlink(config) == pointer
    assert outside.read_bytes() == kept
    lock = consumer.root / "apm.lock.yaml"
    assert not lock.exists() or "plain" not in lock.read_text(encoding="utf-8"), _describe(pruned)


_SHAPE_LINES = {
    "hooks-list": "it is not a JSON object ('hooks': found an array)",
    "marker-number": "it is not a valid hook config ('PreToolUse': found a non-text _apm_source)",
    "marker-object": "it is not a valid hook config ('PreToolUse': found a non-text _apm_source)",
}


def _break_shape(config: Path, shape: str) -> None:
    data = json.loads(config.read_text(encoding="utf-8"))
    if shape == "hooks-list":
        data["hooks"] = []
    else:  # the package's own entry carries a marker that is not text: never APM's
        data["hooks"]["PreToolUse"][0]["_apm_source"] = 5 if shape == "marker-number" else {}
    config.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _shape_refusal(shown: str, shape: str) -> str:
    return (
        f"Refusing to change {shown}: {_SHAPE_LINES[shape]}. APM left the file unchanged. "
        f"Fix or remove {shown}, then re-run."
    )


@pytest.mark.parametrize("op", ["uninstall", "retire"])
@pytest.mark.parametrize("shape", sorted(_SHAPE_LINES))
def test_a_malformed_hook_config_shape_is_one_named_decision(
    tmp_path: Path, apm_binary_path: Path, shape: str, op: str
) -> None:
    """QL (#5709): one shape owner for every cleanup reader. A non-object 'hooks' or a
    non-text _apm_source on the package's own entry is refused by name, ONE line in the
    project-relative spelling, never 'resync', the config byte-identical: uninstall
    refuses before any change (rc 1); an install that drops the package keeps the entry
    and names it (housekeeping, rc 0)."""
    runner, environment, consumer, package = _hooked_consumer(
        tmp_path, apm_binary_path, scripted=op == "retire"
    )
    config = consumer.root / ".claude" / "settings.json"
    sidecar = config.with_name("apm-hooks.json")
    _break_shape(config, shape)
    if op == "retire":
        manifest = consumer.root / "apm.yml"
        data = load_yaml(manifest)
        data["dependencies"] = {"apm": []}
        dump_yaml(data, manifest)
    before, tree = config.read_bytes(), _tree(consumer.root)
    scripts = {
        path.relative_to(consumer.root).as_posix(): path.read_bytes()
        for path in (consumer.root / ".claude" / "hooks").rglob("*")
        if path.is_file()
    }
    sidecar_bytes = sidecar.read_bytes() if sidecar.exists() else None

    argv = ("uninstall", str(package.root)) if op == "uninstall" else _INSTALL
    result = runner.run(argv, scenario_id=op, cwd=consumer.root, env=environment)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == (1 if op == "uninstall" else 0), _describe(result)
    assert text.count(_shape_refusal(".claude/settings.json", shape)) == 1, text
    assert str(config) not in text, text  # one relative spelling, never the absolute path
    assert "resync" not in text and "Traceback" not in text, text
    assert config.read_bytes() == before
    if op == "uninstall":
        assert _tree(consumer.root) == tree, _describe(result)
        return
    # S19 (QL A11): the kept entry keeps what it runs and its claim (R94d/R134), then I2.
    assert scripts, "the scripted hook deployed no script"
    lock_text = (consumer.root / "apm.lock.yaml").read_text(encoding="utf-8")
    for rel, data in scripts.items():
        assert (consumer.root / rel).read_bytes() == data, rel
        assert rel in lock_text, f"{rel} is no longer claimed in apm.lock.yaml"
    assert (sidecar.read_bytes() if sidecar.exists() else None) == sidecar_bytes
    settled = _tree(consumer.root)
    again = runner.run(_INSTALL, scenario_id="retire-again", cwd=consumer.root, env=environment)
    flat = " ".join((again.stdout + again.stderr).split())
    assert again.returncode == 0, _describe(again)
    assert flat.count(_shape_refusal(".claude/settings.json", shape)) == 1, flat
    assert _tree(consumer.root) == settled, _describe(again)


def test_user_uninstall_names_a_non_object_hooks_container(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The -g form of the 'hooks: []' refusal: ~/-relative, named once, nothing changed."""
    world = _world(tmp_path, apm_binary_path)
    home = world.isolated.home
    package = world.isolated.package_root / "p"
    _hook_package(package)
    _manifest(world.isolated.config_root / "apm.yml", str(package), "claude")
    world.apm("install", "-g", cwd=home)
    config = home / _config_rel("claude", user=True)
    _break_shape(config, "hooks-list")
    before = _full_state(home)

    result = world.apm("uninstall", str(package), "-g", cwd=home, expect=None)

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, text
    assert text.count(_shape_refusal(f"~/{_config_rel('claude', user=True)}", "hooks-list")) == 1, (
        text
    )
    assert "resync" not in text, text
    assert _full_state(home) == before


def test_an_unrelated_linked_config_does_not_block_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A linked .claude/settings.json holding no APM entry never stops an uninstall."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "unrelated", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("plain", targets=("claude",))
    sources.add_instruction(package, "plain", '---\napplyTo: "**"\n---\nPlain.\n')
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", dependencies=({"path": str(package.root)},), targets=("claude",)
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(_INSTALL, scenario_id="install", cwd=consumer.root, env=environment)
    assert installed.returncode == 0, _describe(installed)
    outside = isolated.root / "dotfiles" / "settings.json"
    outside.parent.mkdir()
    outside.write_text(json.dumps({"hooks": {"PostToolUse": [_USER_ENTRY]}}) + "\n", "utf-8")
    config = consumer.root / ".claude" / "settings.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    assert not (consumer.root / ".claude" / "apm-hooks.json").exists()
    if os.path.lexists(config):
        config.unlink()
    config.symlink_to(outside)
    pointer, kept = os.readlink(config), outside.read_bytes()

    removed = runner.run(
        ("uninstall", str(package.root)),
        scenario_id="uninstall",
        cwd=consumer.root,
        env=environment,
    )

    assert removed.returncode == 0, _describe(removed)
    assert config.is_symlink() and os.readlink(config) == pointer
    assert outside.read_bytes() == kept
    assert str(package.root) not in (consumer.root / "apm.yml").read_text(encoding="utf-8")


def _state_digest(root: Path) -> dict[str, object]:
    """Every path under *root*: a file's bytes, a link's pointer, else its file type."""
    import stat as _stat

    digest: dict[str, object] = {}
    for path in sorted(root.rglob("*")):
        mode = path.lstat().st_mode
        rel = path.relative_to(root).as_posix()
        if _stat.S_ISLNK(mode):
            digest[rel] = ("link", os.readlink(path))
        elif _stat.S_ISREG(mode):
            digest[rel] = path.read_bytes()
        else:
            digest[rel] = ("type", _stat.S_IFMT(mode))
    return digest


@pytest.mark.parametrize("kind", ["fifo", "linked", "unparseable"])
def test_uninstall_refuses_an_unreadable_config_on_a_dropped_target(
    tmp_path: Path, apm_binary_path: Path, kind: str
) -> None:
    """R1 (QL, binary twin of the CliRunner cell in test_hook_wipe_target_scope_e2e.py):
    codex is dropped from targets: while its config, which the sidecar says holds the
    removed package's entry, is a FIFO, a link or not JSON. Uninstall refuses through
    the one preflight owner: exit 1, the config on one line, one refusal line, and
    every path in the project (apm.yml, lock, config, scripts) unchanged."""
    if kind == "fifo" and not hasattr(os, "mkfifo"):
        pytest.skip("FIFOs need POSIX")
    import yaml

    isolated = IsolatedApmEnvironment.create(tmp_path / "r1", base_env=dict(os.environ))
    environment = isolated.subprocess_env()
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=("claude", "codex"))
    command = {"type": "command", "command": "bash ./scripts/gate.sh"}
    sources.add_hook(
        package, "gate", {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [command]}]}}
    )
    script = package.root / ".apm" / "hooks" / "scripts" / "gate.sh"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    consumer = LocalPackageFactory(isolated.work_root).create(
        "consumer", dependencies=({"path": str(package.root)},), targets=("claude", "codex")
    )
    for name in ("claude", "codex"):
        (consumer.root / KNOWN_TARGETS[name].root_dir).mkdir(parents=True, exist_ok=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),))
    installed = runner.run(_INSTALL, scenario_id="install", cwd=consumer.root, env=environment)
    assert installed.returncode == 0, _describe(installed)
    config = consumer.root / ".codex" / "hooks.json"
    assert b"gate.sh" in config.read_bytes(), _describe(installed)
    manifest = consumer.root / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["targets"] = ["claude"]  # codex is dropped; its config still holds the entry
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    if kind == "unparseable":
        config.write_text("{not json", encoding="utf-8")
    else:
        real = isolated.root / "outside-hooks.json"
        real.write_bytes(config.read_bytes())
        config.unlink()
        if kind == "fifo":
            os.mkfifo(config)
        else:
            config.symlink_to(real)
    before = _state_digest(consumer.root)

    result = runner.run(
        ("uninstall", str(package.root)),
        scenario_id="uninstall",
        cwd=consumer.root,
        env=environment,
    )

    text = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, _describe(result)
    lines = (result.stdout + result.stderr).splitlines()
    assert len([line for line in lines if ".codex/hooks.json" in line]) == 1, text
    assert text.count("Uninstall refused before any change.") == 1, text
    assert _state_digest(consumer.root) == before, _describe(result)
