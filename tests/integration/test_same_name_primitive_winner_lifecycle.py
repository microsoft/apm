"""APMLifecycle: a same-name agent, prompt or instruction keeps one winner on every install (#6610).

PROMISE: P-INV-I1, P-INV-I2 -- when two dependencies ship an agent, a prompt and an
instruction with the same names, every deployed copy comes from one package, the first
install and every later one deploy the same bytes, the lockfile records the files under
that package only and stays byte-identical, and a file APM wrote earlier in the same run
is never reported as an unmanaged local file; the shallower declaration wins, and at
equal depth the first declared wins (source: issue #6610 scope record; OpenAPM req-pr-003).
CELL: OP=install,install,install SRC=git PRIM=agents+prompts+instructions SCOPE=project
TGT=opencode+claude+copilot DEPTH=equal|declared-vs-transitive ORDER=alpha-first|beta-first
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
    output,
    remote_url,
    tree_bytes,
    write,
)

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.requires_apm_binary,
    pytest.mark.promise("P-INV-I1", "P-INV-I2"),
]

_TARGETS = ("opencode", "claude", "copilot")
_UNMANAGED = "not managed by APM"


def _publish(world: MarketplacePackWorld, name: str, *, deps=(), prefix: str = "") -> str:
    root = world.isolated.package_root / name
    lines = [f"name: {name}", "version: 1.0.0", f"description: {name}"]
    if deps:
        lines.append("dependencies:\n  apm:")
        lines += [f"    - git: {remote_url(dep)}\n      ref: {sha}" for dep, sha in deps]
    write(root / "apm.yml", "\n".join(lines) + "\n")
    apm = root / ".apm"
    write(
        apm / "agents" / f"{prefix}reviewer.agent.md",
        f"---\nname: reviewer\ndescription: Reviewer\n---\nSOURCE={name}\n",
    )
    write(
        apm / "prompts" / f"{prefix}deploy.prompt.md",
        f"---\ndescription: Deploy\n---\nSOURCE={name}\n",
    )
    write(
        apm / "instructions" / f"{prefix}style.instructions.md",
        f"---\napplyTo: '**'\ndescription: Style\n---\nSOURCE={name}\n",
    )
    _, commit = world.publish(name, root)
    return commit.sha


def _sources(consumer: Path) -> dict[str, str]:
    """``{deployed path: SOURCE=<package>}`` of every deployed same-name primitive."""
    found: dict[str, str] = {}
    for path in sorted(consumer.rglob("*.md")):
        relative = path.relative_to(consumer)
        if "apm_modules" in relative.parts or relative.parts[0] == "packages":
            continue
        text = path.read_text(encoding="utf-8")
        marks = [line for line in text.splitlines() if line.startswith("SOURCE=")]
        if marks:
            found[relative.as_posix()] = marks[0].removeprefix("SOURCE=")
    return found


def _install(world: MarketplacePackWorld, consumer: Path) -> tuple[str, dict, bytes, dict]:
    result = world.apm(consumer, "install", "--no-policy")
    text = output(result)
    lock = (consumer / "apm.lock.yaml").read_bytes()
    return text, _sources(consumer), lock, tree_bytes(consumer)


def _collision_lines(text: str, path: str) -> list[str]:
    return [line for line in text.splitlines() if f"{path}:" in line and "both ship" in line]


def _assert_one_stable_winner(world: MarketplacePackWorld, consumer: Path) -> tuple[str, str]:
    first_text, first, first_lock, first_tree = _install(world, consumer)
    assert first, first_text
    assert _UNMANAGED not in first_text, first_text
    winners = set(first.values())
    assert len(winners) == 1, (first, first_text)
    for attempt in (1, 2, 3):
        if attempt == 1:
            text, sources, lock, tree = first_text, first, first_lock, first_tree
        else:
            text, sources, lock, tree = _install(world, consumer)
        assert sources == first, (attempt, first, sources, text)
        assert lock == first_lock, (attempt, text)
        assert tree == first_tree, (attempt, text)
        # Every install names each contested path exactly once.
        for path in first:
            assert len(_collision_lines(text, path)) == 1, (attempt, path, text)
    # I3: audit's replay of the lock takes the same decision, so it reports no drift.
    audit = world.apm(consumer, "audit", "--ci", "--no-policy", expect=None)
    assert audit.returncode == 0, output(audit)
    assert tree_bytes(consumer) == first_tree, output(audit)
    return winners.pop(), first_text


@pytest.mark.parametrize("alpha_first", [True, False], ids=["alpha-first", "beta-first"])
def test_equal_depth_same_name_primitives_keep_one_winner(
    tmp_path: Path, apm_binary_path: Path, alpha_first: bool
) -> None:
    """The #6610 G-eq case: alpha and beta, both declared, ship the same names."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = [{"git": remote_url(name), "ref": _publish(world, name)} for name in ("alpha", "beta")]
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=deps if alpha_first else deps[::-1]
    )

    winner, text = _assert_one_stable_winner(world, consumer)

    first, second = ("alpha", "beta") if alpha_first else ("beta", "alpha")
    assert winner == first, text
    named = [line for line in text.splitlines() if "declared first" in line]
    assert named, text
    for line in named:
        kept = line.split("kept ", 1)[1].split("'s", 1)[0]
        assert kept == first or kept.endswith(f"/{first}"), (line, text)
        assert second in line, (line, text)


def test_a_declared_package_keeps_its_same_name_primitives_over_its_dependency(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The #6610 G-tr case: wrapper (declared) depends on alpha; both ship the same names."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    alpha = _publish(world, "alpha")
    wrapper = _publish(world, "wrapper", deps=(("alpha", alpha),))
    consumer = world.consumer(
        "consumer", targets=_TARGETS, deps=({"git": remote_url("wrapper"), "ref": wrapper},)
    )

    winner, text = _assert_one_stable_winner(world, consumer)

    assert winner == "wrapper", text


def test_distinct_names_from_two_packages_deploy_both_without_a_warning(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """Control: no same-name collision, so both packages deploy, nothing is skipped,
    no collision warning prints, and a repeat install changes nothing."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    deps = [
        {"git": remote_url(name), "ref": _publish(world, name, prefix=f"{name}-")}
        for name in ("alpha", "beta")
    ]
    consumer = world.consumer("consumer", targets=_TARGETS, deps=deps)

    text, sources, lock, tree = _install(world, consumer)

    assert set(sources.values()) == {"alpha", "beta"}, (sources, text)
    for name in ("alpha", "beta"):
        assert (consumer / ".opencode" / "agents" / f"{name}-reviewer.md").exists(), text
    for name in ("alpha", "beta"):
        own = [path for path, source in sources.items() if source == name]
        assert all(f"{name}-" in path for path in own), (name, own)
    assert "both ship" not in text and _UNMANAGED not in text and "skipped" not in text, text
    again_text, again, again_lock, again_tree = _install(world, consumer)
    assert (again, again_lock, again_tree) == (sources, lock, tree), again_text
    assert "both ship" not in again_text, again_text
