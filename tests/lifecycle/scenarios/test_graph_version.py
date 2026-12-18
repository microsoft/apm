"""Graph and version scenarios: depth, diamonds, constraints, tag objects, dry-run (#4105).

PROMISE: P-OWN-post-uninstall-dependency-reachability -- a transitive
dependency stays while any declared package still reaches it and goes with
the last one (source: .apm/architecture/owners, deps/reachability.py).
PROMISE: P-OWN-ls-remote-tag-commits -- an annotated tag resolves to its
peeled commit, exactly like a lightweight tag (source: deps/git_remote_ops.py).
PROMISE: P-OWN-git-semver-preflight-resolution -- a semver constraint resolves
to the highest matching tag; an unsatisfiable one fails and changes nothing.
PROMISE: P-OWN-prospective-dry-run-install-plan -- ``install --dry-run`` lists
indirect dependencies and writes nothing.

Every row runs through ``driver.run`` with org policy on (variant ``allow``),
applies I1-I9 after every step and pins the exact changed set of the steps
that mutate. The world serves ``lifecycle/p-skill`` at ``v1.0.0``; deeper
graphs and tag shapes are authored inside each test.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from apm_cli.deps.lockfile import LockFile
from tests.lifecycle import driver
from tests.lifecycle.scenarios._kit import (
    Scenario,
    assert_changes,
    serve_repository,
    skill_package,
)
from tests.lifecycle.world import use_policy
from tests.utils.local_git_repository import LocalGitRepositoryFactory
from tests.utils.local_package import LocalPackageFactory

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I3",
        "P-INV-I5",
        "P-INV-I7",
        "P-OWN-post-uninstall-dependency-reachability",
        "P-OWN-ls-remote-tag-commits",
        "P-OWN-git-semver-preflight-resolution",
        "P-OWN-prospective-dry-run-install-plan",
        "P-OWN-dependency-identity-materialization",
        "P-LAW-reference.depth_reuses_canonical_shallowest_node_identity",
    ),
]

CHAIN = ("g-a", "g-b", "g-c", "g-d")
DIAMOND = {"p-parent": ("p-child",), "p-parent2": ("p-child",)}
# What a first project install writes besides the deployed skills.
INSTALL_WRITES = (
    "project:apm.yml",
    "project:apm.lock.yaml",
    "project:.gitignore",
    "project:.apm-local*",
    "project:apm_modules*",
    # The copilot target root, created even when nothing deploys into it.
    "project:.github",
)


def _skills(*names: str) -> tuple[str, ...]:
    return tuple(f"project:.agents/skills/{name}*" for name in names)


def _chain(world) -> dict[str, str]:
    """g-a -> g-b -> g-c -> g-d, each a skill package beside the others."""
    factory = LocalPackageFactory(world.root / "graph")
    specs: dict[str, str] = {}
    for name, child in zip(CHAIN, (*CHAIN[1:], None), strict=True):
        deps = (f"../{child}",) if child else ()
        specs[name] = str(skill_package(factory, name, dependencies=deps))
    return specs


def _scenario(world, packages, **kwargs) -> Scenario:
    use_policy(world, "allow")
    return Scenario(world, packages, policy="allow", **kwargs)


def test_transitive_chain_deploys_every_depth(lifecycle_world) -> None:
    specs = _chain(lifecycle_world)
    requires = {name: (child,) for name, child in itertools.pairwise(CHAIN)}
    kinds = dict.fromkeys(CHAIN, ("skill",))
    scenario = _scenario(lifecycle_world, specs, kinds=kinds, requires=requires)

    step = scenario.run("install g-a")
    assert_changes(step.changed, (*INSTALL_WRITES, *_skills(*CHAIN)), label="install g-a")
    scenario.assert_deployed()
    assert len(scenario.lock_names()) == len(CHAIN)

    scenario.pair()
    rerun = scenario.run("install")
    assert_changes(rerun.changed, (), label="converged install")
    scenario.finish()


def test_diamond_keeps_shared_child_until_last_parent(lifecycle_world) -> None:
    scenario = _scenario(lifecycle_world, ("p-parent", "p-parent2", "p-child"), requires=DIAMOND)
    step = scenario.run("install p-parent p-parent2")
    assert_changes(
        step.changed,
        (*INSTALL_WRITES, *_skills("p-parent", "p-parent2", "p-child")),
        label="install diamond",
    )
    scenario.assert_deployed()
    assert len(scenario.lock_names()) == 3

    # Re-integrating the survivors prints their lines without package headers.
    first = scenario.run("uninstall p-parent")
    assert_changes(
        first.changed,
        ("project:apm.yml", "project:apm.lock.yaml", "project:apm_modules*", *_skills("p-parent")),
        label="uninstall first parent",
    )
    scenario.assert_deployed()

    last = scenario.run("uninstall p-parent2")
    assert_changes(
        last.changed,
        (
            "project:apm.yml",
            "project:apm.lock.yaml",
            "project:apm_modules*",
            *_skills("p-parent2", "p-child"),
        ),
        label="uninstall last parent",
    )
    scenario.assert_deployed()
    scenario.finish()


def test_user_scope_diamond_deploys_the_shared_child(lifecycle_world) -> None:
    scenario = Scenario(
        lifecycle_world, ("p-parent", "p-parent2", "p-child"), scope="user", requires=DIAMOND
    )
    step = scenario.run("install p-parent p-parent2")
    assert "home:.agents/skills/p-parent/SKILL.md" in step.changed
    scenario.assert_deployed()
    scenario.finish()


@pytest.mark.parametrize(
    ("root_ref", "parent_ref", "exit_code"),
    [
        pytest.param("^1.0.0", "v1.0.0", 0, id="range-and-exact-agree"),
        pytest.param("v1.0.0", "^1.0.0", 0, id="exact-and-range-agree"),
        pytest.param("^9.0.0", None, 1, id="unsatisfiable-range"),
    ],
)
def test_constraint_compatibility(lifecycle_world, root_ref, parent_ref, exit_code) -> None:
    factory = LocalPackageFactory(lifecycle_world.root / "graph")
    specs = {"p-skill": f"lifecycle/p-skill#{root_ref}"}
    requires = {}
    if parent_ref is not None:
        parent = skill_package(factory, "g-pin", dependencies=(f"lifecycle/p-skill#{parent_ref}",))
        specs["g-pin"] = str(parent)
        requires["g-pin"] = ("p-skill",)
    kinds = {"p-skill": ("skill",), "g-pin": ("skill",)}
    scenario = _scenario(lifecycle_world, specs, kinds=kinds, requires=requires)

    step = scenario.run(f"install {' '.join(specs)}", exit=exit_code)
    if exit_code:
        assert_changes(step.changed, (), label="refused constraint")
        assert "^9.0.0" in step.output, "I7: the refusal names the constraint"
    else:
        assert_changes(
            step.changed, (*INSTALL_WRITES, *_skills(*specs)), label="compatible constraints"
        )
        rows = scenario.lock().get_package_dependencies()
        skill_rows = [row for row in rows if row.repo_url == "lifecycle/p-skill"]
        assert len(skill_rows) == 1, rows
        assert skill_rows[0].resolved_ref == "v1.0.0"
        scenario.assert_deployed()
        scenario.pair()
    scenario.finish()


def test_max_depth_reuses_a_direct_dependency_across_declared_refs(lifecycle_world) -> None:
    """A direct org/b#main remains depth 1 when org/a also declares unpinned org/b."""
    factory = LocalPackageFactory(lifecycle_world.root / "depth-identity")
    package_a = skill_package(factory, "a", dependencies=("org/b",))
    package_b = skill_package(factory, "b")
    lifecycle_world.services.publish("org/a", package_a, tag=None)
    lifecycle_world.services.publish("org/b", package_b, tag=None)
    use_policy(lifecycle_world, "max-depth-1")
    scenario = Scenario(
        lifecycle_world,
        {"a": "org/a", "b": "org/b#main"},
        kinds={"a": ("skill",), "b": ("skill",)},
        policy="allow",
        requires={"a": ("b",)},
    )

    installed = scenario.run("install a b")

    assert_changes(
        installed.changed,
        (*INSTALL_WRITES, *_skills("a", "b")),
        label="install first-wins dependency graph",
    )
    rows = scenario.lock().get_package_dependencies()
    assert {row.repo_url: row.depth for row in rows} == {"org/a": 1, "org/b": 1}, rows
    child = next(row for row in rows if row.repo_url == "org/b")
    assert child.resolved_ref == "main"

    audit = scenario.run("audit --ci", read_only=True)
    assert audit.result.returncode == 0, audit.output
    assert "All dependencies within depth limit (1)" in audit.output
    frozen = scenario.run("install --frozen")
    assert frozen.result.returncode == 0, frozen.output
    scenario.finish()


