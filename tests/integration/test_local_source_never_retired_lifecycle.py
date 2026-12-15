"""Installed-CLI proof: a local dependency's own source is never retired.

A local dependency whose folder already sits where a harness reads it
(``path: ./.claude/skills/review``) deploys onto itself. Switching the
manifest targets away from that harness must release the in-place claim,
never delete the folder: it is the user's only copy of the package.
A normal deployed copy elsewhere is still cleaned on the same switch.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml
from tests.utils.apm_lifecycle_runner import ApmLifecycleRunner, CommandResult
from tests.utils.isolated_apm_environment import IsolatedApmEnvironment
from tests.utils.local_git_repository import LocalGitRepositoryFactory

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.requires_e2e_mode,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I7"),
]

_SOURCE = ".claude/skills/review"
_COPY = ".agents/skills/review"


def _evidence(result: CommandResult) -> str:
    return f"command={result.command!r}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


class _World:
    def __init__(self, tmp_path: Path, apm_binary_path: Path, source_rel: str = _SOURCE) -> None:
        self.isolated = IsolatedApmEnvironment.create(tmp_path / "w", base_env=dict(os.environ))
        self.root = self.isolated.work_root / "project"
        self.source_rel = source_rel
        source = self.root / source_rel
        (source / "resources").mkdir(parents=True)
        (source / "SKILL.md").write_bytes(b"---\nname: review\ndescription: Review\n---\nBody\n")
        (source / "resources" / "notes.txt").write_bytes(b"keep me\n")
        self.runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
        self.env = self.isolated.subprocess_env()

    def manifest(self, target: str, *, absolute: bool = False, path: str | None = None) -> None:
        if path is None:
            path = (self.root / self.source_rel).as_posix() if absolute else f"./{self.source_rel}"
        (self.root / "apm.yml").write_text(
            f"name: consumer\nversion: 1.0.0\ntargets: [{target}]\n"
            f"dependencies:\n  apm:\n    - path: {path}\n",
            encoding="ascii",
        )

    def apm(self, *args: str, env: dict[str, str] | None = None) -> CommandResult:
        policy = ("--no-policy",) if args[0] in ("install", "lock") else ()
        result = self.runner.run((*args, *policy), cwd=self.root, env=env or self.env)
        assert result.returncode == 0, _evidence(result)
        return result

    def source(self) -> dict[str, bytes | None]:
        return _tree(self.root / self.source_rel)


def test_switching_targets_away_keeps_an_in_place_local_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """targets claude -> copilot: the in-place source survives byte-identical."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude")
    world.apm("install")
    original = world.source()
    assert original, "the source skill must exist before the switch"

    world.manifest("copilot")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)
    assert (world.root / _COPY / "SKILL.md").is_file(), _evidence(switched)
    # The summary never reports the kept source as cleaned.
    assert f"  - {_SOURCE}/" not in switched.stdout.splitlines(), _evidence(switched)


def test_switching_back_still_cleans_a_deployed_copy(tmp_path: Path, apm_binary_path: Path) -> None:
    """Inverse control: copilot -> claude still retires the .agents copy, keeps the source."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("copilot")
    world.apm("install")
    assert (world.root / _COPY / "SKILL.md").is_file()
    original = world.source()

    world.manifest("claude")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert not (world.root / _COPY).exists(), _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)


def test_lock_then_switch_keeps_an_in_place_local_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """`apm lock` after the switch, then install: the in-place source still survives."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude")
    world.apm("install")
    original = world.source()

    world.manifest("copilot")
    world.apm("lock")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert f"  - {_SOURCE}/" not in switched.stdout.splitlines(), _evidence(switched)
    assert world.source() == original, _evidence(switched)


