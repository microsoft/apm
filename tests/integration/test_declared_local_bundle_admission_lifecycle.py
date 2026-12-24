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

import json
import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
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
_LOCKLESS = "Bundle has no apm.lock.yaml"
_REQUIRE_HASHES = "security:\n  integrity:\n    require_hashes: true\n"


def _evidence(result: CommandResult) -> str:
    return (
        f"command={result.command!r}\nexit={result.returncode}\n"
        f"stdout={result.stdout!r}\nstderr={result.stderr!r}"
    )


def _reason(result: CommandResult) -> list[str]:
    """The integrity refusal's lines, whatever prefix the command renders them with
    (the last one: audit's summary table names it before its details)."""
    lines = (result.stdout + result.stderr).splitlines()
    start = next((i for i in reversed(range(len(lines))) if _REFUSED in lines[i]), None)
    if start is None:
        return []
    strip = ("[x] ", "- ")
    reason = []
    for line in lines[start : start + 3]:
        text = line.strip()
        for prefix in strip:
            text = text.removeprefix(prefix)
        reason.append(text.strip())
    return reason


def _refusal_block(result: CommandResult, headline: str = _REFUSED) -> list[str]:
    lines = (result.stdout + result.stderr).splitlines()
    start = next((i for i, line in enumerate(lines) if headline in line), None)
    if start is None:
        return []
    block = [lines[start]]
    for line in lines[start + 1 : start + 4]:
        if not line.startswith(" ") or line.lstrip().startswith("["):
            break
        block.append(line)
    return [line.removeprefix("[x] ").removeprefix("[!] ") for line in block]


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, *, policy_extra: str = "") -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        policy = tmp_path / "org-policy.yml"
        policy.write_text(_POLICY + policy_extra, encoding="ascii")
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

    def drop_pack_manifest(self) -> None:
        """Keep the bundle's apm.lock.yaml but remove its ``pack`` block."""
        lock = self.bundle / "apm.lock.yaml"
        data = load_yaml(lock)
        assert isinstance(data, dict) and data.pop("pack", None), lock
        dump_yaml(data, lock)

    def tree(self) -> dict[str, bytes]:
        """Every file of the project, HOME and APM_HOME (HOME holds APM_HOME)."""
        return {
            path.relative_to(self.isolated.root).as_posix(): path.read_bytes()
            for base in (self.isolated.work_root, self.isolated.home)
            for path in sorted(base.rglob("*"))
            if path.is_file() and not path.is_symlink()
        }

    def explicit(self, *, extra: tuple[str, ...] = ()) -> CommandResult:
        """``apm install <bundle path>`` from a separate project: the reference route."""
        root = self.isolated.work_root / "explicit"
        self.manifest(root, deps=[], gate=False, targets=["claude"])
        return self.apm(root, "install", str(self.bundle), *extra)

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
    tmp_path: Path, apm_binary_path: Path, scope: str, gate: bool
) -> None:
    """A declared bundle whose content no longer matches its packed manifest is refused
    with the explicit route's message; nothing is written and an approval does not
    admit it. The explicit route's own refusal is the reference."""
    world = _World(tmp_path, apm_binary_path)
    world.change_bundle()
    explicit = world.explicit()
    assert explicit.returncode == 1, _evidence(explicit)
    assert _refusal_block(explicit), _evidence(explicit)
    cwd, argv, root = _scope(world, scope, gate=gate)
    before = world.tree()

    declared = world.apm(cwd, *argv)

    assert declared.returncode == 1, _evidence(declared)
    assert _refusal_block(declared) == _refusal_block(explicit), _evidence(declared)
    assert world.tree() == before, _evidence(declared)
    assert world.deployed_scripts(root) == [], _evidence(declared)
    if gate:
        approve = (
            ("approve", "./dist/hk-1.0.0")
            if scope == "project"
            else ("approve", "-g", str(world.bundle))
        )
        world.apm(cwd, *approve)
        approved = world.tree()
        again = world.apm(cwd, *argv)
        assert again.returncode == 1, _evidence(again)
        assert _refusal_block(again) == _refusal_block(explicit), _evidence(again)
        assert world.tree() == approved, _evidence(again)
        assert world.deployed_scripts(root) == [], _evidence(again)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_a_declared_bundle_without_its_pack_manifest_is_refused_as_an_explicit_install_is(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """A bundle whose apm.lock.yaml lost its ``pack`` block is judged as the explicit
    route judges it: same refusal, nothing written."""
    world = _World(tmp_path, apm_binary_path)
    world.change_bundle()
    world.drop_pack_manifest()
    explicit = world.explicit()
    assert explicit.returncode == 1, _evidence(explicit)
    assert _refusal_block(explicit), _evidence(explicit)
    cwd, argv, root = _scope(world, scope, gate=False)
    before = world.tree()

    declared = world.apm(cwd, *argv)

    assert declared.returncode == 1, _evidence(declared)
    assert _refusal_block(declared) == _refusal_block(explicit), _evidence(declared)
    assert world.tree() == before, _evidence(declared)
    assert world.deployed_scripts(root) == [], _evidence(declared)


@pytest.mark.parametrize(
    "require_hashes", [False, True], ids=["hashes-optional", "hashes-required"]
)
def test_a_declared_bundle_without_a_lock_gets_the_explicit_outcome(
    tmp_path: Path, apm_binary_path: Path, require_hashes: bool
) -> None:
    """A plugin directory with no apm.lock.yaml: the explicit route warns, or refuses
    when org policy requires hashes; the declared route does the same."""
    world = _World(
        tmp_path, apm_binary_path, policy_extra=_REQUIRE_HASHES if require_hashes else ""
    )
    (world.bundle / "apm.lock.yaml").unlink()
    explicit = world.explicit()
    assert explicit.returncode == (1 if require_hashes else 0), _evidence(explicit)
    assert _refusal_block(explicit, _LOCKLESS), _evidence(explicit)
    cwd, argv, root = _scope(world, "project", gate=False)
    before = world.tree()

    declared = world.apm(cwd, *argv)

    assert declared.returncode == explicit.returncode, _evidence(declared)
    assert _refusal_block(declared, _LOCKLESS) == _refusal_block(explicit, _LOCKLESS), _evidence(
        declared
    )
    if require_hashes:
        assert world.tree() == before, _evidence(declared)
        assert world.deployed_scripts(root) == [], _evidence(declared)
    else:
        assert world.deployed_scripts(root) == [_SCRIPT.encode("ascii")], _evidence(declared)


@pytest.mark.parametrize("scope", ["project", "user"])
def test_an_unchanged_declared_bundle_installs_as_before(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """Control: an unchanged declared bundle deploys its packed content, no refusal."""
    world = _World(tmp_path, apm_binary_path)
    cwd, argv, root = _scope(world, scope, gate=False)

    installed = world.apm(cwd, *argv)

    assert installed.returncode == 0, _evidence(installed)
    assert _REFUSED not in installed.stdout + installed.stderr, _evidence(installed)
    assert world.deployed_scripts(root) == [_SCRIPT.encode("ascii")], _evidence(installed)


def test_a_declared_bundle_changed_after_deploy_fails_audit_frozen_and_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Deployed unchanged, then changed in place: audit --ci and install --frozen both
    fail with install's reason, a plain install refuses it, and the deployed copy keeps
    the packed bytes."""
    world = _World(tmp_path, apm_binary_path)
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
    assert _refusal_block(again), _evidence(again)
    assert _reason(audit) == _reason(again), _evidence(audit)
    assert _reason(frozen) == _reason(again), _evidence(frozen)
    assert world.deployed_scripts(root) == [_SCRIPT.encode("ascii")], _evidence(again)


def _hash_check(result: CommandResult) -> dict:
    report = json.loads(result.stdout)
    return next(c for c in report["checks"] if c["name"] == "dependency-content-hashes")


def test_required_hashes_judge_an_installed_lockless_bundle_in_audit_as_install_does(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Installed before org policy required hashes, a bundle with no apm.lock.yaml is
    then refused by install and install --frozen; audit --ci fails with the same reason
    in text, JSON and SARIF and never claims every locked dependency is hashed."""
    world = _World(tmp_path, apm_binary_path)
    (world.bundle / "apm.lock.yaml").unlink()
    cwd, argv, _root = _scope(world, "project", gate=False)
    installed = world.apm(cwd, *argv)
    assert installed.returncode == 0, _evidence(installed)
    world.policy.write_text(_POLICY + _REQUIRE_HASHES, encoding="ascii")

    install = world.apm(cwd, *argv)
    frozen = world.apm(cwd, "install", "--frozen")
    audit = world.apm(cwd, "audit", "--ci", "--no-fail-fast")
    audit_json = world.apm(cwd, "audit", "--ci", "--no-fail-fast", "-f", "json")
    sarif = world.apm(cwd, "audit", "--ci", "--no-fail-fast", "-f", "sarif")

    reason = _refusal_block(install, _LOCKLESS)
    assert install.returncode == 1 and reason, _evidence(install)
    assert frozen.returncode == 1, _evidence(frozen)
    assert _refusal_block(frozen, _LOCKLESS) == reason, _evidence(frozen)
    for result in (audit, audit_json, sarif):
        assert result.returncode == 1, _evidence(result)
        assert "All locked dependencies" not in result.stdout + result.stderr, _evidence(result)
    assert _LOCKLESS + " -- skipping" not in audit.stdout + audit.stderr, _evidence(audit)
    audit_lines = [line.strip().removeprefix("- ") for line in audit.stderr.splitlines()]
    assert reason[0] in audit_lines, _evidence(audit)
    check = _hash_check(audit_json)
    assert check["passed"] is False and reason[0] in check["details"], _evidence(audit_json)
    assert reason[0] in sarif.stdout, _evidence(sarif)


def _plain_package(world: _World) -> None:
    package = world.project / "pkg"
    (package / ".apm" / "instructions").mkdir(parents=True)
    (package / "apm.yml").write_text("name: pkg\nversion: 1.0.0\n", encoding="ascii")
    (package / ".apm" / "instructions" / "pkg.instructions.md").write_text(
        "---\napplyTo: '**'\n---\nUse pkg.\n", encoding="ascii"
    )
    world.manifest(world.project, deps=["./pkg"], gate=False, targets=["claude"])


def _audit_json(world: _World) -> CommandResult:
    return world.apm(world.project, "audit", "--ci", "--no-fail-fast", "-f", "json")


def test_required_hashes_keep_passing_a_local_package_that_is_not_a_bundle(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: a local source package (apm.yml, no plugin.json) under required hashes
    installs and audits clean; the check names only what it checked."""
    world = _World(tmp_path, apm_binary_path, policy_extra=_REQUIRE_HASHES)
    _plain_package(world)
    installed = world.apm(world.project, "install")
    assert installed.returncode == 0, _evidence(installed)

    audit_json = _audit_json(world)

    check = _hash_check(audit_json)
    assert check["passed"] is True, _evidence(audit_json)
    assert check["message"] == "1 local package(s) are not hash-checked", _evidence(audit_json)


def test_required_hashes_name_a_packed_local_bundle_they_checked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A lock holding only an unchanged packed bundle passes and says so, no "All"."""
    world = _World(tmp_path, apm_binary_path, policy_extra=_REQUIRE_HASHES)
    cwd, argv, _root = _scope(world, "project", gate=False)
    installed = world.apm(cwd, *argv)
    assert installed.returncode == 0, _evidence(installed)

    audit_json = _audit_json(world)

    check = _hash_check(audit_json)
    assert check["passed"] is True, _evidence(audit_json)
    assert check["message"] == "1 local bundle(s) match their packed manifests", _evidence(
        audit_json
    )


def test_required_hashes_fail_a_local_row_they_cannot_resolve(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A locked local row whose declaring parent is gone fails the check by name."""
    world = _World(tmp_path, apm_binary_path, policy_extra=_REQUIRE_HASHES)
    _plain_package(world)
    installed = world.apm(world.project, "install")
    assert installed.returncode == 0, _evidence(installed)
    lock_path = world.project / "apm.lock.yaml"
    lock = load_yaml(lock_path)
    assert isinstance(lock, dict), lock_path
    rows = [row for row in lock["dependencies"] if row.get("source") == "local"]
    assert len(rows) == 1, lock
    rows[0]["resolved_by"] = "ghost/parent"
    dump_yaml(lock, lock_path)

    audit_json = _audit_json(world)

    check = _hash_check(audit_json)
    assert audit_json.returncode == 1, _evidence(audit_json)
    assert check["passed"] is False, _evidence(audit_json)
    assert check["message"].startswith("Cannot resolve local dependency './pkg'"), _evidence(
        audit_json
    )


def test_a_local_bundle_that_cannot_be_read_fails_install_and_audit_alike(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A declared bundle whose plugin.json turned unreadable after install is refused
    by install, and the required-hashes audit fails naming the same reason and a remedy
    that, followed verbatim, makes install and audit --ci clean again."""
    world = _World(tmp_path, apm_binary_path, policy_extra=_REQUIRE_HASHES)
    cwd, argv, _root = _scope(world, "project", gate=False)
    installed = world.apm(cwd, *argv)
    assert installed.returncode == 0, _evidence(installed)
    manifest = world.bundle / "plugin.json"
    packed_manifest = manifest.read_bytes()
    manifest.write_text("{not json", encoding="ascii")

    install = world.apm(cwd, *argv)
    audit_json = _audit_json(world)

    headline = f"Cannot read local bundle {world.bundle.resolve()}: "
    check = _hash_check(audit_json)
    assert check["passed"] is False, _evidence(audit_json)
    assert check["message"].startswith(headline), _evidence(audit_json)
    reason = check["message"].removeprefix(headline)
    assert "plugin.json" in reason, _evidence(audit_json)
    assert install.returncode == 1 and reason in install.stderr, _evidence(install)
    remedy = check["details"][check["details"].index(check["message"]) + 1]
    assert remedy == "Repair the bundle's plugin.json, then run the same install again.", _evidence(
        audit_json
    )

    manifest.write_bytes(packed_manifest)  # the remedy: repair, then the same install
    rerun = world.apm(cwd, *argv)
    audit = world.apm(cwd, "audit", "--ci")

    assert rerun.returncode == 0, _evidence(rerun)
    assert audit.returncode == 0, _evidence(audit)


def test_optional_hashes_list_a_lockless_local_bundle_as_unchecked(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """With hashes optional, the passed check still names a bundle it could not verify."""
    world = _World(tmp_path, apm_binary_path)
    (world.bundle / "apm.lock.yaml").unlink()
    cwd, argv, _root = _scope(world, "project", gate=False)
    installed = world.apm(cwd, *argv)
    assert installed.returncode == 0, _evidence(installed)

    audit_json = _audit_json(world)

    check = _hash_check(audit_json)
    assert check["passed"] is True, _evidence(audit_json)
    assert check["details"] == [
        f"{world.bundle.resolve()}: no apm.lock.yaml, integrity not checked"
    ], _evidence(audit_json)


@pytest.mark.parametrize("damage", ["directory-removed", "pack-block-malformed"])
def test_required_hashes_refuse_a_locked_bundle_gone_or_unreadable_by_name(
    tmp_path: Path, apm_binary_path: Path, damage: str
) -> None:
    """After install, a removed bundle directory or a lock whose ``pack`` block is not
    a mapping fails the required-hashes audit by name, in JSON and SARIF, never as a
    pass or a crash; a broken lock names the repack step."""
    world = _World(tmp_path, apm_binary_path, policy_extra=_REQUIRE_HASHES)
    cwd, argv, _root = _scope(world, "project", gate=False)
    installed = world.apm(cwd, *argv)
    assert installed.returncode == 0, _evidence(installed)
    if damage == "directory-removed":
        shutil.rmtree(world.bundle)
    else:
        (world.bundle / "apm.lock.yaml").write_text(
            "lockfile_version: '1'\npack: broken\n", encoding="ascii"
        )

    audit_json = _audit_json(world)
    sarif = world.apm(cwd, "audit", "--ci", "--no-fail-fast", "-f", "sarif")

    check = _hash_check(audit_json)
    assert audit_json.returncode == 1 and check["passed"] is False, _evidence(audit_json)
    assert sarif.returncode == 1 and check["message"] in sarif.stdout, _evidence(sarif)
    if damage == "directory-removed":
        expected = "Cannot read local dependency './dist/hk-1.0.0' at "
        assert check["message"].startswith(expected), _evidence(audit_json)
    else:
        headline = f"Cannot read local bundle {world.bundle.resolve()}: "
        assert check["message"].startswith(headline), _evidence(audit_json)
        assert "invalid 'pack' block" in check["message"], _evidence(audit_json)
        assert check["details"][1] == (
            "Repack the bundle from its source, then run the same install again."
        ), _evidence(audit_json)
