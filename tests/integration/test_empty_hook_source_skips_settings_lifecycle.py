"""A package whose hooks contribute no entries leaves the target config file alone.

PROMISE: P-INV-I7 -- nothing is skipped silently and nothing is written that the
package did not ask for: a package declaring an empty hooks object installs and
uninstalls to the same project tree as the same package without the field, the
skip message stays, and the target's settings file is never created or rewritten
(#7190).
CELL: OP={install,uninstall} SRC={local-path,local-bundle} PRIM=hook(empty document)
      TGT=claude PROV={project,user}
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.bundle.local_bundle import detect_local_bundle
from apm_cli.security.executables import local_bundle_approval_key
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner
from tests.utils.empty_lock import is_empty_lock
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I7"),
]

_INSTALL = ("install", "--no-policy", "--parallel-downloads", "0")
_SKIP_MESSAGE = "contributed no entries to claude settings; skipped."
_SKILL = "---\nname: eh\ndescription: Empty hooks.\n---\n\nEmpty hooks.\n"
_ONE_HOOK = {
    "hooks": {
        "PreToolUse": [
            {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo apm-hook"}]}
        ]
    }
}


@dataclass
class _World:
    tree_root: Path
    package: Path
    isolated_root: Path
    cwd: Path
    flags: tuple[str, ...]
    env: dict[str, str]
    scope: str

    def paths(self) -> tuple[Path, Path]:
        """(manifest, lockfile) for the declared route."""
        if self.scope == "project":
            return self.tree_root / "apm.yml", self.tree_root / "apm.lock.yaml"
        return self.tree_root / ".apm" / "apm.yml", self.tree_root / ".apm" / "apm.lock.yaml"

    def settings_file(self) -> Path:
        return self.tree_root / ".claude" / "settings.json"


def _tree(root: Path, world_root: Path) -> dict[str, bytes]:
    """Every file under *root* except the lockfile and the installed dependency copy.

    Each isolated world's own directory is normalized out before comparing trees.
    """
    world = str(world_root).encode()
    tree: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if not path.is_file() or path.name == "apm.lock.yaml" or "apm_modules" in relative.parts:
            continue
        key = relative.as_posix()
        value = path.read_bytes().replace(world, b"<world>")
        if path.parts[-2:] == (".apm-local", "installation"):
            # The installation token records the bundle identity, which differs by
            # construction between the two bundle variants; it is not hook state.
            value = b"<installation>"
        if ".apm/deployment-receipts" in key:
            # Receipts carry wall-clock times and filesystem root identities, which
            # differ between any two isolated worlds; they are not hook state.
            continue
        tree[key] = value
    return tree


def _declared_world(
    tmp_path: Path,
    label: str,
    *,
    empty_hooks: bool,
    scope: str = "project",
    hook_document: object | None = None,
    targets: tuple[str, ...] = ("claude",),
) -> _World:
    """One isolated world with a local-path package declared in the manifest."""
    isolated = IsolatedApmEnvironment.create(tmp_path / label, base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    package = sources.create("hooked", targets=targets)
    if empty_hooks:
        sources.add_hook(package, "hooks", {"hooks": {}})
    elif isinstance(hook_document, dict):
        sources.add_hook(package, "hooks", hook_document)
    if scope == "project":
        consumers = LocalPackageFactory(isolated.work_root)
        consumer = consumers.create(
            "consumer", dependencies=({"path": str(package.root)},), targets=targets
        )
        return _World(
            consumer.root,
            package.root,
            isolated.root,
            consumer.root,
            (),
            isolated.subprocess_env(),
            scope,
        )
    dump_yaml(
        {
            "name": "user",
            "version": "0.1.0",
            "description": "user scope manifest",
            "author": "APM Test",
            "dependencies": {"apm": [{"path": str(package.root)}]},
            "targets": list(targets),
        },
        isolated.config_root / "apm.yml",
    )
    return _World(
        isolated.home,
        package.root,
        isolated.root,
        isolated.work_root,
        ("-g",),
        isolated.subprocess_env(),
        scope,
    )


def _run(runner, world: _World, args: tuple[str, ...], scenario: str):
    result = runner.run(args, scenario_id=scenario, cwd=world.cwd, env=world.env)
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@pytest.mark.parametrize("scope", ["project", "user"])
def test_empty_hook_document_installs_and_uninstalls_like_an_absent_field(
    tmp_path: Path, apm_engine_command: tuple[str, ...], scope: str
) -> None:
    plain = _declared_world(tmp_path, "plain", empty_hooks=False, scope=scope)
    empty = _declared_world(tmp_path, "empty", empty_hooks=True, scope=scope)
    assert not (plain.package / ".apm" / "hooks" / "hooks.json").exists()
    hook_doc = empty.package / ".apm" / "hooks" / "hooks.json"
    assert json.loads(hook_doc.read_text(encoding="utf-8")) == {"hooks": {}}
    runner = ApmLifecycleRunner(apm_engine_command)

    installed = _run(runner, empty, (*_INSTALL, *empty.flags), "empty-hook-install")
    assert _SKIP_MESSAGE in installed.stdout + installed.stderr
    _run(runner, plain, (*_INSTALL, *plain.flags), "plain-hook-install")

    assert not empty.settings_file().exists()
    assert _tree(empty.tree_root, empty.isolated_root) == _tree(
        plain.tree_root, plain.isolated_root
    )

    # A second install stays silent about files and leaves the same tree.
    installed_again = _run(runner, empty, (*_INSTALL, *empty.flags), "empty-hook-reinstall")
    assert _SKIP_MESSAGE in installed_again.stdout + installed_again.stderr
    assert not empty.settings_file().exists()
    assert _tree(empty.tree_root, empty.isolated_root) == _tree(
        plain.tree_root, plain.isolated_root
    )

    _run(runner, empty, ("uninstall", *empty.flags, str(empty.package)), "empty-hook-uninstall")
    _run(runner, plain, ("uninstall", *plain.flags, str(plain.package)), "plain-hook-uninstall")
    for world in (empty, plain):
        manifest, lockfile = world.paths()
        assert is_empty_lock(lockfile)
        assert "hooked" not in manifest.read_text(encoding="utf-8")
        assert not world.settings_file().exists()
    assert _tree(empty.tree_root, empty.isolated_root) == _tree(
        plain.tree_root, plain.isolated_root
    )


def _pack_bundle_variant(
    build: IsolatedApmEnvironment,
    runner: ApmLifecycleRunner,
    tmp_path: Path,
    label: str,
    *,
    empty_hooks: bool,
) -> tuple[Path, str]:
    """Pack a local bundle carrying an empty hook document or no hooks at all."""
    root = build.package_root / label / "hookpkg"
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(
        "name: hookpkg\nversion: 1.0.0\ndescription: h\nlicense: MIT\ntargets: [claude]\n"
        "dependencies:\n  apm: []\n",
        encoding="utf-8",
    )
    skill = root / ".apm" / "skills" / "eh" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(_SKILL, encoding="utf-8")
    if empty_hooks:
        hooks = root / ".apm" / "hooks" / "hooks.json"
        hooks.parent.mkdir(parents=True)
        hooks.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
    (root / ".claude").mkdir()
    env = build.subprocess_env()
    installed = runner.run(_INSTALL, scenario_id=f"producer-{label}-install", cwd=root, env=env)
    assert installed.returncode == 0, installed.stdout + installed.stderr
    out = tmp_path / f"out-{label}"
    packed = runner.run(
        ("pack", "-o", str(out)), scenario_id=f"producer-{label}-pack", cwd=root, env=env
    )
    assert packed.returncode == 0, packed.stdout + packed.stderr
    (bundle,) = [path for path in out.iterdir() if path.is_dir()]
    info = detect_local_bundle(bundle)
    assert info is not None
    key = local_bundle_approval_key(
        info.package_id,
        str(info.plugin_json.get("version") or ""),
        info.source_dir,
        info.lockfile,
    )
    return bundle, key


def _bundle_world(
    tmp_path: Path,
    label: str,
    *,
    scope: str,
    bundle: Path,
    keys: tuple[str, ...],
) -> _World:
    """One isolated world whose manifest approves both bundle variants."""
    isolated = IsolatedApmEnvironment.create(tmp_path / label, base_env=dict(os.environ))
    manifest = {
        "name": "consumer" if scope == "project" else "user",
        "version": "0.1.0",
        "description": "bundle consumer",
        "author": "APM Test",
        "targets": ["claude"],
        "executables": {"allow": {key: {"hooks": True} for key in keys}},
    }
    if scope == "project":
        consumer = isolated.work_root / "consumer"
        consumer.mkdir()
        dump_yaml(manifest, consumer / "apm.yml")
        return _World(
            consumer,
            bundle,
            isolated.root,
            consumer,
            (),
            isolated.subprocess_env(),
            scope,
        )
    dump_yaml(manifest, isolated.config_root / "apm.yml")
    return _World(
        isolated.home,
        bundle,
        isolated.root,
        isolated.work_root,
        ("-g",),
        isolated.subprocess_env(),
        scope,
    )


@pytest.mark.parametrize("scope", ["project", "user"])
def test_empty_bundle_hooks_install_and_uninstall_like_an_absent_hook_field(
    tmp_path: Path, apm_engine_command: tuple[str, ...], scope: str
) -> None:
    build = IsolatedApmEnvironment.create(tmp_path / "build", base_env=dict(os.environ))
    runner = ApmLifecycleRunner(apm_engine_command)
    plain_bundle, plain_key = _pack_bundle_variant(
        build, runner, tmp_path, "plain", empty_hooks=False
    )
    empty_bundle, empty_key = _pack_bundle_variant(
        build, runner, tmp_path, "empty", empty_hooks=True
    )
    keys = (plain_key, empty_key)

    plain = _bundle_world(tmp_path, "plain", scope=scope, bundle=plain_bundle, keys=keys)
    empty = _bundle_world(tmp_path, "empty", scope=scope, bundle=empty_bundle, keys=keys)

    installed = _run(
        runner,
        empty,
        ("install", "--no-policy", *empty.flags, str(empty.package)),
        "empty-bundle-install",
    )
    assert _SKIP_MESSAGE in installed.stdout + installed.stderr
    _run(
        runner,
        plain,
        ("install", "--no-policy", *plain.flags, str(plain.package)),
        "plain-bundle-install",
    )
    assert not empty.settings_file().exists()
    assert _tree(empty.tree_root, empty.isolated_root) == _tree(
        plain.tree_root, plain.isolated_root
    )

    # A bundle with no deployed hooks refuses uninstall by design; both variants
    # must answer the same way and leave the same tree.
    uninstalled = []
    for label, world in (("empty", empty), ("plain", plain)):
        result = runner.run(
            ("uninstall", *world.flags, str(world.package)),
            scenario_id=f"{label}-bundle-uninstall",
            cwd=world.cwd,
            env=world.env,
        )
        assert result.returncode == 1, result.stdout + result.stderr
        assert "has no hooks deployed" in result.stdout + result.stderr
        uninstalled.append(result)
        assert not world.settings_file().exists()

    def _normalised(result, world: _World) -> str:
        text = result.stdout.replace(str(world.package), "<bundle>")
        return text.replace(str(world.isolated_root), "<world>")

    assert _normalised(uninstalled[0], empty) == _normalised(uninstalled[1], plain)
    assert _tree(empty.tree_root, empty.isolated_root) == _tree(
        plain.tree_root, plain.isolated_root
    )


def test_empty_hook_document_keeps_existing_target_settings_byte_identical(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    world = _declared_world(
        tmp_path, "existing", empty_hooks=True, targets=("claude", "antigravity")
    )
    claude_settings = world.settings_file()
    claude_settings.parent.mkdir(parents=True, exist_ok=True)
    claude_settings.write_text(
        json.dumps({"permissions": {"allow": ["Bash"]}}, indent=4), encoding="utf-8"
    )
    antigravity_settings = world.tree_root / ".agents" / "hooks.json"
    antigravity_settings.parent.mkdir(parents=True, exist_ok=True)
    antigravity_settings.write_text(
        json.dumps({"apm": {}, "mine": {"Stop": []}}, indent=4), encoding="utf-8"
    )
    before = (claude_settings.read_bytes(), antigravity_settings.read_bytes())
    runner = ApmLifecycleRunner(apm_engine_command)

    _run(runner, world, _INSTALL, "empty-hook-existing")

    assert (claude_settings.read_bytes(), antigravity_settings.read_bytes()) == before


def test_a_package_with_one_hook_entry_writes_its_settings_as_before(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    world = _declared_world(tmp_path, "one-hook", empty_hooks=False, hook_document=_ONE_HOOK)
    runner = ApmLifecycleRunner(apm_engine_command)

    result = _run(runner, world, _INSTALL, "one-hook-install")

    assert _SKIP_MESSAGE not in result.stdout + result.stderr
    settings = json.loads(world.settings_file().read_text(encoding="utf-8"))
    commands = [
        handler["command"]
        for entry in settings["hooks"]["PreToolUse"]
        for handler in entry["hooks"]
    ]
    assert commands == ["echo apm-hook"]


def test_previously_owned_hook_entries_are_retired_and_rest_of_file_is_preserved(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    world = _declared_world(tmp_path, "owned", empty_hooks=False, hook_document=_ONE_HOOK)
    settings = world.settings_file()
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        json.dumps({"permissions": {"allow": ["Bash"]}}, indent=4), encoding="utf-8"
    )
    runner = ApmLifecycleRunner(apm_engine_command)
    _run(runner, world, _INSTALL, "owned-install")
    installed = json.loads(settings.read_text(encoding="utf-8"))
    assert installed["hooks"]["PreToolUse"], installed
    assert installed["permissions"] == {"allow": ["Bash"]}

    # The package now declares an empty hooks object: the earlier entries retire.
    (world.package / ".apm" / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": {}}), encoding="utf-8"
    )
    _run(runner, world, _INSTALL, "owned-empty-install")

    retired = json.loads(settings.read_text(encoding="utf-8"))
    assert retired["permissions"] == {"allow": ["Bash"]}
    assert not any(
        entry.get("hooks") for entries in retired.get("hooks", {}).values() for entry in entries
    ), retired


def test_empty_hook_document_leaves_sibling_hook_sidecar_and_user_formatted_settings_unchanged(
    tmp_path: Path, apm_engine_command: tuple[str, ...]
) -> None:
    isolated = IsolatedApmEnvironment.create(tmp_path / "sibling", base_env=dict(os.environ))
    sources = LocalPackageFactory(isolated.package_root)
    sibling = sources.create("sibling-hooked", targets=("claude",))
    sources.add_hook(sibling, "hooks", _ONE_HOOK)
    empty = sources.create("empty-hooked", targets=("claude",))
    sources.add_hook(empty, "hooks", {"hooks": {}})
    consumer = LocalPackageFactory(isolated.work_root).create("consumer", targets=("claude",))
    world = _World(
        consumer.root,
        empty.root,
        isolated.root,
        consumer.root,
        (),
        isolated.subprocess_env(),
        "project",
    )
    runner = ApmLifecycleRunner(apm_engine_command)
    _run(runner, world, ("install", "--no-policy", str(sibling.root)), "sibling-hook-install")
    settings = world.settings_file()
    sidecar = settings.parent / "apm-hooks.json"
    assert settings.exists()
    assert sidecar.exists()
    data = json.loads(settings.read_text(encoding="utf-8"))
    data["permissions"] = {"allow": ["Bash"]}
    settings.write_text(json.dumps(data, indent=4), encoding="utf-8")
    before = (settings.read_bytes(), sidecar.read_bytes())

    result = _run(
        runner, world, ("install", "--no-policy", str(empty.root)), "empty-hook-sibling-install"
    )

    assert _SKIP_MESSAGE in result.stdout + result.stderr
    assert (settings.read_bytes(), sidecar.read_bytes()) == before
