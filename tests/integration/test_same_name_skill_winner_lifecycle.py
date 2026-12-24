"""APMLifecycle: the shallowest declaration wins a same-name skill in every folder (#5832).

PROMISE: P-OWN-skill-layout, P-INV-I1, P-INV-I2 -- when two packages ship a skill with
the same name at different depths, the one declared shallower is deployed in every
skill folder, the lockfile never records the other package as deploying those files,
one warning names both packages and the winner, and a re-install writes nothing; at
equal depth the first declared package wins (#6300, req-pr-003; source: issue #5832
record 7692520500, issue #6300 record 7713333865; reference/cli/install.md, shared
skill assets).
CELL: OP=install,install,uninstall SRC=git PRIM=skills SCOPE=project TGT=claude+copilot|claude|grok-bot
SELECT=walked-bundle|standalone|targeted-parent|paired|native (issue #5832 record 7698521033)
DEPTH=declared-vs-transitive|equal-depth|equal-depth+deeper ORDER=declared-first|declared-last
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from apm_cli.install.skill_winners import shadowed_skill_message
from apm_cli.integration.targets import KNOWN_TARGETS
from apm_cli.utils.yaml_io import dump_yaml, load_yaml
from tests.integration._marketplace_pack_kit import (
    HOST,
    MarketplacePackWorld,
    lock_dep,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)
from tests.lifecycle import driver, oracles
from tests.utils.lifecycle_state import LifecycleStateSnapshot

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-skill-layout", "P-INV-I1", "P-INV-I2"),
]

_TARGETS = ("claude", "copilot")
_SHADOW = "Skill 'review': kept"


def _publish(world: MarketplacePackWorld, name: str, *, skill: bool, deps=()) -> str:
    root = world.isolated.package_root / name
    lines = [f"name: {name}", "version: 1.0.0", f"description: {name}"]
    if deps:
        lines.append("dependencies:\n  apm:")
        lines += [f"    - git: {remote_url(dep)}\n      ref: {sha}" for dep, sha in deps]
    write(root / "apm.yml", "\n".join(lines) + "\n")
    if skill:
        write(root / ".apm" / "skills" / "review" / "SKILL.md", skill_md("review", f"from {name}"))
    else:
        write(root / ".apm" / "instructions" / f"{name}.instructions.md", f"# {name}\n")
    _, commit = world.publish(name, root)
    return commit.sha


def _review_copies(consumer: Path) -> dict[str, str]:
    return {
        path.parent.relative_to(consumer).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(consumer.glob("**/skills/review/SKILL.md"))
        if "apm_modules" not in path.parts
    }


@pytest.mark.parametrize("declared_first", [True, False], ids=["tools-first", "suite-first"])
def test_a_declared_skill_wins_over_a_transitive_one_in_every_folder(
    tmp_path: Path, apm_binary_path: Path, declared_first: bool
) -> None:
    """The #5832 report: tools (declared) and suite -> extras (depth 2) both ship review."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    extras = _publish(world, "extras", skill=True)
    suite = _publish(world, "suite", skill=False, deps=(("extras", extras),))
    tools = _publish(world, "tools", skill=True)
    deps = (
        {"git": remote_url("tools"), "ref": tools},
        {"git": remote_url("suite"), "ref": suite},
    )
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=deps if declared_first else deps[::-1]
    )

    installed = world.apm(consumer, "install", "--no-policy")

    text = output(installed)
    copies = _review_copies(consumer)
    assert copies, text
    assert all("from tools" in body for body in copies.values()), (copies, text)
    lock = world.lock(consumer)
    tools_files = set(lock_dep(lock, "acme/tools")["deployed_files"])
    extras_files = set(lock_dep(lock, "acme/extras").get("deployed_files") or ())
    for folder in copies:
        assert folder in tools_files, (folder, tools_files)
        assert not any(path.startswith(folder) for path in extras_files), (folder, extras_files)
    # #7075 grouping, at the 1.0.0 warning level (D2): one [!] line names both packages.
    named = [line for line in installed.stdout.splitlines() if "Skill 'review'" in line]
    assert len(named) == 1 and named[0].lstrip().startswith("[!] "), text
    assert _SHADOW in named[0], named
    assert "acme/tools" in named[0] and "acme/extras" in named[0], named

    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install", "--no-policy")
    assert tree_bytes(consumer) == settled, output(again)

    # The verbose detail agrees with the warning: tools wins, extras deploys nothing.
    verbose = world.apm(consumer, "install", "--no-policy", "--verbose")
    detail = output(verbose)
    assert verbose.returncode == 0, detail
    assert tree_bytes(consumer) == settled, detail
    lines = (verbose.stdout + verbose.stderr).splitlines()
    shadowed = [line for line in lines if "Skill 'review': kept" in line]
    assert len(shadowed) == 1, detail
    assert "acme/extras" in shadowed[0] and "acme/tools" in shadowed[0], shadowed
    for line in lines:
        if "acme/extras" in line and "review" in line and line not in shadowed:
            assert "not deployed" in line or "skipped" in line, (line, detail)


