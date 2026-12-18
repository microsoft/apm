"""Two local dependencies with one directory name never share a slot (#6544).

PROMISE: P-LAW-reference.distinct_declarations_distinct_slots -- two distinct
declared dependencies never share an install slot, a lock entry or a deployed
path: each is installed and recorded under its own identity, or the command
fails naming both (source: tests/fixtures/lifecycle_bug_ledger/property_catalog/).
PROMISE: P-LAW-outcome.status_matches_state -- the exit status describes the
durable outcome: a declared dependency is never dropped behind exit 0.
CELL: OP={install, install --frozen, uninstall} SRC=local-path PRIM=skill
SCOPE=project LOCK={absent, written-by-an-older-apm, present}; two root local
dependencies whose directories share a basename (../a/review, ../b/review).
OWNER: MaterializationSlots (src/apm_cli/models/dependency/materialization.py),
the #3696 slot claim that names every apm_modules directory before a fetch.
"""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import routes, use_policy
from tests.lifecycle.world.contract import World
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-reference.distinct_declarations_distinct_slots",
        "P-LAW-outcome.status_matches_state",
        "P-INV-I1",
        "P-INV-I2",
        "P-INV-I7",
    ),
]

_A = "../a/review"
_B = "../b/review"


def _skill(name: str) -> bytes:
    return f"---\nname: {name}\ndescription: {name} skill.\n---\n{name}\n".encode("ascii")


def _package(world: World, rel: str, name: str, skill: str) -> None:
    root = (world.project / rel).resolve()
    (root / ".apm" / "skills" / skill).mkdir(parents=True)
    (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", encoding="ascii")
    (root / ".apm" / "skills" / skill / "SKILL.md").write_bytes(_skill(skill))


def _declare(world: World, *deps: object) -> None:
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest.setdefault("dependencies", {})["apm"] = list(deps)
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")


def _world(world: World, *, b_skill: str = "beta") -> None:
    _package(world, _A, "pkg-a", "alpha")
    _package(world, _B, "pkg-b", b_skill)
    use_policy(world, "allow")


def _lock(world: World) -> dict:
    return yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))


def _rows(world: World) -> dict[str, dict]:
    return {row["local_path"]: row for row in _lock(world)["dependencies"]}


def _modules(world: World) -> dict[str, str]:
    """Every file under apm_modules with its sha256, keyed by its POSIX path."""
    root = world.project / "apm_modules"
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _snapshot(world: World) -> LifecycleStateSnapshot:
    return LifecycleStateSnapshot.capture(world.project, targets=("claude",))


def _deployed(world: World, skill: str) -> Path:
    return world.project / ".claude" / "skills" / skill / "SKILL.md"


def test_two_local_dependencies_sharing_a_basename_fail_naming_both(
    lifecycle_world: World,
) -> None:
    """A second local source on a claimed slot is refused before anything is written."""
    world = lifecycle_world
    _world(world)
    _declare(world, _A, _B)
    _assert_refused(world, _A, _B)


@pytest.mark.parametrize("upper", [_A, _B], ids=["first-upper", "second-upper"])
def test_a_case_only_basename_collision_is_refused_identically(
    lifecycle_world: World, upper: str
) -> None:
    """../a/Review and ../b/review share a slot on a case-insensitive disk: refused on every OS."""
    world = lifecycle_world
    _world(world)
    lowered = (world.project / upper).resolve()
    lowered.rename(lowered.with_name("Review"))
    spelled = upper[: -len("review")] + "Review"
    deps = [spelled if dep == upper else dep for dep in (_A, _B)]
    _declare(world, *deps)
    _assert_refused(world, *deps)


def _assert_refused(world: World, first: str, second: str) -> None:
    manifest = (world.project / "apm.yml").read_bytes()
    before = _snapshot(world)
    # --frozen without a lock refuses earlier; the lock cell below covers it.
    for argv in (("install",), ("install", "--no-frozen")):
        result = driver.run(world, argv)
        out = result.stdout + result.stderr
        # Main installed one package and dropped the other behind exit 0.
        assert result.returncode == 1, (argv, out)
        assert first in out and second in out, (argv, out)
        assert "apm_modules/_local/review" in out.lower(), (argv, out)
        assert "set 'alias:' on one" in out, (argv, out)
        # I7: refused before any write, so nothing was dropped silently.
        assert not (world.project / "apm.lock.yaml").exists(), argv
        assert _modules(world) == {}, argv
        assert (world.project / "apm.yml").read_bytes() == manifest, argv
        assert _snapshot(world) == before, argv


