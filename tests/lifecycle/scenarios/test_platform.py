"""Lifecycle scenarios that depend on the platform (#4102).

PROMISE: P-INV-I1..I9 -- every lifecycle step keeps the cross-cutting laws on
each filesystem and OS lane (source: tests/lifecycle/oracles.py).
PROMISE: P-OWN-dependency-identity-materialization -- a casing-only rename of a
dependency keeps one identity and one materialization path, so prune keeps it
(source: .apm/architecture/owners/contracts-tooling.json).
PROMISE: P-OWN-url-path-containment-decoding -- install never writes through a
symlinked deploy directory (source: .apm/architecture/owners/transport-auth-platform.json).
PROMISE: P-LAW-ownership.preserve_unowned -- a case-variant user file survives.
PROMISE: P-OWN-single-file-package-materialization -- a read-only local source
yields an owner-writable copy under apm_modules and is never modified (#5544,
source: .apm/architecture/owners/install-deployment.json).
PROMISE: P-OWN-rmtree-link-safety -- replacing or removing that copy never
fails with a TypeError (source: .apm/architecture/owners/transport-auth-platform.json).
PROMISE: P-LAW-transaction.failed_command_preserves_state and
P-LAW-outcome.status_matches_state -- an unreplaceable copy fails the install
with exit 1, names the path and leaves every durable path unchanged.

Rows run on the lanes that can express them. A row that needs a capability
the lane lacks (a case-insensitive or case-sensitive filesystem, symbolic
links, long paths, a Windows standard user) is skipped with the reason named
in its ``skipif``; the probes run once at collection on the temp filesystem,
where pytest places every lifecycle world.

CELL: OP={install,prune,uninstall} SRC={git,local-path} PRIM=skill SCOPE={project,user}
"""

from __future__ import annotations

import ctypes
import dataclasses
import os
import stat
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

from apm_cli.utils.path_security import strip_extended_prefix_text
from tests.lifecycle.scenarios._kit import Scenario, Tree, assert_changes
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.platform_sensitive,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I3",
        "P-INV-I5",
        "P-INV-I7",
        "P-OWN-dependency-identity-materialization",
        "P-OWN-url-path-containment-decoding",
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
        "P-LAW-transaction.failed_command_preserves_state",
        "P-OWN-rmtree-link-safety",
        "P-OWN-single-file-package-materialization",
    ),
]


# -- capability probes (collection time, on the filesystem of pytest's temp root) --


def _case_insensitive_fs() -> bool:
    """Same probe as tests/integration/test_prune_casing_cli.py, on the temp root."""
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / "CaseProbe").mkdir()
        return (Path(directory) / "caseprobe").exists()


def _symlinks_supported() -> bool:
    with tempfile.TemporaryDirectory() as directory:
        try:
            (Path(directory) / "link").symlink_to(Path(directory))
        except (OSError, NotImplementedError):
            return False
        return True


def _long_paths_supported() -> bool:
    with tempfile.TemporaryDirectory() as directory:
        deep = Path(directory).joinpath(*(["d" * 60] * 6))
        try:
            deep.mkdir(parents=True)
            (deep / "probe.md").write_text("probe\n", encoding="ascii")
        except OSError:
            return False
        return True


def _windows_standard_user() -> bool:
    if sys.platform != "win32":
        return False
    return not ctypes.windll.shell32.IsUserAnAdmin()


CASE_INSENSITIVE = _case_insensitive_fs()
SYMLINKS = _symlinks_supported()
LONG_PATHS = _long_paths_supported()
WINDOWS_STANDARD_USER = _windows_standard_user()

needs_symlinks = pytest.mark.skipif(
    not SYMLINKS,
    reason="lane cannot create symbolic links (Windows standard user without Developer Mode)",
)

# Paths every first install in a fresh world creates besides the package's own.
_FIRST_INSTALL = (
    "project:apm.yml",
    "project:apm.lock.yaml",
    "project:.gitignore",
    "project:.github",
    "project:.apm-local*",
    "project:apm_modules*",
)
_SKILL_ROOT = "project:.agents/skills"