def test_max_depth_refuses_a_dependency_reached_only_at_depth_two(lifecycle_world) -> None:
    factory = LocalPackageFactory(lifecycle_world.root / "depth-two")
    package_a = skill_package(factory, "a", dependencies=("org/b",))
    package_b = skill_package(factory, "b")
    lifecycle_world.services.publish("org/a", package_a, tag=None)
    lifecycle_world.services.publish("org/b", package_b, tag=None)
    scenario = _scenario(
        lifecycle_world,
        {"a": "org/a", "b": "org/b"},
        kinds={"a": ("skill",), "b": ("skill",)},
        requires={"a": ("b",)},
    )

    installed = scenario.run("install a")
    assert_changes(
        installed.changed,
        (*INSTALL_WRITES, *_skills("a", "b")),
        label="install depth-two graph",
    )
    rows = scenario.lock().get_package_dependencies()
    assert {row.repo_url: row.depth for row in rows} == {"org/a": 1, "org/b": 2}, rows
    scenario.pair()

    use_policy(lifecycle_world, "max-depth-1")
    scenario.source_moved()
    refused = scenario.run("install", exit=1)
    assert_changes(refused.changed, (), label="refuse dependency at depth two")
    assert "dependencies.max_depth" in refused.output
    assert "ask your policy admin to raise dependencies.max_depth" in refused.output

    audit = scenario.run("audit --ci", read_only=True, exit=1)
    assert "depth 2 exceeds limit 1" in audit.output
    scenario.finish()


def test_max_depth_does_not_reuse_a_different_origin_with_the_same_repo_name(
    lifecycle_world,
) -> None:
    factory = LocalPackageFactory(lifecycle_world.root / "depth-origin")
    package_a = skill_package(factory, "a", dependencies=("fork/b",))
    package_b = skill_package(factory, "b")
    package_fork_b = skill_package(factory, "fork-b")
    lifecycle_world.services.publish("org/a", package_a, tag=None)
    lifecycle_world.services.publish("org/b", package_b, tag=None)
    lifecycle_world.services.publish("fork/b", package_fork_b, tag=None)
    scenario = _scenario(
        lifecycle_world,
        {"a": "org/a", "b": "org/b#main", "fork-b": "fork/b"},
        kinds={"a": ("skill",), "b": ("skill",), "fork-b": ("skill",)},
        requires={"a": ("fork-b",)},
    )

    installed = scenario.run("install b a")
    assert_changes(
        installed.changed,
        (*INSTALL_WRITES, *_skills("a", "b", "fork-b")),
        label="install same-name dependencies from distinct origins",
    )
    rows = scenario.lock().get_package_dependencies()
    assert {row.repo_url: row.depth for row in rows} == {
        "org/a": 1,
        "org/b": 1,
        "fork/b": 2,
    }, rows
    scenario.pair()

    use_policy(lifecycle_world, "max-depth-1")
    scenario.source_moved()
    refused = scenario.run("install", exit=1)
    assert_changes(refused.changed, (), label="refuse dependency from a different origin")
    assert "dependencies.max_depth" in refused.output
    assert "ask your policy admin to raise dependencies.max_depth" in refused.output

    audit = scenario.run("audit --ci", read_only=True, exit=1)
    assert "depth 2 exceeds limit 1" in audit.output
    scenario.finish()