def test_a_source_in_the_shared_agents_folder_survives_a_switch_away(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Parity: a local dep in .agents/skills/ (copilot) survives targets copilot -> claude."""
    world = _World(tmp_path, apm_binary_path, source_rel=_COPY)
    world.manifest("copilot")
    world.apm("install")
    original = world.source()
    assert original, "the source skill must exist before the switch"

    world.manifest("claude")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _COPY / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").is_file(), _evidence(switched)
    assert f"  - {_COPY}/" not in switched.stdout.splitlines(), _evidence(switched)


def test_a_stale_path_through_a_link_into_the_source_keeps_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Link safety: .agents/skills links to .claude/skills; retiring the copilot claim
    (.agents/skills/review, physically the source) must leave the source byte-identical."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude, copilot")
    world.apm("install")
    assert (world.root / _COPY / "SKILL.md").is_file()
    original = world.source()
    # After the deploy, the user replaces the copilot skills folder with a link
    # into the claude one: the recorded .agents claim now reaches the source.
    shutil.rmtree(world.root / ".agents" / "skills")
    (world.root / ".agents" / "skills").symlink_to(world.root / ".claude" / "skills")

    world.manifest("claude")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)


def test_a_user_scope_local_source_survives_a_switch_away(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """User scope: a ~/ local dependency in ~/.claude/skills survives targets claude -> copilot."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "u", base_env=dict(os.environ))
    source = isolated.home / _SOURCE
    source.mkdir(parents=True)
    skill = b"---\nname: review\ndescription: Review\n---\nBody\n"
    (source / "SKILL.md").write_bytes(skill)
    manifest = isolated.config_root / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    env = isolated.subprocess_env()

    def install(target: str) -> CommandResult:
        manifest.write_text(
            f"name: user\nversion: 1.0.0\ntargets: [{target}]\n"
            f"dependencies:\n  apm:\n    - path: ~/{_SOURCE}\n",
            encoding="ascii",
        )
        result = runner.run(("install", "-g", "--no-policy"), cwd=isolated.work_root, env=env)
        assert result.returncode == 0, _evidence(result)
        return result

    install("claude")
    switched = install("copilot")

    assert switched.returncode == 0, _evidence(switched)
    assert (source / "SKILL.md").read_bytes() == skill, _evidence(switched)


def test_an_absolute_path_declaration_keeps_its_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """An absolute `path:` key names the same source: claude -> copilot keeps it."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude", absolute=True)
    world.apm("install")
    original = world.source()

    world.manifest("copilot", absolute=True)
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)


_UPSTREAM = "https://github.com/acme/review.git"
_REPLACE_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)


def _upstream_env(world: _World) -> dict[str, str]:
    """A local git remote standing in for acme/review, holding skills/review."""
    repositories = LocalGitRepositoryFactory(
        world.isolated.repository_root, env=world.isolated.subprocess_env()
    )
    upstream_source = world.isolated.package_root / "review"
    (upstream_source / "skills" / "review").mkdir(parents=True)
    (upstream_source / "apm.yml").write_text("name: review\nversion: 1.0.0\n", encoding="ascii")
    (upstream_source / "skills" / "review" / "SKILL.md").write_bytes(
        b"---\nname: review\ndescription: Upstream\n---\nUpstream\n"
    )
    upstream = repositories.create("review", source_tree=upstream_source)
    repositories.tag(upstream, "v1.0.0", repositories.commit(upstream, message="v1"))
    return repositories.url_rewrite_subprocess_env_many([(upstream, _UPSTREAM)])


def _replace_manifest(world: _World, target: str, *, replaced: bool) -> None:
    manifest = {
        "$schema": _REPLACE_SCHEMA,
        "name": "consumer",
        "version": "1.0.0",
        "targets": [target],
        "dependencies": {"apm": ["acme/review#v1.0.0"]},
    }
    if replaced:
        manifest["replace"] = [{"for": {"git": _UPSTREAM}, "with": {"path": f"./{_SOURCE}"}}]
    dump_yaml(manifest, world.root / "apm.yml")


def test_a_replaced_remote_with_a_harness_local_source_keeps_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T1: a remote dep replaced by path ./.claude/skills/review keeps its remote lock key;
    claude -> copilot must still keep the replacement's source."""
    world = _World(tmp_path, apm_binary_path)
    env = _upstream_env(world)

    _replace_manifest(world, "claude", replaced=True)
    world.apm("install", env=env)
    original = world.source()
    _replace_manifest(world, "copilot", replaced=True)
    switched = world.apm("install", env=env)

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)


