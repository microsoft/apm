"""APMLifecycle: audit replay and uninstall survivors keep the same-name skill winner (#5832).

PROMISE: P-OWN-skill-layout, P-INV-I1, P-INV-I2 -- the one winner-selection owner that
install consumes for a same-name skill (the shallower declaration; equal depths keep
last-writer) is consumed by ``apm audit --ci`` drift replay, fresh and record-served, and by
uninstall survivor reintegration: a collision audits clean, removing the winner hands
every folder to the next-ranked survivor, and removing the loser leaves the winner's
bytes and ownership untouched (source: issue #5832 record 7692520500).
CELL: OP=install,audit,uninstall SRC=git PRIM=skills SCOPE=project TGT=claude+copilot
DEPTH=declared-vs-transitive
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    lock_dep,
    output,
    remote_url,
    skill_md,
    tree_bytes,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-OWN-skill-layout", "P-INV-I1", "P-INV-I2"),
]

_TARGETS = ("claude", "copilot")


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


def _collision(tmp_path: Path, apm_binary_path: Path) -> tuple[MarketplacePackWorld, Path]:
    """Declared ``tools`` and transitive ``extras`` (via ``suite``) both ship skill ``review``."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    extras = _publish(world, "extras", skill=True)
    suite = _publish(world, "suite", skill=False, deps=(("extras", extras),))
    tools = _publish(world, "tools", skill=True)
    consumer = world.consumer(
        "consumer",
        targets=_TARGETS,
        deps=(
            {"git": remote_url("tools"), "ref": tools},
            {"git": remote_url("suite"), "ref": suite},
        ),
    )
    world.apm(consumer, "install", "--no-policy")
    return world, consumer


def _owned_by(consumer: Path, world: MarketplacePackWorld, package: str) -> set[str]:
    return set(lock_dep(world.lock(consumer), f"acme/{package}").get("deployed_files") or ())


def test_a_same_name_skill_collision_audits_clean_fresh_and_record_served(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, consumer = _collision(tmp_path, apm_binary_path)
    copies = _review_copies(consumer)
    assert copies and all("from tools" in body for body in copies.values()), copies
    settled = tree_bytes(consumer, exclude=(".git", ".apm"))

    fresh = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)
    served = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)

    assert fresh.returncode == 0, output(fresh)
    assert "No drift detected" in output(fresh), output(fresh)
    assert served.returncode == 0, output(served)
    assert "No drift detected" in output(served), output(served)
    assert tree_bytes(consumer, exclude=(".git", ".apm")) == settled


def test_uninstalling_the_winner_hands_every_folder_to_the_next_survivor(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, consumer = _collision(tmp_path, apm_binary_path)

    removed = world.apm(consumer, "uninstall", remote_url("tools"), expect=None)

    assert removed.returncode == 0, output(removed)
    copies = _review_copies(consumer)
    assert copies and all("from extras" in body for body in copies.values()), (
        copies,
        output(removed),
    )
    extras_files = _owned_by(consumer, world, "extras")
    assert [folder for folder in copies if folder not in extras_files] == [], extras_files
    audit = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)
    assert audit.returncode == 0, output(audit)


def test_uninstalling_the_loser_leaves_the_winner_untouched(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world, consumer = _collision(tmp_path, apm_binary_path)
    before = _review_copies(consumer)
    tools_files = _owned_by(consumer, world, "tools")

    removed = world.apm(consumer, "uninstall", remote_url("suite"), expect=None)

    assert removed.returncode == 0, output(removed)
    assert _review_copies(consumer) == before
    assert all("from tools" in body for body in before.values()), before
    assert _owned_by(consumer, world, "tools") == tools_files
    audit = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)
    assert audit.returncode == 0, output(audit)


def test_a_replay_that_cannot_prepare_a_later_package_writes_nothing(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """I7: replay prepares every package before the one skill decision and any write.

    tools sorts after extras and suite; with its cached copy and source both gone,
    ``audit --ci`` cannot prepare it. The drift check is skipped and named (the
    contract on main), and the project (deployed skills, lockfile, receipts) is
    byte-identical: no package was written before the one skill decision.
    """
    world, consumer = _collision(tmp_path, apm_binary_path)
    settled = tree_bytes(consumer, exclude=(".git",))
    shutil.rmtree(world.isolated.repository_root / "tools.git")
    # No record-served or cached copy either: replay must materialize tools and cannot.
    shutil.rmtree(world.isolated.repository_root.parent / "cache", ignore_errors=True)
    for cached in (consumer / "apm_modules").rglob("tools"):
        if cached.is_dir() and (cached / "apm.yml").is_file():
            shutil.rmtree(cached)
    cached_view = tree_bytes(consumer, exclude=(".git",))

    audit = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)

    text = " ".join(output(audit).split())
    # The replay cannot prepare tools: drift is skipped and named, as on main.
    assert audit.returncode == 0, text
    assert "drift skipped: install cache not" in " ".join(audit.stdout.split()), text
    assert tree_bytes(consumer, exclude=(".git",)) == cached_view
    assert {k: v for k, v in settled.items() if not k.startswith("apm_modules/")} == {
        k: v for k, v in cached_view.items() if not k.startswith("apm_modules/")
    }