@pytest.fixture
def tagged_repository(lifecycle_world):
    """``lifecycle/g-tags``: v1.0.0 lightweight, v2.0.0 annotated, on distinct commits."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    packages = LocalPackageFactory(lifecycle_world.root / "tag-src")
    tree = skill_package(packages, "g-tags")
    repository = factory.create("g-tags", source_tree=tree)
    first = factory.commit(repository, message="g-tags v1")
    factory.tag(repository, "v1.0.0", first)
    (repository.worktree / "skills" / "g-tags" / "SKILL.md").write_text(
        "---\nname: g-tags\ndescription: Scenario skill g-tags v2.\n---\n\nUse g-tags v2.\n",
        encoding="ascii",
    )
    second = factory.commit(repository, message="g-tags v2")
    factory.tag(repository, "v2.0.0", second, annotated=True)
    serve_repository(lifecycle_world, "lifecycle/g-tags", repository.origin)
    return {"v1.0.0": first.sha, "v2.0.0": second.sha}


@pytest.mark.parametrize(
    ("ref", "tag"),
    [
        pytest.param("v1.0.0", "v1.0.0", id="lightweight"),
        pytest.param("v2.0.0", "v2.0.0", id="annotated"),
        pytest.param("^2.0.0", "v2.0.0", id="annotated-by-range"),
    ],
)
def test_tag_objects_resolve_to_their_commit(lifecycle_world, tagged_repository, ref, tag) -> None:
    specs = {"g-tags": f"lifecycle/g-tags#{ref}"}
    scenario = _scenario(lifecycle_world, specs, kinds={"g-tags": ("skill",)})
    step = scenario.run("install g-tags")
    assert_changes(step.changed, (*INSTALL_WRITES, *_skills("g-tags")), label=f"install {ref}")
    (row,) = scenario.lock().get_package_dependencies()
    assert row.resolved_commit == tagged_repository[tag], "the peeled commit is locked"
    assert row.resolved_ref == tag
    scenario.assert_deployed()
    scenario.pair()
    scenario.finish()


def test_dry_run_lists_indirect_dependencies(lifecycle_world) -> None:
    specs = _chain(lifecycle_world)
    scenario = _scenario(lifecycle_world, specs, kinds=dict.fromkeys(CHAIN, ("skill",)))
    step = scenario.run("install --dry-run g-a", read_only=True)
    assert_changes(step.changed, (), label="dry-run")
    for child in CHAIN[1:]:
        assert f"../{child} -> install" in step.output, f"I7: dry-run hides {child}"
    assert f"would install {len(CHAIN)} APM dependencies" in step.output
    scenario.assert_deployed()
    scenario.finish()


def _set_range(package: str, old: str, new: str) -> None:
    manifest = Path(package) / "apm.yml"
    text = manifest.read_text(encoding="ascii")
    assert f"#{old}" in text
    manifest.write_text(text.replace(f"#{old}", f"#{new}"), encoding="ascii")


def _range_parents(lifecycle_world, one: str, two: str) -> tuple[Scenario, dict[str, str]]:
    """g-one and g-two each require ``lifecycle/g-tags`` through a version range."""
    factory = LocalPackageFactory(lifecycle_world.root / "graph")
    specs = {
        name: str(skill_package(factory, name, dependencies=(f"lifecycle/g-tags#{ref}",)))
        for name, ref in (("g-one", one), ("g-two", two))
    }
    kinds = {"g-one": ("skill",), "g-two": ("skill",), "g-tags": ("skill",)}
    requires = {"g-one": ("g-tags",), "g-two": ("g-tags",)}
    packages = {**specs, "g-tags": f"lifecycle/g-tags#{one}"}
    return _scenario(lifecycle_world, packages, kinds=kinds, requires=requires), specs


def test_disjoint_version_ranges_fail_closed_naming_both_chains(
    lifecycle_world, tagged_repository
) -> None:
    """req-rs-001: an unsatisfiable set of ranges never resolves first-wins (#5959)."""
    scenario, specs = _range_parents(lifecycle_world, "^1.0.0", "^2.0.0")

    step = scenario.run("install g-one g-two", exit=1)

    assert_changes(step.changed, (), label="conflicting ranges")
    assert "Cannot resolve lifecycle/g-tags: conflicting version ranges." in step.output
    assert "lifecycle/g-tags@^1.0.0" in step.output, "I7: names the first chain"
    assert "lifecycle/g-tags@^2.0.0" in step.output, "I7: names the second chain"
    # #6797: an empty intersection says so; it never blames one chain's own pick.
    assert "No release satisfies every range (^1.0.0, ^2.0.0)." in step.output
    assert "Selected v" not in step.output
    assert "Change the version ranges in the root or parent manifests" in step.output

    # The printed hint: change the range so one release satisfies both, then install.
    _set_range(specs["g-two"], "^2.0.0", "^1.0.0")
    scenario.source_moved()
    healed = scenario.run("install g-one g-two")
    assert_changes(
        healed.changed, (*INSTALL_WRITES, *_skills("g-one", "g-two", "g-tags")), label="hint"
    )
    scenario.assert_deployed()
    scenario.finish()


def test_disjoint_ranges_fail_when_the_selected_release_has_a_child(lifecycle_world) -> None:
    """The selected release declares a child, so resolution walks another level
    after its download rewrote the range to its tag; the conflict still fails
    closed naming both chains (#5977 review)."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    packages = LocalPackageFactory(lifecycle_world.root / "tag-src")
    leaf = factory.create("g-leaf", source_tree=skill_package(packages, "g-leaf"))
    factory.commit(leaf, message="g-leaf")
    serve_repository(lifecycle_world, "lifecycle/g-leaf", leaf.origin)
    tree = skill_package(packages, "g-tags", dependencies=("lifecycle/g-leaf",))
    repository = factory.create("g-tags", source_tree=tree)
    factory.tag(repository, "v1.0.0", factory.commit(repository, message="g-tags v1"))
    (repository.worktree / "skills" / "g-tags" / "SKILL.md").write_text(
        "---\nname: g-tags\ndescription: Scenario skill g-tags v2.\n---\n\nUse g-tags v2.\n",
        encoding="ascii",
    )
    factory.tag(repository, "v2.0.0", factory.commit(repository, message="g-tags v2"))
    serve_repository(lifecycle_world, "lifecycle/g-tags", repository.origin)
    scenario, _ = _range_parents(lifecycle_world, "^1.0.0", "^2.0.0")

    step = scenario.run("install g-one g-two", exit=1)

    assert_changes(step.changed, (), label="conflicting ranges, winner with a child")
    assert "Cannot resolve lifecycle/g-tags: conflicting version ranges." in step.output
    assert "lifecycle/g-tags@^1.0.0" in step.output, "I7: names the first chain"
    assert "lifecycle/g-tags@^2.0.0" in step.output, "I7: names the second chain"
    assert "No release satisfies every range (^1.0.0, ^2.0.0)." in step.output
    scenario.assert_deployed()
    scenario.finish()


def _tags_rows(scenario: Scenario) -> list:
    return [
        row
        for row in scenario.lock().get_package_dependencies()
        if row.repo_url == "lifecycle/g-tags"
    ]


def _publish_tags(lifecycle_world, *tags: str) -> dict[str, str]:
    """``lifecycle/g-tags`` with one commit per *tag*, in order."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    packages = LocalPackageFactory(lifecycle_world.root / "tag-src")
    repository = factory.create("g-tags", source_tree=skill_package(packages, "g-tags"))
    commits = {}
    for tag in tags:
        (repository.worktree / "skills" / "g-tags" / "SKILL.md").write_text(
            f"---\nname: g-tags\ndescription: g-tags {tag}.\n---\n\nUse g-tags {tag}.\n",
            encoding="ascii",
        )
        commit = factory.commit(repository, message=f"g-tags {tag}")
        factory.tag(repository, tag, commit)
        commits[tag] = commit.sha
    serve_repository(lifecycle_world, "lifecycle/g-tags", repository.origin)
    return commits


@pytest.fixture
def minor_tags(lifecycle_world):
    """``lifecycle/g-tags`` tagged v1.4.2 and v1.9.0 (#6797's repro), distinct commits."""
    return _publish_tags(lifecycle_world, "v1.4.2", "v1.9.0")


@pytest.mark.parametrize(
    ("one", "two", "forcing"),
    [
        # '^' sorts before '~': on main the wide ^1.2 edge won, picked v1.9.0 and failed.
        pytest.param("^1.2", "~1.4.0", "g-two", id="caret-then-tilde"),
        pytest.param("~1.4.0", "^1.2", "g-one", id="tilde-then-caret"),
        pytest.param(">=1.2.0 <2.0.0", "<1.5", "g-two", id="wide-then-upper-bound"),
        pytest.param("<1.5", ">=1.2.0 <2.0.0", "g-one", id="upper-bound-then-wide"),
    ],
)
def test_a_diamond_one_release_satisfies_installs_the_highest_common_release(
    lifecycle_world, minor_tags, one, two, forcing
) -> None:
    """req-rs-001 clause 1 (#6797): g-one and g-two reach ``lifecycle/g-tags`` (v1.4.2,
    v1.9.0) through ranges whose intersection holds v1.4.2 only. Whatever the
    declaration order or range text, the install picks v1.4.2, records the range that
    forced it with the chain that declared it (resolved_by and constraint agree), and
    ``--frozen`` replays it."""
    scenario, specs = _range_parents(lifecycle_world, one, two)

    step = scenario.run("install g-one g-two")

    assert_changes(
        step.changed, (*INSTALL_WRITES, *_skills("g-one", "g-two", "g-tags")), label="diamond"
    )
    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == "v1.4.2", step.output
    assert row.resolved_commit == minor_tags["v1.4.2"]
    assert row.resolved_by and row.resolved_by.endswith(forcing), (row.resolved_by, step.output)
    assert row.constraint == {"g-one": one, "g-two": two}[forcing], row.constraint
    assert Path(specs[forcing]).name == forcing
    scenario.assert_deployed()

    # (4) --frozen replays the intersection pick without a write.
    frozen = scenario.run("install --frozen")
    assert_changes(frozen.changed, (), label="frozen replays the intersection pick")
    scenario.pair()
    scenario.finish()


def test_a_deeper_range_that_excludes_the_root_pick_selects_it_again_lower(
    lifecycle_world, minor_tags
) -> None:
    """#6797 (F1', record 7777371321): the root's ``g-tags#^1.2.0`` downloads v1.9.0
    first; g-two's ``>=1.4.0 <1.5.0`` a level deeper excludes it, so g-tags is selected
    again against every range seen: v1.4.2. The root row keeps its own range and no
    resolved_by (0.1.101), and ``--frozen`` replays it."""
    scenario, _ = _range_parents(lifecycle_world, "^1.2.0", ">=1.4.0 <1.5.0")

    step = scenario.run("install g-tags g-two")

    assert_changes(step.changed, (*INSTALL_WRITES, *_skills("g-two", "g-tags")), label="deeper")
    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == "v1.4.2", step.output
    assert row.resolved_commit == minor_tags["v1.4.2"]
    assert (row.constraint, row.resolved_by) == ("^1.2.0", None)
    scenario.assert_deployed()
    frozen = scenario.run("install --frozen")
    assert_changes(frozen.changed, (), label="frozen replays the re-selection")
    scenario.finish()


def test_a_locked_release_a_later_range_excludes_steps_up_once(lifecycle_world, minor_tags) -> None:
    """#6797 (0.1.101 replay exit): the lock holds v1.4.2 (root ``^1.2.0`` and g-two's
    ``<1.5``). g-two now needs ``>=1.5``: the locked release leaves replay once and the
    install takes v1.9.0, the highest release every range admits."""
    scenario, specs = _range_parents(lifecycle_world, "^1.2.0", "<1.5")
    scenario.run("install g-tags g-two")
    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == "v1.4.2"
    _set_range(specs["g-two"], "<1.5", ">=1.5")
    scenario.source_moved()

    step = scenario.run("install")

    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == "v1.9.0", step.output
    assert row.resolved_commit == minor_tags["v1.9.0"]
    scenario.assert_deployed()
    scenario.finish()


def _literal_beside_a_range_with_a_child(lifecycle_world) -> dict[str, str]:
    """``lifecycle/g-tags`` v1.0.0 (no dependency) and v2.0.0, which requires
    ``lifecycle/g-leaf#v1.0.0``; g-one ranges g-tags ``>=1.0.0`` and g-two pins
    ``v1.0.0``, at the same depth."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    leaf = factory.create(
        "g-leaf",
        source_tree=skill_package(LocalPackageFactory(lifecycle_world.root / "l"), "g-leaf"),
    )
    factory.tag(leaf, "v1.0.0", factory.commit(leaf, message="g-leaf v1"))
    serve_repository(lifecycle_world, "lifecycle/g-leaf", leaf.origin)
    plain = skill_package(LocalPackageFactory(lifecycle_world.root / "t1"), "g-tags")
    repository = factory.create("g-tags", source_tree=plain)
    first = factory.commit(repository, message="g-tags v1")
    factory.tag(repository, "v1.0.0", first)
    needs = skill_package(
        LocalPackageFactory(lifecycle_world.root / "t2"),
        "g-tags",
        dependencies=("lifecycle/g-leaf#v1.0.0",),
    )
    (repository.worktree / "apm.yml").write_bytes((needs / "apm.yml").read_bytes())
    second = factory.commit(repository, message="g-tags v2")
    factory.tag(repository, "v2.0.0", second)
    serve_repository(lifecycle_world, "lifecycle/g-tags", repository.origin)
    return {"v1.0.0": first.sha, "v2.0.0": second.sha}


def test_a_same_depth_literal_beside_a_fetched_range_installs_the_literals_release(
    lifecycle_world,
) -> None:
    """#6891: g-one's ``>=1.0.0`` fetches g-tags v2.0.0, whose child makes a later level
    re-sort, and g-two's unfetched ``v1.0.0`` literal wins. The literal is checked
    against the release this install materialized (v2.0.0), which it excludes, so g-tags
    re-selects to v1.0.0: the lock records v1.0.0 at its commit and v2.0.0's child
    g-leaf is neither locked nor deployed."""
    commits = _literal_beside_a_range_with_a_child(lifecycle_world)
    factory = LocalPackageFactory(lifecycle_world.root / "graph")
    specs = {
        name: str(skill_package(factory, name, dependencies=(f"lifecycle/g-tags#{ref}",)))
        for name, ref in (("g-one", ">=1.0.0"), ("g-two", "v1.0.0"))
    }
    kinds = {"g-one": ("skill",), "g-two": ("skill",), "g-tags": ("skill",)}
    requires = {"g-one": ("g-tags",), "g-two": ("g-tags",)}
    packages = {**specs, "g-tags": "lifecycle/g-tags#v1.0.0"}
    scenario = _scenario(lifecycle_world, packages, kinds=kinds, requires=requires)

    step = scenario.run("install g-one g-two")

    (row,) = _tags_rows(scenario)
    assert (row.resolved_ref, row.resolved_commit) == ("v1.0.0", commits["v1.0.0"]), step.output
    urls = {dep.repo_url for dep in scenario.lock().get_package_dependencies()}
    assert "lifecycle/g-leaf" not in urls, step.output
    assert not (lifecycle_world.project / ".agents" / "skills" / "g-leaf").exists()
    scenario.assert_deployed()
    scenario.finish()


def _cross_required(lifecycle_world) -> None:
    """g-a and g-b at v1.0.0 and v2.0.0; each v2.0.0 requires the other ``<2.0.0``."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    for name, other in (("g-a", "g-b"), ("g-b", "g-a")):
        plain = LocalPackageFactory(lifecycle_world.root / f"{name}-v1")
        repository = factory.create(name, source_tree=skill_package(plain, name))
        factory.tag(repository, "v1.0.0", factory.commit(repository, message=f"{name} v1"))
        needs = skill_package(
            LocalPackageFactory(lifecycle_world.root / f"{name}-v2"),
            name,
            dependencies=(f"lifecycle/{other}#<2.0.0",),
        )
        (repository.worktree / "apm.yml").write_bytes((needs / "apm.yml").read_bytes())
        factory.tag(repository, "v2.0.0", factory.commit(repository, message=f"{name} v2"))
        serve_repository(lifecycle_world, f"lifecycle/{name}", repository.origin)


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        pytest.param(
            "g-a g-b", {"lifecycle/g-a": "v2.0.0", "lifecycle/g-b": "v1.0.0"}, id="a-first"
        ),
        pytest.param(
            "g-b g-a", {"lifecycle/g-a": "v1.0.0", "lifecycle/g-b": "v2.0.0"}, id="b-first"
        ),
    ],
)
def test_cross_requiring_releases_resolve_once_per_declaration_order(
    lifecycle_world, order, expected
) -> None:
    """#6797 (0.1.101 F2): g-a@2 requires g-b ``<2.0.0`` and g-b@2 requires g-a
    ``<2.0.0``. In FIFO order the first excluding edge re-selects its package, which
    drops the other release's queued edge unseen: declaration order decides, once,
    deterministically, never looping."""
    _cross_required(lifecycle_world)
    scenario = _scenario(
        lifecycle_world,
        {"g-a": "lifecycle/g-a#>=1.0.0", "g-b": "lifecycle/g-b#>=1.0.0"},
        kinds={"g-a": ("skill",), "g-b": ("skill",)},
    )

    step = scenario.run(f"install {order}")

    picked = {
        row.repo_url: row.resolved_ref
        for row in scenario.lock().get_package_dependencies()
        if row.repo_url in expected
    }
    assert picked == expected, step.output
    again = scenario.run("install")
    assert_changes(again.changed, (), label="cross-required pick repeats")
    scenario.finish()


