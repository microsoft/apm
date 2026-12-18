"""APMLifecycle: at equal depth the first declared package wins a same-name skill (#6300).

PROMISE: P-LAW-outcome.winner_change_announced_once, P-OWN-skill-layout, P-INV-I1,
P-INV-I2 -- two packages at the same dependency depth that ship a skill with the same
name are processed in manifest declaration order (direct first, transitive in lockfile
order) and the FIRST declared one is deployed in every skill folder and recorded as the
lockfile owner, whatever the resolution or write order (OpenAPM req-pr-003). The first
install that changes a project's winner prints exactly one line naming the skill, the
new winner and the replaced one; a repeat install, an unrelated change and a first
install print none ("once" comes from the prior lock versus the new lock). #5832's
shallower-wins rule is unchanged (source: issue #6300 record 7713333865; oracle design
by QL).
CELL: OP=install,install SRC=git PRIM=skills SCOPE=project TGT=claude+copilot
DEPTH=equal ORDER=alpha-first|beta-first|reordered DRYRUN=no|yes KEYS=1|2
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    lock_dep,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)
from tests.integration.test_same_name_skill_winner_lifecycle import (
    _TARGETS,
    _equal_depth_world,
    _publish,
    _review_copies,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-outcome.winner_change_announced_once",
        "P-OWN-skill-layout",
        "P-INV-I1",
        "P-INV-I2",
    ),
]

_NOTICE = re.compile(
    r"Skill '([^']+)' (?:now deploys|would deploy) from '([^']+)'.*replacing '([^']+)'"
)


def _short(key: str) -> str:
    return key.split("/", 1)[1] if key.count("/") >= 2 else key


def _notices(text: str) -> list[tuple[str, str, str]]:
    """(skill, new winner, replaced) per notice line, keys without their host."""
    return [
        (name, _short(new), _short(old))
        for line in text.splitlines()
        if (match := _NOTICE.search(line))
        for name, new, old in [match.groups()]
    ]


def _owner_of(lock: dict, folder: str) -> list[str]:
    return [
        dep["repo_url"]
        for dep in lock["dependencies"]
        if any(path.startswith(folder) for path in dep.get("deployed_files") or ())
    ]


def _reorder(consumer: Path) -> None:
    """Reverse the declared order of the manifest's apm dependencies."""
    manifest = consumer / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"].reverse()
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _assert_winner(world, consumer: Path, winner: str, loser: str, text: str) -> None:
    copies = _review_copies(consumer)
    assert copies, text
    assert all(f"from {winner}" in body for body in copies.values()), (copies, text)
    lock = world.lock(consumer)
    for folder in copies:
        assert _owner_of(lock, folder) == [f"acme/{winner}"], (folder, text)
    loser_files = set(lock_dep(lock, f"acme/{loser}").get("deployed_files") or ())
    assert not any(path.startswith(folder) for folder in copies for path in loser_files)


@pytest.mark.parametrize(
    ("order", "winner", "loser"),
    [("alpha-first", "alpha", "beta"), ("beta-first", "beta", "alpha")],
)
def test_the_first_declared_package_wins_an_equal_depth_collision(
    tmp_path: Path, apm_binary_path: Path, order: str, winner: str, loser: str
) -> None:
    """Whatever the write order, the first declared package deploys in every folder."""
    world, consumer = _equal_depth_world(tmp_path, apm_binary_path, deeper=False, order=order)

    installed = world.apm(consumer, "install", "--no-policy")

    text = output(installed)
    _assert_winner(world, consumer, winner, loser, text)
    assert _notices(installed.stdout) == [], text  # a first install changes no winner
    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install", "--no-policy")
    assert tree_bytes(consumer) == settled, output(again)