@pytest.mark.parametrize(
    ("target", "selected", "standalone"),
    [
        pytest.param("claude", True, False, id="selected-walked-bundle"),
        pytest.param("grok-bot", False, False, id="retained-workflow"),
        pytest.param("claude", True, True, id="selected-apm-subskills"),
    ],
)
def test_direct_skill_survives_bundle_selection_and_targeted_install(
    tmp_path: Path, apm_binary_path: Path, target: str, selected: bool, standalone: bool
) -> None:
    """A selected child or a reinstall of just its parent cannot displace a direct skill."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    extras = world.isolated.package_root / "extras"
    if standalone:
        write(extras / "apm.yml", "name: extras\nversion: 1.0.0\n")
    source = extras / ".apm" if standalone else extras
    write(source / "skills/review/SKILL.md", skill_md("review", "from extras"))
    child = world.publish("extras", extras)[1].sha
    suite = world.isolated.package_root / "suite"
    write(
        suite / "apm.yml",
        "name: suite\nversion: 1.0.0\ndescription: suite\ndependencies:\n  apm:\n"
        f"    - git: {remote_url('extras')}\n      ref: {child}\n"
        + ("      skills: [review]\n" if selected else ""),
    )
    write(suite / ".apm/skills/unique/SKILL.md", skill_md("unique", "from suite"))
    parent = world.publish("suite", suite)[1].sha
    tools = _publish(world, "tools", skill=True)
    project = world.consumer(
        "consumer",
        targets=(target,),
        deps=(
            {"git": remote_url("tools"), "ref": tools},
            {"git": remote_url("suite"), "ref": parent},
        ),
    )
    env = dict(world.env, COLUMNS="240")
    if driver.selected_driver() == "engine":
        env["PYTHONPATH"] += os.pathsep + str(Path(__file__).resolve().parents[2] / "src")
    lane = SimpleNamespace(project=project, env=env)
    folder = KNOWN_TARGETS[target].skills_rel_root + "/review"
    path = folder + "/SKILL.md"
    owner = f"{HOST}/acme/tools"
    content = skill_md("review", "from tools").encode()
    digest = "sha256:" + hashlib.sha256(content).hexdigest()
    repeat = ("install",) if selected else ("install", f"{remote_url('suite')}#{parent}")
    for first, args in ((True, ("install",)), (False, repeat)):
        before = LifecycleStateSnapshot.capture(project, targets=(target,))
        result = driver.run(lane, args)
        after = LifecycleStateSnapshot.capture(project, targets=(target,))
        assert result.returncode == 0, output(result)
        oracles.check_output(result, oracles.operation_for(args))
        lock = world.lock(project)
        direct, deeper = lock_dep(lock, "acme/tools"), lock_dep(lock, "acme/extras")
        assert direct.get("depth", 1) == 1 and deeper["depth"] == 2
        assert (deeper.get("skill_subset") or []) == (["review"] if selected else [])
        assert (project / path).read_bytes() == content, output(result)
        assert set(direct["deployed_files"]) == {folder, path}
        assert direct["deployed_file_hashes"] == {path: digest}
        assert not deeper.get("deployed_files") and not deeper.get("deployed_file_hashes")
        rows = [row for row in lock["deployments"] if row["value"] in (folder, path)]
        assert sorted(row["value"] for row in rows) == [folder, path]
        assert all(row["owners"] == [owner] and row["active_owner"] == owner for row in rows)
        assert {row["value"]: row["content_hash"] for row in rows} == {folder: None, path: digest}
        if first or not selected:
            # #7075 grouping, at the 1.0.0 warning level (D2): one [!] line naming
            # kept and skipped.
            named = [line for line in result.stdout.splitlines() if "Skill 'review'" in line]
            assert len(named) == 1 and named[0].lstrip().startswith("[!] "), output(result)
            assert all(s in named[0] for s in ("acme/extras", owner, "kept", "skipped"))
        if not first:
            assert after == before

    uninstall = ("uninstall", remote_url("tools"))
    removed = driver.run(lane, uninstall)
    assert removed.returncode == 0, output(removed)
    oracles.check_output(removed, oracles.operation_for(uninstall))
    restored = LifecycleStateSnapshot.capture(project, targets=(target,))
    assert restored.lockfile_bytes != after.lockfile_bytes
    assert (project / path).read_bytes() == skill_md("review", "from extras").encode()
    lock = world.lock(project)
    assert set(lock_dep(lock, "acme/extras")["deployed_files"]) == {folder, path}
    assert {row["repo_url"] for row in lock["dependencies"]} == {"acme/suite", "acme/extras"}
    assert {
        row["value"]: row["owners"] for row in lock["deployments"] if row["value"] in (folder, path)
    } == {folder: [f"{HOST}/acme/extras"], path: [f"{HOST}/acme/extras"]}


def _skill_lane(world: MarketplacePackWorld, project: Path) -> SimpleNamespace:
    env = dict(world.env, COLUMNS="240")
    if driver.selected_driver() == "engine":
        env["PYTHONPATH"] += os.pathsep + str(Path(__file__).resolve().parents[2] / "src")
    return SimpleNamespace(project=project, env=env)


def _assert_skill_owner(project: Path, lock: dict, target: str, name: str, package: str) -> None:
    folder = KNOWN_TARGETS[target].skills_rel_root + "/" + name
    path = folder + "/SKILL.md"
    content = skill_md(name, f"from {package}").encode()
    digest = "sha256:" + hashlib.sha256(content).hexdigest()
    assert (project / path).read_bytes() == content
    owner = f"{HOST}/acme/{package}"
    rows = [row for row in lock["deployments"] if row["value"] in (folder, path)]
    assert len(rows) == 2 and all(
        r["owners"] == [owner] and r["active_owner"] == owner for r in rows
    )
    assert {r["value"]: r["content_hash"] for r in rows} == {folder: None, path: digest}
    for dep in lock["dependencies"]:
        expected = dep["repo_url"] == f"acme/{package}"
        assert set(dep.get("deployed_files") or ()) & {folder, path} == (
            {folder, path} if expected else set()
        )
        assert (dep.get("deployed_file_hashes") or {}).get(path) == (digest if expected else None)


@pytest.mark.parametrize("paired", [False, True], ids=["empty-projection", "inactive-pairing"])
def test_only_an_eligible_skill_source_can_shadow_a_deeper_provider(
    tmp_path: Path, apm_binary_path: Path, paired: bool
) -> None:
    """Tools selects review only for inactive Copilot. Only extras can deploy it to Claude."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    tools = world.isolated.package_root / "tools"
    write(tools / ".apm/skills/lint/SKILL.md", skill_md("lint", "from tools"))
    direct = _publish(world, "tools", skill=True)
    extras = _publish(world, "extras", skill=True)
    suite = world.isolated.package_root / "suite"
    manifest = (
        "name: suite\nversion: 1.0.0\ndependencies:\n  apm:\n"
        f"    - git: {remote_url('extras')}\n      ref: {extras}\n"
    )
    if paired:
        manifest += (
            f"    - git: {remote_url('tools')}\n      ref: {direct}\n"
            "      skills: [lint]\n      targets: [claude]\n"
        )
    write(suite / "apm.yml", manifest)
    write(suite / ".apm/skills/unique/SKILL.md", skill_md("unique", "from suite"))
    parent = world.publish("suite", suite)[1].sha
    other = _publish(world, "other", skill=False)
    project = world.consumer(
        "consumer",
        targets=("claude",),
        deps=(
            {
                "git": remote_url("tools"),
                "ref": direct,
                "skills": ["review"],
                "targets": ["copilot"],
            },
            {"git": remote_url("suite"), "ref": parent},
            {"git": remote_url("other"), "ref": other},
        ),
    )
    lane = _skill_lane(world, project)
    for args in (
        ("install",),
        ("audit", "--ci"),
        ("audit", "--ci"),
        ("uninstall", remote_url("other")),
        ("install",),
    ):
        before = LifecycleStateSnapshot.capture(project, targets=("claude",))
        result = driver.run(lane, args)
        assert result.returncode == 0, output(result)
        oracles.check_output(result, oracles.operation_for(args))
        after = LifecycleStateSnapshot.capture(project, targets=("claude",))
        lock = world.lock(project)
        assert lock_dep(lock, "acme/extras")["depth"] == 2
        assert bool(lock_dep(lock, "acme/tools").get("subset_pairings")) is paired
        # Non-vacuous (#7075): the absent phrase is the shadow line's own opening.
        assert shadowed_skill_message("review", ("acme/x",), ["acme/y"])[0].startswith(_SHADOW)
        assert _SHADOW not in output(result), output(result)
        _assert_skill_owner(project, lock, "claude", "review", "extras")
        if paired:
            _assert_skill_owner(project, lock, "claude", "lint", "tools")
        if args[0] == "audit":
            assert "No drift detected" in output(result)
            assert after == before
        elif args[0] == "uninstall":
            assert "acme/other" not in {dep["repo_url"] for dep in lock["dependencies"]}
        elif before.lockfile_bytes is not None:
            assert after == before