def test_ranges_with_no_common_release_across_depths_fail_closed_the_same_every_run(
    lifecycle_world,
) -> None:
    """#6797 (F1'): the root pins ``g-tags#1.3.0``; g-two needs ``<1.3.0`` a level
    deeper. No release satisfies both, so the install fails closed naming both ranges,
    identically on every run."""
    _publish_tags(lifecycle_world, "v1.0.0", "v1.3.0")
    scenario, _ = _range_parents(lifecycle_world, "1.3.0", "<1.3.0")

    outputs = []
    for _attempt in range(2):
        step = scenario.run("install g-tags g-two", exit=1)
        assert_changes(step.changed, (), label="no common release")
        assert "No release satisfies every range (1.3.0, <1.3.0)." in step.output
        assert "lifecycle/g-tags@<1.3.0" in step.output, "names the deeper chain"
        outputs.append(step.output.split("[x] Cannot resolve", 1)[1].split("[x] Failed", 1)[0])
    assert outputs[0] == outputs[1], "fails the same way on every run"
    scenario.finish()


def _looping_tags(lifecycle_world, loop_range: str, low: str = "v1.4.2") -> None:
    """``lifecycle/g-tags`` *low* (no dependencies) and v1.9.0, which depends on
    ``lifecycle/g-loop``; g-loop requires ``lifecycle/g-tags#<loop_range>``."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    packages = LocalPackageFactory(lifecycle_world.root / "loop-src")
    loop_tree = skill_package(packages, "g-loop", dependencies=(f"lifecycle/g-tags#{loop_range}",))
    loop = factory.create("g-loop", source_tree=loop_tree)
    factory.commit(loop, message="g-loop")
    serve_repository(lifecycle_world, "lifecycle/g-loop", loop.origin)
    repository = factory.create("g-tags", source_tree=skill_package(packages, "g-tags"))
    factory.tag(repository, low, factory.commit(repository, message=f"g-tags {low}"))
    with_loop = skill_package(
        LocalPackageFactory(lifecycle_world.root / "loop-src-2"),
        "g-tags",
        dependencies=("lifecycle/g-loop",),
    )
    (repository.worktree / "apm.yml").write_bytes((with_loop / "apm.yml").read_bytes())
    factory.tag(repository, "v1.9.0", factory.commit(repository, message="g-tags v1.9.0"))
    serve_repository(lifecycle_world, "lifecycle/g-tags", repository.origin)


@pytest.mark.parametrize(
    ("loop_range", "expected"),
    [
        pytest.param("<1.5", "v1.4.2", id="lower-release-drops-the-cycle"),
        pytest.param("<1.0", None, id="no-release-left"),
    ],
)
def test_a_release_whose_own_dependency_excludes_it_ends_in_one_pick_or_fails_closed(
    lifecycle_world, loop_range, expected
) -> None:
    """#6797 (F1') termination: g-tags v1.9.0 pulls g-loop, which requires g-tags
    ``loop_range``. Re-selection only lowers g-tags: v1.4.2 has no g-loop, so the
    install settles there; with ``<1.0`` no release is left and it fails closed. Both
    end the same way on every run, never looping."""
    _looping_tags(lifecycle_world, loop_range)
    scenario = _scenario(
        lifecycle_world,
        {"g-tags": "lifecycle/g-tags#^1.2.0"},
        kinds={"g-tags": ("skill",)},
    )

    if expected is None:
        for _attempt in range(2):
            step = scenario.run("install g-tags", exit=1)
            assert_changes(step.changed, (), label="no release left")
            assert f"No release satisfies every range (^1.2.0, {loop_range})." in step.output
        scenario.finish()
        return
    step = scenario.run("install g-tags")
    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == expected, step.output
    assert not [
        r for r in scenario.lock().get_package_dependencies() if r.repo_url == "lifecycle/g-loop"
    ]
    again = scenario.run("install g-tags")
    assert_changes(again.changed, (), label="settled pick repeats")
    scenario.finish()


def test_an_empty_set_names_a_ghost_range_with_the_release_that_declared_it(
    lifecycle_world,
) -> None:
    """#6797 (QL round 2 (f)): v1.9.0's g-loop requires ``<1.7``; re-selected, v1.6.0's
    g-gate requires ``>=1.8``. No release satisfies ``^1.2.0``, ``<1.7`` and ``>=1.8``,
    so the install fails closed naming all three, and marks ``<1.7``: the release that
    declared it is no longer selected."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    packages = LocalPackageFactory(lifecycle_world.root / "gate-src")
    for name, needs in (("g-loop", "<1.7"), ("g-gate", ">=1.8")):
        repo = factory.create(
            name,
            source_tree=skill_package(packages, name, dependencies=(f"lifecycle/g-tags#{needs}",)),
        )
        factory.commit(repo, message=name)
        serve_repository(lifecycle_world, f"lifecycle/{name}", repo.origin)
    repository = factory.create("g-tags", source_tree=skill_package(packages, "g-tags"))
    for tag, child in (("v1.6.0", "g-gate"), ("v1.9.0", "g-loop")):
        manifest = skill_package(
            LocalPackageFactory(lifecycle_world.root / f"gate-{tag}"),
            "g-tags",
            dependencies=(f"lifecycle/{child}",),
        )
        (repository.worktree / "apm.yml").write_bytes((manifest / "apm.yml").read_bytes())
        factory.tag(repository, tag, factory.commit(repository, message=f"g-tags {tag}"))
    serve_repository(lifecycle_world, "lifecycle/g-tags", repository.origin)
    scenario = _scenario(
        lifecycle_world, {"g-tags": "lifecycle/g-tags#^1.2.0"}, kinds={"g-tags": ("skill",)}
    )

    step = scenario.run("install g-tags", exit=1)

    assert_changes(step.changed, (), label="ghost in an empty set")
    assert "No release satisfies every range (" in step.output
    for spelled in ("^1.2.0", "<1.7", ">=1.8"):
        assert spelled in step.output, spelled
    ghost = [line for line in step.output.splitlines() if "lifecycle/g-tags@<1.7" in line]
    assert ghost and "(declared by a release no longer selected)" in ghost[0], step.output
    scenario.finish()