def test_a_lock_an_older_apm_wrote_for_the_shared_slot_is_refused_too(
    lifecycle_world: World,
) -> None:
    """Rows an older APM recorded on one slot replay to the same refusal, never a silent drop."""
    world = lifecycle_world
    _world(world)
    _declare(world, _A, {"path": _B, "alias": "review-b"})
    assert driver.run(world, ("install",)).returncode == 0
    # The older build's shape: both rows on _local/review, each with its own content hash.
    lock = _lock(world)
    for row in lock["dependencies"]:
        row.pop("alias", None)
    (world.project / "apm.lock.yaml").write_text(
        yaml.safe_dump(lock, sort_keys=False), encoding="utf-8"
    )
    _declare(world, _A, _B)
    before = _snapshot(world)

    for argv in (("install", "--frozen"), ("install", "--no-frozen")):
        result = driver.run(world, argv)
        out = result.stdout + result.stderr
        assert result.returncode == 1, (argv, out)
        assert _A in out and _B in out, (argv, out)
        assert "set 'alias:' on one" in out, (argv, out)
        assert _snapshot(world) == before, argv


def test_an_alias_gives_the_second_package_its_own_slot_through_its_lifecycle(
    lifecycle_world: World,
) -> None:
    """The printed remedy: alias one package; both install, replay and uninstall apart."""
    world = lifecycle_world
    _world(world)
    _declare(world, _A, {"path": _B, "alias": "review-b"})

    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    # (a) both packages' primitives deploy.
    assert _deployed(world, "alpha").read_bytes() == _skill("alpha")
    assert _deployed(world, "beta").read_bytes() == _skill("beta")
    # (b) two lock rows, each resolving to its own source and slot.
    rows = _rows(world)
    assert set(rows) == {_A, _B}
    assert ".claude/skills/alpha/SKILL.md" in rows[_A]["deployed_files"]
    assert ".claude/skills/beta/SKILL.md" in rows[_B]["deployed_files"]
    assert rows[_B]["alias"] == "review-b"
    modules = _modules(world)
    assert "_local/review/.apm/skills/alpha/SKILL.md" in modules
    assert "review-b/.apm/skills/beta/SKILL.md" in modules
    installed = _snapshot(world)
    installed_modules = modules

    # (c) a converged repeat is a no-op (I2), and a clean checkout replays it.
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == installed
    assert _modules(world) == installed_modules
    shutil.rmtree(world.project / ".claude")
    shutil.rmtree(world.project / "apm_modules")
    frozen = driver.run(world, ("install", "--frozen"))
    assert frozen.returncode == 0, (frozen.stdout, frozen.stderr)
    assert _snapshot(world) == installed
    assert _modules(world) == installed_modules

    # (d) uninstalling one leaves the other's files intact.
    gone = driver.run(world, ("uninstall", _B))
    assert gone.returncode == 0, (gone.stdout, gone.stderr)
    assert not _deployed(world, "beta").exists()
    assert _deployed(world, "alpha").read_bytes() == _skill("alpha")
    assert set(_rows(world)) == {_A}
    assert "_local/review/.apm/skills/alpha/SKILL.md" in _modules(world)
    assert not (world.project / "apm_modules" / "review-b").exists()


def test_a_shared_skill_name_under_an_alias_goes_to_the_first_declared(
    lifecycle_world: World,
) -> None:
    """Same deployed name from both packages: the first declared writes it (#6300)."""
    world = lifecycle_world
    _world(world, b_skill="alpha")
    _declare(world, _A, _B)
    refused = driver.run(world, ("install",))
    assert refused.returncode == 1, refused.stdout + refused.stderr

    _declare(world, _A, {"path": _B, "alias": "review-b"})
    result = driver.run(world, ("install",))
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "see #6300" not in out, out  # the interim last-installed warning is gone
    skill = ".claude/skills/alpha/SKILL.md"
    rows = _rows(world)
    assert skill in rows[_A].get("deployed_files", []), rows
    assert skill not in rows[_B].get("deployed_files", []), rows
    assert _deployed(world, "alpha").exists()


def test_one_local_dependency_per_basename_keeps_its_slot_and_lock(
    lifecycle_world: World,
) -> None:
    """Negative control: distinct basenames keep _local/<basename> and their lock rows."""
    world = lifecycle_world
    _world(world)
    _package(world, "../c/other", "pkg-c", "gamma")
    _declare(world, _A, "../c/other")

    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    rows = _rows(world)
    assert {path: row["repo_url"] for path, row in rows.items()} == {
        _A: "_local/review",
        "../c/other": "_local/other",
    }
    assert all("alias" not in row for row in rows.values())
    assert set(_modules(world)) == {
        "_local/review/apm.yml",
        "_local/review/.apm/skills/alpha/SKILL.md",
        "_local/other/apm.yml",
        "_local/other/.apm/skills/gamma/SKILL.md",
    }
    installed = _snapshot(world)
    lock_bytes = (world.project / "apm.lock.yaml").read_bytes()
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert (world.project / "apm.lock.yaml").read_bytes() == lock_bytes
    assert _snapshot(world) == installed


