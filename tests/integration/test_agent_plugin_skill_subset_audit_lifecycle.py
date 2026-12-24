"""APMLifecycle: audit reads an Agent Plugin's recorded skill subset as install does (#7511).

PROMISE: P-INV-I3 -- for an Agent Plugin dependency with ``skills: [two]``,
``apm install``, ``apm install --frozen`` and ``apm audit --ci`` agree whether
``targets:`` skips the plugin or deploys it: audit never reports a recorded
skill as missing when the package holds it, and an error reading the plugin
is reported as that error, never as missing skills (record 7914122320).

PROMISE: P-INV-I2 -- a repeated install is a byte-for-byte no-op.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from apm_cli.agent_plugins.constants import PLUGIN_SCHEMA_ID
from apm_cli.utils.yaml_io import load_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I3", "P-INV-I2"),
]

_MISSING = "recorded skill subset path(s) not found in package tree"
_UNREADABLE = "the package's skills could not be read"
# Policy enforcement on: block mode, denying nothing these cells install.
_POLICY = "name: org\nversion: '1.0'\nenforcement: block\ndependencies:\n  deny:\n    - contoso/forbidden\n"
_SHAPES = {
    # The plain skill keeps the install non-empty while the plugin is skipped.
    "skipped-by-targets": (("claude",), True),
    "skipped-by-codex": (("codex",), True),
    "copilot": (("copilot",), False),
    "claude-and-copilot": (("claude", "copilot"), False),
}


def _evidence(result: CommandResult) -> str:
    return f"exit={result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: Skill {name}.\n---\n# {name}\n"


def _world(project: Path, targets: tuple[str, ...], plain: bool, selected: bool = True) -> None:
    """An Agent Plugin ``kit`` with skills ``one`` and ``two``; the consumer selects ``two``."""
    kit = project / "vendor" / "kit"
    _write(
        kit / "plugin.json",
        f'{{"$schema": "{PLUGIN_SCHEMA_ID}", "name": "kit", "version": "1.0.0"}}\n',
    )
    for name in ("one", "two"):
        _write(kit / "skills" / name / "SKILL.md", _skill(name))
    _write(project / "vendor" / "solo" / "SKILL.md", _skill("solo"))
    kit_entry = (
        "    - path: ./vendor/kit\n      skills: [two]\n" if selected else "    - ./vendor/kit\n"
    )
    _write(
        project / "apm.yml",
        f"name: consumer\nversion: 1.0.0\ntargets: [{', '.join(targets)}]\n"
        "dependencies:\n  apm:\n" + kit_entry + ("    - ./vendor/solo\n" if plain else ""),
    )


def _cli(tmp_path: Path, apm_binary_path: Path, shape: str, selected: bool = True):
    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    env = isolated.subprocess_env()
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    project = isolated.work_root / "consumer"
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    targets, plain = _SHAPES[shape]
    _world(project, targets, plain, selected)

    def apm(*args: str) -> CommandResult:
        if args[0] in ("install", "audit"):
            args = (*args, "--policy", str(policy))
        result = runner.run(args, cwd=project, env=env)
        for stream in (result.stdout, result.stderr):
            assert stream.isascii(), _evidence(result)
        return result

    return project, targets, apm


def _kit_row(project: Path) -> dict:
    lock = load_yaml(project / "apm.lock.yaml")
    return next(dep for dep in lock["dependencies"] if dep["name"] == "kit")


@pytest.mark.parametrize("shape", list(_SHAPES))
def test_install_frozen_and_audit_agree_on_a_skills_selected_agent_plugin(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    project, targets, apm = _cli(tmp_path, apm_binary_path, shape)

    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert "enforcement=block" in installed.stdout + installed.stderr, _evidence(installed)
    row = _kit_row(project)
    assert row["skill_subset"] == ["two"]
    if "copilot" in targets:
        # The native route loads the whole plugin; its fingerprint is what drift verifies.
        plugin = project / row["native_plugin"]["root"]
        assert (plugin / "skills" / "one" / "SKILL.md").is_file()
        assert (plugin / "skills" / "two" / "SKILL.md").is_file()
        assert row["native_plugin"]["fingerprint"] == row["content_hash"]
    else:
        assert "native_plugin" not in row
    before = LifecycleStateSnapshot.capture(project, targets=targets)

    audit = apm("audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)
    assert _MISSING not in audit.stdout + audit.stderr, _evidence(audit)
    frozen = apm("install", "--frozen")
    assert frozen.returncode == 0, _evidence(frozen)
    assert LifecycleStateSnapshot.capture(project, targets=targets) == before
    # The full frozen path: the package is fetched again, not read from apm_modules.
    shutil.rmtree(project / "apm_modules")
    fetched = apm("install", "--frozen")
    assert fetched.returncode == 0, _evidence(fetched)
    assert LifecycleStateSnapshot.capture(project, targets=targets) == before
    refetched_audit = apm("audit", "--ci")
    assert refetched_audit.returncode == 0, _evidence(refetched_audit)
    repeat = apm("install")
    assert repeat.returncode == 0, _evidence(repeat)
    assert LifecycleStateSnapshot.capture(project, targets=targets) == before


@pytest.mark.parametrize("shape", ["skipped-by-targets", "copilot"])
def test_audit_still_reports_a_really_missing_skill_and_its_remedy_converges(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    project, _targets, apm = _cli(tmp_path, apm_binary_path, shape)
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    shutil.rmtree(project / "apm_modules" / "_local" / "kit" / "skills" / "two")

    audit = apm("audit", "--ci")
    text = audit.stdout + audit.stderr
    assert audit.returncode == 1, _evidence(audit)
    assert f"./vendor/kit: {_MISSING}: two" in text, _evidence(audit)
    assert "regenerate lockfile (apm install)" in text, _evidence(audit)

    remedy = apm("install")
    assert remedy.returncode == 0, _evidence(remedy)
    assert (project / "apm_modules" / "_local" / "kit" / "skills" / "two" / "SKILL.md").is_file()
    healed = apm("audit", "--ci")
    assert healed.returncode == 0, _evidence(healed)
    assert apm("install", "--frozen").returncode == 0


def test_an_unreadable_plugin_is_reported_as_that_error_not_as_missing_skills(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "skipped-by-targets")
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    _write(project / "apm_modules" / "_local" / "kit" / "plugin.json", "{bad\n")

    audit = apm("audit", "--ci")
    text = audit.stdout + audit.stderr
    assert audit.returncode == 1, _evidence(audit)
    assert f"./vendor/kit: {_UNREADABLE} -- " in text, _evidence(audit)
    assert "Invalid JSON" in text, _evidence(audit)
    assert _MISSING not in text, _evidence(audit)


@pytest.mark.parametrize("shape", ["skipped-by-targets", "copilot"])
def test_a_plugin_without_a_skills_selection_audits_clean(
    tmp_path: Path, apm_binary_path: Path, shape: str
) -> None:
    """Control: no ``skills:`` selection records no subset, so audit never reads one."""
    project, _targets, apm = _cli(tmp_path, apm_binary_path, shape, selected=False)
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert "skill_subset" not in _kit_row(project)

    audit = apm("audit", "--ci")
    assert audit.returncode == 0, _evidence(audit)
    assert "skill-subset-consistency" in audit.stdout, _evidence(audit)


def test_a_config_only_apm_yml_beside_the_plugin_is_read_through_its_ir(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot thread reachability.py:386: an Agent Plugin may carry a config-only
    ``apm.yml`` sidecar (``includes: []``, no name or version); install accepts it, and
    audit reads the plugin through its canonical IR, never as an unverifiable node."""
    project, targets, apm = _cli(tmp_path, apm_binary_path, "copilot")
    _write(project / "vendor" / "kit" / "apm.yml", "includes: []\n")

    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    before = LifecycleStateSnapshot.capture(project, targets=targets)
    audit = apm("audit", "--ci")
    frozen = apm("install", "--frozen")

    text = audit.stdout + audit.stderr
    assert audit.returncode == 0, _evidence(audit)
    assert "selection unverified" not in text and _MISSING not in text, _evidence(audit)
    assert frozen.returncode == 0, _evidence(frozen)
    assert LifecycleStateSnapshot.capture(project, targets=targets) == before


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permissions that bind the current user",
)
def test_an_unreadable_skills_folder_is_reported_as_that_error_not_as_missing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot thread ci_checks_support.py:114: only a missing folder means "no skills";
    a PermissionError enumerating the plugin's ``skills/`` is reported as that error."""
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "skipped-by-targets")
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    skills = project / "apm_modules" / "_local" / "kit" / "skills"
    skills.chmod(0)
    try:
        audit = apm("audit", "--ci")
    finally:
        skills.chmod(0o755)

    text = audit.stdout + audit.stderr
    assert audit.returncode == 1, _evidence(audit)
    assert f"./vendor/kit: {_UNREADABLE} -- " in text, _evidence(audit)
    assert "Permission denied" in text, _evidence(audit)
    assert _MISSING not in text, _evidence(audit)


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX permissions that bind the current user",
)
def test_an_unreadable_selected_skill_file_is_reported_as_that_error(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot thread ci_checks_support.py:108: the loader skips a selected skill it
    cannot read (an error diagnostic, not a validation error); audit reports that
    read error instead of finding the skill by its folder name."""
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "skipped-by-targets")
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    selected = project / "apm_modules" / "_local" / "kit" / "skills" / "two" / "SKILL.md"
    selected.chmod(0)
    try:
        audit = apm("audit", "--ci")
    finally:
        selected.chmod(0o644)

    text = audit.stdout + audit.stderr
    assert audit.returncode == 1, _evidence(audit)
    assert f"./vendor/kit: {_UNREADABLE} -- " in text, _evidence(audit)
    assert _MISSING not in text, _evidence(audit)
    assert (project / "apm_modules" / "_local" / "kit" / "skills" / "two").is_dir()


@pytest.mark.skipif(
    sys.platform == "win32", reason="a directory symlink needs privileges on Windows"
)
def test_a_symlinked_skills_folder_is_reported_not_passed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL v5 (42886fd0): the loader reports a ``skills/`` folder that is a symlink on
    component ``skills``, not on one skill; with ``skills: [two]`` recorded, audit
    names that read error instead of passing (v1.0.0 and main exit 1 too)."""
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "skipped-by-targets")
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    kit = project / "apm_modules" / "_local" / "kit"
    moved = tmp_path / "moved-skills"
    shutil.move(str(kit / "skills"), moved)
    (kit / "skills").symlink_to(moved, target_is_directory=True)

    audit = apm("audit", "--ci")

    text = audit.stdout + audit.stderr
    assert audit.returncode == 1, _evidence(audit)
    assert f"./vendor/kit: {_UNREADABLE} -- " in text, _evidence(audit)
    assert (kit / "skills").is_symlink()


