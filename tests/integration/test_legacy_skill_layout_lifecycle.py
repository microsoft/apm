"""Real-CLI lifecycle: skill re-integration keeps the layout the install used (#3773).

``apm install --legacy-skill-paths`` deploys skills to per-client roots
(``.github/skills`` at project scope, ``~/.copilot/skills`` at user scope)
instead of the shared ``.agents/skills``. Every later path that re-integrates
skills without the flag -- the ``apm audit --ci`` drift replay and the
uninstall survivor rebuild -- must deploy to the same layout, derived from the
recorded deployments, so a clean legacy install is not reported as drift and
survivors are not copied into ``.agents/skills`` unrecorded.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from apm_cli.integration.targets import KNOWN_TARGETS, USER_ROOT_ENV_VARS, USER_ROOT_VARIABLES
from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import CommandResult
from tests.utils.local_github_https_fixture import openssl_executable
from tests.utils.skill_selection_world import (
    AUDIT_CI,
    INSTALL,
    SkillSelectionWorld,
    audit_failures,
    locked,
    skill_dirs,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.skipif(openssl_executable() is None, reason="openssl CLI not available"),
]

_SKILLS = ("alpha", "beta", "gamma", "delta")
_SHARED_SKILLS = Path(".agents") / "skills"
_GLOBAL_INSTALL = ("install", "-g", "--no-policy", "--parallel-downloads", "0")
_LAYOUTS = {
    # layout -> (install flags, project skills root, user skills root)
    "legacy": (("--legacy-skill-paths",), Path(".github") / "skills", Path(".copilot") / "skills"),
    "default": ((), _SHARED_SKILLS, _SHARED_SKILLS),
}


def _world(tmp_path: Path, apm_binary_path: Path) -> SkillSelectionWorld:
    return SkillSelectionWorld.create(tmp_path / "w", (str(apm_binary_path),))


def _assert_audit_green(world: SkillSelectionWorld, cwd: Path, env: dict[str, str], sid: str):
    result = world.run(AUDIT_CI, cwd=cwd, env=env, expect=None, scenario_id=sid)
    assert result.returncode == 0, (audit_failures(result), result.stderr[-2000:])


def _user_manifest(
    world: SkillSelectionWorld, dependencies: list[object], targets: tuple[str, ...] = ("copilot",)
) -> None:
    dump_yaml(
        {
            "name": "user",
            "version": "0.1.0",
            "description": "user scope manifest",
            "author": "APM Test",
            "dependencies": {"apm": dependencies},
            "targets": list(targets),
        },
        world.isolated.config_root / "apm.yml",
    )


@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_project_skill_layout_survives_audit_and_uninstall(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    """Install, audit, uninstall an unrelated package, audit, uninstall the bundle."""
    flags, skills_rel, _user_rel = _LAYOUTS[layout]
    world = _world(tmp_path, apm_binary_path)
    bundle = world.publish("bundle", skills=("alpha", "beta")).slug
    c = world.publish("pkg-c", instructions=["c-rules"]).slug
    project = world.project("consumer", dependencies=[bundle, c])
    skills_root = project / skills_rel
    with world.serve() as env:
        world.run((*INSTALL, *flags), cwd=project, env=env, scenario_id="pl-install")
        assert skill_dirs(skills_root) == ["alpha", "beta"]
        recorded = set(locked(project, bundle)["deployed_files"])
        _assert_audit_green(world, project, env, "pl-audit")

        world.run(("uninstall", c), cwd=project, env=env, scenario_id="pl-uninstall-c")
        assert skill_dirs(skills_root) == ["alpha", "beta"]
        if layout == "legacy":
            assert skill_dirs(project / _SHARED_SKILLS) == []
        assert set(locked(project, bundle)["deployed_files"]) == recorded
        _assert_audit_green(world, project, env, "pl-audit-after-c")

        world.run(("uninstall", bundle), cwd=project, env=env, scenario_id="pl-uninstall-b")
        assert skill_dirs(skills_root) == []


def test_legacy_skill_layout_still_reports_real_drift(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A hand-edited legacy-layout skill is still drift."""
    world = _world(tmp_path, apm_binary_path)
    bundle = world.publish("bundle", skills=("alpha",)).slug
    project = world.project("consumer", dependencies=[bundle])
    with world.serve() as env:
        world.run((*INSTALL, "--legacy-skill-paths"), cwd=project, env=env, scenario_id="ld-in")
        skill = project / ".github" / "skills" / "alpha" / "SKILL.md"
        skill.write_text(skill.read_text(encoding="utf-8") + "\nedited\n", encoding="utf-8")
        result = world.run(AUDIT_CI, cwd=project, env=env, expect=None, scenario_id="ld-audit")
    assert result.returncode != 0
    details = "\n".join(audit_failures(result).get("drift", []))
    assert ".github/skills/alpha/SKILL.md" in details, audit_failures(result)
    assert ".agents/skills" not in details, details