def test_the_refusal_runs_no_pre_install_script_and_reaches_no_network(
    lifecycle_world: World,
) -> None:
    """A trusted pre-install script never runs for a manifest install refuses."""
    world = lifecycle_world
    _world(world)
    marker = world.project.parent / "pre-install.log"
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["lifecycle"] = {
        "pre-install": [{"type": "command", "bash": f"echo ran >> '{marker}'"}]
    }
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    trusted = driver.run(world, ("lifecycle", "trust"))
    assert trusted.returncode == 0, (trusted.stdout, trusted.stderr)
    _declare(world, _A, _B)
    world.services.reset()

    _assert_refused(world, _A, _B)
    assert not marker.exists()
    assert world.services.egress_log() == []


def test_the_refusal_comes_before_a_scripts_policy_fetch(lifecycle_world: World) -> None:
    """A scripts: block makes the entry gate discover policy; an uncached remote
    APM_POLICY_SOURCE would be fetched. The collision refuses first, with no egress."""
    world = lifecycle_world
    _world(world)
    manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
    manifest["scripts"] = {"start": "echo start"}
    (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")
    world.env["APM_POLICY_SOURCE"] = f"https://{routes.MIRROR_HOSTS[0]}/policies/org.yml"
    _declare(world, _A, _B)
    world.services.reset()
    world.services.script(
        routes.MIRROR_HOSTS[0], "/policies/org.yml", 200, {"Content-Type": "text/yaml"}, b"{}\n"
    )

    _assert_refused(world, _A, _B)
    assert world.services.egress_log() == []


def _parent(world: World, rel: str, *deps: str) -> None:
    root = (world.project / rel).resolve()
    root.mkdir(parents=True)
    (root / "apm.yml").write_text(
        yaml.safe_dump({"name": "pkg-p", "version": "1.0.0", "dependencies": {"apm": list(deps)}}),
        encoding="ascii",
    )


def test_a_transitive_local_source_named_like_a_root_one_gets_its_own_slot(
    lifecycle_world: World,
) -> None:
    """Guard: ../b/review declared by a local package lands in its #2155 hashed slot.

    It never shares the root ../a/review's _local/review, so both deploy.
    """
    world = lifecycle_world
    _world(world)
    _parent(world, "../p", "../b/review")
    _declare(world, _A, "../p")

    first = driver.run(world, ("install",))
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert _deployed(world, "alpha").read_bytes() == _skill("alpha")
    assert _deployed(world, "beta").read_bytes() == _skill("beta")
    slots = {path.split("/.apm/")[0] for path in _modules(world) if "/.apm/skills/" in path}
    assert "_local/review" in slots and len(slots) == 2, slots
    installed = _snapshot(world)
    again = driver.run(world, ("install",))
    assert again.returncode == 0, (again.stdout, again.stderr)
    assert _snapshot(world) == installed


@pytest.mark.parametrize(
    ("prod", "dev"),
    [
        ([{"path": _A, "alias": "review-a"}, _B], [_A]),
        ([{"path": _A, "alias": "review-a"}, _A, _B], []),
    ],
    ids=["dev-duplicate", "repeated-prod"],
)
def test_a_duplicate_declaration_the_resolver_discards_claims_no_slot(
    lifecycle_world: World, prod: list, dev: list
) -> None:
    """Only the first declaration of a package claims a slot, as the resolver selects it."""
    world = lifecycle_world
    _world(world)
    _declare(world, *prod)
    if dev:
        manifest = yaml.safe_load((world.project / "apm.yml").read_text(encoding="utf-8"))
        manifest["devDependencies"] = {"apm": dev}
        (world.project / "apm.yml").write_text(yaml.safe_dump(manifest), encoding="ascii")

    result = driver.run(world, ("install",))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert _deployed(world, "alpha").read_bytes() == _skill("alpha")
    assert _deployed(world, "beta").read_bytes() == _skill("beta")
    modules = _modules(world)
    assert "review-a/.apm/skills/alpha/SKILL.md" in modules
    assert "_local/review/.apm/skills/beta/SKILL.md" in modules


def test_a_positional_package_is_not_fetched_or_added_for_a_refused_manifest(
    lifecycle_world: World,
) -> None:
    """The project manifest's slot refusal precedes positional validation and its fetch."""
    world = lifecycle_world
    _world(world)
    extra = world.project.parent / "extra"
    (extra / ".apm" / "skills" / "extra").mkdir(parents=True)
    (extra / "apm.yml").write_text("name: extra\nversion: 1.0.0\n", encoding="ascii")
    (extra / ".apm" / "skills" / "extra" / "SKILL.md").write_bytes(_skill("extra"))
    world.services.publish("acme/extra", extra)
    _declare(world, _A, _B)
    manifest = (world.project / "apm.yml").read_bytes()
    before = _snapshot(world)

    result = driver.run(world, ("install", "acme/extra", "--no-frozen"))
    out = result.stdout + result.stderr
    assert result.returncode == 1, out
    assert _A in out and _B in out, out
    assert "set 'alias:' on one" in out, out
    assert world.services.egress_log() == []
    assert (world.project / "apm.yml").read_bytes() == manifest
    assert not (world.project / "apm.lock.yaml").exists()
    assert _modules(world) == {}
    assert _snapshot(world) == before
