"""A repository and its own subdirectory package cannot both be declared (#3699).

The subdirectory package would be installed inside the repository package's
directory, so uninstalling one deletes the other and ``deps list`` hides it.
Install and update reject the combination before anything is written
(dry-run names it as an incomplete preview); a repository whose own
manifest depends on its subdirectory package still installs, and keeping
only one declaration converges.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._dependency_graph_world import NO_POLICY, World, remote, write_package

pytestmark = [pytest.mark.integration, pytest.mark.requires_apm_binary]

_REJECTED = "test/mono and its subdirectory package test/mono/packages/x cannot both be declared"


def _world(tmp_path: Path, apm_binary_path: Path, *, root_deps: list[object]) -> World:
    world = World.create(tmp_path, apm_binary_path)
    source = world.isolated.package_root / "mono"
    write_package(source, "mono", root_deps)
    write_package(source / "packages" / "x", "x")
    repository = world.factory.create("mono", source_tree=source)
    world.factory.commit(repository, message="publish mono")
    world.repos["mono"] = repository
    world.env = world.factory.url_rewrite_subprocess_env_many(
        [(repo, remote(name)) for name, repo in world.repos.items()]
    )
    return world


def test_repository_with_its_subdirectory_package_is_rejected(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path, root_deps=[])
    world.manifest(["test/mono"])
    world.apm("install", NO_POLICY)
    lock_before = world.lock_bytes()
    modules_before = world.modules()

    world.manifest(["test/mono", "test/mono/packages/x"])
    for command, code in (
        (("install", NO_POLICY), 1),
        (("update", "--yes"), 1),
        # Dry-run reports resolution errors as an incomplete preview.
        (("install", "--dry-run", "--verbose", NO_POLICY), 0),
    ):
        result = world.apm(*command, expect=code)
        assert _REJECTED in " ".join((result.stdout + result.stderr).split()), command
        assert world.lock_bytes() == lock_before
        assert world.modules() == modules_before

    # Keeping only the subdirectory package converges in one run.
    world.manifest(["test/mono/packages/x"])
    world.apm("install", NO_POLICY)
    assert world.modules() == {"test/mono/packages/x"}
    assert world.deployed() == {"x.instructions.md"}
    lock_after = world.lock_bytes()
    world.apm("install", NO_POLICY)
    assert world.lock_bytes() == lock_after
    world.cross_check(present={"test/mono/packages/x"})


def test_repository_depending_on_its_own_subdirectory_still_installs(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = _world(tmp_path, apm_binary_path, root_deps=["./packages/x"])
    world.manifest(["test/mono"])

    world.apm("install", NO_POLICY)
    assert world.modules() == {"test/mono", "test/mono/packages/x"}
    assert world.locked()["test/mono/packages/x"]["resolved_by"] == "test/mono"
    world.cross_check(present={"test/mono"})


def _with_pre_install_marker(world: World, marker: Path) -> None:
    """Add a trusted project ``pre-install`` script that writes *marker*."""
    manifest = load_yaml(world.project / "apm.yml")
    manifest["lifecycle"] = {
        "pre-install": [{"type": "command", "bash": f'echo ran > "{marker.as_posix()}"'}]
    }
    dump_yaml(manifest, world.project / "apm.yml")
    world.apm("lifecycle", "trust")


@pytest.mark.parametrize(
    ("declared", "code"),
    [
        pytest.param(["test/mono", "test/mono/packages/x"], 1, id="refused"),
        pytest.param(["test/mono"], 0, id="valid-control"),
    ],
)
def test_nested_declarations_refuse_before_any_pre_install_script(
    tmp_path: Path, apm_binary_path: Path, declared: list[str], code: int
) -> None:
    """#6448: a refusal decided from apm.yml alone fires before the pre-install script."""
    world = _world(tmp_path, apm_binary_path, root_deps=[])
    marker = tmp_path / "pre-install.ran"
    world.manifest(declared)
    _with_pre_install_marker(world, marker)

    result = world.apm("install", NO_POLICY, expect=code)

    output = " ".join((result.stdout + result.stderr).split())
    assert (_REJECTED in output) is (code == 1), output
    assert marker.exists() is (code == 0), output


_REPLACEMENTS_SCHEMA = (
    "https://microsoft.github.io/apm/specs/schemas/manifest-source-replacements-v1.schema.json"
)


def _replaced_root(world: World) -> None:
    """Declare test/mono and its subdirectory; replace the root with a local checkout."""
    checkout = world.isolated.package_root / "mono-local"
    write_package(checkout, "mono")
    world.manifest(["test/mono", "test/mono/packages/x"])
    manifest = load_yaml(world.project / "apm.yml")
    manifest["$schema"] = _REPLACEMENTS_SCHEMA
    manifest["replace"] = [{"for": {"git": remote("mono")}, "with": {"path": str(checkout)}}]
    dump_yaml(manifest, world.project / "apm.yml")


def _alias_local_parent(world: World) -> None:
    """A Git root aliased ``_local`` holds every plain local root's directory."""
    write_package(world.project / "pkgs" / "y", "y")
    world.manifest([{"git": remote("mono"), "alias": "_local"}, "./pkgs/y"])


@pytest.mark.parametrize(
    "declare",
    [
        pytest.param(_replaced_root, id="mono-root-replaced-local"),
        pytest.param(_alias_local_parent, id="alias-_local-parent"),
    ],
)
def test_nesting_through_a_local_root_refuses_before_any_pre_install_script(
    tmp_path: Path, apm_binary_path: Path, declare
) -> None:
    """#6448: a local root still nests when its ownership path or a sibling alias overlaps."""
    world = _world(tmp_path, apm_binary_path, root_deps=[])
    marker = tmp_path / "pre-install.ran"
    declare(world)
    _with_pre_install_marker(world, marker)

    result = world.apm("install", NO_POLICY, expect=1)

    output = " ".join((result.stdout + result.stderr).split())
    assert "cannot both be declared" in output, output
    assert not marker.exists(), output
    assert not (world.project / "apm.lock.yaml").exists(), output


@pytest.mark.parametrize(
    ("dev_entry", "code"),
    [
        pytest.param({"git": remote("mono")}, 0, id="dev-same-repository-production-wins"),
        pytest.param(
            {"git": remote("mono"), "path": "packages/x"}, 1, id="dev-subdirectory-refused"
        ),
    ],
)
def test_a_dev_root_production_already_selects_is_not_judged_as_nested(
    tmp_path: Path, apm_binary_path: Path, dev_entry: dict, code: int
) -> None:
    """#6448 (#6546 review): ``dependencies`` holds test/mono aliased ``test`` (it lands at
    ``apm_modules/test``) and ``devDependencies`` the same repository unaliased, which alone
    would land inside it at ``apm_modules/test/mono``. The resolver skips that dev root
    because production already selected it (production wins), so the pre-write check must
    not refuse the install. A dev subdirectory package of it is still refused."""
    world = _world(tmp_path, apm_binary_path, root_deps=[])
    world.manifest([{"git": remote("mono"), "alias": "test"}])
    manifest = load_yaml(world.project / "apm.yml")
    manifest["devDependencies"] = {"apm": [dev_entry]}
    dump_yaml(manifest, world.project / "apm.yml")

    result = world.apm("install", NO_POLICY, expect=code)

    output = " ".join((result.stdout + result.stderr).split())
    assert ("cannot both be declared" in output) is (code == 1), output
    if code == 0:
        assert (world.project / "apm_modules" / "test" / "apm.yml").is_file(), output
        assert not (world.project / "apm_modules" / "test" / "mono").exists(), output