def test_a_replacement_introduced_with_the_switch_keeps_its_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """acme/review deploys to .claude/skills/review; the user then replaces it with that
    folder and switches claude -> copilot in one edit. The old lock has no replacement."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/unused")
    env = _upstream_env(world)
    _replace_manifest(world, "claude", replaced=False)
    world.apm("install", env=env)
    original = _tree(world.root / _SOURCE)
    assert original, "the upstream skill must be deployed before the switch"

    _replace_manifest(world, "copilot", replaced=True)
    switched = world.apm("install", env=env)

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert _tree(world.root / _SOURCE) == original, _evidence(switched)


def test_a_source_nested_in_a_stale_skill_directory_keeps_it(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """packages/review ships review/inner; the user declares the deployed inner folder as
    a local source and switches claude -> copilot: the stale parent claim keeps it."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    (world.root / "packages/review/inner").mkdir()
    (world.root / "packages/review/inner/SKILL.md").write_bytes(
        b"---\nname: inner\ndescription: Inner\n---\nInner\n"
    )
    world.manifest("claude")
    world.apm("install")
    inner = world.root / _SOURCE / "inner"
    original = _tree(inner)
    assert original, "the nested skill must be deployed before the switch"

    (world.root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
        f"dependencies:\n  apm:\n    - path: ./packages/review\n    - path: ./{_SOURCE}/inner\n",
        encoding="ascii",
    )
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (inner / "SKILL.md").read_bytes() == original["SKILL.md"], _evidence(switched)
    assert _tree(inner) == original, _evidence(switched)


def test_a_source_that_was_an_earlier_deployment_survives_receipt_orphan_cleanup(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T2: APM first deploys packages/review to .claude/skills/review (with receipts); the
    user then declares that folder as the local source and moves only the dependency to
    copilot while claude stays enabled. Receipt-orphan cleanup (dep_key "") must keep it."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    world.manifest("claude")
    world.apm("install")
    deployed = world.root / _SOURCE / "SKILL.md"
    assert deployed.is_file()
    skill = deployed.read_bytes()

    def declare(dependency_target: str) -> None:
        (world.root / "apm.yml").write_text(
            "name: consumer\nversion: 1.0.0\ntargets: [claude, copilot]\n"
            f"dependencies:\n  apm:\n    - path: ./{_SOURCE}\n"
            f"      targets: [{dependency_target}]\n",
            encoding="ascii",
        )

    for dependency_target in ("claude", "copilot"):
        declare(dependency_target)
        result = world.apm("install")
        assert result.returncode == 0, _evidence(result)
        assert deployed.read_bytes() == skill, _evidence(result)
    for command in (("install",), ("prune",)):
        result = world.apm(*command)
        assert result.returncode == 0, _evidence(result)
        assert deployed.read_bytes() == skill, _evidence(result)


def test_a_dotdot_reentry_declaration_keeps_its_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """T3: `path: ../project/.claude/skills/review` names the same folder."""
    world = _World(tmp_path, apm_binary_path)
    path = f"../{world.root.name}/{_SOURCE}"
    world.manifest("claude", path=path)
    world.apm("install")
    original = world.source()

    world.manifest("copilot", path=path)
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)


def test_a_link_alias_declaration_keeps_its_source(tmp_path: Path, apm_binary_path: Path) -> None:
    """T3: `path: ./review`, a link to .claude/skills/review, names the same folder."""
    world = _World(tmp_path, apm_binary_path)
    (world.root / "review").symlink_to(world.root / _SOURCE)
    world.manifest("claude", path="./review")
    world.apm("install")
    original = world.source()

    world.manifest("copilot", path="./review")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(switched)


