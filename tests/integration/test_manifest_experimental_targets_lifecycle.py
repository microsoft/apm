"""APMLifecycle: an enabled experimental target declared in apm.yml installs (#5815).

PROMISE: P-OWN-manifest-target-declaration -- apm.yml ``targets:`` accepts an
experimental target exactly when ``--target`` does: while its experimental flag
is enabled. A disabled one keeps today's ``Unknown target`` exit 2, for install
and for every other reader of the declaration (source: #5815 scope record).
CELL: OP=install SRC=local PRIM=skill SCOPE={project, user} TGT={openclaw,
grok-cloud, copilot-cowork} GATE=experimental-flag{on, off}
owner: core/apm_yml.py (_validate_canonical)
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._policy_scope_kit import POLICY_CACHE_DIR, skill_package_tree
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_github_https_fixture import (
    local_github_https_fixture,
    openssl_executable,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-OWN-manifest-target-declaration",
        "P-INV-I7",
        "P-INV-I8",
        "P-LAW-outcome.local_refusal_before_network",
    ),
]


def _evidence(result: CommandResult) -> str:
    return f"argv={result.command!r} exit={result.returncode}\n{result.stdout}\n{result.stderr}"


def _unknown_target_error(target: str) -> str:
    return f"Error: Unknown target '{target}'"


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, target: str, scope: str) -> None:
        self.isolated = IsolatedApmEnvironment.create(
            tmp_path.resolve() / "world", base_env=dict(os.environ)
        )
        self.target, self.scope = target, scope
        self.env = {**self.isolated.subprocess_env(), "COLUMNS": "400"}
        self.cowork = self.isolated.root / "cowork-skills"
        self.cowork.mkdir()
        self.env["APM_COPILOT_COWORK_SKILLS_DIR"] = str(self.cowork)
        self.project = self.isolated.work_root / "project"
        self.project.mkdir()
        self.package = self.isolated.package_root / "kit"
        skill_package_tree(self.package, "kit")
        dump_yaml(
            {
                "name": "consumer",
                "version": "1.0.0",
                "targets": [target],
                "dependencies": {"apm": [str(self.package)]},
            },
            self.manifest,
        )
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    @property
    def manifest(self) -> Path:
        root = self.isolated.config_root if self.scope == "user" else self.project
        return root / "apm.yml"

    def apm(self, *args: str) -> CommandResult:
        flags = ("-g",) if self.scope == "user" and args[0] in ("install", "compile") else ()
        cwd = self.isolated.work_root if self.scope == "user" else self.project
        result = self.runner.run((args[0], *flags, *args[1:]), cwd=cwd, env=self.env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    def flag(self, state: str) -> None:
        result = self.apm("experimental", state, self.target)
        assert result.returncode == 0, _evidence(result)

    def deployed(self) -> list[str]:
        lock = load_yaml(self.manifest.parent / "apm.lock.yaml") or {}
        rows = [row for row in lock.get("dependencies") or [] if row.get("local_path")]
        return [path for row in rows for path in row.get("deployed_files") or []]


@pytest.mark.parametrize(
    ("target", "scope"),
    [("openclaw", "project"), ("grok-cloud", "project"), ("copilot-cowork", "user")],
)
def test_an_enabled_experimental_target_in_apm_yml_installs(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    world = _World(tmp_path, apm_binary_path, target, scope)

    # Disabled: today's refusal, before any write.
    refused = world.apm("install", "--no-policy")
    assert refused.returncode == 2, _evidence(refused)
    assert _unknown_target_error(target) in refused.stderr.splitlines(), _evidence(refused)
    assert not (world.manifest.parent / "apm.lock.yaml").exists(), _evidence(refused)

    world.flag("enable")
    installed = world.apm("install", "--no-policy")
    assert installed.returncode == 0, _evidence(installed)
    assert "Unknown target" not in installed.stdout + installed.stderr, _evidence(installed)
    deployed = world.deployed()
    assert any(path.endswith("kit-skill/SKILL.md") for path in deployed), deployed
    if target == "copilot-cowork":
        assert (world.cowork / "kit-skill" / "SKILL.md").is_file(), _evidence(installed)
    else:
        base = world.project
        assert all((base / path).exists() for path in deployed), deployed


def test_compile_reads_the_declaration_through_the_same_gate(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A non-install reader accepts the enabled target and refuses the disabled one alike."""
    world = _World(tmp_path, apm_binary_path, "openclaw", "project")
    # Compile content, so the accepted dry run compiles as `apm compile` would (#7428).
    rule = world.project / ".apm" / "instructions" / "x.instructions.md"
    rule.parent.mkdir(parents=True)
    rule.write_text('---\napplyTo: "**"\n---\nRule.\n', encoding="utf-8")

    refused = world.apm("compile", "--dry-run")
    assert refused.returncode == 2, _evidence(refused)
    assert _unknown_target_error("openclaw") in refused.stderr.splitlines(), _evidence(refused)

    world.flag("enable")
    accepted = world.apm("compile", "--dry-run")
    assert accepted.returncode == 0, _evidence(accepted)
    assert "Unknown target" not in accepted.stdout + accepted.stderr, _evidence(accepted)

    world.flag("disable")
    again = world.apm("compile", "--dry-run")
    assert again.returncode == 2, _evidence(again)
    assert again.stderr == refused.stderr, _evidence(again)


