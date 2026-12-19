"""The same-name skill selector: the shallowest declaration wins; ties stay last-writer (#5832)."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from apm_cli.install.skill_winners import SkillClaim, select_skill_winners

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-skill-layout")]


def _claim(key: str, depth: int, *names: str) -> SkillClaim:
    return SkillClaim(dep_key=key, depth=depth, node_id=key, names=frozenset(names))


def test_a_declared_package_wins_over_a_transitive_one_whatever_the_order() -> None:
    winners = select_skill_winners(
        [_claim("acme/extras", 2, "review"), _claim("acme/tools", 1, "review", "lint")]
    )

    assert winners.winner_of("review") == "acme/tools"
    assert winners.loses("acme/extras", "review")
    assert not winners.loses("acme/tools", "review")
    assert dict(winners.shadowed) == {"review": ("acme/extras",)}
    assert winners.winner_of("lint") is None


@pytest.mark.parametrize(
    ("orders", "winner", "loser"),
    [((0, 1), "acme/beta", "acme/alpha"), ((1, 0), "acme/alpha", "acme/beta")],
    ids=["beta-declared-first", "alpha-declared-first"],
)
def test_the_first_declared_claim_wins_an_equal_depth_tie(
    orders: tuple[int, int], winner: str, loser: str
) -> None:
    """A tie at the shallowest depth goes to the first declared package (#6300, req-pr-003)."""
    beta, alpha = (
        replace(_claim("acme/beta", 1, "review"), order=orders[0]),
        replace(_claim("acme/alpha", 1, "review"), order=orders[1]),
    )
    winners = select_skill_winners([beta, alpha])

    assert winners.winner_of("review") == winner
    # Both still deploy (#3288 member ownership); the loser yields the shared paths.
    assert not winners.loses(loser, "review") and not winners.loses(winner, "review")
    assert winners.tie_loser(loser, "review") and not winners.tie_loser(winner, "review")


def test_a_deeper_claim_loses_to_a_shallowest_tie() -> None:
    """Every deeper claim loses; the tied shallowest claims all write, first declared first."""
    winners = select_skill_winners(
        [
            _claim("acme/extras", 2, "review"),
            replace(_claim("acme/beta", 1, "review"), order=1),
            replace(_claim("acme/alpha", 1, "review"), order=0),
        ]
    )

    assert winners.loses("acme/extras", "review")
    assert not winners.loses("acme/alpha", "review")
    assert not winners.loses("acme/beta", "review")
    assert winners.winner_of("review") == "acme/alpha"
    assert winners.shallower_of("review") == ("acme/alpha", "acme/beta")
    assert dict(winners.shadowed) == {"review": ("acme/extras",)}


def test_an_ineligible_name_does_not_compete() -> None:
    """A shallow package whose subset leaves a name out never wins it."""
    winners = select_skill_winners(
        [_claim("acme/tools", 1, "lint"), _claim("acme/extras", 2, "review")]
    )

    assert not winners.shadowed
    assert not winners.loses("acme/extras", "review")


@pytest.mark.parametrize("extras_row", [True, False], ids=["locked-depth", "unranked"])
def test_a_package_the_graph_does_not_rank_is_never_treated_as_declared(
    tmp_path, extras_row: bool
) -> None:
    """No graph rank: the lock row's depth decides; with no row either, the claim ranks
    after every known depth instead of falling back to a declared package's depth 1."""
    from apm_cli.deps.lockfile import LockedDependency, LockFile
    from apm_cli.install.skill_winners import install_skill_winners
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    def package(name: str) -> SimpleNamespace:
        root = tmp_path / name
        (root / ".apm" / "skills" / "review").mkdir(parents=True)
        (root / ".apm" / "skills" / "review" / "SKILL.md").write_text("---\nname: review\n---\n")
        (root / "apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n")
        ref = DependencyReference.parse(f"acme/{name}")
        info = PackageInfo(
            package=APMPackage.from_apm_yml(root / "apm.yml"),
            install_path=root,
            dependency_ref=ref,
            package_type=PackageType.APM_PACKAGE,
        )
        return (SimpleNamespace(dep_ref=ref), SimpleNamespace(package_info=info))

    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="acme/tools"))
    if extras_row:
        lock.add_dependency(LockedDependency(repo_url="acme/extras", depth=2))
    plan = SimpleNamespace(projection_targets=[KNOWN_TARGETS["claude"]], source_plan=None)
    integrator = SimpleNamespace(skill_source_memo={}, skill_winners=None)
    ctx = SimpleNamespace(
        frozen=False,
        dependency_graph=None,
        integrators={"skill": integrator},
        existing_lockfile=lock,
    )

    winners = install_skill_winners(
        ctx, [package("extras"), package("tools")], {"acme/extras": plan, "acme/tools": plan}
    )

    assert winners.loses("acme/extras", "review")
    assert winners.winner_of("review") == "acme/tools"


@pytest.mark.parametrize(
    "selected", [["*"], ["nested/review"], ["review"]], ids=["all", "path", "name"]
)
def test_a_persisted_selection_claims_the_skill_it_deploys(tmp_path, selected) -> None:
    """Replay and survivors pass the persisted ``skills:`` value: it matches as deployment does."""
    from apm_cli.install.skill_winners import effective_skill_names
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    root = tmp_path / "tools"
    (root / ".apm" / "skills" / "review").mkdir(parents=True)
    (root / ".apm" / "skills" / "review" / "SKILL.md").write_text("---\nname: review\n---\n")
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    info = PackageInfo(
        package=APMPackage.from_apm_yml(root / "apm.yml"),
        install_path=root,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )

    assert effective_skill_names(info, selected=selected, target_names=("claude",)) == {"review"}