def test_a_ghost_range_steers_the_pick_but_is_never_recorded(lifecycle_world) -> None:
    """#6797 (0.1.101, QL round 2 (b)): g-one needs ``g-tags#^1.2.0``; v1.9.0 pulls
    g-loop, whose ``<1.7`` excludes it, so g-tags is selected again at v1.6.0, which
    has no g-loop. g-loop's range steered the pick, but only final chains are
    recorded: the row names g-one and ``^1.2.0``, and a second install leaves the
    lock byte for byte."""
    _looping_tags(lifecycle_world, "<1.7", low="v1.6.0")
    factory = LocalPackageFactory(lifecycle_world.root / "graph")
    one = str(skill_package(factory, "g-one", dependencies=("lifecycle/g-tags#^1.2.0",)))
    scenario = _scenario(
        lifecycle_world,
        {"g-one": one, "g-tags": "lifecycle/g-tags#^1.2.0"},
        kinds={"g-one": ("skill",), "g-tags": ("skill",)},
        requires={"g-one": ("g-tags",)},
    )

    step = scenario.run("install g-one")

    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == "v1.6.0", step.output
    assert (row.constraint, row.resolved_by.rsplit("/", 1)[-1]) == ("^1.2.0", "g-one")
    assert not [
        r for r in scenario.lock().get_package_dependencies() if r.repo_url == "lifecycle/g-loop"
    ]
    lock = scenario.lock_path.read_bytes()
    again = scenario.run("install g-one")
    assert_changes(again.changed, (), label="ghost-free lock repeats")
    assert scenario.lock_path.read_bytes() == lock
    scenario.finish()


@pytest.mark.parametrize(
    ("one", "two", "forcing"),
    [
        # No release above the pick is admitted by any range: the shallowest-first chain.
        pytest.param("<1.5.0", "<1.4.0", "g-one", id="no-admitted-higher-release"),
        # v1.6.0 is admitted by g-one's union only: g-two excludes it, so g-two forces.
        pytest.param("<1.4.0 || >=1.6.0", "<1.5.0", "g-two", id="union-range"),
    ],
)
def test_the_forcing_chain_excludes_the_lowest_higher_release_a_range_admits(
    lifecycle_world, one, two, forcing
) -> None:
    """#6797 panel rule 2 (0.1.101): over tags v1.0.0, v1.3.0 and v1.6.0, both ranges
    pick v1.3.0. N is the lowest higher release some range admits; the forcing chain is
    the shallowest, then first, range excluding N, else the shallowest, then first."""
    _publish_tags(lifecycle_world, "v1.0.0", "v1.3.0", "v1.6.0")
    scenario, _ = _range_parents(lifecycle_world, one, two)

    step = scenario.run("install g-one g-two")

    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == "v1.3.0", step.output
    assert row.resolved_by.rsplit("/", 1)[-1] == forcing, (row.resolved_by, step.output)
    assert row.constraint == {"g-one": one, "g-two": two}[forcing]
    scenario.assert_deployed()
    scenario.finish()


