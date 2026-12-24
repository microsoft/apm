"""User-scope ``audit --ci`` judges the targets ``install -g`` recorded (#7709).

With no ``targets:`` in ``~/.apm/apm.yml``, ``apm install -g --target T``
records T in the user lockfile. ``audit --ci`` must replay those same targets
instead of falling back to harness detection, which never selects an
explicit-only target such as antigravity, and so reported every deployed skill
as drift.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS
from tests.lifecycle.known import KnownFailure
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
        self.manifest.write_text("name: user\nversion: 1.0.0\ndependencies:\n  apm: []\n")
        self.declare(declared)

    def declare(self, targets: list[str] | None) -> None:
        """Rewrite the manifest's ``targets:`` (``None`` removes it), keeping its deps."""
        text = self.manifest.read_text(encoding="utf-8")
        deps = text[text.index("dependencies:") :]
        listed = "".join(f"  - {name}\n" for name in targets or ())
        declared = "" if targets is None else f"targets:\n{listed}" if targets else "targets: []\n"
        self.manifest.write_text(f"name: user\nversion: 1.0.0\n{declared}{deps}", "utf-8")

    def plant(self, relative: str) -> Path:
        """A user-authored skill APM never deployed: it must never be audited or removed."""
        path = self.env.home / relative / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nname: mine\ndescription: mine\n---\n\nUser.\n", "utf-8")
        return path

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


def test_user_content_scan_judges_the_recorded_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """file_scanner's drift pass reads the same target set as audit --ci."""
    world = _World(tmp_path, apm_binary_path)
    world.install(["antigravity"])
    scan = world.run("audit", cwd=world.env.home / ".apm")
    output = " ".join((scan.stdout + scan.stderr).split())
    assert scan.returncode == 0, output
    assert "No drift detected" in output and "Drift detected" not in output


def test_user_update_is_unchanged_by_the_recorded_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: update -g (exec-decision staleness) converges and writes nothing."""
    world = _World(tmp_path, apm_binary_path)
    world.install(["antigravity"])
    before = world.home_state()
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


def test_user_declared_empty_targets_judges_only_the_recorded_rows(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6968 now holds at user scope: ``targets: []`` audits what the lock records."""
    world = _World(tmp_path, apm_binary_path)
    world.install(["antigravity"])
    world.declare([])
    decoys = [
        world.plant(f"{KNOWN_TARGETS[name].for_scope(user_scope=True).root_dir}/skills/decoy")
        for name in _DETECTED
    ]
    result = world.audit()
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 0, output
    assert "/skills/decoy/" not in output
    edited = world.skill_path("antigravity", "alpha")
    edited.write_text(edited.read_text(encoding="utf-8") + "\nhand edit\n", "utf-8")
    result = world.audit()
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    # The drift replay judges the recorded row itself, not only the content hash.
    assert f"modified: {edited.relative_to(world.env.home).as_posix()}" in output
    assert "/skills/decoy/" not in output
    assert all(decoy.is_file() for decoy in decoys)


def test_user_dropped_target_is_cleaned_and_nothing_else(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A declared set that drops a recorded target: only APM-owned rows go."""
    kept, never = _DETECTED[0], _DETECTED[1]
    world = _World(tmp_path, apm_binary_path, declared=["antigravity", kept])
    world.install(["antigravity", kept])
    antigravity_root = KNOWN_TARGETS["antigravity"].for_scope(user_scope=True).root_dir
    never_root = KNOWN_TARGETS[never].for_scope(user_scope=True).root_dir
    mine = [
        world.plant(f"{antigravity_root}/skills/mine"),
        world.plant(f"{never_root}/skills/alpha"),
    ]
    world.declare([kept])
    result = world.audit()
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    dropped = {
        world.skill_path("antigravity", s).relative_to(world.env.home).as_posix() for s in _SKILLS
    }
    assert all(path in output for path in dropped), output

    before = world.home_state()
    result = world.run("install", "-g")
    assert result.returncode == 0, result.stdout + result.stderr
    after = world.home_state()
    assert set(before) - set(after) == dropped
    assert {p for p in after if p not in before or before[p] != after[p]} <= {
        p for p in after if p.startswith(".apm/")
    }
    assert world.audit().returncode == 0

    before = world.home_state()
    result = world.run("uninstall", "-g", str(world.package.root))
    assert result.returncode == 0, result.stdout + result.stderr
    removed = set(before) - set(world.home_state())
    assert {p for p in removed if not p.startswith(".apm/")} == {
        world.skill_path(kept, s).relative_to(world.env.home).as_posix() for s in _SKILLS
    }
    assert all(path.is_file() for path in mine)


# The remedy audit --ci prints after a hand edit names bare 'apm install -g',
# which re-detects harnesses instead of replaying the recorded antigravity
# target, so the audit still fails after it runs. Same on v1.0.0 and 9e2e36cb.
_REMEDY_7710 = KnownFailure(
    "#7710",
    "the printed 'apm install -g' remedy for an edited user-scope antigravity skill "
    "does not re-target antigravity, so audit --ci still fails; same on v1.0.0",
    r"printed remedy .* left audit --ci at rc 1",
)
_PRINTED_COMMAND = re.compile(r"run '(apm [^']+)'")


@_REMEDY_7710.mark()
def test_user_audit_printed_remedy_converges_as_printed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Step 9: run the remedy audit --ci prints, exactly as printed."""
    world = _World(tmp_path, apm_binary_path)
    world.install(["antigravity"])
    edited = world.skill_path("antigravity", "alpha")
    edited.write_text(edited.read_text(encoding="utf-8") + "\nhand edit\n", "utf-8")
    result = world.audit()
    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, output
    commands = {m for m in _PRINTED_COMMAND.findall(output) if m.startswith("apm install")}
    assert len(commands) == 1, output
    (printed,) = commands
    assert "aside" in output, output
    edited.rename(tmp_path / "aside-SKILL.md")
    remedy = world.run(*shlex.split(printed)[1:])
    assert remedy.returncode == 0, remedy.stdout + remedy.stderr
    after = world.audit()
    assert after.returncode == 0, (
        f"printed remedy {printed!r} left audit --ci at rc {after.returncode}: "
        + " ".join((after.stdout + after.stderr).split())[-400:]
    )
    assert edited.is_file()
