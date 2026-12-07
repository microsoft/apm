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
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._policy_scope_kit import skill_package_tree
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-manifest-target-declaration", "P-INV-I7", "P-INV-I8"),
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
