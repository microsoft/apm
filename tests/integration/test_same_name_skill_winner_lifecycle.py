"""APMLifecycle: the shallowest declaration wins a same-name skill in every folder (#5832).

PROMISE: P-OWN-skill-layout, P-INV-I1, P-INV-I2 -- when two packages ship a skill with
the same name, the one declared shallowest (ties by dependency id, the resolver's key)
is deployed in every skill folder, the lockfile never records the other package as
deploying those files, one warning names both packages and the winner, and a
re-install writes nothing (source: issue #5832 record 7679517735).
CELL: OP=install,install SRC=git PRIM=skills SCOPE=project TGT=claude+copilot
DEPTH=declared-vs-transitive|equal-depth
"""

from __future__ import annotations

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


def test_a_declared_skill_wins_over_a_transitive_one_in_every_folder(
    tmp_path: Path, apm_binary_path: Path
) -> None:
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

    installed = world.apm(consumer, "install", "--no-policy")

    text = output(installed)
    copies = _review_copies(consumer)
    assert copies, text
    assert all("from tools" in body for body in copies.values()), (copies, text)
    lock = world.lock(consumer)
    tools_files = set(lock_dep(lock, remote_url("tools"))["deployed_files"])
    extras_files = set(lock_dep(lock, remote_url("extras")).get("deployed_files") or ())
    for folder in copies:
        assert folder in tools_files, (folder, tools_files)
        assert not any(path.startswith(folder) for path in extras_files), (folder, extras_files)
    warning = [line for line in installed.stdout.splitlines() if "review" in line and "[!]" in line]
    assert len(warning) == 1, text
    assert "acme/tools" in warning[0] and "acme/extras" in warning[0], warning

    settled = tree_bytes(consumer)
    again = world.apm(consumer, "install", "--no-policy")
    assert tree_bytes(consumer) == settled, output(again)


def test_equal_depth_resolves_by_dependency_id_and_warns(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    beta = _publish(world, "beta", skill=True)
    alpha = _publish(world, "alpha", skill=True)
    consumer = world.consumer(
        "consumer",
        targets=_TARGETS,
        deps=(
            {"git": remote_url("beta"), "ref": beta},
            {"git": remote_url("alpha"), "ref": alpha},
        ),
    )

    installed = world.apm(consumer, "install", "--no-policy")

    copies = _review_copies(consumer)
    assert copies, output(installed)
    assert all("from alpha" in body for body in copies.values()), (copies, output(installed))
    warning = [line for line in installed.stdout.splitlines() if "review" in line and "[!]" in line]
    assert len(warning) == 1, output(installed)
    assert "acme/alpha" in warning[0] and "acme/beta" in warning[0], warning