@pytest.mark.parametrize(
    ("removed", "owner"),
    [
        pytest.param("suite", "tools", id="deeper-leaves"),
        pytest.param("tools", "extras", id="winner-leaves"),
    ],
)
def test_removing_a_same_name_provider_leaves_the_skill_install_would_deploy(
    tmp_path: Path, apm_binary_path: Path, removed: str, owner: str
) -> None:
    """tools (declared) and suite -> extras (depth 2) both ship review. Removing the deeper
    provider keeps tools' copy untouched; removing the winner hands review to extras, as a
    fresh install of what remains would. Either way a re-install writes nothing."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    extras = _publish(world, "extras", skill=True)
    suite = _publish(world, "suite", skill=False, deps=(("extras", extras),))
    tools = _publish(world, "tools", skill=True)
    project = world.consumer(
        "consumer",
        targets=_TARGETS,
        deps=(
            {"git": remote_url("tools"), "ref": tools},
            {"git": remote_url("suite"), "ref": suite},
        ),
    )
    lane = _skill_lane(world, project)
    for args in (("install",), ("uninstall", remote_url(removed)), ("install",), ("audit", "--ci")):
        before = LifecycleStateSnapshot.capture(project, targets=_TARGETS)
        result = driver.run(lane, args)
        assert result.returncode == 0, output(result)
        oracles.check_output(result, oracles.operation_for(args))
        after = LifecycleStateSnapshot.capture(project, targets=_TARGETS)
        lock = world.lock(project)
        if args[0] == "install" and before.lockfile_bytes is None:
            for target in _TARGETS:
                _assert_skill_owner(project, lock, target, "review", "tools")
            continue
        repos = {dep["repo_url"] for dep in lock["dependencies"]}
        assert f"acme/{removed}" not in repos
        assert ("acme/extras" in repos) is (removed != "suite")
        for target in _TARGETS:
            _assert_skill_owner(project, lock, target, "review", owner)
        if args[0] != "uninstall":
            assert after == before


def test_shadowed_native_root_keeps_uncontested_children(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    root = world.isolated.package_root / "review"
    write(root / "SKILL.md", skill_md("review", "from review"))
    write(root / ".apm/skills/lint/SKILL.md", skill_md("lint", "from review"))
    child = world.publish("review", root)[1].sha
    suite = _publish(world, "suite", skill=False, deps=(("review", child),))
    tools = _publish(world, "tools", skill=True)
    project = world.consumer(
        "consumer",
        targets=_TARGETS,
        deps=(
            {"git": remote_url("tools"), "ref": tools},
            {"git": remote_url("suite"), "ref": suite},
        ),
    )
    lane = _skill_lane(world, project)
    for args in (("install",), ("install",), ("audit", "--ci")):
        before = LifecycleStateSnapshot.capture(project, targets=_TARGETS)
        result = driver.run(lane, args)
        assert result.returncode == 0, output(result)
        oracles.check_output(result, oracles.operation_for(args))
        after = LifecycleStateSnapshot.capture(project, targets=_TARGETS)
        lock = world.lock(project)
        assert lock_dep(lock, "acme/review")["depth"] == 2
        for target in _TARGETS:
            _assert_skill_owner(project, lock, target, "review", "tools")
            _assert_skill_owner(project, lock, target, "lint", "review")
        if before.lockfile_bytes is not None:
            assert after == before


def _equal_depth_world(tmp_path: Path, apm_binary_path: Path, *, deeper: bool, order: str):
    """alpha and beta (both declared) ship review; with *deeper*, suite -> extras ships it too."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    alpha = _publish(world, "alpha", skill=True)
    beta = _publish(world, "beta", skill=True)
    deps = [
        {"git": remote_url("alpha"), "ref": alpha},
        {"git": remote_url("beta"), "ref": beta},
    ]
    if deeper:
        extras = _publish(world, "extras", skill=True)
        suite = _publish(world, "suite", skill=False, deps=(("extras", extras),))
        deps.insert(
            0 if order == "deeper-first" else len(deps), {"git": remote_url("suite"), "ref": suite}
        )
    if order == "beta-first":
        deps.reverse()
    return world, world.consumer("consumer", targets=_TARGETS, deps=tuple(deps))


