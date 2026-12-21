"""APMLifecycle: a local bundle declared in apm.yml is admitted as an explicit install is.

PROMISE: P-INV-I4 -- a local bundle a manifest declares meets the same bundle
admission as ``apm install <path>``: content that no longer matches its packed
manifest is refused with the same message, at project and user scope, and with
or without the executables gate; nothing is deployed, an approval does not admit
it, and audit and frozen install agree it is not clean. An unchanged bundle
installs as before (source: bundle admission owner, install/bundle_admission.py).
CELL: OP=install,approve,audit SRC=local-bundle(declared|path) PRIM=hook
SCOPE=project|user CONTENT=packed|changed GATE=policy-on,executables(on|off)
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I4", "P-INV-I7"),
]

_POLICY = (
    "name: org\nversion: '1.0'\nenforcement: block\n"
    "dependencies:\n  deny: ['acme/never-installed']\n"
)
_HOOK = (
    '{"hooks":{"PostToolUse":[{"matcher":"Edit","hooks":'
    '[{"type":"command","command":"./scripts/hk-hook.sh","timeout":10}]}]}}\n'
)
_SCRIPT = "#!/bin/sh\necho packed-content\n"
_REL = "hooks/scripts/hk-hook.sh"
_REFUSED = "Bundle integrity check failed:"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _refusal_block(result: CommandResult) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    start = next(i for i, line in enumerate(lines) if _REFUSED in line)
    return [line.removeprefix("[x] ") for line in lines[start : start + 3]]


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        policy = tmp_path / "org-policy.yml"
        policy.write_text(_POLICY, encoding="ascii")
        # Policy ON: an explicit org policy source replaces discovery.
        self.env = {**self.isolated.subprocess_env(), "APM_POLICY_SOURCE": str(policy)}
        self.policy = policy
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        producer = self.isolated.work_root / "producer"
        scripts = producer / ".apm" / "hooks" / "scripts"
        scripts.mkdir(parents=True)
        (producer / "apm.yml").write_text(
            "name: hk\nversion: 1.0.0\ndescription: hk\ndependencies: {}\n", encoding="ascii"
        )
        (producer / ".apm" / "hooks" / "hk-hook.json").write_text(_HOOK, encoding="ascii")
        (scripts / "hk-hook.sh").write_text(_SCRIPT, encoding="ascii")
        (scripts / "hk-hook.sh").chmod(0o755)
        packed = self.apm(producer, "pack", "-o", "dist")
        assert packed.returncode == 0, _evidence(packed)
        self.packed = producer / "dist" / "hk-1.0.0"
        self.project = self.isolated.work_root / "consumer"
        self.project.mkdir()
        self.bundle = self.project / "dist" / "hk-1.0.0"
        shutil.copytree(self.packed, self.bundle, symlinks=True)

    def apm(self, cwd: Path, *args: str) -> CommandResult:
        result = self.runner.run(args, cwd=cwd, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    def change_bundle(self) -> None:
        """Change one byte of a packed file, leaving the packed manifest as it was."""
        script = self.bundle / _REL
        script.write_bytes(script.read_bytes().replace(b"packed-", b"Packed-"))

    def manifest(self, root: Path, *, deps: list[str], gate: bool, **extra: object) -> None:
        data: dict[str, object] = {"name": "c", "version": "0.1.0", **extra}
        data["dependencies"] = {"apm": deps}
        if gate:
            data["executables"] = {}
        root.mkdir(parents=True, exist_ok=True)
        dump_yaml(data, root / "apm.yml")

    def deployed_scripts(self, root: Path) -> list[bytes]:
        found = root / ".agents" / "plugins"
        return [p.read_bytes() for p in sorted(found.rglob("hk-hook.sh"))] if found.is_dir() else []


@pytest.fixture
def world(tmp_path: Path, apm_binary_path: Path) -> _World:
    return _World(tmp_path, apm_binary_path)


def _scope(world: _World, scope: str, *, gate: bool) -> tuple[Path, tuple[str, ...], Path]:
    """(cwd, install argv, deploy root) for a manifest declaring the bundle."""
    if scope == "project":
        world.manifest(world.project, deps=["./dist/hk-1.0.0"], gate=gate, targets=["claude"])
        return world.project, ("install",), world.project
    home = Path(world.env["HOME"])
    world.manifest(Path(world.env["APM_HOME"]), deps=[str(world.bundle)], gate=gate)
    return home, ("install", "-g", "--target", "claude"), home


@pytest.mark.parametrize("gate", [False, True], ids=["exec-open", "exec-gated"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_changed_declared_bundle_is_refused_as_an_explicit_install_is(
    world: _World, scope: str, gate: bool
) -> None:
    """A declared bundle whose content no longer matches its packed manifest is refused
    with the explicit route's message; nothing deploys and an approval does not admit
    it. The explicit route's own refusal is the reference."""
    world.change_bundle()
    explicit_root = world.isolated.work_root / "explicit"
    world.manifest(explicit_root, deps=[], gate=False, targets=["claude"])
    explicit = world.apm(explicit_root, "install", str(world.bundle))
    assert explicit.returncode == 1, _evidence(explicit)
    cwd, argv, root = _scope(world, scope, gate=gate)

    declared = world.apm(cwd, *argv)

    assert declared.returncode == 1, _evidence(declared)
    assert _refusal_block(declared) == _refusal_block(explicit), _evidence(declared)
    assert world.deployed_scripts(root) == [], _evidence(declared)
    if gate:
        approve = (
            ("approve", "./dist/hk-1.0.0")
            if scope == "project"
            else ("approve", "-g", str(world.bundle))
        )
        world.apm(cwd, *approve)
        again = world.apm(cwd, *argv)
        assert again.returncode == 1, _evidence(again)
        assert _refusal_block(again) == _refusal_block(explicit), _evidence(again)
        assert world.deployed_scripts(root) == [], _evidence(again)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_unchanged_declared_bundle_installs_as_before(world: _World, scope: str) -> None:
    """Control: an unchanged declared bundle deploys its packed content, no refusal."""
    cwd, argv, root = _scope(world, scope, gate=False)

    installed = world.apm(cwd, *argv)

    assert installed.returncode == 0, _evidence(installed)
    assert _REFUSED not in installed.stdout + installed.stderr, _evidence(installed)
    assert world.deployed_scripts(root) == [_SCRIPT.encode("ascii")], _evidence(installed)


def test_a_declared_bundle_changed_after_deploy_fails_audit_frozen_and_install(
    world: _World,
) -> None:
    """Deployed unchanged, then changed in place: audit --ci and install --frozen both
    fail, a plain install refuses it, and the deployed copy keeps the packed bytes."""
    cwd, argv, root = _scope(world, "project", gate=False)
    installed = world.apm(cwd, *argv)
    assert installed.returncode == 0, _evidence(installed)
    world.change_bundle()

    audit = world.apm(cwd, "audit", "--ci", "--no-fail-fast")
    frozen = world.apm(cwd, "install", "--frozen")
    again = world.apm(cwd, *argv)

    assert audit.returncode == 1, _evidence(audit)
    assert frozen.returncode == 1, _evidence(frozen)
    assert again.returncode == 1, _evidence(again)
    assert _REFUSED in again.stdout + again.stderr, _evidence(again)
    assert world.deployed_scripts(root) == [_SCRIPT.encode("ascii")], _evidence(again)