def test_a_reanchor_decides_one_skill_name_across_every_root(tmp_path, monkeypatch) -> None:
    """A deeper provider of a skill in one root loses it in every root (#5832): it is never
    predicted as a root's writer just because the shallower one ships elsewhere."""
    from apm_cli.commands.uninstall.local_reanchor import LocalReanchorPlan
    from apm_cli.commands.uninstall.local_reanchor_writers import carried_writers
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    claude = ".claude/skills/shared/asset.txt"
    copilot = ".github/skills/shared/asset.txt"
    for path in (claude, copilot):
        (tmp_path / path).parent.mkdir(parents=True)
        (tmp_path / path).write_bytes(b"x")
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="acme/e"))
    lock.add_dependency(LockedDependency(repo_url="acme/z", depth=2))
    plan = LocalReanchorPlan(renames={"old": "acme/e"})

    def render(*args, on_package, **kwargs):
        on_package("acme/e", [claude], tmp_path)
        on_package("acme/z", [copilot], tmp_path)
        return tmp_path

    monkeypatch.setattr("apm_cli.integration.cleanup._render_locked", render)
    from apm_cli.commands.uninstall.local_reanchor import LocalReanchorRefused

    with pytest.raises(LocalReanchorRefused, match="would change its writer"):
        carried_writers(lock, plan, tmp_path, str, {"acme/e": 3})


def test_carried_writers_indexes_skill_providers_once(tmp_path, monkeypatch) -> None:
    """Adding members must not rescan the whole render for each member (#5832)."""
    from apm_cli.commands.uninstall.local_reanchor import LocalReanchorPlan
    from apm_cli.commands.uninstall.local_reanchor_writers import carried_writers
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    probes = []
    folder = ".claude/skills/review/"

    class RenderPath(str):
        def rstrip(self, chars=None):
            return RenderPath(super().rstrip(chars))

        def startswith(self, prefix, *args):
            if prefix == folder:
                probes.append(self)
            return super().startswith(prefix, *args)

    paths = [RenderPath(f"{folder}asset-{i}.txt") for i in range(16)]
    (tmp_path / folder).mkdir(parents=True)
    for path in paths:
        (tmp_path / path).write_bytes(b"unchanged")
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="acme/tools"))
    lock.add_dependency(LockedDependency(repo_url="acme/extras", depth=2))
    plan = LocalReanchorPlan(renames={"old": "acme/tools"})

    def render(*args, on_package, **kwargs):
        on_package("acme/tools", paths, tmp_path)
        on_package("acme/extras", paths, tmp_path)
        return tmp_path

    monkeypatch.setattr("apm_cli.integration.cleanup._render_locked", render)
    assert carried_writers(lock, plan, tmp_path, str, {}) == {}
    assert len(probes) <= len(paths)


def test_the_decision_and_the_write_read_one_skill_source_listing(tmp_path) -> None:
    """The write reuses the listing the decision read, even if a source appears in between."""
    from apm_cli.install.skill_winners import decided_skill_sources, effective_skill_names
    from apm_cli.integration.skill_integrator import SkillIntegrator
    from apm_cli.integration.targets import KNOWN_TARGETS
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    root = tmp_path / "tools"
    (root / ".apm" / "skills" / "review").mkdir(parents=True)
    (root / ".apm" / "skills" / "review" / "SKILL.md").write_text("---\nname: review\n---\n")
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    info = PackageInfo(
        package=APMPackage.from_apm_yml(root / "apm.yml"),
        install_path=root,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )
    integrator = SkillIntegrator()

    decided = decided_skill_sources(integrator, info)
    (root / ".apm" / "skills" / "late").mkdir()
    (root / ".apm" / "skills" / "late" / "SKILL.md").write_text("---\nname: late\n---\n")

    assert decided_skill_sources(integrator, info) is decided
    assert effective_skill_names(info, source_selection=decided) == frozenset({"review"})
    project = tmp_path / "project"
    (project / ".claude").mkdir(parents=True)
    integrator.integrate_package_skill(info, project, targets=[KNOWN_TARGETS["claude"]])
    skills = project / ".claude" / "skills"
    assert sorted(path.name for path in skills.iterdir()) == ["review"]
    assert (skills / "review" / "SKILL.md").read_text() == "---\nname: review\n---\n"


def test_each_decision_lists_skill_sources_afresh(tmp_path) -> None:
    """The memo lives from one decision to its writes: the next decision re-lists.

    Install and audit replay each reset it before deciding, so a package
    re-materialized for a later decision (update, reinstall, replay after
    install) is never served an earlier listing.
    """
    from types import SimpleNamespace

    from apm_cli.install.drift_replay_support import replay_skill_winners
    from apm_cli.install.skill_winners import (
        decided_skill_sources,
        effective_skill_names,
        install_skill_winners,
    )
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    root = tmp_path / "tools"
    (root / ".apm" / "skills" / "review").mkdir(parents=True)
    (root / ".apm" / "skills" / "review" / "SKILL.md").write_text("---\nname: review\n---\n")
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    info = PackageInfo(
        package=APMPackage.from_apm_yml(root / "apm.yml"),
        install_path=root,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )
    integrator = SimpleNamespace(skill_source_memo={}, skill_winners=None)
    ctx = SimpleNamespace(
        frozen=False,
        dependency_graph=None,
        targets=(),
        integrators={"skill": integrator},
        existing_lockfile=None,
    )

    first = decided_skill_sources(integrator, info)
    (root / ".apm" / "skills" / "late").mkdir()
    (root / ".apm" / "skills" / "late" / "SKILL.md").write_text("---\nname: late\n---\n")
    install_skill_winners(ctx, [], {})
    after_install = decided_skill_sources(integrator, info)
    replay_skill_winners([], (), False, integrator)

    assert after_install is not first
    assert decided_skill_sources(integrator, info) is not after_install
    assert effective_skill_names(info, source_selection=after_install) == frozenset(
        {"review", "late"}
    )


@pytest.mark.parametrize(
    ("module", "materialize", "decide"),
    [
        (
            "install/phases/integrate.py",
            "prepare_integration_materialization(",
            "preflight_skill_materializations(",
        ),
        ("install/drift.py", "_materialize_install_path(", "replay_skill_winners("),
    ],
)
def test_no_package_is_materialized_after_the_skill_decision(
    module: str, materialize: str, decide: str
) -> None:
    """Between a decision and its writes nothing re-materializes a package (the memo's lifetime)."""
    from pathlib import Path

    import apm_cli

    source = (Path(apm_cli.__file__).parent / module).read_text(encoding="utf-8")
    decision = source.index(decide)
    assert materialize in source[:decision]
    assert materialize not in source[decision:]


