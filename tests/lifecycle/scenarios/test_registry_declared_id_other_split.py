"""A declared three-part registry id never runs another package's lock row (#7758).

PROMISE: P-LAW-outcome.status_matches_state -- exit status and diagnostics
truthfully describe the durable outcome; P-INV-I3 -- ``install --frozen`` and
``audit --ci`` agree, with the same remediation (source:
tests/fixtures/lifecycle_bug_ledger/property_catalog/outcome.status_matches_state.json).
CELL: OP=audit+frozen SRC=registry PRIM=skill SCOPE=project LOCK=other-split
(apm.yml declares ``id: acme/team/skills``; its lock row records ``acme/team`` with
``virtual_path: skills``, the state a hand fix of a rewritten entry leaves).
CELL: OP=audit+frozen SRC=registry PRIM=skill SCOPE=project GATE=deny-after-deploy
FORM=plain|split DENY=exact|tree|namespace -- each spelling is denied by its own
identity (req-pl-018 (a), src/apm_cli/policy/matcher.py _policy_identities).
"""

from __future__ import annotations

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.world import World, registry, use_policy, use_registry

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-LAW-outcome.status_matches_state", "P-INV-I3"),
]

_TEAM = "acme/team"
_SKILLS = "acme/team/skills"
_DEPLOYED = ".agents/skills/skills/SKILL.md"


def _skill(body: str) -> str:
    return f"---\nname: skills\ndescription: Team skills.\n---\n{body}\n"


def _publish(world: World, tmp_path) -> None:
    team = tmp_path / "team"
    (team / "skills").mkdir(parents=True)
    (team / "apm.yml").write_text("name: team\nversion: 1.0.0\n", encoding="ascii")
    (team / "skills" / "SKILL.md").write_text(_skill("From acme/team."), encoding="ascii")
    skills = tmp_path / "skills"
    (skills / ".apm" / "skills" / "skills").mkdir(parents=True)
    (skills / "apm.yml").write_text("name: skills\nversion: 1.0.0\n", encoding="ascii")
    (skills / ".apm" / "skills" / "skills" / "SKILL.md").write_text(
        _skill("From acme/team/skills."), encoding="ascii"
    )
    world.services.package_registry.publish(_TEAM, "1.0.0", registry.zip_tree(team))
    world.services.package_registry.publish(_SKILLS, "1.0.0", registry.zip_tree(skills))


def _declare(world: World, entry: dict) -> None:
    manifest = world.project / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data.setdefault("dependencies", {})["apm"] = [entry]
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _run(world: World, *argv: str):
    return driver.run(world, argv)


def _deployed(world: World) -> str:
    return (world.project / _DEPLOYED).read_text(encoding="utf-8")


_SPLIT = KnownFailure(
    "#7758",
    "audit --ci and install --frozen accept a lock row recorded for another package",
    r"accepted the lock row of acme/team",
)


def test_a_declared_three_part_id_deploys_its_own_package(lifecycle_world: World, tmp_path) -> None:
    """Control: an honest ``id: acme/team/skills`` install deploys that package's bytes."""
    world = lifecycle_world
    use_registry(world)
    use_policy(world, "deny-pkg")
    _publish(world, tmp_path)
    _declare(world, {"id": _SKILLS, "version": "1.0.0"})
    first = _run(world, "install")
    assert first.returncode == 0, first.stdout + first.stderr
    assert "From acme/team/skills." in _deployed(world)
    audit = _run(world, "audit", "--ci")
    assert audit.returncode == 0, audit.stdout + audit.stderr


@_SPLIT.mark()
def test_a_lock_row_of_another_split_is_refused_by_audit_and_frozen(
    lifecycle_world: World, tmp_path
) -> None:
    """apm.yml declares acme/team/skills, but its lock row runs acme/team's bytes."""
    world = lifecycle_world
    use_registry(world)
    use_policy(world, "deny-pkg")
    _publish(world, tmp_path)
    _declare(world, {"id": _TEAM, "path": "skills", "version": "1.0.0"})
    first = _run(world, "install")
    assert first.returncode == 0, first.stdout + first.stderr
    assert "From acme/team." in _deployed(world)
    lock = (world.project / "apm.lock.yaml").read_bytes()
    _declare(world, {"id": _SKILLS, "version": "1.0.0"})

    audit = _run(world, "audit", "--ci")
    frozen = _run(world, "install", "--frozen")

    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    accepted = [
        f"{name} rc 0"
        for name, result in (("audit --ci", audit), ("install --frozen", frozen))
        if result.returncode == 0
    ]
    assert not accepted, (
        f"{', '.join(accepted)}: accepted the lock row of acme/team for declared "
        f"{_SKILLS}; deployed: {_deployed(world)!r}"
    )
    for result in (audit, frozen):
        assert _SKILLS in result.stdout + result.stderr, result.stdout + result.stderr


_FORMS = {
    "plain": {"id": _SKILLS, "version": "1.0.0"},
    "split": {"id": _TEAM, "path": "skills", "version": "1.0.0"},
}
# req-pl-018 (a): a deny also matches the repository coordinate of a package at a
# virtual path. ``path: skills`` selects inside acme/team, so an exact ``acme/team``
# deny reaches it; ``acme/team/skills`` is another package (owner acme/team), which
# only the namespace form ``acme/team/**`` reaches.
_DENIED = {
    ("deny-team-exact", "plain"): None,
    ("deny-team-exact", "split"): "acme/team",
    ("deny-team-tree", "plain"): "acme/team/**",
    ("deny-team-tree", "split"): "acme/team/**",
    ("deny-team-namespace", "plain"): "acme/team/**",
    ("deny-team-namespace", "split"): "acme/team",
}


@pytest.mark.parametrize(("variant", "form"), sorted(_DENIED))
def test_a_deny_reaches_each_spelling_by_its_identity(
    lifecycle_world: World, tmp_path, variant: str, form: str
) -> None:
    """audit --ci and install --frozen give one verdict per spelling and deny (I3, I4)."""
    world = lifecycle_world
    use_registry(world)
    use_policy(world, "allow")
    _publish(world, tmp_path)
    _declare(world, _FORMS[form])
    first = _run(world, "install")
    assert first.returncode == 0, first.stdout + first.stderr
    lock = (world.project / "apm.lock.yaml").read_bytes()
    deployed = _deployed(world)
    use_policy(world, variant)

    audit = _run(world, "audit", "--ci")
    frozen = _run(world, "install", "--frozen")

    assert (world.project / "apm.lock.yaml").read_bytes() == lock
    assert _deployed(world) == deployed
    pattern = _DENIED[variant, form]
    for result in (audit, frozen):
        text = " ".join((result.stdout + result.stderr).split())
        if pattern is None:
            assert result.returncode == 0, text
            assert "denied by pattern" not in text, text
        else:
            assert result.returncode == 1, text
            assert f"denied by pattern: {pattern} " in f"{text} ", text