@pytest.mark.parametrize(
    ("order", "winner", "loser"),
    [("alpha-first", "alpha", "beta"), ("beta-first", "beta", "alpha")],
)
def test_an_equal_depth_collision_goes_to_the_first_declared_package(
    tmp_path: Path, apm_binary_path: Path, order: str, winner: str, loser: str
) -> None:
    """Equal depth follows req-pr-003 (#6300): the first declared package writes the skill.

    No copy is replaced and nothing is announced on a first install; the loser's
    folder is never written.
    """
    world, consumer = _equal_depth_world(tmp_path, apm_binary_path, deeper=False, order=order)

    installed = world.apm(consumer, "install", "--no-policy")

    text = output(installed)
    assert installed.returncode == 0, text
    assert "replaced by a different package" not in installed.stdout, text
    assert "see #6300" not in text, text
    copies = _review_copies(consumer)
    assert copies, text
    assert all(f"from {winner}" in body for body in copies.values()), (copies, text)
    lock = world.lock(consumer)
    winner_files = set(lock_dep(lock, f"acme/{winner}")["deployed_files"])
    loser_files = set(lock_dep(lock, f"acme/{loser}").get("deployed_files") or ())
    for folder in copies:
        assert folder in winner_files, (folder, winner_files)
        assert not any(path.startswith(folder) for path in loser_files), (folder, loser_files)


