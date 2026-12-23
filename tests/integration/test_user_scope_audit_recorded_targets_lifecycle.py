"""User-scope ``audit --ci`` judges the targets ``install -g`` recorded (#7709).

With no ``targets:`` in ``~/.apm/apm.yml``, ``apm install -g --target T``
records T in the user lockfile. ``audit --ci`` must replay those same targets
instead of falling back to harness detection, which never selects an
explicit-only target such as antigravity, and so reported every deployed skill
as drift.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.promise("P-LAW-outcome.status_matches_state"),
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
]

_SKILLS = ("alpha", "beta")
_FLAG_FREE_USER_SKILL_TARGETS = sorted(
    name
    for name, profile in KNOWN_TARGETS.items()
    if profile.user_supported is True
    and profile.requires_flag is None
    and "skills" in profile.primitives
)
# Explicit-only targets are never auto-detected: the failing fallback missed them.
_EXPLICIT_ONLY = sorted(
    name
    for name, profile in KNOWN_TARGETS.items()
    if not profile.detect_by_dir
    and profile.requires_flag is None
    and profile.user_supported
    and "skills" in profile.primitives
)
_DETECTED = [n for n in _FLAG_FREE_USER_SKILL_TARGETS if KNOWN_TARGETS[n].detect_by_dir]
_CELLS = {
    "antigravity": ["antigravity"],
    "explicit-only": _EXPLICIT_ONLY[:4],
    "antigravity-plus-detected": ["antigravity", *_DETECTED[:3]],
}


class _World:
    def __init__(
        self, tmp_path: Path, apm_binary_path: Path, *, declared: list[str] | None = None
    ) -> None:
        self.env = IsolatedApmEnvironment.create(tmp_path / "world", base_env={})
        self.process_env = self.env.subprocess_env()
        self.runner = ApmLifecycleRunner((str(apm_binary_path),))
        factory = LocalPackageFactory(self.env.package_root)
        self.package = factory.create("skills-pkg")
        for name in _SKILLS:
            factory.add_skill(
                self.package, name, f"---\nname: {name}\ndescription: {name}\n---\n\nBody.\n"
            )
        # Given: a user manifest that declares no targets (or *declared*).
        self.manifest = self.env.home / ".apm" / "apm.yml"
        targets = "".join(f"  - {name}\n" for name in declared or ())
        self.manifest.write_text(
            "name: user\nversion: 1.0.0\n"
            + (f"targets:\n{targets}" if declared else "")
            + "dependencies:\n  apm: []\n",
            encoding="utf-8",
        )

    def run(self, *args: str, cwd: Path | None = None) -> CommandResult:
        return self.runner.run(
            args,
            scenario_id="-".join(args[:2]),
            cwd=cwd or self.env.work_root,
            env=self.process_env,
        )

    def install(self, targets: list[str]) -> CommandResult:
        result = self.run("install", "-g", str(self.package.root), "--target", ",".join(targets))
        assert result.returncode == 0, result.stdout + result.stderr
        return result

    def audit(self) -> CommandResult:
        return self.run("audit", "--ci", cwd=self.env.home / ".apm")

    def skill_path(self, target: str, skill: str) -> Path:
        profile = KNOWN_TARGETS[target].for_scope(user_scope=True)
        assert profile is not None
        return self.env.home / profile.root_dir / "skills" / skill / "SKILL.md"

    def home_state(self) -> dict[str, str]:
        return {
            path.relative_to(self.env.home).as_posix(): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in sorted(self.env.home.rglob("*"))
            if path.is_file() and not path.name.endswith(".apm-lifecycle.lock")
        }


@pytest.mark.parametrize("targets", list(_CELLS.values()), ids=list(_CELLS))
def test_user_install_with_undeclared_targets_audits_clean_and_converges(
    tmp_path: Path, apm_binary_path: Path, targets: list[str]
) -> None:
    world = _World(tmp_path, apm_binary_path)
    assert len(targets) == len(set(targets)) >= 1
    world.install(targets)
    assert "targets" not in world.manifest.read_text(encoding="utf-8")
    deployed = world.skill_path("antigravity", "alpha")
    assert deployed.is_file()

    result = world.audit()
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "drift detected:" not in output
    assert "no drift detected against lockfile" in " ".join(output.split())
    assert "orphaned (" not in output and "unintegrated (" not in output

    # I2: the same install again writes no byte under HOME.
    before = world.home_state()
    world.install(targets)
    assert world.home_state() == before
    assert world.audit().returncode == 0

    # The other user-scope readers of the audit target set agree: the content
    # scan with its drift pass, and update -g (exec-decision staleness).
    scan = world.run("audit", cwd=world.env.home / ".apm")
    scan_output = " ".join((scan.stdout + scan.stderr).split())
    assert scan.returncode == 0, scan_output
    assert "No drift detected" in scan_output and "Drift detected" not in scan_output
    updated = world.run("update", "-g", "--yes")
    assert updated.returncode == 0, updated.stdout + updated.stderr
    assert world.home_state() == before


def test_user_install_with_declared_targets_still_audits_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: a declared ``targets:`` wins over the recorded set, as before."""
    world = _World(tmp_path, apm_binary_path, declared=["antigravity"])
    world.install(["antigravity"])
    result = world.audit()
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("damage", ["edited", "deleted"])
def test_user_audit_still_names_a_damaged_antigravity_skill(
    tmp_path: Path, apm_binary_path: Path, damage: str
) -> None:
    world = _World(tmp_path, apm_binary_path)
    world.install(["antigravity"])
    deployed = world.skill_path("antigravity", "alpha")
    if damage == "edited":
        deployed.write_text(deployed.read_text(encoding="utf-8") + "\nhand edit\n", "utf-8")
    else:
        deployed.unlink()
    result = world.audit()
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    assert deployed.relative_to(world.env.home).as_posix() in output
    # Only the damaged skill is reported; its untouched sibling is not.
    assert world.skill_path("antigravity", "beta").relative_to(world.env.home).as_posix() not in (
        output
    )