def test_uninstall_of_an_unrelated_package_keeps_the_legacy_skill_layout(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """U1 x legacy layout: survivors are re-integrated where install put them, nothing unrecorded."""
    world = _world(tmp_path, apm_binary_path)
    bundle = world.publish("bundle", skills=_SKILLS).slug
    c = world.publish("pkg-c", instructions=["c-rules"]).slug
    project = world.project("consumer", dependencies=[{"git": bundle, "skills": ["alpha"]}, c])
    legacy_root = project / ".github" / "skills"
    with world.serve() as env:
        world.run((*INSTALL, "--legacy-skill-paths"), cwd=project, env=env, scenario_id="ul-in")
        assert skill_dirs(legacy_root) == ["alpha"]
        recorded = set(locked(project, bundle)["deployed_files"])
        world.run(("uninstall", c), cwd=project, env=env, scenario_id="ul-rm")
    assert skill_dirs(project / _SHARED_SKILLS) == []
    assert skill_dirs(legacy_root) == ["alpha"]
    assert set(locked(project, bundle)["deployed_files"]) == recorded


@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_user_skill_layout_survives_audit_and_uninstall(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    """-g: legacy skills stay under ~/.copilot/skills through audit and uninstall."""
    flags, _project_rel, skills_rel = _LAYOUTS[layout]
    world = _world(tmp_path, apm_binary_path)
    bundle = world.publish("bundle", skills=("alpha", "beta")).slug
    c = world.publish("pkg-c", instructions=["c-rules"]).slug
    _user_manifest(world, [bundle, c])
    apm_home = world.isolated.config_root
    home = world.isolated.home
    skills_root = home / skills_rel
    cwd = world.isolated.work_root
    with world.serve() as env:
        world.run((*_GLOBAL_INSTALL, *flags), cwd=cwd, env=env, scenario_id="ul-g-install")
        assert skill_dirs(skills_root) == ["alpha", "beta"]
        _assert_audit_green(world, apm_home, env, "ul-g-audit")

        world.run(("uninstall", "-g", c), cwd=cwd, env=env, scenario_id="ul-g-uninstall-c")
        assert skill_dirs(skills_root) == ["alpha", "beta"]
        if layout == "legacy":
            assert skill_dirs(home / _SHARED_SKILLS) == []
        _assert_audit_green(world, apm_home, env, "ul-g-audit-after-c")

        world.run(("uninstall", "-g", bundle), cwd=cwd, env=env, scenario_id="ul-g-uninstall-b")
        assert skill_dirs(skills_root) == []


def _env_rooted_targets() -> list[object]:
    """Targets whose user root an env var selects and whose skills converge by default."""
    names = sorted(
        name
        for name in {*USER_ROOT_ENV_VARS, "copilot"}
        if (mapping := KNOWN_TARGETS[name].primitives.get("skills")) is not None
        and mapping.deploy_root is not None
    )
    return [
        pytest.param(
            name,
            marks=pytest.mark.skipif(
                name not in USER_ROOT_ENV_VARS,
                reason="needs the COPILOT_HOME user-root owner from #3782",
            ),
        )
        for name in names
    ]


@pytest.mark.parametrize("target", _env_rooted_targets())
def test_env_rooted_legacy_skill_layout_survives_audit_and_uninstall(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """-g with an out-of-HOME user root: legacy skills stay there, never in ~/.agents/skills."""
    world = _world(tmp_path, apm_binary_path)
    env_root = world.isolated.root / "elsewhere" / f"{target}-profile"
    env_root.mkdir(parents=True)
    world.extra_env[USER_ROOT_ENV_VARS.get(target, "COPILOT_HOME")] = str(env_root)
    bundle = world.publish("bundle", skills=("alpha", "beta")).slug
    c = world.publish("pkg-c", instructions=["c-rules"]).slug
    _user_manifest(world, [bundle, c], targets=(target,))
    apm_home = world.isolated.config_root
    home = world.isolated.home
    variable = USER_ROOT_VARIABLES.get(target)
    # An XDG base variable selects <value>/<xdg_subdir> (OpenCode, #5844).
    selected = env_root / variable.xdg_subdir if variable and variable.xdg_subdir else env_root
    skills_root = selected / "skills"
    cwd = world.isolated.work_root
    with world.serve() as env:
        world.run(
            (*_GLOBAL_INSTALL, "--legacy-skill-paths"), cwd=cwd, env=env, scenario_id="er-install"
        )
        assert skill_dirs(skills_root) == ["alpha", "beta"]
        _assert_audit_green(world, apm_home, env, "er-audit")
        world.run(("uninstall", "-g", c), cwd=cwd, env=env, scenario_id="er-uninstall-c")
        assert skill_dirs(skills_root) == ["alpha", "beta"]
        _assert_audit_green(world, apm_home, env, "er-audit-after-c")
        world.run(("uninstall", "-g", bundle), cwd=cwd, env=env, scenario_id="er-uninstall-b")
        assert skill_dirs(skills_root) == []
    assert skill_dirs(home / _SHARED_SKILLS) == []
    default_root = KNOWN_TARGETS[target].user_root_dir or KNOWN_TARGETS[target].root_dir
    assert skill_dirs(home / default_root / "skills") == []


def _regress_lock_to_pre_hash_era(lock_root: Path, slug: str, legacy_rel: str, shape: str) -> None:
    """Rewrite one package's legacy rows the way APM <= 0.11 or a 0.15 upgrade left them.

    ``dir-rows``: each skill is one directory entry with no member hashes (0.11).
    ``no-rows``: the legacy entries are gone while the files stay (0.15 upgrade).
    Deployment ledger rows for the legacy root are dropped in both shapes.
    """
    from apm_cli.utils.yaml_io import load_yaml

    path = lock_root / "apm.lock.yaml"
    data = load_yaml(path)
    prefix = f"{legacy_rel}/"
    for dep in data["dependencies"]:
        if dep.get("repo_url") != slug:
            continue
        files = list(dep.get("deployed_files") or [])
        legacy = [f for f in files if f.startswith(prefix)]
        assert legacy, files
        kept = [f for f in files if not f.startswith(prefix)]
        if shape == "dir-rows":
            kept += sorted({prefix + f[len(prefix) :].split("/", 1)[0] for f in legacy})
        dep["deployed_files"] = sorted(kept)
        hashes = dep.get("deployed_file_hashes") or {}
        dep["deployed_file_hashes"] = {k: v for k, v in hashes.items() if not k.startswith(prefix)}
    data["deployments"] = [
        row for row in data.get("deployments") or [] if not str(row.get("value")).startswith(prefix)
    ]
    dump_yaml(data, path)


def _tree_bytes(root: Path) -> dict[str, bytes | str]:
    """Every entry under *root*: file bytes, or the link target of a symlink."""
    entries: dict[str, bytes | str] = {}
    if not root.exists():
        return entries
    for path in sorted(root.rglob("*")):
        key = path.relative_to(root).as_posix()
        if path.is_symlink():
            entries[key] = f"-> {path.readlink()}"
        elif path.is_file():
            entries[key] = path.read_bytes()
    return entries


_USER_OWNED = (
    "beta/SKILL.md",
    "alpha.bak-20260602/SKILL.md",
    "gamma",
    "notes.md",
    "my-own/SKILL.md",
)


@dataclass
class _Upgrade:
    """A pre-hash-era legacy skill tree with user content, after one flagless install."""

    world: SkillSelectionWorld
    env: dict[str, str]
    bundle: str
    install: tuple[str, ...]
    cwd: Path
    lock_root: Path
    legacy_rel: Path
    legacy: Path
    shared: Path
    linked_target: Path
    user_owned: dict[str, bytes | str]
    target_before: dict[str, bytes | str]
    first: CommandResult


@contextmanager
def _upgraded(tmp_path: Path, apm_binary_path: Path, scope: str, shape: str) -> Iterator[_Upgrade]:
    """Deploy per-client skills, regress the lock and receipts, add user content, install."""
    world = _world(tmp_path, apm_binary_path)
    bundle = world.publish("bundle", skills=("alpha", "beta", "gamma")).slug
    if scope == "user":
        _user_manifest(world, [bundle])
        base = world.isolated.home
        lock_root = world.isolated.config_root
        cwd = world.isolated.work_root
        install = _GLOBAL_INSTALL
        legacy_rel = _LAYOUTS["legacy"][2]
    else:
        base = lock_root = cwd = world.project("consumer", dependencies=[bundle])
        install = INSTALL
        legacy_rel = _LAYOUTS["legacy"][1]
    legacy = base / legacy_rel
    with world.serve() as env:
        world.run((*install, "--legacy-skill-paths"), cwd=cwd, env=env, scenario_id="lr-old")
        assert skill_dirs(legacy) == ["alpha", "beta", "gamma"]
        _regress_lock_to_pre_hash_era(lock_root, bundle, legacy_rel.as_posix(), shape)
        shutil.rmtree(world.isolated.config_root / "deployment-receipts", ignore_errors=True)
        # The user edited beta, backed up alpha, linked gamma elsewhere, and
        # keeps a note and a skill of their own in the same root.
        edited = legacy / "beta" / "SKILL.md"
        edited.write_text(edited.read_text(encoding="utf-8") + "\nmy notes\n", encoding="utf-8")
        backup = legacy / "alpha.bak-20260602"
        backup.mkdir()
        (backup / "SKILL.md").write_bytes((legacy / "alpha" / "SKILL.md").read_bytes())
        linked_target = world.isolated.root / "my-gamma"
        (legacy / "gamma").rename(linked_target)
        (legacy / "gamma").symlink_to(linked_target, target_is_directory=True)
        (legacy / "notes.md").write_text("my notes\n", encoding="utf-8")
        (legacy / "my-own").mkdir()
        (legacy / "my-own" / "SKILL.md").write_text("---\nname: my-own\n---\n", encoding="utf-8")
        before = _tree_bytes(legacy)
        user_owned = {name: before[name] for name in _USER_OWNED}
        target_before = _tree_bytes(linked_target)
        first = world.run(install, cwd=cwd, env=env, expect=None, scenario_id="lr-upgrade")
        yield _Upgrade(
            world,
            env,
            bundle,
            install,
            cwd,
            lock_root,
            legacy_rel,
            legacy,
            base / _SHARED_SKILLS,
            linked_target,
            user_owned,
            target_before,
            first,
        )


def _assert_user_content_kept(up: _Upgrade) -> None:
    after = _tree_bytes(up.legacy)
    assert {name: after.get(name) for name in _USER_OWNED} == up.user_owned
    assert (up.legacy / "gamma").is_symlink()
    assert _tree_bytes(up.linked_target) == up.target_before


@pytest.mark.parametrize("scope", ["project", "user"])
def test_upgrade_keeps_unproven_legacy_skill_entries(
    tmp_path: Path, apm_binary_path: Path, scope: str
) -> None:
    """#5830 keep guard: edited, renamed, linked and foreign legacy entries are never removed."""
    with _upgraded(tmp_path, apm_binary_path, scope, "dir-rows") as up:
        output = up.first.stdout + up.first.stderr
        assert up.first.returncode == 0, output
        _assert_user_content_kept(up)
        second = up.world.run(up.install, cwd=up.cwd, env=up.env, expect=None, scenario_id="lk-2")
        assert second.returncode == 0, second.stdout + second.stderr
        _assert_user_content_kept(up)


def test_kept_legacy_copy_does_not_block_the_no_op_fast_path(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#5830 (F1): after the upgrade's full run, a kept edited copy leaves no-ops fast."""
    with _upgraded(tmp_path, apm_binary_path, "project", "no-rows") as up:
        assert up.first.returncode == 0, up.first.stdout + up.first.stderr
        env = {**up.env, "APM_INSTALL_FAST_PATH": "trace"}
        plain = ("install",)  # any option takes the full run
        second = up.world.run(plain, cwd=up.cwd, env=env, expect=None, scenario_id="lf-2")
        output = second.stdout + second.stderr
        assert second.returncode == 0, output
        assert "install fast path: no-op" in output, output
        assert "legacy skill migration pending" not in output, output
        _assert_user_content_kept(up)


@pytest.mark.parametrize("shape", ["dir-rows", "no-rows"])
@pytest.mark.parametrize("link_target", ["outside", "inside"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_legacy_copy_behind_a_linked_folder_is_kept(
    tmp_path: Path, apm_binary_path: Path, scope: str, link_target: str, shape: str
) -> None:
    """#5830 (N1): a legacy copy reached through a link APM did not create is never removed.

    The legacy skills root links to a folder outside the scope root, or to one
    inside it (the project's vendor copy, or ~/dotfiles). Both the recorded
    rows and the unrecorded sweep must keep it.
    """
    world = _world(tmp_path, apm_binary_path)
    bundle = world.publish("bundle", skills=("alpha",)).slug
    if scope == "user":
        _user_manifest(world, [bundle])
        base, lock_root, cwd = (
            world.isolated.home,
            world.isolated.config_root,
            world.isolated.work_root,
        )
        install, legacy_rel = _GLOBAL_INSTALL, _LAYOUTS["legacy"][2]
        inside = base / "dotfiles" / "skills"
    else:
        base = lock_root = cwd = world.project("consumer", dependencies=[bundle])
        install, legacy_rel = INSTALL, _LAYOUTS["legacy"][1]
        inside = base / "vendor" / "skills"
    target = world.isolated.root / "shared-skills" if link_target == "outside" else inside
    with world.serve() as env:
        world.run((*install, "--legacy-skill-paths"), cwd=cwd, env=env, scenario_id="ln-old")
        _regress_lock_to_pre_hash_era(lock_root, bundle, legacy_rel.as_posix(), shape)
        shutil.rmtree(world.isolated.config_root / "deployment-receipts", ignore_errors=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        (base / legacy_rel).rename(target)
        (base / legacy_rel).symlink_to(target, target_is_directory=True)
        before = _tree_bytes(target)
        assert "alpha/SKILL.md" in before, sorted(before)
        result = world.run(install, cwd=cwd, env=env, expect=None, scenario_id="ln-up")
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert _tree_bytes(target) == before, output
        assert (base / legacy_rel).is_symlink()
        assert skill_dirs(base / _SHARED_SKILLS) == ["alpha"]
        named = [line for line in output.splitlines() if f"{legacy_rel.as_posix()}/alpha" in line]
        assert len(named) == 1, output
        again = world.run(install, cwd=cwd, env=env, expect=None, scenario_id="ln-2")
        assert again.returncode == 0, again.stdout + again.stderr
        assert _tree_bytes(target) == before


@pytest.mark.parametrize("shape", ["dir-rows", "no-rows"])
@pytest.mark.parametrize("scope", ["project", "user"])
def test_upgrade_retires_proven_legacy_skill_copies(
    tmp_path: Path, apm_binary_path: Path, scope: str, shape: str
) -> None:
    """#5830: an old per-client skill copy goes only when its bytes are proven APM's."""
    with _upgraded(tmp_path, apm_binary_path, scope, shape) as up:
        output = up.first.stdout + up.first.stderr
        assert up.first.returncode == 0, output
        after = _tree_bytes(up.legacy)
        assert not (up.legacy / "alpha").exists(), sorted(after)
        _assert_user_content_kept(up)
        assert skill_dirs(up.shared) == ["alpha", "beta", "gamma"]
        legacy_beta = f"{up.legacy_rel.as_posix()}/beta"
        named = [line for line in output.splitlines() if legacy_beta in line]
        assert len(named) == 1, output
        assert "Traceback" not in output
        recorded = set(locked(up.lock_root, up.bundle)["deployed_files"])
        legacy_alpha = f"{up.legacy_rel.as_posix()}/alpha"
        assert not any(p.startswith(legacy_alpha) for p in recorded), recorded
        assert f"{_SHARED_SKILLS.as_posix()}/alpha/SKILL.md" in recorded, recorded

        lock_bytes = (up.lock_root / "apm.lock.yaml").read_bytes()
        second = up.world.run(up.install, cwd=up.cwd, env=up.env, expect=None, scenario_id="lr-2")
        assert second.returncode == 0, second.stdout + second.stderr
        assert _tree_bytes(up.legacy) == after
        assert (up.lock_root / "apm.lock.yaml").read_bytes() == lock_bytes