@pytest.mark.parametrize("order", ["deeper-first", "deeper-last"])
def test_a_deeper_skill_loses_to_an_equal_depth_tie_in_every_order(
    tmp_path: Path, apm_binary_path: Path, order: str
) -> None:
    """A transitive copy never wins, even against a tie; the tie goes to the first declared."""
    world, consumer = _equal_depth_world(tmp_path, apm_binary_path, deeper=True, order=order)

    installed = world.apm(consumer, "install", "--no-policy")

    text = output(installed)
    copies = _review_copies(consumer)
    assert copies, text
    assert all("from alpha" in body for body in copies.values()), (copies, text)
    lock = world.lock(consumer)
    extras_files = set(lock_dep(lock, "acme/extras").get("deployed_files") or ())
    alpha_files = set(lock_dep(lock, "acme/alpha")["deployed_files"])
    for folder in copies:
        assert folder in alpha_files, (folder, alpha_files)
        assert not any(path.startswith(folder) for path in extras_files), (folder, extras_files)
    shadowed = [line for line in installed.stdout.splitlines() if "Skill 'review': kept" in line]
    assert len(shadowed) == 1, text
    assert all(name in shadowed[0] for name in ("acme/extras", "acme/alpha")), shadowed
    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install", "--no-policy")
    assert tree_bytes(consumer) == settled, output(again)