def test_a_link_alias_introduced_with_the_switch_keeps_its_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """packages/review deploys to .claude/skills/review; the user then declares ./review, a
    link to that folder, and switches claude -> copilot in one edit. The old lock names
    only packages/review."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    world.manifest("claude")
    world.apm("install")
    deployed = world.root / _SOURCE
    original = _tree(deployed)
    assert original, "packages/review must be deployed before the alias is declared"

    (world.root / "review").symlink_to(deployed)
    world.manifest("copilot", path="./review")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (deployed / "SKILL.md").read_bytes() == original["SKILL.md"], _evidence(switched)
    assert _tree(deployed) == original, _evidence(switched)


def test_uninstalling_an_in_place_local_dependency_keeps_its_source(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Uninstall: the in-place source survives; the copilot copy APM made is removed."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude, copilot")
    world.apm("install")
    assert (world.root / _COPY / "SKILL.md").is_file()
    original = world.source()

    removed = world.apm("uninstall", f"./{_SOURCE}")

    assert removed.returncode == 0, _evidence(removed)
    assert (world.root / _SOURCE / "SKILL.md").read_bytes() == original["SKILL.md"]
    assert world.source() == original, _evidence(removed)
    assert not (world.root / _COPY).exists(), _evidence(removed)
    assert _SOURCE not in (world.root / "apm.yml").read_text(encoding="ascii")
    assert _SOURCE not in (world.root / "apm.lock.yaml").read_text(encoding="utf-8")


def test_an_uninstalled_source_that_was_a_deployment_survives_a_later_prune(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """APM deploys packages/review to .claude/skills/review; the user adopts that folder as
    a local source, then uninstalls it while another dependency stays. Neither a later
    prune nor an install may delete it through its earlier deployment receipts."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    keep = world.root / "packages" / "keep"
    keep.mkdir()
    (keep / "SKILL.md").write_bytes(b"---\nname: keep\ndescription: Keep\n---\nKeep\n")
    world.manifest("claude")
    world.apm("install")
    deployed = world.root / _SOURCE
    original = _tree(deployed)
    assert original, "packages/review must be deployed before it is adopted"
    (world.root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [claude]\n"
        f"dependencies:\n  apm:\n    - path: ./{_SOURCE}\n    - path: ./packages/keep\n",
        encoding="ascii",
    )
    world.apm("install")

    removed = world.apm("uninstall", f"./{_SOURCE}")
    assert _tree(deployed) == original, _evidence(removed)
    for command in (("prune",), ("install",)):
        result = world.apm(*command)
        assert result.returncode == 0, _evidence(result)
        assert _tree(deployed) == original, _evidence(result)


# -- #6553 follow-up: four paths the first fix missed ---------------------------