@pytest.mark.skipif(
    sys.platform == "win32", reason="a directory symlink needs privileges on Windows"
)
def test_a_plugin_copy_linked_outside_apm_modules_is_reported_not_aborted(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot thread ci_checks_support.py:100: ``apm_modules/_local/kit`` linked
    outside apm_modules fails the install-path containment check; audit completes and
    reports that read error instead of aborting."""
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "skipped-by-targets")
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    kit = project / "apm_modules" / "_local" / "kit"
    outside = tmp_path / "outside-kit"
    shutil.move(str(kit), outside)
    kit.symlink_to(outside, target_is_directory=True)

    audit = apm("audit", "--ci")

    text = audit.stdout + audit.stderr
    assert audit.returncode == 1, _evidence(audit)
    assert "could not be read" in text, _evidence(audit)
    assert "Traceback" not in text, _evidence(audit)


def test_a_plugin_without_a_skills_folder_audits_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Healthy control (QL v5): an Agent Plugin with no ``skills/`` folder and no
    recorded subset installs and audits clean; the folder-level check only reads a
    folder that is there."""
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "skipped-by-targets", selected=False)
    shutil.rmtree(project / "vendor" / "kit" / "skills")
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)

    audit = apm("audit", "--ci")

    assert audit.returncode == 0, _evidence(audit)
    assert _UNREADABLE not in audit.stdout + audit.stderr, _evidence(audit)
    assert not (project / "vendor" / "kit" / "skills").exists()