def test_reordering_the_manifest_moves_the_winner_and_announces_it_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL cells 1, 2 and 6: first install silent, the change once, the repeat silent."""
    world, consumer = _equal_depth_world(
        tmp_path, apm_binary_path, deeper=False, order="alpha-first"
    )
    first = world.apm(consumer, "install", "--no-policy")
    assert _notices(first.stdout) == [], output(first)
    _assert_winner(world, consumer, "alpha", "beta", output(first))

    _reorder(consumer)
    changed = world.apm(consumer, "install", "--no-policy")

    text = output(changed)
    assert _notices(changed.stdout) == [("review", "acme/beta", "acme/alpha")], text
    _assert_winner(world, consumer, "beta", "alpha", text)
    repeat = world.apm(consumer, "install", "--no-policy")
    assert _notices(repeat.stdout) == [], output(repeat)


def test_an_unrelated_change_announces_no_winner(tmp_path: Path, apm_binary_path: Path) -> None:
    """QL cell 3: a new unrelated dependency leaves the winner, so no line."""
    world, consumer = _equal_depth_world(
        tmp_path, apm_binary_path, deeper=False, order="alpha-first"
    )
    world.apm(consumer, "install", "--no-policy")
    other = _publish(world, "other", skill=False)
    manifest = consumer / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"].append({"git": remote_url("other"), "ref": other})
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    installed = world.apm(consumer, "install", "--no-policy")

    assert _notices(installed.stdout) == [], output(installed)
    _assert_winner(world, consumer, "alpha", "beta", output(installed))


def test_two_skills_changing_winner_are_announced_once_each(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL cell 4: one line per changed skill, each once."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    shas = {}
    for name in ("alpha", "beta"):
        root = world.isolated.package_root / name
        write(root / "apm.yml", f"name: {name}\nversion: 1.0.0\ndescription: {name}\n")
        for skill in ("review", "lint"):
            write(root / ".apm" / "skills" / skill / "SKILL.md", skill_md(skill, f"from {name}"))
        shas[name] = world.publish(name, root)[1].sha
    deps = tuple({"git": remote_url(name), "ref": shas[name]} for name in ("alpha", "beta"))
    consumer = world.consumer("consumer", targets=_TARGETS, deps=deps)
    world.apm(consumer, "install", "--no-policy")
    _reorder(consumer)

    changed = world.apm(consumer, "install", "--no-policy")

    assert sorted(_notices(changed.stdout)) == [
        ("lint", "acme/beta", "acme/alpha"),
        ("review", "acme/beta", "acme/alpha"),
    ], output(changed)


def test_a_dry_run_names_no_winner_change_and_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL cell 5 (ruled): a dry run does not preview a winner; the real install announces it."""
    world, consumer = _equal_depth_world(
        tmp_path, apm_binary_path, deeper=False, order="alpha-first"
    )
    world.apm(consumer, "install", "--no-policy")
    _reorder(consumer)
    before = tree_bytes(consumer)

    preview = world.apm(consumer, "install", "--no-policy", "--dry-run")

    text = output(preview)
    assert _notices(preview.stdout) == [], text
    assert "same-name skill winners are not previewed" in preview.stdout, text
    assert tree_bytes(consumer) == before, text
    real = world.apm(consumer, "install", "--no-policy")
    assert _notices(real.stdout) == [("review", "acme/beta", "acme/alpha")], output(real)


def test_a_transitive_tie_goes_to_the_first_in_lockfile_order_and_never_flips(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL ruling A (req-pr-003): transitive deps are appended in lockfile order.

    hub declares zeta, then alpha; both ship review at depth 2. The lock orders them
    (depth, repo_url), so alpha writes every copy and zeta's folder is never written.
    A first install announces no winner (#6300 record); a reinstall keeps the winner,
    changes no byte and prints no notice, whatever the fetch order.
    """
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    zeta = _publish(world, "zeta", skill=True)
    alpha = _publish(world, "alpha", skill=True)
    hub = _publish(world, "hub", skill=False, deps=(("zeta", zeta), ("alpha", alpha)))
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=({"git": remote_url("hub"), "ref": hub},)
    )

    installed = world.apm(consumer, "install", "--no-policy")

    text = output(installed)
    assert installed.returncode == 0, text
    _assert_winner(world, consumer, "alpha", "zeta", text)
    assert _notices(installed.stdout) == [], text
    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install", "--no-policy")
    assert tree_bytes(consumer) == settled, output(again)
    _assert_winner(world, consumer, "alpha", "zeta", output(again))
    assert _notices(again.stdout) == [], output(again)


def test_an_existing_project_moves_to_the_first_declared_winner_once(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """QL condition: an existing lock that records the later-declared owner (as the
    last-writer release left it) moves to the first declared once, with the one
    #6300 notice, and then stays put."""
    world, consumer = _equal_depth_world(
        tmp_path, apm_binary_path, deeper=False, order="alpha-first"
    )
    manifest = consumer / "apm.yml"
    declared = manifest.read_text(encoding="utf-8")
    data = yaml.safe_load(declared)
    data["dependencies"]["apm"] = data["dependencies"]["apm"][1:]  # beta only
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    existing = world.apm(consumer, "install", "--no-policy")
    assert existing.returncode == 0, output(existing)
    assert _owner_of(world.lock(consumer), ".claude/skills/review") == ["acme/beta"]

    manifest.write_text(declared, encoding="utf-8")  # alpha declared first, beta's lock
    upgraded = world.apm(consumer, "install", "--no-policy")

    text = output(upgraded)
    assert _notices(upgraded.stdout) == [("review", "acme/alpha", "acme/beta")], text
    _assert_winner(world, consumer, "alpha", "beta", text)
    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install", "--no-policy")
    assert _notices(again.stdout) == [], output(again)
    assert tree_bytes(consumer) == settled, output(again)


def test_uninstalling_an_unrelated_package_keeps_the_first_declared_writer(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """#6662 review: the uninstall survivor rebuild writes each tied member as install
    decides, so beta (declared first) keeps review when gamma leaves."""
    world, consumer = _equal_depth_world(
        tmp_path, apm_binary_path, deeper=False, order="beta-first"
    )
    gamma = _publish(world, "gamma", skill=False)
    manifest = consumer / "apm.yml"
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    data["dependencies"]["apm"].append({"git": remote_url("gamma"), "ref": gamma})
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    installed = world.apm(consumer, "install", "--no-policy")
    _assert_winner(world, consumer, "beta", "alpha", output(installed))

    removed = world.apm(consumer, "uninstall", remote_url("gamma"))

    text = output(removed)
    assert removed.returncode == 0, text
    _assert_winner(world, consumer, "beta", "alpha", text)
    assert _notices(removed.stdout) == [], text
