"""APMLifecycle: only effect-bearing Claude manifest keys park a native plugin.

PROMISE: P-OWN-claude-native-plugin-registration -- an intact Claude plugin whose
plugin.json carries only fields Claude Code documents as inert (displayName,
documentationUrl, icon, types, ...) deploys whole for every harness that reads its
root, with no APM path vetting of icon or types; an effect-bearing key (monitors,
workflows, settings, userConfig, channels, dependencies, outputStyles,
experimental), an unknown key and a non-string text field still park it with the
field named (source: issue #5701 and #5732 scope records).
CELL: OP=install SRC=local PRIM=native-plugin(claude) SCOPE={user, project}
TGT={claude, copilot} GATE=executables.allow={}
owner: claude_plugins/admission.py (MANIFEST_FIELD_CLASSES)
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.artifact_snapshot import ArtifactSnapshot, assert_unchanged
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-claude-native-plugin-registration", "P-INV-I2", "P-INV-I5"),
]

_NAME = "fragments"
# The reporter's descriptive fields, as published (fragments-sdk/agent-plugin).
_DESCRIPTIVE = {
    "displayName": "Fragments",
    "icon": "./assets/logo.png",
    "documentationUrl": "https://usefragments.com/docs/agents",
    "supportUrl": "https://github.com/fragments-sdk/agent-plugin/issues",
    "privacyPolicyUrl": "https://usefragments.com/privacy",
    "termsOfServiceUrl": "https://usefragments.com/terms",
}


def _evidence(result: CommandResult) -> str:
    return f"argv={result.command!r} exit={result.returncode}\n{result.stdout}\n{result.stderr}"


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, scope: str, target: str) -> None:
        isolated = IsolatedApmEnvironment.create(tmp_path.resolve() / "world", base_env=os.environ)
        self.scope = scope
        self.home = isolated.home
        self.apm_home = isolated.root / "apm-home"
        self.apm_home.mkdir()
        self.env = isolated.subprocess_env()
        self.env.update(APM_HOME=str(self.apm_home), APM_NO_CACHE="1", COLUMNS="400")
        for variable in ("COPILOT_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            self.env.pop(variable, None)
        self.cwd = isolated.work_root
        self.project = isolated.work_root / "project"
        self.project.mkdir()
        self.plugin = isolated.package_root / _NAME
        manifest = {"name": scope, "version": "1.0.0", "targets": [target]}
        manifest["executables"] = {"allow": {}}
        self.manifest.write_text(yaml.safe_dump(manifest), encoding="utf-8")
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=120)

    @property
    def manifest(self) -> Path:
        return (self.apm_home if self.scope == "user" else self.project) / "apm.yml"

    @property
    def base(self) -> Path:
        return self.home if self.scope == "user" else self.project

    def write_plugin(self, **fields: object) -> None:
        manifest = {"name": _NAME, "version": "1.7.0", "description": "d", **fields}
        path = self.plugin / ".claude-plugin/plugin.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        skill = self.plugin / "skills/check/SKILL.md"
        skill.parent.mkdir(parents=True, exist_ok=True)
        skill.write_text("---\nname: check\ndescription: check\n---\ncheck\n", encoding="ascii")
        (self.plugin / "assets").mkdir(exist_ok=True)
        (self.plugin / "assets/logo.png").write_bytes(b"\x89PNG\r\n\x1a\n")

    def write_worktrunk(self) -> None:
        """A twin of max-sixty/worktrunk plugins/worktrunk (a Claude Code mod, #5732)."""
        self.write_plugin(
            name="worktrunk",
            author={"name": "Worktrunk", "url": "https://github.com/max-sixty/worktrunk"},
            homepage="https://worktrunk.dev",
            repository="https://github.com/max-sixty/worktrunk",
            license="MIT OR Apache-2.0",
            keywords=["git", "worktree", "claude-code", "agent"],
            icon="./assets/logo.png",
            types="./types/index.d.ts",
        )
        for rel, text in {
            "types/index.d.ts": "export type Seen = { dir: string; lastAt: number }\n",
            "hooks/register.tsx": "export default function register() {}\n",
            "tsconfig.json": '{"extends": "./.claude-plugin/types/tsconfig.json"}\n',
            "hooks/wt.sh": "#!/bin/sh\nexit 0\n",
        }.items():
            (self.plugin / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.plugin / rel).write_text(text, encoding="ascii")
        command = 'bash "$CLAUDE_PLUGIN_ROOT/hooks/wt.sh" config plugins claude hook || true'
        hooks = {
            "modules": ["./register.tsx"],
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": command}]}]},
        }
        (self.plugin / "hooks/hooks.json").write_text(json.dumps(hooks), encoding="ascii")

    def install(self, *argv: str) -> CommandResult:
        flags = ("-g",) if self.scope == "user" else ()
        cwd = self.cwd if self.scope == "user" else self.project
        result = self.runner.run(("install", *flags, *argv), cwd=cwd, env=self.env)
        assert result.returncode == 0, _evidence(result)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    def approve(self, package: str) -> CommandResult:
        flags = ("-g",) if self.scope == "user" else ()
        cwd = self.cwd if self.scope == "user" else self.project
        return self.runner.run(("approve", *flags, package), cwd=cwd, env=self.env)

    def native_root(self) -> Path | None:
        lock = yaml.safe_load((self.manifest.parent / "apm.lock.yaml").read_text("utf-8"))
        (row,) = [r for r in lock["dependencies"] if r.get("local_path") == str(self.plugin)]
        record = row.get("native_plugin")
        return record and self.base / record["root"]


@pytest.mark.parametrize(
    ("scope", "target"),
    [("user", "claude"), ("project", "claude"), ("project", "copilot")],
)
def test_descriptive_manifest_fields_deploy_the_plugin_whole(
    tmp_path: Path, apm_binary_path: Path, scope: str, target: str
) -> None:
    world = _World(tmp_path, apm_binary_path, scope, target)
    world.write_plugin(**_DESCRIPTIVE)
    installed = world.install(str(world.plugin))
    assert "Parked" not in installed.stdout + installed.stderr, _evidence(installed)
    root = world.native_root()
    assert root is not None, _evidence(installed)
    # I1: the locked root on disk is the publisher's manifest and icon, byte for byte.
    published = world.plugin / ".claude-plugin/plugin.json"
    assert (root / ".claude-plugin/plugin.json").read_bytes() == published.read_bytes()
    assert (root / "assets/logo.png").read_bytes() == (
        world.plugin / "assets/logo.png"
    ).read_bytes()

    # I2 + I5: the converged install changes no bytes in any root.
    roots = (world.home, world.apm_home, world.project)
    before = [ArtifactSnapshot.capture(path) for path in roots]
    again = world.install()
    assert "Parked" not in again.stdout, _evidence(again)
    for path, snapshot in zip(roots, before, strict=True):
        assert_unchanged(snapshot, ArtifactSnapshot.capture(path))


@pytest.mark.parametrize(
    ("scope", "target"),
    [("user", "claude"), ("project", "claude"), ("project", "copilot")],
)
def test_worktrunk_mod_with_types_deploys_the_plugin_whole(
    tmp_path: Path, apm_binary_path: Path, scope: str, target: str
) -> None:
    """#5732: a mod's types path is inert; only the exec-type gate on its hooks decides."""
    world = _World(tmp_path, apm_binary_path, scope, target)
    world.write_worktrunk()
    gated = world.install(str(world.plugin))
    output = " ".join((gated.stdout + gated.stderr).split())
    assert "Parked native plugin" in output and ": not approved" in output, output
    assert "ships types" not in output and world.native_root() is None, output

    # The printed hint: approve the package, then install again.
    approved = world.approve(str(world.plugin))
    assert approved.returncode == 0, _evidence(approved)
    installed = world.install()
    assert "Parked" not in installed.stdout + installed.stderr, _evidence(installed)
    root = world.native_root()
    assert root is not None, _evidence(installed)
    for rel in (".claude-plugin/plugin.json", "types/index.d.ts", "hooks/register.tsx"):
        assert (root / rel).read_bytes() == (world.plugin / rel).read_bytes(), rel

    roots = (world.home, world.apm_home, world.project)
    before = [ArtifactSnapshot.capture(path) for path in roots]
    again = world.install()
    assert "Parked" not in again.stdout, _evidence(again)
    for path, snapshot in zip(roots, before, strict=True):
        assert_unchanged(snapshot, ArtifactSnapshot.capture(path))


# `dependencies` resolves as APM dependencies before admission (a network fetch):
# its park is the unit cell test_declared_plugin_dependencies_park_with_one_diagnostic.
_EFFECT_BEARING = {
    "channels": ({"channels": [{"server": "x"}]}, "it ships channels,"),
    "experimental": ({"experimental": {"monitors": "./m.json"}}, "it ships experimental,"),
    "monitors": ({"monitors": "./monitors.json"}, "it ships monitors,"),
    "outputStyles": ({"outputStyles": "./styles"}, "it ships outputStyles,"),
    "settings": ({"settings": {"agent": "x"}}, "it ships settings,"),
    "userConfig": ({"userConfig": {"token": {"type": "string"}}}, "it ships userConfig,"),
    "workflows": ({"workflows": "./workflows"}, "it ships workflows,"),
}


@pytest.mark.parametrize(
    ("fields", "named"),
    [
        *_EFFECT_BEARING.values(),
        ({"displayName": {"text": "x"}}, "manifest field 'displayName' must be a string"),
        ({"totallyBogusField": "x"}, "it ships totallyBogusField,"),
    ],
    ids=[*_EFFECT_BEARING, "non-string", "unknown-key"],
)
def test_unvetted_manifest_fields_still_park_with_the_field_named(
    tmp_path: Path, apm_binary_path: Path, fields: dict, named: str
) -> None:
    world = _World(tmp_path, apm_binary_path, "project", "claude")
    world.write_plugin(**{**_DESCRIPTIVE, "types": "./types/index.d.ts", **fields})
    installed = world.install(str(world.plugin))
    output = " ".join((installed.stdout + installed.stderr).split())
    assert named in output, output
    assert output.count("Parked native plugin") == 1, output  # I9
    assert world.native_root() is None, output
    assert not (world.project / ".agents/plugins" / _NAME).exists(), output