def _skill_package(world, name: str) -> Path:
    factory = LocalPackageFactory(world.root / "platform-packages")
    package = factory.create(name, version="1.0.0")
    factory.add_skill(package, name, f"---\nname: {name}\ndescription: {name}.\n---\n\nBody.\n")
    return package.root


def _deployed_tree(scenario: Scenario, name: str) -> dict[str, bytes]:
    root = scenario.world.project / ".agents" / "skills" / name
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _rename_dependency(manifest: Path, old: str, new: str) -> None:
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"] = [
        new if item == old else item for item in data["dependencies"]["apm"]
    ]
    manifest.write_text(yaml.safe_dump(data), encoding="utf-8")


# -- case folding ---------------------------------------------------------------


def test_casing_only_rename_keeps_package_through_prune_and_install(lifecycle_world) -> None:
    """A dependency renamed only by letter case is the same package: prune keeps
    it on every filesystem and the next install converges without a re-deploy."""
    spec = lifecycle_world.packages["p-skill:git"].spec
    scenario = Scenario(lifecycle_world, {"p-skill": spec})
    installed = scenario.run(["install", spec])
    assert_changes(
        installed.changed,
        (*_FIRST_INSTALL, "project:.agents*"),
        label="install",
    )
    deployed = _deployed_tree(scenario, "p-skill")

    renamed = spec.replace("lifecycle/p-skill", "Lifecycle/P-Skill")
    _rename_dependency(lifecycle_world.project / "apm.yml", spec, renamed)
    scenario.model = scenario.model.edit("apm.yml")
    scenario.specs["p-skill"] = renamed

    pruned = scenario.run("prune")
    assert_changes(pruned.changed, (), label="prune after a casing-only rename")
    assert "No orphaned packages found" in pruned.output

    reinstalled = scenario.run("install")
    assert _deployed_tree(scenario, "p-skill") == deployed
    assert len(scenario.lock_names()) == 1, scenario.lock_names()
    assert not any(path.startswith(_SKILL_ROOT) for path in reinstalled.changed), sorted(
        reinstalled.changed
    )
    scenario.run("install")  # converged: I2 byte no-op
    scenario.pair()
    scenario.assert_deployed()
    scenario.finish()


@pytest.mark.skipif(
    CASE_INSENSITIVE,
    reason="case-insensitive filesystem: the case-variant directory IS the deployed one",
)
def test_case_variant_user_skill_survives_on_case_sensitive_fs(lifecycle_world) -> None:
    scenario = Scenario(lifecycle_world, ["p-skill"])
    user = Tree(lifecycle_world.project)
    user.write(".agents/skills/P-Skill/SKILL.md", "user-owned skill with a case-variant name\n")

    installed = scenario.run("install p-skill")
    assert_changes(
        installed.changed,
        (*_FIRST_INSTALL, "project:.agents/skills/p-skill*"),
        label="install",
    )
    user.assert_intact("install")
    scenario.pair()
    removed = scenario.run("uninstall p-skill")
    assert_changes(
        removed.changed,
        (
            "project:apm.yml",
            "project:apm.lock.yaml",
            "project:.agents/skills/p-skill*",
            "project:apm_modules*",
        ),
        label="uninstall",
    )
    user.assert_intact("uninstall")
    scenario.assert_deployed()
    scenario.finish()


@pytest.mark.skipif(
    not CASE_INSENSITIVE,
    reason="needs a case-insensitive filesystem (macOS and Windows lanes)",
)
def test_case_variant_user_skill_blocks_install_on_case_insensitive_fs(lifecycle_world) -> None:
    scenario = Scenario(lifecycle_world, ["p-skill"])
    user = Tree(lifecycle_world.project)
    user.write(".agents/skills/P-Skill/SKILL.md", "user-owned skill with a case-variant name\n")

    refused = scenario.run("install p-skill", exit=1)
    assert_changes(refused.changed, (), label="refused install")
    assert "conflicts with unmanaged file" in refused.output, refused.output
    user.assert_intact("refused install")
    scenario.finish()