def test_a_nested_source_released_from_a_stale_directory_claim_survives_a_later_prune(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(1) End-to-end control: the nested declared source kept by a stale parent claim
    survives undeclaration, prune and install. The directory-only inventory itself is
    pinned at the owner (test_a_directory_only_stale_claim_retires_the_nested_sources_receipts)."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    (world.root / "packages/review/inner").mkdir()
    (world.root / "packages/review/inner/SKILL.md").write_bytes(
        b"---\nname: inner\ndescription: Inner\n---\nInner\n"
    )
    world.manifest("claude")
    world.apm("install")
    inner = world.root / _SOURCE / "inner"
    original = _tree(inner)
    assert original, "the nested skill must be deployed before the switch"
    (world.root / "apm.yml").write_text(
        "name: consumer\nversion: 1.0.0\ntargets: [copilot]\n"
        f"dependencies:\n  apm:\n    - path: ./packages/review\n    - path: ./{_SOURCE}/inner\n",
        encoding="ascii",
    )
    world.apm("install")
    world.manifest("copilot", path="./packages/review")

    for command in (("prune",), ("install",)):
        result = world.apm(*command)
        assert result.returncode == 0, _evidence(result)
        assert _tree(inner) == original, _evidence(result)


def test_a_new_transitive_local_dependency_keeps_the_folder_it_adopts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(2) packages/review deploys to .claude/skills/review; the switch to copilot also adds
    packages/parent, whose own apm.yml adopts that folder as a local source."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    world.manifest("claude")
    world.apm("install")
    deployed = world.root / _SOURCE
    original = _tree(deployed)
    assert original, "packages/review must be deployed before it is adopted"
    parent = world.root / "packages" / "parent"
    parent.mkdir()
    (parent / "apm.yml").write_text(
        f"name: parent\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ../../{_SOURCE}\n",
        encoding="ascii",
    )

    world.manifest("copilot", path="./packages/parent")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert (deployed / "SKILL.md").read_bytes() == original["SKILL.md"], _evidence(switched)
    assert _tree(deployed) == original, _evidence(switched)


def test_an_install_root_switch_keeps_a_source_the_working_manifest_adopts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(3) `install --root out`: apm.yml stays in the working directory, the deployment and
    lock go to out/. The manifest adopts the deployed folder while switching targets."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    out = world.root / "out"
    out.mkdir()
    world.manifest("claude")
    world.apm("install", "--root", str(out))
    deployed = out / _SOURCE
    original = _tree(deployed)
    assert original, "packages/review must be deployed under --root before it is adopted"

    world.manifest("copilot", path=deployed.as_posix())
    switched = world.apm("install", "--root", str(out))

    assert switched.returncode == 0, _evidence(switched)
    assert (deployed / "SKILL.md").read_bytes() == original["SKILL.md"], _evidence(switched)
    assert _tree(deployed) == original, _evidence(switched)


def test_a_user_scope_source_behind_a_harness_link_survives_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """(4) After an install claims ~/.agents/skills/review, the user links ~/.agents/skills
    to ~/.claude/skills (the source's home): that claim now names the source."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "u", base_env=dict(os.environ))
    source = isolated.home / _SOURCE
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(b"---\nname: review\ndescription: Review\n---\nBody\n")
    (source / "notes.txt").write_bytes(b"keep me\n")
    manifest = isolated.config_root / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot, cursor, opencode]\n"
        f"dependencies:\n  apm:\n    - path: ~/{_SOURCE}\n",
        encoding="ascii",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    env = isolated.subprocess_env()
    installed = runner.run(("install", "-g", "--no-policy"), cwd=isolated.work_root, env=env)
    assert installed.returncode == 0, _evidence(installed)
    agents = isolated.home / ".agents" / "skills"
    assert (agents / "review" / "SKILL.md").is_file(), _evidence(installed)
    shutil.rmtree(agents)
    agents.symlink_to(isolated.home / ".claude" / "skills", target_is_directory=True)
    original = _tree(source)

    removed = runner.run(("uninstall", "-g", f"~/{_SOURCE}"), cwd=isolated.work_root, env=env)

    assert removed.returncode == 0, _evidence(removed)
    assert (source / "SKILL.md").read_bytes() == original["SKILL.md"], _evidence(removed)
    assert _tree(source) == original, _evidence(removed)


@pytest.mark.parametrize("command", ["uninstall", "switch"])
@pytest.mark.parametrize("linked", ["resources", "resources/deep"], ids=["depth-4", "depth-5"])
def test_a_user_scope_source_behind_a_deep_link_survives(
    tmp_path: Path, apm_binary_path: Path, linked: str, command: str
) -> None:
    """(4) A user link inside the deployed skill folder (ancestor depth 4 or 5, below the
    harness roots) points into the declared source: no cleanup deletes through it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "u", base_env=dict(os.environ))
    source = isolated.home / _SOURCE
    (source / "resources" / "deep").mkdir(parents=True)
    (source / "SKILL.md").write_bytes(b"---\nname: review\ndescription: Review\n---\nBody\n")
    (source / "resources" / "deep" / "notes.txt").write_bytes(b"keep me\n")
    manifest = isolated.config_root / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)

    def declare(targets: str) -> None:
        manifest.write_text(
            f"name: user\nversion: 1.0.0\ntargets: [{targets}]\n"
            f"dependencies:\n  apm:\n    - path: ~/{_SOURCE}\n",
            encoding="ascii",
        )

    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    env = isolated.subprocess_env()
    declare("claude, copilot, cursor, opencode")
    installed = runner.run(("install", "-g", "--no-policy"), cwd=isolated.work_root, env=env)
    assert installed.returncode == 0, _evidence(installed)
    copy = isolated.home / ".agents" / "skills" / "review" / linked
    assert copy.is_dir(), _evidence(installed)
    shutil.rmtree(copy)
    copy.symlink_to(source / linked, target_is_directory=True)
    original = _tree(source)

    if command == "uninstall":
        argv = ("uninstall", "-g", f"~/{_SOURCE}")
    else:
        declare("claude")
        argv = ("install", "-g", "--no-policy")
    result = runner.run(argv, cwd=isolated.work_root, env=env)

    assert result.returncode == 0, _evidence(result)
    assert _tree(source) == original, _evidence(result)