@pytest.mark.parametrize("selected", [True, False], ids=["subset", "no-subset"])
def test_a_root_skill_md_beside_the_skills_folder_keeps_the_selection(
    tmp_path: Path, apm_binary_path: Path, selected: bool
) -> None:
    """Copilot thread skill_integrator.py:814: an Agent Plugin may hold a root
    ``SKILL.md`` and ``skills/two/SKILL.md``; audit reads the plugin's canonical
    skills, so the recorded ``skills: [two]`` is present, not missing."""
    project, _targets, apm = _cli(
        tmp_path, apm_binary_path, "skipped-by-targets", selected=selected
    )
    _write(project / "vendor" / "kit" / "SKILL.md", _skill("kit"))
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    assert (project / "apm_modules" / "_local" / "kit" / "SKILL.md").is_file()

    audit = apm("audit", "--ci")

    assert audit.returncode == 0, _evidence(audit)
    assert _MISSING not in audit.stdout + audit.stderr, _evidence(audit)


def test_a_skill_bundle_with_a_recorded_subset_audits_clean(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Healthy control (Regent): a non-plugin skill bundle with ``skills: [two]`` keeps
    the integrator's selectable names; install and audit agree at 0."""
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "copilot")
    shutil.rmtree(project / "vendor" / "kit")
    for name in ("one", "two"):
        _write(project / "vendor" / "bundle" / "skills" / name / "SKILL.md", _skill(name))
    _write(
        project / "apm.yml",
        "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./vendor/bundle\n      skills: [two]\n",
    )
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    lock = load_yaml(project / "apm.lock.yaml")
    row = next(dep for dep in lock["dependencies"] if dep["name"] == "bundle")
    assert row["skill_subset"] == ["two"], row
    assert row.get("package_type") != "agent_plugin", row

    audit = apm("audit", "--ci")

    assert audit.returncode == 0, _evidence(audit)
    assert _MISSING not in audit.stdout + audit.stderr, _evidence(audit)


