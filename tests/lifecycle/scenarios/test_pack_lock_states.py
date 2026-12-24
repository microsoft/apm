"""``apm pack`` over a missing, a stale and a newer-APM lock (#4097, #7443).

PROMISE: P-INV-I5 -- ``pack --dry-run`` writes nothing, and the bundle is
built from apm.lock.yaml: a dependency apm.yml declares but the lock does not
record is not packed, and pack names it with the converging ``apm install``
(I7, #7443; source: docs/src/content/docs/reference/cli/pack.md,
"The bundle is built from apm.lock.yaml").
PROMISE: P-INV-I7 -- with dependencies declared and no apm.lock.yaml, every
bundle format refuses with the same line, exit 1, and writes nothing; the
printed ``apm install`` converges and pack then ships the dependency (#7443).
PROMISE: P-OWN-lockfile-generator-compatibility -- a lock written by a newer
APM in a format this APM reads only warns: pack builds from it as usual (#5549;
source: deps/lockfile_generator.py).

T4 (OP x SCOPE x LOCK) for OP=pack at project scope: pack has no user-scope
form. Each row applies I1-I9 through the scenario kit.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml

from tests.lifecycle.scenarios._kit import Scenario, assert_changes, credits
from tests.lifecycle.world import use_policy

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.lifecycle_smoke,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I5", "P-INV-I7", "P-OWN-lockfile-generator-compatibility"),
]

_FORMATS = ("claude-plugin", "agent-plugin")
_LOCK_MISSING = (
    "apm.lock.yaml not found -- run 'apm install' to resolve dependencies into "
    "apm.lock.yaml, then pack again."
)

_PACK = {"OP": "pack", "SCOPE": "project"}


def _installed(world) -> Scenario:
    use_policy(world, "allow")
    specs = {name: world.packages[f"{name}:git"].spec for name in ("p-skill", "p-lsp")}
    scenario = Scenario(world, specs, policy="allow")
    scenario.run("install p-skill")
    return scenario


def _packed(step) -> set[str]:
    return {line.strip() for line in step.result.stdout.splitlines()}


def _unlocked_lines(step) -> list[str]:
    """The [!] lines that name declared dependencies the lock does not record."""
    text = f"{step.result.stdout}\n{step.result.stderr}"
    return [line for line in text.splitlines() if "apm.lock.yaml does not record" in line]


def _bundle_paths(world) -> list[str]:
    """Bundle output and the plugin manifest a pack generates in the source."""
    project = world.project
    return sorted(
        path.relative_to(project).as_posix()
        for path in (
            project / "build",
            project / ".claude-plugin" / "plugin.json",
            project / ".github" / "plugin" / "plugin.json",
        )
        if path.exists()
    )


@pytest.mark.parametrize("fmt", _FORMATS)
def test_pack_refuses_declared_dependencies_without_a_lock(lifecycle_world, fmt) -> None:
    # The user declares p-skill in apm.yml and has not installed it: no lock yet.
    use_policy(lifecycle_world, "allow")
    spec = lifecycle_world.packages["p-skill:git"].spec
    scenario = Scenario(lifecycle_world, {"p-skill": spec}, policy="allow")
    manifest = lifecycle_world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {}).setdefault("apm", []).append(spec)
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    scenario.adopt("p-skill", lock="absent")
    assert not scenario.lock_path.exists()
    refused = scenario.run(f"pack --format {fmt}", exit=1)
    assert refused.result.returncode == 1
    assert _LOCK_MISSING in refused.output, refused.output
    assert refused.output.count("apm.lock.yaml not found") == 1, refused.output
    assert_changes(refused.changed, (), label=f"pack --format {fmt} without a lock")
    assert _bundle_paths(lifecycle_world) == [], "a refused pack writes no bundle"
    assert not scenario.lock_path.exists()
    # The printed remedy, run as printed, converges: pack then ships the dependency.
    scenario.run("install")
    packed = scenario.run(f"pack --format {fmt} --dry-run", exit=0)
    assert any(line.endswith("p-skill/SKILL.md") for line in _packed(packed)), packed.output
    assert _unlocked_lines(packed) == [], packed.output
    scenario.finish()


@pytest.mark.parametrize("fmt", _FORMATS)
def test_pack_without_dependencies_or_a_lock_still_packs(lifecycle_world, fmt) -> None:
    # Control (#3994): nothing to resolve, so no lock is needed. Policy on, as pack reads it.
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, {}, policy="allow")
    assert not scenario.lock_path.exists()
    step = scenario.run(f"pack --format {fmt}", exit=0)
    assert step.result.returncode == 0
    assert "apm.lock.yaml not found" not in step.output, step.output
    assert _unlocked_lines(step) == [], step.output
    assert (lifecycle_world.project / "build").is_dir(), step.output


@pytest.mark.parametrize("fmt", _FORMATS)
def test_pack_with_a_complete_lock_packs_its_dependencies(lifecycle_world, fmt) -> None:
    # Control: every declared dependency is locked, so pack warns about none.
    scenario = _installed(lifecycle_world)
    step = scenario.run(f"pack --format {fmt} --dry-run", exit=0)
    assert any(line.endswith("p-skill/SKILL.md") for line in _packed(step)), step.output
    assert _unlocked_lines(step) == [], step.output
    assert_changes(step.changed, (), label="pack --dry-run")
    scenario.finish()


def test_pack_builds_from_a_stale_lock(lifecycle_world) -> None:
    scenario = _installed(lifecycle_world)
    # Control: an approved, locked LSP package is packed (.lsp.json ships).
    scenario.run("install p-lsp")
    scenario.run("approve p-lsp")
    scenario.run("install")
    control = scenario.run("pack --dry-run", exit=0)
    assert ".lsp.json" in _packed(control), control.output
    manifest = lifecycle_world.project / "apm.yml"
    approvals = yaml.safe_load(manifest.read_text(encoding="utf-8"))["executables"]
    scenario.run("uninstall p-lsp")
    # The user declares p-lsp again, still approved, without locking it: the manifest
    # alone would ship .lsp.json, so its absence proves pack reads the lock.
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"].append(scenario.specs["p-lsp"])
    data["executables"] = approvals
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")
    scenario.model = scenario.model.approve("p-lsp", scenario.kinds["p-lsp"])
    scenario.adopt("p-lsp", lock="stale")
    step = scenario.run("pack --dry-run", exit=0, credit=[{**_PACK, "LOCK": "stale"}])
    listed = _packed(step)
    assert "skills/p-skill/SKILL.md" in listed, step.output
    assert ".lsp.json" not in listed, "a dependency the lock does not record is not packed"
    # I7 (#7443): the omission is named once, with the install that converges.
    unlocked = _unlocked_lines(step)
    assert len(unlocked) == 1, step.output
    assert unlocked[0].startswith("[!]"), unlocked
    assert "p-lsp" in unlocked[0] and "p-skill" not in unlocked[0], unlocked
    assert "run 'apm install'" in unlocked[0], unlocked
    assert_changes(step.changed, (), label="pack --dry-run")
    # --json reports the same line once in its warnings, and prints no text line.
    as_json = scenario.run("pack --dry-run --json", exit=0)
    report = json.loads(as_json.result.stdout)
    named = [line for line in report["warnings"] if "apm.lock.yaml does not record" in line]
    assert named == [unlocked[0].removeprefix("[!]").strip()], report["warnings"]
    assert "[!]" not in as_json.result.stdout, as_json.result.stdout
    # The printed remedy, run as printed, converges: pack then ships p-lsp, silently.
    scenario.run("install")
    converged = scenario.run("pack --dry-run", exit=0)
    assert ".lsp.json" in _packed(converged), converged.output
    assert _unlocked_lines(converged) == [], converged.output
    scenario.finish()


def test_pack_warns_and_builds_from_a_lock_a_newer_apm_wrote(lifecycle_world) -> None:
    scenario = _installed(lifecycle_world)
    text = scenario.lock_path.read_text(encoding="utf-8")
    text, count = re.subn(r"^apm_version: .*$", "apm_version: 99.0.0", text, flags=re.M)
    assert count == 1, text
    scenario.lock_path.write_text(text, encoding="utf-8")
    scenario.model = scenario.model.with_lock("newer-generator")
    # The kit holds the step to the one-warning law (#5549).
    step = scenario.run("pack --dry-run", exit=0, credit=[{**_PACK, "LOCK": "newer-generator"}])
    assert "skills/p-skill/SKILL.md" in _packed(step), step.output
    assert_changes(step.changed, (), label="pack --dry-run")
    scenario.finish()


CREDITS = credits(
    __file__,
    {
        "test_pack_builds_from_a_stale_lock": [{**_PACK, "LOCK": "stale"}],
        "test_pack_warns_and_builds_from_a_lock_a_newer_apm_wrote": [
            {**_PACK, "LOCK": "newer-generator"}
        ],
    },
)