@pytest.mark.parametrize("command", ["uninstall", "switch"])
def test_a_user_source_behind_a_link_in_a_config_dir_outside_home_survives(
    tmp_path: Path, apm_binary_path: Path, command: str
) -> None:
    """CLAUDE_CONFIG_DIR outside HOME: its claims are absolute. The deployed skill folder
    there becomes a link to the declared source; no -g cleanup deletes through it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "u", base_env=dict(os.environ))
    source = isolated.home / "src" / "review"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(b"---\nname: review\ndescription: Review\n---\nBody\n")
    (source / "notes.txt").write_bytes(b"keep me\n")
    config = tmp_path / "claude-config"
    config.mkdir()
    manifest = isolated.config_root / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)

    def declare(targets: str) -> None:
        manifest.write_text(
            f"name: user\nversion: 1.0.0\ntargets: [{targets}]\n"
            "dependencies:\n  apm:\n    - path: ~/src/review\n",
            encoding="ascii",
        )

    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    env = {**isolated.subprocess_env(), "CLAUDE_CONFIG_DIR": str(config)}
    declare("claude, copilot")
    installed = runner.run(("install", "-g", "--no-policy"), cwd=isolated.work_root, env=env)
    assert installed.returncode == 0, _evidence(installed)
    deployed = config / "skills" / "review"
    assert (deployed / "SKILL.md").is_file(), _evidence(installed)
    shutil.rmtree(deployed)
    deployed.symlink_to(source, target_is_directory=True)
    original = _tree(source)

    if command == "uninstall":
        argv = ("uninstall", "-g", "~/src/review")
    else:
        declare("copilot")
        argv = ("install", "-g", "--no-policy")
    result = runner.run(argv, cwd=isolated.work_root, env=env)

    # uninstall -g may refuse the absolute claims outright (no writes); either way the
    # source is never deleted through the link.
    assert result.returncode == 0 or command == "uninstall", _evidence(result)
    assert _tree(source) == original, _evidence(result)


def test_a_nested_packages_sibling_dependency_keeps_the_folder_it_adopts(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A local package nested in a linked folder declares ``../review``, a deployed folder:
    its source anchors at the declaring package, not at the project root."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    world.manifest("claude")
    world.apm("install")
    deployed = world.root / _SOURCE
    original = _tree(deployed)
    assert original, "packages/review must be deployed before it is adopted"
    outside = tmp_path / "outside" / "parent"
    outside.mkdir(parents=True)
    (outside / "apm.yml").write_text(
        "name: parent\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ../review\n",
        encoding="ascii",
    )
    (tmp_path / "outside" / "review").symlink_to(deployed, target_is_directory=True)
    (world.root / ".claude" / "skills" / "parent").symlink_to(outside, target_is_directory=True)

    world.manifest("copilot", path=f"./{_SOURCE.rsplit('/', 1)[0]}/parent")
    switched = world.apm("install")

    assert switched.returncode == 0, _evidence(switched)
    assert _tree(deployed) == original, _evidence(switched)


def test_an_install_root_source_dropped_from_the_manifest_survives(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """`install --root out`: the working manifest adopts out/.claude/skills/review, then
    drops it while another dependency stays. The lock row (relative to the working
    directory) still names the source, so orphan cleanup keeps it."""
    world = _World(tmp_path, apm_binary_path, source_rel="packages/review")
    keep = world.root / "packages" / "keep"
    keep.mkdir()
    (keep / "SKILL.md").write_bytes(b"---\nname: keep\ndescription: Keep\n---\nKeep\n")
    out = world.root / "out"
    out.mkdir()
    world.manifest("claude")
    world.apm("install", "--root", str(out))
    deployed = out / _SOURCE
    original = _tree(deployed)
    assert original, "packages/review must be deployed under --root before it is adopted"

    def declare(*paths: str) -> None:
        entries = "".join(f"    - path: {path}\n" for path in paths)
        (world.root / "apm.yml").write_text(
            f"name: consumer\nversion: 1.0.0\ntargets: [claude]\ndependencies:\n  apm:\n{entries}",
            encoding="ascii",
        )

    declare(f"./out/{_SOURCE}", "./packages/keep")
    world.apm("install", "--root", str(out))
    declare("./packages/keep")
    dropped = world.apm("install", "--root", str(out))

    assert dropped.returncode == 0, _evidence(dropped)
    assert _tree(deployed) == original, _evidence(dropped)


def _chain_agents_to(root: Path, skills: Path) -> None:
    """Replace ``root/.agents`` with ``dotfiles/agents`` whose ``skills`` links to *skills*."""
    agents = root / ".agents"
    dotfiles = root / "dotfiles" / "agents"
    dotfiles.mkdir(parents=True)
    shutil.rmtree(agents)
    agents.symlink_to(dotfiles, target_is_directory=True)
    (dotfiles / "skills").symlink_to(skills, target_is_directory=True)


def test_a_user_scope_source_behind_chained_links_survives_uninstall(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """-g: ~/.agents -> ~/dotfiles/agents, whose skills -> ~/.claude/skills (the source's
    home): a link to a link to the source. uninstall -g keeps it."""
    isolated = IsolatedApmEnvironment.create(tmp_path / "u", base_env=dict(os.environ))
    source = isolated.home / _SOURCE
    source.mkdir(parents=True)
    (source / "SKILL.md").write_bytes(b"---\nname: review\ndescription: Review\n---\nBody\n")
    (source / "notes.txt").write_bytes(b"keep me\n")
    manifest = isolated.config_root / "apm.yml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        "name: user\nversion: 1.0.0\ntargets: [claude, copilot, cursor, opencode]\n"
        f"dependencies:\n  apm:\n    - path: ~/{_SOURCE}\n",
        encoding="ascii",
    )
    runner = ApmLifecycleRunner((str(apm_binary_path),), timeout_seconds=180)
    env = isolated.subprocess_env()
    installed = runner.run(("install", "-g", "--no-policy"), cwd=isolated.work_root, env=env)
    assert installed.returncode == 0, _evidence(installed)
    assert (isolated.home / _COPY / "SKILL.md").is_file(), _evidence(installed)
    _chain_agents_to(isolated.home, isolated.home / ".claude" / "skills")
    original = _tree(source)

    removed = runner.run(("uninstall", "-g", f"~/{_SOURCE}"), cwd=isolated.work_root, env=env)

    assert removed.returncode == 0, _evidence(removed)
    assert _tree(source) == original, _evidence(removed)


def test_a_project_source_behind_chained_links_survives_a_switch_away(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Project: .agents -> dotfiles/agents, whose skills -> .claude/skills (the source's
    home): a link to a link to the source. Switching copilot away keeps it."""
    world = _World(tmp_path, apm_binary_path)
    world.manifest("claude, copilot")
    world.apm("install")
    assert (world.root / _COPY / "SKILL.md").is_file()
    _chain_agents_to(world.root, world.root / ".claude" / "skills")
    original = world.source()

    world.manifest("claude")
    switched = world.runner.run(("install", "--no-policy"), cwd=world.root, env=world.env)

    assert _tree(world.root / _SOURCE) == original, _evidence(switched)