def _case_sensitive(folder: Path) -> bool:
    probe = folder / "case-probe"
    probe.mkdir(parents=True)
    try:
        (folder / "CASE-PROBE").mkdir()
    except FileExistsError:
        return False
    return True


def test_a_case_ambiguous_skills_folder_is_reported_not_passed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot thread ci_checks_support.py:93: ``skills/`` beside ``Skills/`` disables
    the plugin's skills tree (an error on component ``skills``); with ``skills: [two]``
    recorded, audit names that read error instead of finding ``two`` on disk."""
    if not _case_sensitive(tmp_path / "probe"):
        pytest.skip("needs a case-sensitive filesystem")
    project, _targets, apm = _cli(tmp_path, apm_binary_path, "skipped-by-targets")
    installed = apm("install")
    assert installed.returncode == 0, _evidence(installed)
    kit = project / "apm_modules" / "_local" / "kit"
    _write(kit / "Skills" / "two" / "SKILL.md", _skill("two"))

    audit = apm("audit", "--ci")

    text = audit.stdout + audit.stderr
    assert audit.returncode == 1, _evidence(audit)
    assert f"./vendor/kit: {_UNREADABLE} -- " in text, _evidence(audit)
    assert (kit / "skills" / "two" / "SKILL.md").is_file()


def test_a_parked_codex_bundle_never_makes_a_target_skip_install_succeed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot thread outcome.py:281 (#2796): ``install -g`` with ``targets: [codex]``
    skips the Agent Plugin, and the Codex native bundle parks awaiting executable
    approval; neither deploys, so the install fails, and no Codex config is written.
    Policy is on through ``apm config set policy-source`` (``-g`` takes no ``--policy``)."""
    from tests.integration.test_approve_parked_native_plugin_lifecycle import _codex_world

    world, bundle = _codex_world(tmp_path, apm_binary_path)
    kit = world.packages / "kit"
    _write(kit / "plugin.json", f'{{"$schema": "{PLUGIN_SCHEMA_ID}", "name": "kit"}}\n')
    _write(kit / "skills" / "one" / "SKILL.md", _skill("one"))
    policy = world.packages.parent / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    configured = world.apm("config", "set", "policy-source", str(policy))
    assert configured.returncode == 0, _evidence(configured)

    installed = world.apm("install", "-g", str(kit), str(bundle))

    text = installed.stdout + installed.stderr
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert "Parked native plugin" in text, _evidence(installed)
    assert "No selected target received this package" in text, _evidence(installed)
    assert "Installation failed" in text, _evidence(installed)
    assert not (world.home / ".codex" / "config.toml").exists(), _evidence(installed)