def _publish_skill(world: MarketplacePackWorld, name: str, skill: str, title: str = "") -> str:
    root = world.isolated.package_root / name
    write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\ndescription: {name}\n")
    body = skill_md(title or skill, f"from {name}")
    write(root / ".apm" / "skills" / skill / "SKILL.md", body)
    _, commit = world.publish(name, root)
    return commit.sha


_RENAMED_TIE = "Rename one skill to keep both."


@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param("Review", "review", id="case-variant"),
        pytest.param("review", "review", id="same-name"),
        pytest.param("Review", "other", id="distinct"),
    ],
)
def test_skills_that_deploy_under_one_name_warn_once_and_the_first_declared_wins(
    tmp_path: Path, apm_binary_path: Path, first: str, second: str
) -> None:
    """#7083: alpha ships skill `Review`, beta `review`; both deploy as folder `review`.

    The install that creates the tie prints one [!] line naming both source names,
    both packages, the kept one and the fix; the first declared wins (req-pr-003). A
    repeat install says nothing. A same-name tie stays silent, as on 1.0.0 (#6300),
    and distinct names (`Review`, `other`) deploy both with no warning. Uninstalling
    the winner deploys the other package's copy.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    alpha = _publish_skill(world, "alpha", first)
    beta = _publish_skill(world, "beta", second)
    deps = (
        {"git": remote_url("alpha"), "ref": alpha},
        {"git": remote_url("beta"), "ref": beta},
    )
    consumer = world.consumer("consumer", targets=_TARGETS, deps=deps)

    installed = world.apm(consumer, "install")

    text = output(installed)
    warned = [line for line in installed.stdout.splitlines() if _RENAMED_TIE in line]
    # One [!] in total for a renamed tie (the grouped same-name line never repeats it).
    bangs = [line for line in installed.stdout.splitlines() if "[!]" in line]
    if second in (first, "other"):
        assert not bangs, text
    else:
        assert len(warned) == 1 and bangs == warned, text
        line = " ".join(warned[0].split())
        assert line.startswith("[!] "), line
        alpha_label, beta_label = f"{HOST}/acme/alpha", f"{HOST}/acme/beta"
        for fact in (f"'Review' (from '{alpha_label}')", f"'review' (from '{beta_label}')"):
            assert fact in line, line
        assert "both deploy as skill 'review', so one folder cannot hold both" in line, line
    copies = _review_copies(consumer)
    assert set(copies) == {".agents/skills/review", ".claude/skills/review"}, (copies, text)
    assert all("from alpha" in body for body in copies.values()), (copies, text)
    if second == "other":  # no tie: beta's skill deploys under its own name
        others = sorted(consumer.glob("*/skills/other/SKILL.md"))
        assert [path.parent.parent.parent.name for path in others] == [".agents", ".claude"]
        assert all("from beta" in path.read_text(encoding="utf-8") for path in others), text
        return
    lock = world.lock(consumer)
    assert not lock_dep(lock, "acme/beta").get("deployed_files"), lock

    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install")
    assert _RENAMED_TIE not in again.stdout, output(again)
    assert tree_bytes(consumer) == settled, output(again)
    # A new, unrelated dependency rewrites the lock but creates no tie: still silent.
    gamma = _publish(world, "gamma", skill=False)
    manifest = load_yaml(consumer / "apm.yml")
    manifest["dependencies"]["apm"].append({"git": remote_url("gamma"), "ref": gamma})
    dump_yaml(manifest, consumer / "apm.yml")
    widened = world.apm(consumer, "install")
    assert lock_dep(world.lock(consumer), "acme/gamma"), output(widened)
    assert _RENAMED_TIE not in widened.stdout, output(widened)
    assert _review_copies(consumer) == copies, output(widened)

    removed = world.apm(consumer, "uninstall", remote_url("alpha"))
    copies = _review_copies(consumer)
    assert set(copies) == {".agents/skills/review", ".claude/skills/review"}, output(removed)
    assert all("from beta" in body for body in copies.values()), (copies, output(removed))
    assert _RENAMED_TIE not in removed.stdout, output(removed)


def test_installing_a_package_whose_skill_deploys_under_an_installed_name_warns_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7083: alpha (`Review`) is installed; `apm install <beta>` adds beta (`review`).

    That targeted install creates the tie, so it prints the one [!] line naming both
    source names and packages, though alpha is not reinstalled; alpha's copy stays.
    A later full install says nothing.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    alpha = _publish_skill(world, "alpha", "Review")
    beta = _publish_skill(world, "beta", "review")
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=({"git": remote_url("alpha"), "ref": alpha},)
    )
    first = world.apm(consumer, "install")
    assert "[!]" not in first.stdout, output(first)

    added = world.apm(consumer, "install", f"{remote_url('beta')}#{beta}")

    text = output(added)
    bangs = [" ".join(line.split()) for line in added.stdout.splitlines() if "[!]" in line]
    assert len(bangs) == 1 and _RENAMED_TIE in bangs[0], text
    for fact in (f"'Review' (from '{HOST}/acme/alpha')", f"'review' (from '{HOST}/acme/beta')"):
        assert fact in bangs[0], bangs
    copies = _review_copies(consumer)
    assert set(copies) == {".agents/skills/review", ".claude/skills/review"}, (copies, text)
    assert all("from alpha" in body for body in copies.values()), (copies, text)
    assert not lock_dep(world.lock(consumer), "acme/beta").get("deployed_files"), text

    again = world.apm(consumer, "install")
    assert "[!]" not in again.stdout, output(again)


def test_a_renamed_tie_names_untrusted_folder_names_on_one_escaped_line(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#7083: skill folder names are package content. alpha ships `Re<ESC>view`, beta
    `re<LF>view`; both deploy as `review`. The one [!] line shows each name escaped
    (`Re?view`, `re?view`): no raw ESC or BEL, and the newline cannot forge a line."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    try:
        alpha = _publish_skill(world, "alpha", "Re\x1bview", title="review")
        beta = _publish_skill(world, "beta", "re\nview", title="review")
    except OSError as error:  # a file system that refuses control bytes in names
        pytest.skip(f"control bytes in folder names refused here: {error}")
    deps = (
        {"git": remote_url("alpha"), "ref": alpha},
        {"git": remote_url("beta"), "ref": beta},
    )
    consumer = world.consumer("consumer", targets=_TARGETS, deps=deps)

    installed = world.apm(consumer, "install")

    said = installed.stdout + installed.stderr
    assert "\x1b" not in said and "\x07" not in said, repr(said)
    bangs = [line for line in installed.stdout.splitlines() if "[!]" in line]
    assert len(bangs) == 1 and _RENAMED_TIE in bangs[0], said
    line = " ".join(bangs[0].split())
    assert f"'Re?view' (from '{HOST}/acme/alpha')" in line, line
    assert f"'re?view' (from '{HOST}/acme/beta')" in line, line
    assert not [row for row in said.splitlines() if row.lstrip().startswith("view'")], said