def test_a_legacy_layout_source_survives_the_skill_path_migration(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """``path: ./.github/skills/review`` deployed onto itself by ``--legacy-skill-paths``;
    the next install without the flag migrates legacy skills to ``.agents/skills`` and
    must keep the source: the migration deletes through the same source owner."""
    world = _World(tmp_path, apm_binary_path, ".github/skills/review")
    world.manifest("copilot")
    world.apm("install", "--legacy-skill-paths")
    original = world.source()
    assert original.get("SKILL.md"), "the source skill must exist before the migration"

    migrated = world.apm("install")

    assert migrated.returncode == 0, _evidence(migrated)
    assert world.source() == original, _evidence(migrated)
    assert (world.root / _COPY / "SKILL.md").is_file(), _evidence(migrated)


def test_the_skill_path_migration_still_retires_a_deployed_legacy_copy(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Negative control: a source outside the harness folders deploys a legacy copy to
    ``.github/skills/review``; the migration still retires that APM-owned copy."""
    world = _World(tmp_path, apm_binary_path, "pkgs/review")
    world.manifest("copilot")
    world.apm("install", "--legacy-skill-paths")
    legacy = world.root / ".github" / "skills" / "review"
    assert (legacy / "SKILL.md").is_file(), "the legacy copy must exist before the migration"
    original = world.source()

    migrated = world.apm("install")

    assert migrated.returncode == 0, _evidence(migrated)
    assert not legacy.exists(), _evidence(migrated)
    assert (world.root / _COPY / "SKILL.md").is_file(), _evidence(migrated)
    assert world.source() == original, _evidence(migrated)