def test_a_prerelease_counts_only_under_the_edge_that_opts_in(lifecycle_world) -> None:
    """#6797 panel rule 3 (0.1.101, section 7.3.1): g-one's union names v1.1.0-beta.1,
    so that pre-release is eligible for g-one only; g-two's plain ``^1.0.0`` never
    admits it, so the diamond takes v1.0.0, not the beta."""
    _publish_tags(lifecycle_world, "v1.0.0", "v1.1.0-beta.1")
    scenario, _ = _range_parents(lifecycle_world, ">=1.1.0-beta.1 <2.0.0 || ^1.0.0", "^1.0.0")

    step = scenario.run("install g-one g-two")

    (row,) = _tags_rows(scenario)
    assert row.resolved_ref == "v1.0.0", step.output
    scenario.assert_deployed()
    scenario.finish()


def test_compatible_version_ranges_still_resolve(lifecycle_world, tagged_repository) -> None:
    """Ranges the selected release satisfies together keep resolving (#5959 control)."""
    scenario, _ = _range_parents(lifecycle_world, "^1.0.0", "~1.0.0")

    step = scenario.run("install g-one g-two")

    assert_changes(
        step.changed, (*INSTALL_WRITES, *_skills("g-one", "g-two", "g-tags")), label="compatible"
    )
    rows = [
        row
        for row in scenario.lock().get_package_dependencies()
        if row.repo_url == "lifecycle/g-tags"
    ]
    assert [row.resolved_ref for row in rows] == ["v1.0.0"]
    # #6797: the recorded range is the one the recorded chain declared.
    assert (rows[0].constraint, rows[0].resolved_by.rsplit("/", 1)[-1]) == ("^1.0.0", "g-one")
    scenario.assert_deployed()
    # (#6797) Today's pick already satisfies both ranges: it stays, and a repeat
    # install rewrites no byte of the lockfile.
    lock = scenario.lock_path.read_bytes()
    again = scenario.run("install g-one g-two")
    assert_changes(again.changed, (), label="compatible repeat")
    assert scenario.lock_path.read_bytes() == lock
    scenario.pair()
    scenario.finish()


def test_an_old_lock_whose_pair_names_two_chains_keeps_its_parent_and_repairs_the_range(
    lifecycle_world, tagged_repository
) -> None:
    """#6797 rule (e) (QL record 7776150152) and 0.1.101 replay repair: an older APM could
    record resolved_by for g-two beside g-one's range. ``--frozen`` replays that lock
    unchanged; the next plain install keeps the still-attributable locked parent g-two
    and repairs only the range to g-two's ``~1.0.0``, keeping versions, commits and
    deployments, from local data alone."""
    scenario, _ = _range_parents(lifecycle_world, "^1.0.0", "~1.0.0")
    scenario.run("install g-one g-two")
    good = scenario.lock_path.read_bytes()
    lock = scenario.lock()
    (row,) = [row for row in lock.get_package_dependencies() if row.repo_url == "lifecycle/g-tags"]
    right = row.resolved_by
    row.resolved_by = right.replace("g-one", "g-two")
    lock.write(scenario.lock_path)
    scenario.source_moved()
    old = scenario.lock_path.read_bytes()
    assert old != good
    row.constraint = "~1.0.0"
    repaired = scenario.lock_path.with_name("repaired.lock.yaml")
    lock.write(repaired)
    expected = repaired.read_bytes()
    repaired.unlink()

    frozen = scenario.run("install --frozen")
    assert_changes(frozen.changed, (), label="frozen keeps an old attribution")
    assert scenario.lock_path.read_bytes() == old

    # Panel rule 4: the pair alone never re-resolves remotely. With the origin gone,
    # a tag listing would fail; the writable install replays the lock instead.
    origin = lifecycle_world.root / "repos" / "g-tags.git"
    hidden = origin.with_name("g-tags.git.offline")
    origin.rename(hidden)
    try:
        healed = scenario.run("install")
    finally:
        hidden.rename(origin)
    assert_changes(healed.changed, ("project:apm.lock.yaml",), label="range repaired only")
    assert scenario.lock_path.read_bytes() == expected
    scenario.assert_deployed()
    scenario.finish()


def _relock_local_content(scenario: Scenario, package: str) -> None:
    """Record *package*'s current bytes in the lock, as the install that wrote it would.

    Reproduces a lock an earlier, first-wins APM wrote while the conflicting
    ranges were already declared: every row matches the manifests on disk.
    """
    from apm_cli.install.phases.local_content import compute_local_package_hash

    lock = scenario.lock()
    name = Path(package).name
    (row,) = [
        row
        for row in lock.get_package_dependencies()
        if row.local_path and Path(row.local_path).name == name
    ]
    row.content_hash = compute_local_package_hash(Path(package), framed=row.content_hash_framed)
    lock.write(scenario.lock_path)
    scenario.source_moved()


def test_frozen_install_refuses_a_lock_that_misses_a_declared_range(
    lifecycle_world, tagged_repository
) -> None:
    """``install --frozen`` detects the same conflict against the lock's release (#5959)."""
    scenario, specs = _range_parents(lifecycle_world, "^1.0.0", "~1.0.0")
    scenario.run("install g-one g-two")
    _set_range(specs["g-two"], "~1.0.0", "^2.0.0")
    _relock_local_content(scenario, specs["g-two"])

    step = scenario.run("install --frozen", exit=1)

    assert_changes(step.changed, (), label="frozen conflicting ranges")
    assert "Cannot resolve lifecycle/g-tags: conflicting version ranges." in step.output
    assert "apm.lock.yaml selects v1.0.0, which does not satisfy ^2.0.0" in step.output
    assert "--frozen never rewrites it" in step.output

    # The printed hint: change the range back into agreement, then a plain install.
    _set_range(specs["g-two"], "^2.0.0", "^1.0.0")
    scenario.source_moved()
    scenario.run("install")
    scenario.assert_deployed()
    scenario.finish()


def _chained_tags(lifecycle_world) -> None:
    """g-a, g-b and g-c at v1.4.0 and v1.9.0; g-a@1.9 requires g-b ``<1.5`` and
    g-b@1.4 requires g-c ``<1.5`` (Copilot 4950472311's A/B/C chain)."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    needs = {("g-a", "v1.9.0"): "lifecycle/g-b#<1.5", ("g-b", "v1.4.0"): "lifecycle/g-c#<1.5"}
    for name in ("g-a", "g-b", "g-c"):
        plain = LocalPackageFactory(lifecycle_world.root / f"{name}-src")
        repository = factory.create(name, source_tree=skill_package(plain, name))
        for tag in ("v1.4.0", "v1.9.0"):
            deps = (needs[(name, tag)],) if (name, tag) in needs else ()
            tree = skill_package(
                LocalPackageFactory(lifecycle_world.root / f"{name}-{tag}"), name, dependencies=deps
            )
            (repository.worktree / "apm.yml").write_bytes((tree / "apm.yml").read_bytes())
            (repository.worktree / "skills" / name / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: {name} {tag}.\n---\n\nUse {name} {tag}.\n",
                encoding="ascii",
            )
            factory.tag(repository, tag, factory.commit(repository, message=f"{name} {tag}"))
        serve_repository(lifecycle_world, f"lifecycle/{name}", repository.origin)


def test_a_reused_release_keeps_its_tag_so_a_new_range_still_checks_it(lifecycle_world) -> None:
    """#6797 round 3 (Copilot 4950472311): g-a@1.9 re-selects g-b to v1.4.0, whose
    ``<1.5`` on g-c arrives only in the re-selection pass. g-c did not move, so that
    pass reuses this run's v1.9.0 copy; the reuse keeps its concrete tag, so the new
    range excludes it and g-c is selected again: v1.4.0."""
    _chained_tags(lifecycle_world)
    scenario = _scenario(
        lifecycle_world,
        {name: f"lifecycle/{name}#^1.0.0" for name in ("g-a", "g-b", "g-c")},
        kinds={name: ("skill",) for name in ("g-a", "g-b", "g-c")},
    )

    step = scenario.run("install g-a g-b g-c")

    picked = {
        row.repo_url: row.resolved_ref
        for row in scenario.lock().get_package_dependencies()
        if row.repo_url.startswith("lifecycle/g-")
    }
    assert picked == {
        "lifecycle/g-a": "v1.9.0",
        "lifecycle/g-b": "v1.4.0",
        "lifecycle/g-c": "v1.4.0",
    }, step.output
    scenario.assert_deployed()
    again = scenario.run("install")
    assert_changes(again.changed, (), label="the chained re-selection repeats")
    scenario.finish()


@pytest.mark.parametrize("pinned", ["v1.4.2", "g-tags--v1.4.2"], ids=["bare-v", "scoped"])
def test_a_commit_pinned_pick_materializes_its_own_tag_among_equal_versions(
    lifecycle_world, pinned: str
) -> None:
    """#6797 round 4 (Copilot 4951397879, integrity): ``v1.4.2`` and
    ``g-tags--v1.4.2`` name one version at two commits. g-one pins one commit, g-two
    needs ``<1.5`` and the root ``^1.2.0``: the pick is the pinned tag, and the
    install fetches exactly that tag's commit, never the other equal-version tag.
    The lock's resolved_commit, the pin and the deployed skill all name it."""
    commits = _publish_tags(lifecycle_world, "v1.4.2", "g-tags--v1.4.2", "v1.9.0")
    factory = LocalPackageFactory(lifecycle_world.root / "graph")
    refs = {"g-one": commits[pinned], "g-two": "<1.5"}
    specs = {
        name: str(skill_package(factory, name, dependencies=(f"lifecycle/g-tags#{ref}",)))
        for name, ref in refs.items()
    }
    scenario = _scenario(
        lifecycle_world,
        {**specs, "g-tags": "lifecycle/g-tags#^1.2.0"},
        kinds={name: ("skill",) for name in ("g-one", "g-two", "g-tags")},
        requires={"g-one": ("g-tags",), "g-two": ("g-tags",)},
    )

    step = scenario.run("install g-one g-two g-tags")

    (row,) = _tags_rows(scenario)
    assert (row.resolved_ref, row.resolved_commit) == (pinned, commits[pinned]), step.output
    deployed = lifecycle_world.project / ".agents" / "skills" / "g-tags" / "SKILL.md"
    assert f"Use g-tags {pinned}." in deployed.read_text(encoding="ascii"), step.output
    scenario.assert_deployed()
    again = scenario.run("install")
    assert_changes(again.changed, (), label="the pinned pick repeats")
    scenario.finish()