# -- long paths -----------------------------------------------------------------


@pytest.mark.skipif(
    not LONG_PATHS,
    reason="lane rejects paths over 260 characters (Windows without LongPathsEnabled)",
)
def test_long_paths_install_reinstall_and_uninstall(lifecycle_world) -> None:
    name = "p-long-" + "x" * 57  # the 64-character skill name limit
    source = _skill_package(lifecycle_world, name)
    deep = source / "skills" / name / "references" / ("d" * 60) / ("e" * 60) / ("f" * 60)
    deep.mkdir(parents=True)
    (deep / ("g" * 60 + ".md")).write_text("deep reference\n", encoding="ascii")
    scenario = Scenario(lifecycle_world, {name: str(source)}, kinds={name: ["skill"]})

    installed = scenario.run(["install", str(source)])
    assert_changes(
        installed.changed,
        (*_FIRST_INSTALL, "project:.agents*"),
        label="install",
    )
    files = _deployed_tree(scenario, name)
    reference = next(path for path in files if path.endswith(".md") and path != "SKILL.md")
    longest = lifecycle_world.project / ".agents" / "skills" / name / reference
    assert len(str(longest)) > 260, len(str(longest))
    assert files[reference] == b"deep reference\n"

    scenario.run("install")  # converged: I2 byte no-op
    scenario.pair()
    # The I3 pair runs before the last uninstall: with nothing declared,
    # install --frozen and audit --ci disagree (#4050, covered elsewhere).
    removed = scenario.run(["uninstall", str(source)])
    assert not (lifecycle_world.project / ".agents" / "skills" / name).exists()
    assert_changes(
        removed.changed,
        ("project:apm.yml", "project:apm.lock.yaml", "project:.agents*", "project:apm_modules*"),
        label="uninstall",
    )
    scenario.assert_deployed()
    scenario.finish()


# -- symbolic links ---------------------------------------------------------------


@needs_symlinks
def test_in_package_symlink_is_deployed_as_a_regular_file(lifecycle_world) -> None:
    source = _skill_package(lifecycle_world, "p-link")
    (source / "shared").mkdir()
    (source / "shared" / "ref.md").write_text("shared reference\n", encoding="ascii")
    (source / "skills" / "p-link" / "ref.md").symlink_to(Path("..", "..", "shared", "ref.md"))
    scenario = Scenario(lifecycle_world, {"p-link": str(source)}, kinds={"p-link": ["skill"]})

    scenario.run(["install", str(source)])
    deployed = lifecycle_world.project / ".agents" / "skills" / "p-link" / "ref.md"
    assert not deployed.is_symlink()
    assert deployed.read_bytes() == b"shared reference\n"
    scenario.run("install")  # converged: I2 byte no-op
    scenario.pair()
    scenario.assert_deployed()
    scenario.finish()


@needs_symlinks
def test_symlink_escaping_the_package_fails_closed(lifecycle_world) -> None:
    source = _skill_package(lifecycle_world, "p-link")
    outside = Tree(lifecycle_world.root)
    outside.write("outside/secret.md", "not part of any package\n")
    (source / "skills" / "p-link" / "ref.md").symlink_to(
        lifecycle_world.root / "outside" / "secret.md"
    )
    scenario = Scenario(lifecycle_world, {"p-link": str(source)}, kinds={"p-link": ["skill"]})

    refused = scenario.run(["install", str(source)], exit=1)
    assert_changes(refused.changed, (), label="refused install")
    assert "escapes the package root" in refused.output, refused.output
    outside.assert_intact("refused install")
    scenario.finish()


