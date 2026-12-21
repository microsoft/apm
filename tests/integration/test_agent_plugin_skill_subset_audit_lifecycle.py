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


def test_a_fetched_sibling_its_own_targets_skip_never_makes_the_install_succeed(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Copilot thread outcome.py:276 (#2796): with ``targets: [claude]`` the Agent Plugin
    is skipped and the only sibling, freshly fetched from git, restricts itself to
    ``[codex]``, so nothing deploys. A fetch is not a deployment: install fails and
    writes nothing, as a repeat or frozen install (which fetch nothing) would."""
    from tests.utils.local_git_repository import LocalGitRepositoryFactory
    from tests.utils.local_package import LocalPackageFactory

    isolated = IsolatedApmEnvironment.create(tmp_path / "world", base_env=dict(os.environ))
    repositories = LocalGitRepositoryFactory(
        isolated.repository_root, env=isolated.subprocess_env()
    )
    sibling = LocalPackageFactory(isolated.package_root).create("sib", targets=("codex",))
    LocalPackageFactory(isolated.package_root).add_skill(sibling, "sib", _skill("sib"))
    repository = repositories.create("sib", source_tree=sibling.root)
    repositories.commit(repository, message="Publish sib")
    url = "https://github.com/apm-fixture-org/sib"
    env = repositories.url_rewrite_subprocess_env_many(((repository, url),))
    project = isolated.work_root / "consumer"
    _world(project, ("claude",), plain=False)
    manifest = project / "apm.yml"
    _write(
        manifest,
        manifest.read_text(encoding="utf-8")
        + f"    - git: {url}\n      ref: main\n      targets: [codex]\n",
    )
    policy = isolated.work_root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="ascii")
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)

    installed = runner.run(("install", "--policy", str(policy)), cwd=project, env=env)

    text = installed.stdout + installed.stderr
    assert text.isascii(), _evidence(installed)
    assert installed.returncode == 1, _evidence(installed)
    assert "enforcement=block" in text, _evidence(installed)
    assert "No selected target received this package" in text, _evidence(installed)
    assert "Installation failed" in text, _evidence(installed)
    assert not (project / "apm.lock.yaml").exists(), _evidence(installed)
    assert not (project / ".claude" / "skills").exists(), _evidence(installed)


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