@pytest.mark.parametrize("variant", ["deny-range-tags", "allow"], ids=["denied", "allowed"])
def test_a_policy_denied_diamond_lists_no_tags_before_the_refusal(
    lifecycle_world, minor_tags, variant: str
) -> None:
    """#6797 round 4 (Copilot, policy): g-one needs ``lifecycle/g-tags#^1.2.0`` and g-two
    ``#<1.5``, so the diamond pick lists g-tags' tags. Under an org policy that denies
    g-tags, the install refuses it by identity before any contact: no request reaches
    the g-tags repository and no lock is written. Control: an allowing policy lists
    the tags and installs v1.4.2."""
    factory = LocalPackageFactory(lifecycle_world.root / "graph")
    specs = {
        name: str(skill_package(factory, name, dependencies=(f"lifecycle/g-tags#{ref}",)))
        for name, ref in (("g-one", "^1.2.0"), ("g-two", "<1.5"))
    }
    if variant == "allow":
        use_policy(lifecycle_world, variant)
        lifecycle_world.services.reset()
        result = driver.run(lifecycle_world, ("install", specs["g-one"], specs["g-two"]))
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        assert [e for e in lifecycle_world.services.egress_log() if "g-tags" in e["path"]]
        lock = LockFile.read(lifecycle_world.project / "apm.lock.yaml")
        (row,) = [r for r in lock.get_package_dependencies() if r.repo_url == "lifecycle/g-tags"]
        assert row.resolved_commit == minor_tags["v1.4.2"], output
        return
    use_policy(lifecycle_world, variant)
    lifecycle_world.services.reset()

    result = driver.run(lifecycle_world, ("install", specs["g-one"], specs["g-two"]))

    output = result.stdout + result.stderr
    contacted = [e for e in lifecycle_world.services.egress_log() if "g-tags" in e["path"]]
    assert contacted == [], f"a denied repository was contacted: {contacted}"
    assert result.returncode == 1, output
    assert "lifecycle/g-tags" in output and "denied" in output, output
    assert not (lifecycle_world.project / "apm.lock.yaml").exists(), output
    assert not (lifecycle_world.project / ".agents" / "skills" / "g-tags").exists(), output


def test_a_literal_selected_row_keeps_the_git_literal_lock_shape(lifecycle_world) -> None:
    """#6809 (0.1.101 literal requirements, QL): the root pins ``g-tags#v1.5.0`` and g-two
    needs ``~1.5.0`` (v1.5.3 exists). The literal selects v1.5.0, which the range admits;
    the lock row keeps the Section 5.6 git-literal shape (the ref, no constraint, no
    resolved_by), and ``install --frozen`` checks the range against it and passes. A
    later range that excludes v1.5.0 fails closed under clause 2, frozen or not."""
    commits = _publish_tags(lifecycle_world, "v1.5.0", "v1.5.3")
    factory = LocalPackageFactory(lifecycle_world.root / "graph")
    two = str(skill_package(factory, "g-two", dependencies=("lifecycle/g-tags#~1.5.0",)))
    scenario = _scenario(
        lifecycle_world,
        {"g-two": two, "g-tags": "lifecycle/g-tags#v1.5.0"},
        kinds={"g-two": ("skill",), "g-tags": ("skill",)},
        requires={"g-two": ("g-tags",)},
    )

    step = scenario.run("install g-tags g-two")

    (row,) = _tags_rows(scenario)
    assert (row.resolved_ref, row.resolved_commit) == ("v1.5.0", commits["v1.5.0"]), step.output
    assert (row.constraint, row.resolved_by) == (None, None), step.output
    frozen = scenario.run("install --frozen")
    assert_changes(frozen.changed, (), label="frozen replays the literal row")
    # A later range that excludes the literal's release fails closed (clause 2): the
    # literal-selected release is never re-selected.
    _set_range(two, "~1.5.0", ">=1.5.1")
    _relock_local_content(scenario, two)
    frozen_refused = scenario.run("install --frozen", exit=1)
    assert_changes(frozen_refused.changed, (), label="frozen: a range excludes the literal")
    assert "conflicting version ranges." in frozen_refused.output, frozen_refused.output
    assert "which does not satisfy >=1.5.1" in frozen_refused.output, frozen_refused.output
    scenario.source_moved()
    refused = scenario.run("install g-tags g-two", exit=1)
    assert_changes(refused.changed, (), label="a later range excludes the literal")
    assert "Cannot resolve lifecycle/g-tags: conflicting version ranges." in refused.output
    assert "which does not satisfy >=1.5.1" in refused.output, refused.output
    scenario.finish()