@needs_symlinks
def test_symlinked_deploy_directory_is_refused(lifecycle_world) -> None:
    scenario = Scenario(lifecycle_world, ["p-skill"])
    elsewhere = Tree(lifecycle_world.root / "elsewhere-skills")
    elsewhere.write("README.md", "a directory outside the project\n")
    (lifecycle_world.project / ".agents").mkdir()
    (lifecycle_world.project / ".agents" / "skills").symlink_to(elsewhere.root)

    # The readlink text as the refusal shows it, without a Windows long-path prefix.
    pointer = strip_extended_prefix_text(
        os.readlink(lifecycle_world.project / ".agents" / "skills")
    )

    refused = scenario.run("install p-skill", exit=1)
    assert_changes(refused.changed, (), label="refused install")
    assert (
        f"Refusing deployment through a symlinked path component: .agents/skills -> {pointer}."
        in refused.output
    )
    elsewhere.assert_intact("refused install")
    assert sorted(path.name for path in elsewhere.root.iterdir()) == ["README.md"]
    scenario.finish()


# -- Windows standard user --------------------------------------------------------


@pytest.mark.skipif(
    not WINDOWS_STANDARD_USER,
    reason="needs a Windows standard (non-administrator) user",
)
def test_windows_standard_user_user_scope_lifecycle(lifecycle_world) -> None:
    scenario = Scenario(lifecycle_world, ["p-skill"], scope="user")
    scenario.run("install p-skill")
    scenario.assert_deployed()
    scenario.run("install")  # converged: I2 byte no-op
    scenario.run("uninstall p-skill")
    scenario.assert_deployed()
    scenario.finish()


# -- read-only local source (#5544) ------------------------------------------------


def _modes(root: Path) -> dict[str, int]:
    return {
        path.relative_to(root).as_posix(): stat.S_IMODE(path.lstat().st_mode)
        for path in [root, *root.rglob("*")]
    }


def _bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and not path.is_symlink()
    }


def _grant_owner(root: Path) -> None:
    """Restore owner access below *root*, entering each directory before its children."""
    if root.is_symlink() or not root.exists():
        return
    mode = stat.S_IMODE(root.lstat().st_mode)
    root.chmod(mode | (stat.S_IRWXU if root.is_dir() else stat.S_IRUSR | stat.S_IWUSR))
    if root.is_dir():
        for child in root.iterdir():
            _grant_owner(child)


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX mode bits do not bind root, and Windows has no read-only directories",
)
@pytest.mark.parametrize("scope", ("project", "user"))
def test_read_only_local_source_installs_reinstalls_and_uninstalls(lifecycle_world, scope) -> None:
    name = "p-read-only"
    source = _skill_package(lifecycle_world, name)
    specs = {name: str(source), "p-skill": lifecycle_world.packages["p-skill"].spec}
    scenario = Scenario(lifecycle_world, specs, kinds={name: ["skill"]}, scope=scope)
    local = scenario.manifest_root / "apm_modules" / "_local"
    copy = local / source.name
    # `chmod -R a-w` on the source, as a Nix store path or read-only mount ships it.
    for path in sorted([source, *source.rglob("*")], reverse=True):
        path.chmod(stat.S_IMODE(path.lstat().st_mode) & ~0o222)
    source_modes = _modes(source)
    try:
        scenario.run(["install", name])
        assert (scenario.deploy_root / ".agents" / "skills" / name / "SKILL.md").is_file()
        unwritable = sorted(
            entry for entry, mode in _modes(copy).items() if not mode & stat.S_IWUSR
        )
        assert not unwritable, f"apm_modules copy is not owner-writable: {unwritable}"

        scenario.run("install")  # converged: I2 byte no-op, the copy is replaced in place

        local.chmod(stat.S_IRUSR | stat.S_IXUSR)  # no copy under _local can be replaced
        try:
            failed = scenario.run("install p-skill", exit=1)
        finally:
            local.chmod(stat.S_IRWXU)
        assert failed.changed == frozenset(), sorted(failed.changed)
        assert str(local) in failed.output or os.path.realpath(local) in failed.output, (
            failed.output
        )
        assert "Permission denied" in failed.output, failed.output
        for marker in ("TypeError", "missing required argument"):
            assert marker not in failed.output, failed.output

        scenario.run("install p-skill")  # recovers once _local is writable again
        scenario.run("install")
        scenario.run(["uninstall", name])
        assert not copy.exists(), sorted(_modes(copy))
        scenario.assert_deployed()
        assert _modes(source) == source_modes, "the read-only source was modified"
        scenario.finish()
    finally:
        _grant_owner(source)
        _grant_owner(scenario.manifest_root / "apm_modules")