def test_a_memoized_listing_is_rooted_where_the_integrator_listed_before(tmp_path) -> None:
    """Under a symlinked root the decision's listing equals the integrator's own (resolved) one.

    The integrator lists on ``install_path.resolve()``; the decision lists on the
    install path as materialized. Both must root every skill source at the
    resolved package root, so a memo hit deploys exactly what main deployed.
    """
    from copy import copy

    from apm_cli.install.skill_winners import decided_skill_sources
    from apm_cli.integration.skill_preflight import selected_skill_sources
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    real = tmp_path / "real" / "tools"
    for name in ("review", "lint"):
        (real / ".apm" / "skills" / name).mkdir(parents=True)
        (real / ".apm" / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
    (real / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    linked = tmp_path / "link" / "tools"
    info = PackageInfo(
        package=APMPackage.from_apm_yml(linked / "apm.yml"),
        install_path=linked,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )
    resolved = copy(info)
    resolved.install_path = linked.resolve()

    memoized = decided_skill_sources(SimpleNamespace(skill_source_memo={}), info)
    direct = selected_skill_sources(resolved)

    assert (memoized.route, memoized.native_root) == (direct.route, direct.native_root)
    assert memoized.children == direct.children
    assert all(path.is_relative_to(real.resolve()) for path in memoized.children.values())


def _skill_package(root, folders_with_skill, folders_without):
    from apm_cli.models.apm_package import APMPackage, DependencyReference, PackageInfo, PackageType

    for name in folders_with_skill:
        (root / ".apm" / "skills" / name).mkdir(parents=True)
        (root / ".apm" / "skills" / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
    for name in folders_without:
        (root / ".apm" / "skills" / name).mkdir(parents=True)
    (root / "apm.yml").write_text("name: tools\nversion: 1.0.0\n")
    return PackageInfo(
        package=APMPackage.from_apm_yml(root / "apm.yml"),
        install_path=root,
        dependency_ref=DependencyReference.parse("acme/tools"),
        package_type=PackageType.APM_PACKAGE,
    )


def test_a_listing_never_holds_a_folder_without_skill_md(tmp_path) -> None:
    """The names the decision claims come only from folders that hold a SKILL.md."""
    from apm_cli.install.skill_winners import effective_skill_names
    from apm_cli.integration.skill_preflight import selected_skill_sources

    info = _skill_package(tmp_path / "tools", ["review"], ["notes"])

    selection = selected_skill_sources(info)

    assert set(selection.children) == {"review"}
    assert effective_skill_names(info, source_selection=selection) == frozenset({"review"})


def test_claiming_names_from_a_listing_stats_no_skill_md(tmp_path, monkeypatch) -> None:
    """effective_skill_names reads the listing it is given; it does not stat SKILL.md again."""
    from pathlib import Path

    from apm_cli.install.skill_winners import effective_skill_names
    from apm_cli.integration.skill_preflight import selected_skill_sources

    info = _skill_package(tmp_path / "tools", ["review", "lint"], [])
    selection = selected_skill_sources(info)
    calls = []
    real_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: calls.append(self) or real_is_file(self))

    names = effective_skill_names(info, source_selection=selection)

    assert names == frozenset({"review", "lint"})
    assert calls == []


def test_the_skill_preflight_reads_the_decisions_listing_without_listing_again(
    tmp_path, monkeypatch
) -> None:
    """Given the decision's listing, the selection preflight resolves and lists nothing."""
    import os

    from apm_cli.install.skill_winners import decided_skill_sources, memoized_skill_sources
    from apm_cli.integration.skill_preflight import preflight_skill_selection

    info = _skill_package(tmp_path / "tools", ["review"], [])
    integrator = SimpleNamespace(skill_source_memo={})
    assert memoized_skill_sources(integrator, info) is None
    assert integrator.skill_source_memo == {}  # a read never inserts
    decided = decided_skill_sources(integrator, info)
    calls = []
    real_realpath, real_scandir = os.path.realpath, os.scandir
    monkeypatch.setattr(
        os.path, "realpath", lambda *a, **k: calls.append(a) or real_realpath(*a, **k)
    )
    monkeypatch.setattr(os, "scandir", lambda *a, **k: calls.append(a) or real_scandir(*a, **k))

    passed = preflight_skill_selection(
        info,
        skill_subset=None,
        source_plan=None,
        source_selection=memoized_skill_sources(integrator, info),
    )

    assert passed
    assert memoized_skill_sources(integrator, info) is decided
    assert calls == []


def _locked(repo_url: str, depth: int = 1, *deployed: str, **fields):
    from apm_cli.deps.lockfile import LockedDependency

    return LockedDependency(repo_url=repo_url, depth=depth, deployed_files=list(deployed), **fields)


def _lock(*rows):
    from apm_cli.deps.lockfile import LockFile

    lock = LockFile()
    for row in rows:
        lock.dependencies[row.get_unique_key()] = row
    return lock


def test_a_marketplace_declaration_keeps_its_rank_through_its_locked_coordinate() -> None:
    """#6662 review: a first-declared marketplace package keeps rank 0 under its Git key."""
    from apm_cli.install.skill_winners import declaration_order
    from apm_cli.models.dependency.reference import DependencyReference

    market = DependencyReference(
        repo_url="_marketplace/acme-market/beta",
        is_marketplace=True,
        marketplace_name="acme-market",
        marketplace_plugin_name="beta",
    )
    alpha = DependencyReference.parse("acme/alpha")
    beta_row = _locked("acme/beta", discovered_via="acme-market", marketplace_plugin_name="beta")
    lock = _lock(beta_row, _locked("acme/alpha"))

    order = declaration_order([market, alpha], lockfile=lock)

    assert order[beta_row.get_unique_key()] == 0
    assert order[alpha.get_unique_key()] == 1


def test_transitive_ties_follow_the_lockfile_order() -> None:
    """#6662 review: equal-depth transitive claims rank by the lock's (depth, repo_url)."""
    from apm_cli.install.skill_winners import declaration_order

    a = _locked("_local/a", 2, source="local", local_path="./vendor/z/a")
    z = _locked("_local/z", 2, source="local", local_path="./vendor/a/z")
    order = declaration_order([], lockfile=_lock(z, a))
    claims = [
        replace(_claim(row.get_unique_key(), 2, "review"), order=order[row.get_unique_key()])
        for row in (z, a)
    ]

    assert order[a.get_unique_key()] < order[z.get_unique_key()]
    assert select_skill_winners(claims).winner_of("review") == a.get_unique_key()


class _Diagnostics:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def warn(self, message: str) -> None:
        self.lines.append(message)


def _tied(winner: str, *others: str):
    from apm_cli.install.skill_winners import SkillWinners

    return SkillWinners(winners={"review": winner}, tied={"review": (winner, *others)})


def test_a_member_of_another_skill_is_no_prior_owner() -> None:
    """#6662 review: beta's .agents/skills/docs/review is not the review skill."""
    from apm_cli.install.skill_winners import announce_winner_changes

    lock = _lock(
        _locked("acme/alpha", 1, ".agents/skills/review/"),
        _locked("acme/beta", 1, ".agents/skills/docs/review/"),
    )
    diagnostics = _Diagnostics()

    announce_winner_changes(_tied("acme/alpha", "acme/beta"), lock, diagnostics)

    assert diagnostics.lines == []


def test_a_departed_prior_owner_is_still_named_once() -> None:
    """#6662 review: gamma owned review and left; the tied winner names it once."""
    from apm_cli.install.skill_winners import announce_winner_changes

    lock = _lock(
        _locked("acme/gamma", 1, ".agents/skills/review/"),
        _locked("acme/alpha", 1),
        _locked("acme/beta", 1),
    )
    diagnostics = _Diagnostics()

    announce_winner_changes(_tied("acme/alpha", "acme/beta"), lock, diagnostics)

    assert diagnostics.lines == [
        "Skill 'review' now deploys from 'acme/alpha' (declared first at the same depth), "
        "replacing 'acme/gamma'"
    ]


def test_an_upgraded_install_ranks_ties_like_a_fresh_one() -> None:
    """#6662 review: the winner is a function of the current graph, not install history.

    z was direct in the prior lock (depth 1) and is now transitive beside a (depth 2).
    """
    from apm_cli.install.skill_winners import declaration_order

    a, z = _locked("acme/a", 2), _locked("acme/z", 1)
    resolved = [
        (a.get_unique_key(), 2, "acme/a", None),
        (z.get_unique_key(), 2, "acme/z", None),
    ]

    fresh = declaration_order([], None, resolved)
    upgraded = declaration_order([], _lock(a, z), resolved)

    assert fresh[a.get_unique_key()] < fresh[z.get_unique_key()]
    assert upgraded[a.get_unique_key()] < upgraded[z.get_unique_key()]


@pytest.mark.parametrize(
    ("beta_files", "announced"),
    [((".agents/skills/review/beta.md",), False), ((".agents/skills/review/SKILL.md",), True)],
    ids=["asset-only", "skill-md"],
)
def test_only_the_skill_folder_or_its_skill_md_makes_a_prior_owner(
    beta_files: tuple[str, ...], announced: bool
) -> None:
    """#6662 review: a preserved asset beneath the skill is no ownership of the skill."""
    from apm_cli.install.skill_winners import announce_winner_changes

    lock = _lock(_locked("acme/alpha", 1), _locked("acme/beta", 1, *beta_files))
    diagnostics = _Diagnostics()

    announce_winner_changes(_tied("acme/alpha", "acme/beta"), lock, diagnostics)

    assert bool(diagnostics.lines) is announced


def test_a_frozen_or_replayed_run_keeps_the_owner_the_lock_records() -> None:
    """#6662 review: a prior-release lock recording beta keeps beta as the one writer
    in a frozen install or replay, so the skill is never deployed from neither."""
    from apm_cli.install.skill_winners import honor_recorded_winners

    alpha = replace(_claim("acme/alpha", 1, "review"), order=0)
    beta = replace(_claim("acme/beta", 1, "review"), order=1)
    decided = select_skill_winners([alpha, beta])
    lock = _lock(_locked("acme/alpha", 1), _locked("acme/beta", 1, ".agents/skills/review/"))

    kept = honor_recorded_winners(decided, lock)

    assert decided.winner_of("review") == "acme/alpha"
    assert kept.winner_of("review") == "acme/beta"
    assert kept.tie_loser("acme/alpha", "review") and not kept.tie_loser("acme/beta", "review")
    assert honor_recorded_winners(decided, _lock(_locked("acme/alpha", 1))) is decided


@pytest.mark.parametrize("alternate", [True, False], ids=["replayed-lock", "default"])
def test_a_replay_ranks_and_keeps_owners_from_the_lock_it_replays(tmp_path, alternate) -> None:
    """#6662 review: a replay against another lock (frozen, re-anchor) ranks by THAT lock."""
    from apm_cli.deps.lockfile import get_lockfile_path
    from apm_cli.install.drift_replay_support import replay_rank_inputs

    (tmp_path / "apm.yml").write_text("name: p\nversion: 1.0.0\n", encoding="utf-8")
    live = _lock(_locked("acme/z", 2), _locked("acme/alpha", 2, ".agents/skills/review/"))
    live.write(get_lockfile_path(tmp_path))
    other = tmp_path / "replayed.lock.yaml"
    _lock(_locked("acme/a", 2), _locked("acme/beta", 2, ".agents/skills/review/")).write(other)
    config = SimpleNamespace(
        project_root=tmp_path,
        user_scope=False,
        on_package=None,
        lockfile_path=other if alternate else get_lockfile_path(tmp_path),
    )

    attributing, declared, recorded = replay_rank_inputs(config)

    expected = ("acme/a", "acme/beta") if alternate else ("acme/alpha", "acme/z")
    assert attributing is False
    assert sorted(recorded.dependencies) == sorted(expected)
    assert sorted(declared, key=declared.__getitem__) == list(expected)


def _native(tmp_path, key: str, *members: str):
    """A native skill package ``review`` shipping SKILL.md plus *members* (and a .apm file)."""
    from apm_cli.integration.skill_preflight import SkillSourceSelection

    root = tmp_path / key.replace("/", "_") / "review"
    for member in ("SKILL.md", ".apm/internal.md", *members):
        (root / member).parent.mkdir(parents=True, exist_ok=True)
        (root / member).write_text(f"{key} {member}\n", encoding="utf-8")
    return SimpleNamespace(install_path=root), SkillSourceSelection("native", root, {})


def _tie(*keys: str):
    from apm_cli.install.skill_winners import SkillWinners

    return SkillWinners(winners={"review": keys[0]}, tied={"review": keys})


def test_each_member_has_one_writer_across_three_tied_providers(tmp_path) -> None:
    """#6662 review: A ships only SKILL.md; B and C both ship extra.txt; B (first) writes it."""
    from apm_cli.install.skill_winners import member_write_allowed, member_writers

    listings = {
        "acme/a": _native(tmp_path, "acme/a"),
        "acme/b": _native(tmp_path, "acme/b", "extra.txt"),
        "acme/c": _native(tmp_path, "acme/c", "extra.txt", "c-only.md"),
    }
    winners = _tie("acme/a", "acme/b", "acme/c")
    decided = member_writers(winners, listings)
    integrator = SimpleNamespace(
        skill_winners=winners, skill_member_writers=decided, skill_member_owners={}
    )
    folder = ".agents/skills/review"

    def allowed(owner: str, member: str) -> bool:
        return member_write_allowed(integrator, f"{folder}/{member}", owner, "review", folder)

    writer = decided["review"].writer
    assert [writer(m, ".agents/skills") for m in ("SKILL.md", "extra.txt", "c-only.md")] == [
        "acme/a",
        "acme/b",
        "acme/c",
    ]
    assert writer(".apm/internal.md", ".agents/skills") is None  # never deployed (.apm)
    assert allowed("acme/a", "SKILL.md") and not allowed("acme/b", "SKILL.md")
    assert allowed("acme/b", "extra.txt") and not allowed("acme/c", "extra.txt")
    assert allowed("acme/c", "c-only.md")


def test_a_member_is_reserved_only_in_the_roots_its_writer_deploys_to(tmp_path) -> None:
    """#6662: a first-declared provider deploying only to Claude reserves nothing in .agents."""
    from apm_cli.install.skill_winners import member_writers
    from apm_cli.integration.targets import KNOWN_TARGETS

    listings = {"acme/w": _native(tmp_path, "acme/w"), "acme/p": _native(tmp_path, "acme/p")}
    plans = {
        "acme/w": SimpleNamespace(projection_targets=[KNOWN_TARGETS["claude"]], source_plan=None),
        "acme/p": SimpleNamespace(
            projection_targets=[KNOWN_TARGETS["claude"], KNOWN_TARGETS["codex"]], source_plan=None
        ),
    }

    decision = member_writers(_tie("acme/w", "acme/p"), listings, plans)["review"]

    assert decision.writer("SKILL.md", KNOWN_TARGETS["claude"].skills_rel_root) == "acme/w"
    assert decision.writer("SKILL.md", KNOWN_TARGETS["codex"].skills_rel_root) == "acme/p"


def test_a_member_the_first_provider_dropped_goes_to_the_next_one_shipping_it(tmp_path) -> None:
    """#6662 review: the lock still records A for extra.txt, but A no longer ships it."""
    from apm_cli.install.skill_winners import member_write_allowed, member_writers

    listings = {
        "acme/a": _native(tmp_path, "acme/a"),
        "acme/b": _native(tmp_path, "acme/b", "extra.txt"),
    }
    winners = _tie("acme/a", "acme/b")
    folder = ".agents/skills/review"
    integrator = SimpleNamespace(
        skill_winners=winners,
        skill_member_writers=member_writers(winners, listings),
        skill_member_owners={f"{folder}/extra.txt": "acme/a"},
    )

    assert member_write_allowed(integrator, f"{folder}/extra.txt", "acme/b", "review", folder)


@pytest.mark.parametrize("path", ["agent-data/workflows/review/", ".agents/skills/review/SKILL.md"])
def test_a_registered_skill_root_makes_a_prior_owner(path: str) -> None:
    """#6662 review: Grok Bot's agent-data/workflows root is a skill root too."""
    from apm_cli.install.skill_winners import announce_winner_changes

    lock = _lock(_locked("acme/alpha", 1), _locked("acme/beta", 1, path))
    diagnostics = _Diagnostics()

    announce_winner_changes(_tied("acme/alpha", "acme/beta"), lock, diagnostics)

    assert len(diagnostics.lines) == 1


@pytest.mark.parametrize(
    ("committed_owner", "announced"), [("acme/beta", False), ("acme/alpha", True)]
)
def test_the_notice_follows_the_committed_owner(committed_owner: str, announced: bool) -> None:
    """#6662 review: a kept user edit (the committed lock still records beta) announces nothing."""
    from apm_cli.install.skill_winners import announce_winner_changes

    prior = _lock(_locked("acme/alpha", 1), _locked("acme/beta", 1, ".agents/skills/review/"))
    owners = {"acme/alpha": (), "acme/beta": ()}
    owners[committed_owner] = (".agents/skills/review/",)
    committed = _lock(*(_locked(key, 1, *paths) for key, paths in owners.items()))
    diagnostics = _Diagnostics()

    announce_winner_changes(
        _tied("acme/alpha", "acme/beta"), prior, diagnostics, committed=committed
    )

    assert bool(diagnostics.lines) is announced


def test_a_first_declared_provider_not_read_this_run_keeps_its_recorded_members(tmp_path) -> None:
    """``apm install a`` with b declared first: b's recorded SKILL.md stays b's, a keeps a.md."""
    from apm_cli.install.skill_winners import member_writers

    lock = _lock(
        _locked("acme/b", 1, ".agents/skills/review/SKILL.md", ".agents/skills/review/b.md")
    )
    listings = {"acme/a": _native(tmp_path, "acme/a", "a.md")}

    decision = member_writers(_tie("acme/b", "acme/a"), listings, lockfile=lock)["review"]

    root = ".agents/skills"
    assert [decision.writer(m, root) for m in ("SKILL.md", "b.md", "a.md")] == [
        "acme/b",
        "acme/b",
        "acme/a",
    ]
    assert decision.listed == {"acme/a"}


def test_an_attribution_replay_ranks_and_claims_no_same_name_primitive() -> None:
    """#6610: with ``on_package`` set, every package replays its own output: the
    prepared order is kept and no claim scope is open, so no path is arbitrated."""
    from types import SimpleNamespace

    from apm_cli.install.skill_winners import ranked
    from apm_cli.integration.same_name_winners import claim_scope

    prepared = [(SimpleNamespace(name=name), None, None, None) for name in ("b", "a")]
    config = SimpleNamespace(on_package=lambda *_: None, project_root=None, user_scope=False)

    seen = [(entry[0].name, claim_scope(None)) for entry in ranked(prepared, config)]

    assert seen == [("b", None), ("a", None)]


def test_a_frozen_replay_keeps_the_recorded_per_file_owner(tmp_path) -> None:
    """#6662 review: the lock records shared.txt for B; the ranking would pick A. A
    replay restores B's file; the ranking applies only to unrecorded paths."""
    from apm_cli.install.skill_winners import member_write_allowed, member_writers

    listings = {
        "acme/a": _native(tmp_path, "acme/a", "shared.txt"),
        "acme/b": _native(tmp_path, "acme/b", "shared.txt"),
    }
    winners = _tie("acme/a", "acme/b")
    folder = ".agents/skills/review"
    integrator = SimpleNamespace(
        skill_winners=winners,
        skill_member_writers=member_writers(winners, listings),
        skill_member_owners={},
        _replay_owners={f"{folder}/shared.txt": "acme/b"},
    )

    def allowed(owner: str, member: str) -> bool:
        return member_write_allowed(integrator, f"{folder}/{member}", owner, "review", folder)

    assert allowed("acme/b", "shared.txt") and not allowed("acme/a", "shared.txt")
    assert allowed("acme/a", "SKILL.md") and not allowed("acme/b", "SKILL.md")  # unrecorded


def test_a_retained_member_only_provider_still_claims_the_skill() -> None:
    """#6662 review: B owns only review/shared.txt, yet a targeted install keeps B's claim."""
    from apm_cli.install.skill_winners import _retained_claims

    lock = _lock(_locked("acme/b", 1, ".agents/skills/review/shared.txt"))

    claims = _retained_claims(lock, set(), {"acme/b": (1, "acme/b")})

    assert [claim.names for claim in claims] == [frozenset({"review"})]


def test_a_paired_skill_reserves_only_the_roots_it_is_paired_with(tmp_path) -> None:
    """#6662 review: A pairs review with Claude only, so it reserves nothing in Codex's root."""
    from apm_cli.install.skill_winners import member_writers
    from apm_cli.integration.targets import KNOWN_TARGETS

    class _Pairing:
        def selects_target(self, name: str) -> bool:
            return True

        def skills_for_target(self, name: str):
            return ("review",) if name == "claude" else ("lint",)

    targets = [KNOWN_TARGETS["claude"], KNOWN_TARGETS["codex"]]
    plans = {k: SimpleNamespace(projection_targets=targets, source_plan=None) for k in ("a", "b")}
    listings = {"a": _native(tmp_path, "a"), "b": _native(tmp_path, "b")}

    decision = member_writers(_tie("a", "b"), listings, plans, pairings={"a": _Pairing()})["review"]

    assert decision.writer("SKILL.md", KNOWN_TARGETS["claude"].skills_rel_root) == "a"
    assert decision.writer("SKILL.md", KNOWN_TARGETS["codex"].skills_rel_root) == "b"


def test_an_external_root_target_ranks_members_under_its_encoded_root(tmp_path) -> None:
    """#6662 review: copilot-cowork entries live under cowork://skills, not the static root."""
    from apm_cli.install.skill_winners import member_writers
    from apm_cli.integration.targets import KNOWN_TARGETS

    cowork = KNOWN_TARGETS["copilot-cowork"]
    plans = {k: SimpleNamespace(projection_targets=[cowork], source_plan=None) for k in ("a", "b")}
    listings = {"a": _native(tmp_path, "a"), "b": _native(tmp_path, "b")}

    decision = member_writers(_tie("a", "b"), listings, plans)["review"]

    assert decision.writer("SKILL.md", "cowork://skills") == "a"


def test_a_withheld_external_root_member_is_not_kept_by_the_tie_loser(tmp_path) -> None:
    """#6662 review: a cowork member withheld as ``cowork://skills/...`` is matched from
    its absolute path, so the loser never keeps (re-claims) the writer's file."""
    from apm_cli.install.skill_winners import keeps_skipped_member
    from apm_cli.integration.skill_integrator import SkillIntegrator

    cowork_root = tmp_path / "cowork" / "skills"
    target = SimpleNamespace(name="copilot-cowork", managed_deploy_root=cowork_root)
    integrator = SkillIntegrator()
    integrator._materialization_session = SimpleNamespace(root=tmp_path / "project")
    integrator._skill_targets = [target]
    member = cowork_root / "review" / "SKILL.md"
    withheld = integrator._skill_path_entry(member, tmp_path / "project")
    assert withheld.startswith("cowork://")
    integrator.skill_tie_withheld = {withheld}

    assert not keeps_skipped_member(integrator, member)
    assert keeps_skipped_member(integrator, cowork_root / "review" / "own.md")


def test_a_run_resolves_each_claimed_directory_once(tmp_path, monkeypatch) -> None:
    """#6610 cost: claims key by the resolved parent folder, resolved once per run, so a
    plugin's files cost one realpath per folder, not one per file; a symlinked folder
    still claims as its target."""
    import os

    from apm_cli.integration.same_name_winners import claim

    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real, target_is_directory=True)
    calls: list[str] = []
    original = os.path.realpath

    def counting(path, *args, **kwargs):
        calls.append(str(path))
        return original(path, *args, **kwargs)

    class _Run:
        pass

    monkeypatch.setattr(os.path, "realpath", counting)
    scope = _Run()

    owners = [claim(scope, real / f"f{i}.md", "acme/a") for i in range(20)]
    via_link = claim(scope, tmp_path / "link" / "f0.md", "acme/b")

    assert owners == ["acme/a"] * 20
    assert via_link == "acme/a", "a symlinked folder claims as its target"
    assert len(calls) == 2, calls


def test_each_run_resolves_a_claimed_folder_afresh(tmp_path) -> None:
    """#6610 cost, QL: the folder cache lives with one run (its session), never the
    process, so a second command in the same process re-resolves a retargeted link."""
    from apm_cli.integration.same_name_winners import _claim_key

    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    link = tmp_path / "link"
    link.symlink_to(first, target_is_directory=True)

    class _Run:
        pass

    one, two = _Run(), _Run()
    before = _claim_key(one, link / "a.md")
    link.unlink()
    link.symlink_to(second, target_is_directory=True)

    assert _claim_key(one, link / "a.md") == before, "one run resolves a folder once"
    assert _claim_key(two, link / "a.md") == (second.resolve() / "a.md").as_posix()


def test_a_symlinked_folder_below_the_root_is_refused_or_claimed_as_its_target(tmp_path) -> None:
    """#6610 cost proof: deploy refuses a link below the project root, and a claim made
    through a linked folder keys by its target, so one file is never claimed twice."""
    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.integration.same_name_winners import _CLAIMS, claim

    project = tmp_path / "project"
    real = project / "real-instructions"
    real.mkdir(parents=True)
    (project / ".github").mkdir()
    (project / ".github" / "instructions").symlink_to(real, target_is_directory=True)

    refused = BaseIntegrator.validate_deploy_path(
        ".github/instructions/style.instructions.md", project
    )

    class _Run:
        pass

    run = _Run()
    via_link = claim(run, project / ".github" / "instructions" / "style.instructions.md", "acme/a")
    via_target = claim(run, real / "style.instructions.md", "acme/b")

    assert refused is False, "deploy never writes through a link below the root"
    assert (via_link, via_target) == ("acme/a", "acme/a"), "one owner, keyed by the target"
    assert list(_CLAIMS[run]) == [(real.resolve() / "style.instructions.md").as_posix()]


def test_two_losers_whose_names_print_alike_are_counted_apart(tmp_path) -> None:
    """#7075 review: the same-name line groups skipped packages by their raw owner key,
    never by sanitized text, so two non-ASCII owners that print alike count as two."""
    from types import SimpleNamespace

    from apm_cli.integration.base_integrator import BaseIntegrator
    from apm_cli.integration.same_name_winners import claim
    from apm_cli.utils.diagnostics import CATEGORY_SAME_NAME, DiagnosticCollector

    class _Run:
        pass

    run = _Run()
    target = tmp_path / ".github" / "agents" / "reviewer.agent.md"
    target.parent.mkdir(parents=True)
    claim(run, target, "acme/lead")
    diagnostics = DiagnosticCollector()
    for owner in ("acme/caf\u00e9", "acme/caf\u00e8"):
        integrator = SimpleNamespace(_overwrite_gate=SimpleNamespace(session=run, owner=owner))
        BaseIntegrator._lost_same_name_claim(
            integrator, target, ".github/agents/reviewer.agent.md", diagnostics, contested=True
        )

    lines = [d.message for d in diagnostics.by_category().get(CATEGORY_SAME_NAME, [])]
    assert len(lines) == 1, lines
    assert "3 packages ship this file" in lines[0], lines
    assert lines[0].endswith("skipped acme/caf?, acme/caf?."), lines


def test_a_retained_lock_claim_costs_a_realpath_only_where_a_claim_lands(
    tmp_path, monkeypatch
) -> None:
    """#6610 cost: retained lock paths wait by folder under the root resolved once; a
    folder no claim touches is never resolved, and a claimed folder still honours the
    retained, higher-ranked owner."""
    import os

    from apm_cli.integration.same_name_winners import _RANKS, _seed_retained, claim

    for folder in ("agents", *(f"skills/s{i}" for i in range(10))):
        (tmp_path / ".github" / folder).mkdir(parents=True)
    row = SimpleNamespace(
        deployed_files=[".github/agents/a.agent.md"]
        + [f".github/skills/s{i}/SKILL.md" for i in range(10)]
    )
    lock = SimpleNamespace(dependencies={"acme/kept": row})

    class _Run:
        pass

    run = _Run()
    _RANKS[run] = {"acme/kept": (1, 0), "acme/new": (1, 1)}
    calls: list[str] = []
    original = os.path.realpath

    def counting(path, *args, **kwargs):
        calls.append(str(path))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", counting)
    _seed_retained(run, _RANKS[run], set(), lock, tmp_path)
    winner = claim(run, tmp_path / ".github" / "agents" / "a.agent.md", "acme/new")

    assert winner == "acme/kept", "the retained owner ranks first and keeps its path"
    assert len(calls) == 2, calls  # the project root once, the claimed folder once


def test_a_retained_owner_keeps_its_file_when_the_project_is_reached_through_a_link(
    tmp_path,
) -> None:
    """#6610 (L1): the lock's root is written through a linked ancestor while the claim
    arrives by the resolved path; both meet physically, so the retained owner wins."""
    from apm_cli.integration.same_name_winners import _RANKS, _seed_retained, claim

    real = tmp_path / "real"
    (real / "project" / ".github" / "agents").mkdir(parents=True)
    (tmp_path / "alias").symlink_to(real, target_is_directory=True)
    linked_project = tmp_path / "alias" / "project"
    lock = SimpleNamespace(
        dependencies={"acme/kept": SimpleNamespace(deployed_files=[".github/agents/a.agent.md"])}
    )

    class _Run:
        pass

    run = _Run()
    _RANKS[run] = {"acme/kept": (1, 0), "acme/new": (1, 1)}
    _seed_retained(run, _RANKS[run], set(), lock, linked_project)
    resolved = real.resolve() / "project" / ".github" / "agents" / "a.agent.md"

    assert claim(run, resolved, "acme/new") == "acme/kept"


def test_same_repo_subdirectory_ties_keep_the_lockfile_order() -> None:
    """#6751 review: two transitive packages from subdirectories of one repository tie on
    (depth, repo_url); they keep LockFile.get_all_dependencies() order, never key order."""
    from apm_cli.install.skill_winners import declaration_order

    zeta = _locked("acme/mono", 2, virtual_path="pkgs/zeta", is_virtual=True)
    alpha = _locked("acme/mono", 2, virtual_path="pkgs/alpha", is_virtual=True)
    lock = _lock(zeta, alpha)
    order = declaration_order([], lockfile=lock)
    claims = [
        replace(_claim(row.get_unique_key(), 2, "review"), order=order[row.get_unique_key()])
        for row in (alpha, zeta)
    ]

    canonical = [row.get_unique_key() for row in lock.get_all_dependencies()]
    assert sorted(canonical, key=order.__getitem__) == canonical
    assert select_skill_winners(claims).winner_of("review") == zeta.get_unique_key()


def test_withheld_members_grow_one_set_in_place() -> None:
    """#6751 review: each withheld member is added to one set, never a copy (O(N))."""
    from types import SimpleNamespace

    from apm_cli.install.skill_winners import MemberWriters, SkillWinners, member_write_allowed

    members = frozenset(f"m{index}.md" for index in range(3))
    decision = MemberWriters(
        providers=(("a", members, frozenset({".claude/skills"})), ("b", members, frozenset()))
    )
    integrator = SimpleNamespace(
        skill_winners=SkillWinners(winners={"review": "a"}, tied={"review": ("a", "b")}),
        skill_member_writers={"review": decision},
        skill_tie_withheld=set(),
    )
    withheld = integrator.skill_tie_withheld
    folder = ".claude/skills/review"

    for member in sorted(members):
        assert not member_write_allowed(integrator, f"{folder}/{member}", "b", "review", folder)

    assert integrator.skill_tie_withheld is withheld
    assert withheld == {f"{folder}/{member}" for member in members}


def test_a_reanchor_predicts_the_first_claimant_of_a_same_name_agent(tmp_path, monkeypatch) -> None:
    """#6751 review: a non-skill same-name path (an agent) goes to the package a fresh
    install integrates first (same_name_winners, #6610), never the deepest or last; a
    re-anchor that leaves that winner unchanged carries nothing and refuses nothing."""
    from apm_cli.commands.uninstall.local_reanchor import LocalReanchorPlan
    from apm_cli.commands.uninstall.local_reanchor_writers import carried_writers
    from apm_cli.deps.lockfile import LockedDependency, LockFile

    agent = ".claude/agents/review.md"
    (tmp_path / agent).parent.mkdir(parents=True)
    (tmp_path / agent).write_bytes(b"a's agent\n")
    lock = LockFile()
    lock.add_dependency(LockedDependency(repo_url="acme/a", deployed_files=[agent]))
    lock.add_dependency(LockedDependency(repo_url="acme/b"))
    plan = LocalReanchorPlan(renames={"old": "acme/b"})

    def render(*args, on_package, **kwargs):
        on_package("acme/a", [agent], tmp_path)
        on_package("acme/b", [agent], tmp_path)
        return tmp_path

    monkeypatch.setattr("apm_cli.integration.cleanup._render_locked", render)

    assert carried_writers(lock, plan, tmp_path, str, {"acme/b": 2}) == {}


class _CountingSet(set):
    """A withheld set that counts how often a check walks it."""

    walks = 0

    def __iter__(self):
        type(self).walks += 1
        return super().__iter__()


def test_keeping_a_skipped_member_never_scans_the_withheld_set(tmp_path) -> None:
    """#6693 review: keeping a skipped member is one O(1) membership check through the
    locator codec, never a scan of every withheld path (O(N^2) across N members)."""
    from apm_cli.install.skill_winners import keeps_skipped_member
    from apm_cli.integration.skill_integrator import SkillIntegrator

    root = tmp_path / "project"
    skills = root / ".claude" / "skills" / "review"
    integrator = SkillIntegrator()
    integrator._materialization_session = SimpleNamespace(root=root)
    from apm_cli.integration.targets import KNOWN_TARGETS

    integrator._skill_targets = [KNOWN_TARGETS["claude"]]
    withheld = _CountingSet(
        integrator._skill_path_entry(skills / f"w{index}.md", root) for index in range(50)
    )
    integrator.skill_tie_withheld = withheld
    _CountingSet.walks = 0

    assert not keeps_skipped_member(integrator, skills / "w7.md")
    assert keeps_skipped_member(integrator, skills / "own.md")
    assert _CountingSet.walks == 0


class _CountingMembers(frozenset):
    """A provider's member set that counts membership checks."""

    checks = 0

    def __contains__(self, item) -> bool:
        type(self).checks += 1
        return super().__contains__(item)


def test_resolving_tied_members_costs_no_per_member_provider_scan() -> None:
    """#6693 review: N=3 tied providers each shipping K=4 unique members plus SKILL.md;
    resolving every member's writer is one index lookup each, never a walk over the
    providers (K*N*(N+1)/2 membership checks before)."""
    from apm_cli.install.skill_winners import MemberWriters

    root = ".claude/skills"
    providers = tuple(
        (
            key,
            _CountingMembers({"SKILL.md", *(f"{key}-{index}.md" for index in range(4))}),
            frozenset({root}),
        )
        for key in ("a", "b", "c")
    )
    decision = MemberWriters(providers=providers)
    _CountingMembers.checks = 0

    writers = {
        member: decision.writer(member, root) for _, members, _ in providers for member in members
    }

    assert writers["SKILL.md"] == "a"
    assert all(writers[f"{key}-{index}.md"] == key for key in "abc" for index in range(4))
    assert decision.writer("SKILL.md", ".agents/skills") is None
    assert _CountingMembers.checks == 0


class _CountingRow:
    """A lock row whose deployed_files counts how often a check reads it."""

    reads = 0

    def __init__(self, files) -> None:
        self._files = list(files)

    @property
    def deployed_files(self):
        type(self).reads += 1
        return self._files


@pytest.mark.parametrize("skills", [1, 8])
def test_recorded_skill_owners_cost_one_lock_pass_whatever_the_tied_skills(skills: int) -> None:
    """#6693 review: with K tied skills, honoring the recorded owners reads each lock row
    once, announcing winner changes reads each of its two locks once, and a named install's
    member decision reads each retained provider's row once (was K each)."""
    from types import SimpleNamespace

    from apm_cli.install.skill_winners import (
        SkillWinners,
        announce_winner_changes,
        honor_recorded_winners,
        member_writers,
    )

    names = [f"s{index}" for index in range(skills)]
    rows = {
        key: _CountingRow(f".claude/skills/{name}/SKILL.md" for name in names)
        for key in ("alpha", "beta")
    }
    lock = SimpleNamespace(dependencies=rows, get_dependency=rows.get)
    winners = SkillWinners(
        winners={name: "alpha" for name in names}, tied={name: ("alpha", "beta") for name in names}
    )
    warned: list[str] = []
    _CountingRow.reads = 0

    honor_recorded_winners(winners, lock)
    honored = _CountingRow.reads
    announce_winner_changes(winners, lock, SimpleNamespace(warn=warned.append), committed=lock)

    assert honored == len(rows)
    assert _CountingRow.reads - honored == 2 * len(rows)
    assert warned == []
    announced = _CountingRow.reads
    # A named install reads no tied provider's sources: each keeps what the lock records.
    decided = member_writers(winners, listings={}, lockfile=lock)

    assert _CountingRow.reads - announced == len(rows)
    assert all(decided[name].writer("SKILL.md", ".claude/skills") == "alpha" for name in names)
