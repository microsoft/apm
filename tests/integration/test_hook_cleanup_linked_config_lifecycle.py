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
from pathlib import Path

import pytest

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


def _hooked_consumer(tmp_path: Path, apm_binary_path: Path):
    """A consumer with one hooked package installed for claude: (runner, env, consumer, package)."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "shape", base_env=dict(os.environ))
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
    return runner, environment, consumer, package


@pytest.mark.parametrize("broken", ["apm-hooks.json", "settings.json"])
def test_a_non_object_hook_file_is_refused_by_name(
    tmp_path: Path, apm_binary_path: Path, broken: str
) -> None:
    """A `[]` sidecar or config never crashes uninstall: refused by name, nothing changed."""
    runner, environment, consumer, package = _hooked_consumer(tmp_path, apm_binary_path)
    (consumer.root / ".claude" / broken).write_text("[]\n", encoding="utf-8")
    tree = _tree(consumer.root)

    for argv in (("uninstall", str(package.root), "--dry-run"), ("uninstall", str(package.root))):
        result = runner.run(argv, scenario_id="uninstall", cwd=consumer.root, env=environment)
        text = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 1, _describe(result)
        assert "Traceback" not in text, text
        if broken == "settings.json":  # the user config's parse owner names it (R126, #5609)
            refusal = (
                "Refusing to change .claude/settings.json: it is not a JSON object "
                "(root: found an array). APM left the file unchanged. Fix or remove "
                ".claude/settings.json, then re-run."
            )
            assert text.count(refusal) == 1, text
            assert "Preserved managed hook path" not in text, text
        else:  # APM's own record: the file is kept and named
            assert "Preserved managed hook path: .claude/settings.json" in text, text
        assert _tree(consumer.root) == tree, _describe(result)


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
    runner, environment, consumer, package = _hooked_consumer(tmp_path, apm_binary_path)
    config = consumer.root / ".claude" / "settings.json"
    _break_shape(config, shape)
    if op == "retire":
        manifest = consumer.root / "apm.yml"
        data = load_yaml(manifest)
        data["dependencies"] = {"apm": []}
        dump_yaml(data, manifest)
    before, tree = config.read_bytes(), _tree(consumer.root)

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
