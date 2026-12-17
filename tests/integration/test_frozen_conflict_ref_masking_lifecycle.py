"""A frozen immutable-requirement conflict names no credential-shaped ref (#6818).

PROMISE: P-OWN-credential-value-rendering -- the shipped ``apm`` entrypoint
masks a credential-shaped ``key=value`` ref in every line it prints: the
conflict's declared chain renders each ancestor's ref through ``display_ref``
(the structural layer), and the CLI's process-output masking is the backstop.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._dependency_graph_world import NO_POLICY, World, remote, write_package

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.e2e,
    pytest.mark.promise("P-OWN-credential-value-rendering"),
]

_SECRET = "S3CRETVALUE0123"


def test_a_frozen_conflict_through_the_cli_prints_no_access_shaped_ref(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = World.create(tmp_path, apm_binary_path)
    shared = world.factory.create(
        "s", source_tree=write_package(world.isolated.package_root / "s", "s")
    )
    old = world.factory.commit(shared, message="s old")
    (shared.worktree / "NOTES.md").write_text("second\n", encoding="ascii")
    new = world.factory.commit(shared, message="s new")
    world.repos["s"] = shared
    parent_tree = write_package(
        world.isolated.package_root / "p", "p", [f"{remote('s')}#{new.sha}"]
    )
    parent = world.factory.create("p", source_tree=parent_tree)
    world.factory.tag(parent, f"token={_SECRET}", world.factory.commit(parent, message="p"))
    world.repos["p"] = parent
    world._route()
    world.manifest([f"{remote('p')}#token={_SECRET}"])
    world.apm("install", NO_POLICY)
    lock = load_yaml(world.project / "apm.lock.yaml")
    for row in lock["dependencies"]:
        if row["repo_url"].endswith("/s"):
            row["resolved_commit"] = old.sha  # the lock now disagrees with p's pin
    dump_yaml(lock, world.project / "apm.lock.yaml")

    result = world.apm("install", "--frozen", NO_POLICY, expect=None)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "incompatible immutable requirements" in output, output
    assert _SECRET not in output, output