def test_removing_an_enabled_experimental_target_retires_its_files(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Reconciliation treats an enabled experimental target as declared: dropping it retires it."""
    world = _World(tmp_path, apm_binary_path, "openclaw", "project")
    world.flag("enable")
    data = load_yaml(world.manifest)
    data["targets"] = ["claude", "openclaw"]
    dump_yaml(data, world.manifest)
    both = world.apm("install", "--no-policy")
    assert both.returncode == 0, _evidence(both)
    openclaw_only = [path for path in world.deployed() if path.startswith(".agents/")]
    assert openclaw_only, world.deployed()

    data["targets"] = ["claude"]
    dump_yaml(data, world.manifest)
    narrowed = world.apm("install", "--no-policy")
    assert narrowed.returncode == 0, _evidence(narrowed)
    remaining = world.deployed()
    assert remaining and all(path.startswith(".claude/") for path in remaining), remaining
    assert not any((world.project / path).exists() for path in openclaw_only), _evidence(narrowed)


def test_target_flag_with_the_target_also_declared_in_apm_yml(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``install <pkg> --target openclaw`` reads apm.yml too: both paths share one gate."""
    world = _World(tmp_path, apm_binary_path, "openclaw", "project")
    data = load_yaml(world.manifest)
    data["dependencies"] = {"apm": []}
    dump_yaml(data, world.manifest)
    argv = ("install", str(world.package), "--target", "openclaw", "--no-policy")

    refused = world.apm(*argv)
    assert refused.returncode == 2, _evidence(refused)
    assert _unknown_target_error("openclaw") in refused.stderr.splitlines(), _evidence(refused)
    assert not (world.manifest.parent / "apm.lock.yaml").exists(), _evidence(refused)

    world.flag("enable")
    installed = world.apm(*argv)
    assert installed.returncode == 0, _evidence(installed)
    deployed = world.deployed()
    assert any(path.endswith("kit-skill/SKILL.md") for path in deployed), deployed
    assert all((world.project / path).exists() for path in deployed), deployed


def _deploy_with_target_flag_only(world: _World) -> list[str]:
    """``targets: [claude]`` in apm.yml; openclaw deployed by ``--target`` alone."""
    data = load_yaml(world.manifest)
    data["targets"] = ["claude"]
    dump_yaml(data, world.manifest)
    world.flag("enable")
    for argv in (("install", "--no-policy"), ("install", "--no-policy", "--target", "openclaw")):
        result = world.apm(*argv)
        assert result.returncode == 0, _evidence(result)
    openclaw_only = [path for path in world.deployed() if path.startswith(".agents/")]
    assert openclaw_only, world.deployed()
    return openclaw_only


def test_an_enabled_experimental_target_not_in_apm_yml_is_reconciled_like_a_stable_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Flag on: a plain install retires a --target-only experimental deployment."""
    world = _World(tmp_path, apm_binary_path, "openclaw", "project")
    openclaw_only = _deploy_with_target_flag_only(world)

    plain = world.apm("install", "--no-policy")
    assert plain.returncode == 0, _evidence(plain)
    assert all(path.startswith(".claude/") for path in world.deployed()), world.deployed()
    assert not any((world.project / path).exists() for path in openclaw_only), _evidence(plain)


def test_a_disabled_experimental_deployment_is_kept_by_a_plain_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Flag toggled off after a --target deploy: a plain install keeps its files and rows."""
    world = _World(tmp_path, apm_binary_path, "openclaw", "project")
    openclaw_only = _deploy_with_target_flag_only(world)
    world.flag("disable")

    plain = world.apm("install", "--no-policy")
    assert plain.returncode == 0, _evidence(plain)
    assert set(openclaw_only) <= set(world.deployed()), world.deployed()
    assert all((world.project / path).exists() for path in openclaw_only), _evidence(plain)


# --- #6328: every --target a disabled experimental target refuses before any write ---


def _flag_only_world(tmp_path: Path, apm_binary_path: Path, target: str, scope: str) -> _World:
    """``targets`` unset in apm.yml: ``--target`` alone requests the experimental target."""
    world = _World(tmp_path, apm_binary_path, target, scope)
    data = load_yaml(world.manifest)
    del data["targets"]
    dump_yaml(data, world.manifest)
    return world


# Every user-scope command takes the lifecycle lock and may stamp the version
# check; neither is install state.
_COMMAND_INFRA = (
    ".apm-local/.apm-lifecycle.lock",
    ".apm/.apm-lifecycle.lock",
    ".cache/apm/last_version_check",
)


def _tree(root: Path, ignore: tuple[str, ...] = ()) -> dict[str, bytes | None]:
    """Every path under *root* with its bytes (``None`` for a directory)."""
    tree = {
        path.relative_to(root).as_posix(): None if path.is_dir() else path.read_bytes()
        for path in sorted(root.rglob("*"))
    }
    return {
        rel: data
        for rel, data in tree.items()
        if not any(rel == skip or rel.startswith(f"{skip}/") for skip in ignore)
        and not any(skip.startswith(f"{rel}/") for skip in ignore)
    }


def _assert_hint(result: CommandResult, target: str) -> None:
    output = result.stdout + result.stderr
    assert f"apm experimental enable {target}" in output, _evidence(result)
    assert f"The '{target}' target requires an experimental flag." in output, _evidence(result)


def _assert_only_hint(result: CommandResult, target: str) -> None:
    """The refused install prints today's hint and no install summary or interruption."""
    _assert_hint(result, target)
    output = result.stdout + result.stderr
    for absent in ("interrupted", "No files were installed", "apm.lock.yaml", "[x]"):
        assert absent not in output, _evidence(result)


@pytest.mark.parametrize(
    ("target", "scope"),
    [
        ("openclaw", "project"),
        ("grok-cloud", "project"),
        ("copilot-app", "user"),
        ("copilot-cowork", "user"),
    ],
)
def test_only_disabled_experimental_targets_requested_writes_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """#6328: the hint, exit 0, and the project or user root byte-identical."""
    world = _flag_only_world(tmp_path, apm_binary_path, target, scope)
    root = world.manifest.parent if scope == "project" else world.isolated.root / "home"
    ignore = _COMMAND_INFRA if scope == "user" else ()
    before = _tree(root, ignore)

    result = world.apm("install", "--target", target)

    assert result.returncode == 0, _evidence(result)
    _assert_only_hint(result, target)
    assert not (world.manifest.parent / "apm.lock.yaml").exists(), _evidence(result)
    assert not (world.manifest.parent / "apm_modules").exists(), _evidence(result)
    assert _tree(root, ignore) == before, _evidence(result)


def test_only_disabled_experimental_target_keeps_an_earlier_install(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6328: after a normal install, the refused run leaves lock and apm_modules byte-identical."""
    world = _flag_only_world(tmp_path, apm_binary_path, "openclaw", "project")
    first = world.apm("install", "--target", "claude")
    assert first.returncode == 0, _evidence(first)
    assert (world.project / "apm.lock.yaml").is_file(), _evidence(first)
    before = _tree(world.project)

    result = world.apm("install", "--target", "openclaw")

    assert result.returncode == 0, _evidence(result)
    _assert_hint(result, "openclaw")
    assert _tree(world.project) == before, _evidence(result)


def test_only_disabled_experimental_target_refuses_before_probing_a_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6328: ``install <pkg> --target openclaw`` refuses before probing or adding the package."""
    world = _flag_only_world(tmp_path, apm_binary_path, "openclaw", "project")
    before = _tree(world.project)

    result = world.apm("install", "owner/missing", "--target", "openclaw")

    assert result.returncode == 0, _evidence(result)
    _assert_only_hint(result, "openclaw")
    assert "owner/missing" not in result.stdout + result.stderr, _evidence(result)
    assert _tree(world.project) == before, _evidence(result)


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
def test_only_disabled_experimental_target_refuses_before_policy_discovery(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6328: a ``scripts:`` manifest under an uncached org policy refuses before any fetch."""
    world = _flag_only_world(tmp_path, apm_binary_path, "openclaw", "project")
    data = load_yaml(world.manifest)
    data["scripts"] = {"hello": "echo hello"}
    dump_yaml(data, world.manifest)
    for argv in (
        ("git", "init", "-q", "--initial-branch=main"),
        ("git", "remote", "add", "origin", "https://github.com/contoso/consumer.git"),
    ):
        subprocess.run(argv, cwd=world.project, env=world.env, check=True)
    repositories = LocalGitRepositoryFactory(
        world.isolated.repository_root, env=world.isolated.subprocess_env()
    )
    policy_source = world.isolated.package_root / "org-policy"
    policy_source.mkdir()
    dump_yaml(
        {"name": "org", "version": "1.0.0", "enforcement": "warn"},
        policy_source / "apm-policy.yml",
    )
    policy = repositories.create(".github", source_tree=policy_source)
    repositories.commit(policy, message="policy")
    ignore = (*_COMMAND_INFRA, ".apm-lifecycle.lock")
    roots = (world.project, world.isolated.config_root, world.isolated.cache_root)
    before = [_tree(root, ignore) for root in roots]

    with local_github_https_fixture(tmp_path / "certs", {"contoso/.github": policy}) as fx:
        env = fx.child_environment(world.env)
        result = world.runner.run(("install", "--target", "openclaw"), cwd=world.project, env=env)
        # The CLI's own release check is not install traffic.
        fetches = [seen for seen in fx.observations if "/contoso/" in seen.path]

    assert result.returncode == 0, _evidence(result)
    _assert_only_hint(result, "openclaw")
    assert fetches == [], fetches
    assert not (world.isolated.cache_root / POLICY_CACHE_DIR).exists(), _evidence(result)
    assert [_tree(root, ignore) for root in roots] == before, _evidence(result)


def test_only_disabled_experimental_target_discards_a_root_it_created(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6328: ``--root <new dir>`` with only a disabled target leaves no directory behind."""
    world = _flag_only_world(tmp_path, apm_binary_path, "openclaw", "project")
    before = _tree(world.project)

    result = world.apm("install", "--root", "new-root", "--target", "openclaw")

    assert result.returncode == 0, _evidence(result)
    _assert_only_hint(result, "openclaw")
    assert _tree(world.project) == before, _evidence(result)


def test_local_bundle_with_only_a_disabled_experimental_target_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6328: a local bundle install to a disabled target shows the hint and writes nothing."""
    world = _flag_only_world(tmp_path, apm_binary_path, "openclaw", "project")
    producer = world.package
    data = load_yaml(producer / "apm.yml")
    data["dependencies"] = {"apm": []}
    dump_yaml(data, producer / "apm.yml")
    for argv in (("install", "--no-policy", "--target", "claude"), ("pack", "-o", "out")):
        built = world.runner.run(argv, cwd=producer, env=world.env)
        assert built.returncode == 0, _evidence(built)
    bundles = [path for path in (producer / "out").iterdir() if path.is_dir()]
    assert len(bundles) == 1, bundles
    before = _tree(world.project)

    result = world.apm("install", str(bundles[0]), "--target", "openclaw")

    assert result.returncode == 0, _evidence(result)
    _assert_hint(result, "openclaw")
    assert _tree(world.project) == before, _evidence(result)


def test_mixed_enabled_and_disabled_targets_install_the_enabled_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: ``--target claude,openclaw`` hints for openclaw and installs for claude."""
    world = _flag_only_world(tmp_path, apm_binary_path, "openclaw", "project")

    result = world.apm("install", "--target", "claude,openclaw")

    assert result.returncode == 0, _evidence(result)
    _assert_hint(result, "openclaw")
    deployed = world.deployed()
    assert deployed and all(path.startswith(".claude/") for path in deployed), deployed
    assert all((world.project / path).exists() for path in deployed), deployed
    assert (world.project / "apm_modules").is_dir(), _evidence(result)


def test_an_enabled_experimental_target_flag_installs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: with the flag enabled, ``--target openclaw`` installs as before."""
    world = _flag_only_world(tmp_path, apm_binary_path, "openclaw", "project")
    world.flag("enable")

    result = world.apm("install", "--target", "openclaw")

    assert result.returncode == 0, _evidence(result)
    assert "requires an experimental flag" not in result.stdout + result.stderr, _evidence(result)
    deployed = world.deployed()
    assert any(path.endswith("kit-skill/SKILL.md") for path in deployed), deployed
    assert all((world.project / path).exists() for path in deployed), deployed


# --- #6447: the disabled-only --target refusal also holds with no apm.yml ---


def _no_manifest_world(tmp_path: Path, apm_binary_path: Path, target: str, scope: str) -> _World:
    """No apm.yml in the scope; a git origin makes the contoso org policy discoverable."""
    world = _World(tmp_path, apm_binary_path, target, scope)
    world.manifest.unlink()
    for argv in (
        ("git", "init", "-q", "--initial-branch=main"),
        ("git", "remote", "add", "origin", "https://github.com/contoso/consumer.git"),
    ):
        subprocess.run(argv, cwd=world.project, env=world.env, check=True)
    # A fresh release-check stamp: the CLI's own update check stays off the wire.
    for stamp in (
        world.isolated.home / ".cache" / "apm" / "last_version_check",
        world.isolated.home / "AppData" / "Local" / "apm" / "cache" / "last_version_check",
    ):
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.touch()
    return world


def _served_org(world: _World) -> dict[str, object]:
    """``contoso/pkg`` and the ``contoso/.github`` org policy, served from local repos."""
    repositories = LocalGitRepositoryFactory(
        world.isolated.repository_root, env=world.isolated.subprocess_env()
    )
    policy_source = world.isolated.package_root / "org-policy"
    policy_source.mkdir()
    dump_yaml(
        {"name": "org", "version": "1.0.0", "enforcement": "warn"},
        policy_source / "apm-policy.yml",
    )
    policy = repositories.create(".github", source_tree=policy_source)
    repositories.commit(policy, message="policy")
    package = repositories.create("pkg", source_tree=world.package)
    repositories.tag(package, "v1.0.0", repositories.commit(package, message="pkg"))
    return {"contoso/.github": policy, "contoso/pkg": package}


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
@pytest.mark.parametrize(("target", "scope"), [("openclaw", "project"), ("copilot-app", "user")])
def test_only_disabled_experimental_target_with_no_manifest_probes_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """#6447: no apm.yml, ``install contoso/pkg --target <t>``: hint, exit 0, zero requests."""
    world = _no_manifest_world(tmp_path, apm_binary_path, target, scope)
    served = _served_org(world)
    cwd = world.isolated.work_root if scope == "user" else world.project
    root = world.project if scope == "project" else world.isolated.home
    ignore = (*_COMMAND_INFRA, ".apm-lifecycle.lock")
    roots = (root, world.isolated.cache_root)
    before = [_tree(path, ignore) for path in roots]
    argv = ("install", *(("-g",) if scope == "user" else ()), "contoso/pkg", "--target", target)

    with local_github_https_fixture(tmp_path / "certs", served) as fx:
        result = world.runner.run(argv, cwd=cwd, env=fx.child_environment(world.env))
        requests = fx.observations

    assert result.returncode == 0, _evidence(result)
    _assert_only_hint(result, target)
    assert requests == (), requests
    assert not (world.isolated.cache_root / POLICY_CACHE_DIR).exists(), _evidence(result)
    assert not world.manifest.exists(), _evidence(result)
    assert [_tree(path, ignore) for path in roots] == before, _evidence(result)


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
def test_an_enabled_target_with_no_manifest_does_probe_the_package(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control for the zero-request oracle: an enabled target probes contoso/pkg."""
    world = _no_manifest_world(tmp_path, apm_binary_path, "openclaw", "project")
    served = _served_org(world)

    with local_github_https_fixture(tmp_path / "certs", served) as fx:
        argv = ("install", "contoso/pkg", "--target", "claude", "--dry-run")
        result = world.runner.run(argv, cwd=world.project, env=fx.child_environment(world.env))
        requests = fx.observations

    assert "requires an experimental flag" not in result.stdout + result.stderr, _evidence(result)
    assert any("/contoso/pkg" in seen.path for seen in requests), (requests, _evidence(result))


def test_mixed_targets_with_no_manifest_install_the_enabled_one(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6447 control: no apm.yml, ``--target claude,openclaw`` installs for claude as today."""
    world = _no_manifest_world(tmp_path, apm_binary_path, "openclaw", "project")

    result = world.apm("install", str(world.package), "--target", "claude,openclaw")

    assert result.returncode == 0, _evidence(result)
    _assert_hint(result, "openclaw")
    assert world.manifest.is_file(), _evidence(result)
    deployed = world.deployed()
    assert deployed and all(path.startswith(".claude/") for path in deployed), deployed
    assert all((world.project / path).exists() for path in deployed), deployed


@pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available")
def test_an_invalid_manifest_keeps_exit_2_with_a_disabled_only_target(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6447 control: an unknown apm.yml target exits 2 before any package probe or hint."""
    world = _no_manifest_world(tmp_path, apm_binary_path, "openclaw", "project")
    served = _served_org(world)
    dump_yaml(
        {"name": "consumer", "version": "1.0.0", "targets": ["no-such-target"]}, world.manifest
    )
    before = _tree(world.project)

    with local_github_https_fixture(tmp_path / "certs", served) as fx:
        argv = ("install", "contoso/pkg", "--target", "openclaw")
        result = world.runner.run(argv, cwd=world.project, env=fx.child_environment(world.env))
        requests = fx.observations

    assert result.returncode == 2, _evidence(result)
    assert _unknown_target_error("no-such-target") in result.stderr.splitlines(), _evidence(result)
    output = result.stdout + result.stderr
    assert "requires an experimental flag" not in output, _evidence(result)
    # Manifest validation precedes any network probe (#5815 precedence).
    assert requests == (), requests
    assert "Validating" not in output, _evidence(result)
    assert _tree(world.project) == before, _evidence(result)


def test_a_bare_install_with_no_manifest_keeps_the_missing_manifest_error(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6447 control: no apm.yml and no package, ``--target openclaw`` still exits 1."""
    world = _no_manifest_world(tmp_path, apm_binary_path, "openclaw", "project")
    before = _tree(world.project)

    result = world.apm("install", "--target", "openclaw")

    assert result.returncode == 1, _evidence(result)
    output = result.stdout + result.stderr
    assert "No apm.yml found" in output, _evidence(result)
    assert "requires an experimental flag" not in output, _evidence(result)
    assert _tree(world.project) == before, _evidence(result)