_HELD_LINK_CELLS = [
    *(
        ("project", op, parent_mode, link)
        for op in ("reinstall", "uninstall")
        for parent_mode in ("read-only", "unsearchable")
        for link in ("to-file", "to-dir")
    ),
    # S113: -g writes may go through a user-owned link, but a followed link is never a
    # deletion root at any scope; prune has no user scope.
    ("user", "uninstall", "read-only", "to-dir"),
    ("user", "uninstall", "read-only", "to-file"),
    ("project", "prune", "read-only", "to-dir"),
]


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX mode bits do not bind root, and Windows symlinks need a privilege",
)
@pytest.mark.parametrize(
    ("scope", "op", "parent_mode", "link"),
    _HELD_LINK_CELLS,
    ids=["-".join(cell) for cell in _HELD_LINK_CELLS],
)
def test_a_link_in_a_read_only_directory_of_the_copy_is_removed(
    lifecycle_world, scope, op, parent_mode, link
) -> None:
    """#5568: replacing or removing a copy whose read-only directory holds a link removes
    the link itself; its target outside apm_modules stays byte- and mode-identical."""
    name = "p-held-link"
    source = _skill_package(lifecycle_world, name)
    scenario = Scenario(lifecycle_world, {name: str(source)}, kinds={name: ["skill"]}, scope=scope)
    copy = scenario.manifest_root / "apm_modules" / "_local" / source.name
    outside = lifecycle_world.root / "link-targets"
    (outside / "dir").mkdir(parents=True)
    (outside / "dir" / "kept.txt").write_text("kept\n", encoding="ascii")
    target = outside / "file.txt"
    target.write_text("outside apm_modules\n", encoding="ascii")
    target.chmod(stat.S_IRUSR)
    (outside / "dir").chmod(stat.S_IRUSR | stat.S_IXUSR)
    target_state = _modes(outside), _bytes(outside), os.stat(target)
    try:
        scenario.run(["install", name])
        held = copy / "held"
        held.mkdir()
        (held / "link").symlink_to(target if link == "to-file" else outside / "dir")
        mode = stat.S_IRUSR | stat.S_IXUSR if parent_mode == "read-only" else stat.S_IWUSR
        held.chmod(mode)
        # The hand-placed link drifts the APM-owned copy: the next install is not a no-op.
        scenario.model = dataclasses.replace(scenario.model, converged=False)

        if op == "reinstall":
            step = scenario.run("install")  # re-materializes every local copy
            assert (copy / "apm.yml").is_file(), step.output
        elif op == "prune":
            scenario.drop_from_manifest(name)
            step = scenario.run("prune")
            assert not os.path.lexists(copy), sorted(_modes(copy))
        else:
            step = scenario.run(["uninstall", name])
            assert not os.path.lexists(copy), sorted(_modes(copy))
        assert step.result.returncode == 0, step.output
        assert not os.path.lexists(held), step.output
        # The replaced copy, link included, is removed, not parked in retained staging.
        staging = scenario.manifest_root / "apm_modules" / ".apm-resolution-staging"
        assert not staging.exists(), sorted(_modes(staging))
        assert "cleanup is incomplete" not in step.output, step.output
        modes, data, info = target_state
        assert _modes(outside) == modes, "a link target outside apm_modules changed mode"
        assert _bytes(outside) == data, "a link target outside apm_modules changed bytes"
        assert os.stat(target).st_mtime_ns == info.st_mtime_ns, "the link target was written"
        scenario.assert_deployed()
        scenario.finish()
    finally:
        _grant_owner(scenario.manifest_root / "apm_modules")
        _grant_owner(outside)