def _ab_graph(lifecycle_world) -> None:
    """Copilot's A/B graph: g-a and g-b at v1.0.0 and v2.0.0; g-a@2 requires g-a ``<2.0.0``
    and g-c, g-a@1 requires g-b ``<2.0.0``, g-b@2 requires g-a ``>=2.0.0``."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    needs = {
        ("g-a", "v2.0.0"): ("lifecycle/g-a#<2.0.0", "lifecycle/g-c#>=1.0.0"),
        ("g-a", "v1.0.0"): ("lifecycle/g-b#<2.0.0",),
        ("g-b", "v2.0.0"): ("lifecycle/g-a#>=2.0.0",),
    }
    for name, tags in (("g-a", ("v1.0.0", "v2.0.0")), ("g-b", ("v1.0.0", "v2.0.0"))):
        repository = factory.create(
            name, source_tree=skill_package(LocalPackageFactory(lifecycle_world.root / name), name)
        )
        for tag in tags:
            tree = skill_package(
                LocalPackageFactory(lifecycle_world.root / f"{name}-{tag}"),
                name,
                dependencies=needs.get((name, tag), ()),
            )
            (repository.worktree / "apm.yml").write_bytes((tree / "apm.yml").read_bytes())
            (repository.worktree / "skills" / name / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: {name} {tag}.\n---\n\nUse {name} {tag}.\n",
                encoding="ascii",
            )
            factory.tag(repository, tag, factory.commit(repository, message=f"{name} {tag}"))
        serve_repository(lifecycle_world, f"lifecycle/{name}", repository.origin)
    plain = LocalPackageFactory(lifecycle_world.root / "g-c")
    c = factory.create("g-c", source_tree=skill_package(plain, "g-c"))
    factory.tag(c, "v1.0.0", factory.commit(c, message="g-c v1"))
    serve_repository(lifecycle_world, "lifecycle/g-c", c.origin)


def test_the_ab_graph_installs_a_consistent_pair_and_no_abandoned_rows(lifecycle_world) -> None:
    """#6797 (QL (C), Copilot range_selection:86): restart-from-roots re-selection on the
    A/B graph installs g-a v1.0.0 and g-b v1.0.0, exit 0, a selection every final edge
    accepts. g-c, expanded only under the abandoned g-a@2, has no lock row and is not
    deployed: the lock holds exactly g-a and g-b."""
    _ab_graph(lifecycle_world)
    scenario = _scenario(
        lifecycle_world,
        {"g-a": "lifecycle/g-a#>=1.0.0", "g-b": "lifecycle/g-b#>=1.0.0"},
        kinds={"g-a": ("skill",), "g-b": ("skill",)},
    )

    step = scenario.run("install g-a g-b")

    rows = {row.repo_url: row.resolved_ref for row in scenario.lock().get_package_dependencies()}
    assert rows == {"lifecycle/g-a": "v1.0.0", "lifecycle/g-b": "v1.0.0"}, step.output
    assert not (lifecycle_world.project / ".agents" / "skills" / "g-c").exists(), step.output
    scenario.assert_deployed()
    again = scenario.run("install")
    assert_changes(again.changed, (), label="the A/B pick repeats")
    from tests.lifecycle.commit_oracle import CHECKED

    before = CHECKED[0]
    scenario.finish()
    assert CHECKED[0] >= before + 2, "Scenario.finish() must run the commit oracle (#6797)"


def test_a_restart_stages_each_unchanged_remote_once(lifecycle_world, tmp_path: Path) -> None:
    """#6901 Copilot local_content:626 (red at e69ae0ed): a restart pass re-staged every
    remote it reached, even one whose selector and pick were unchanged. On the A/B graph
    plus an unchanged root g-c, two restarts re-staged g-c's unchanged (reference,
    range_pick) each time: 8 stagings at e69ae0ed's src, 6 with the reuse, counted in the
    real CLI (measured on POSIX, non-root, F1b capture of 86422b2d)."""
    from tests.fixtures.perf.counters import counted_env, read_spawn_log

    _ab_graph(lifecycle_world)
    scenario = _scenario(
        lifecycle_world,
        {
            "g-a": "lifecycle/g-a#>=1.0.0",
            "g-b": "lifecycle/g-b#>=1.0.0",
            "g-c": "lifecycle/g-c#>=1.0.0",
        },
        kinds={"g-a": ("skill",), "g-b": ("skill",), "g-c": ("skill",)},
    )
    log = tmp_path / "staging.jsonl"
    plain = dict(lifecycle_world.env)
    lifecycle_world.env.update(counted_env(plain, log, fs=False, calls=True))
    lifecycle_world.env["APM_PERF_COUNT_STAGING"] = "1"
    try:
        step = scenario.run("install g-a g-b g-c")
    finally:
        lifecycle_world.env.clear()
        lifecycle_world.env.update(plain)

    counters = read_spawn_log(log)
    if not counters["modules"]:
        pytest.skip("the call counters load only in a Python entry point, not the binary")
    staged = counters["calls"].get("_activate_validated_candidate", 0)
    assert step.result.returncode == 0, step.output
    rows = {row.repo_url: row.resolved_ref for row in scenario.lock().get_package_dependencies()}
    assert rows["lifecycle/g-a"] == rows["lifecycle/g-b"] == "v1.0.0", step.output
    assert staged == 6, (staged, step.output)


def _section_74(lifecycle_world) -> dict[str, str]:
    """OpenAPM 0.1.101 Section 7.4: g-bar@2 -> g-foo ``^1.5.0``, g-qux@1 -> g-foo
    ``~1.7.0``; g-foo is tagged v1.7.4 and v1.8.0."""
    factory = LocalGitRepositoryFactory(lifecycle_world.root / "repos", env=lifecycle_world.env)
    for name, tag, deps in (
        ("g-bar", "v2.0.0", ("lifecycle/g-foo#^1.5.0",)),
        ("g-qux", "v1.0.0", ("lifecycle/g-foo#~1.7.0",)),
    ):
        tree = skill_package(
            LocalPackageFactory(lifecycle_world.root / name), name, dependencies=deps
        )
        repository = factory.create(name, source_tree=tree)
        factory.tag(repository, tag, factory.commit(repository, message=f"{name} {tag}"))
        serve_repository(lifecycle_world, f"lifecycle/{name}", repository.origin)
    foo = factory.create(
        "g-foo",
        source_tree=skill_package(LocalPackageFactory(lifecycle_world.root / "foo"), "g-foo"),
    )
    commits = {}
    for tag in ("v1.7.4", "v1.8.0"):
        (foo.worktree / "skills" / "g-foo" / "SKILL.md").write_text(
            f"---\nname: g-foo\ndescription: g-foo {tag}.\n---\n\nUse g-foo {tag}.\n",
            encoding="ascii",
        )
        commit = factory.commit(foo, message=f"g-foo {tag}")
        factory.tag(foo, tag, commit)
        commits[tag] = commit.sha
    serve_repository(lifecycle_world, "lifecycle/g-foo", foo.origin)
    return commits


def test_the_section_7_4_fragment_records_the_qux_chain_at_v1_7_4(lifecycle_world) -> None:
    """#6809 0.1.101 Section 7.4: root -> g-bar ``^2.0.0`` -> g-foo ``^1.5.0`` and root ->
    g-qux ``^1.0.0`` -> g-foo ``~1.7.0``. The pick is v1.7.4, the highest release both
    ranges admit (v1.8.0 is excluded by ``~1.7.0``); the row records ``~1.7.0``, the
    forcing chain's range, resolved_by g-qux and depth 2."""
    commits = _section_74(lifecycle_world)
    use_policy(lifecycle_world, "allow")

    step = driver.run(
        lifecycle_world, ("install", "lifecycle/g-bar#^2.0.0", "lifecycle/g-qux#^1.0.0")
    )

    output = step.stdout + step.stderr
    assert step.returncode == 0, output
    lock_path = lifecycle_world.project / "apm.lock.yaml"
    rows = {r.repo_url: r for r in LockFile.read(lock_path).get_package_dependencies()}
    assert set(rows) == {"lifecycle/g-bar", "lifecycle/g-qux", "lifecycle/g-foo"}, output
    row = rows["lifecycle/g-foo"]
    assert (row.resolved_ref, row.resolved_commit) == ("v1.7.4", commits["v1.7.4"]), output
    assert (row.constraint, row.depth) == ("~1.7.0", 2), output
    assert row.resolved_by and row.resolved_by.endswith("g-qux"), output
    deployed = lifecycle_world.project / ".agents" / "skills" / "g-foo" / "SKILL.md"
    assert "Use g-foo v1.7.4." in deployed.read_text(encoding="ascii"), output
    before = lock_path.read_bytes()
    frozen = driver.run(lifecycle_world, ("install", "--frozen"))
    assert frozen.returncode == 0, frozen.stdout + frozen.stderr
    assert lock_path.read_bytes() == before, "frozen replay rewrote the lock"
