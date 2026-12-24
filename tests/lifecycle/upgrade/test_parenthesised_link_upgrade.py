"""Upgrade from 1.0.1: a parenthesised link it left as written still verifies (#7906).

PROMISE: P-LAW-upgrade.previous_release_state_accepted -- apm 1.0.1 left a Markdown
link whose target holds parentheses (``manual(v2).context.md``) as written, broken.
After upgrading, ``apm audit --ci`` and ``apm install --frozen`` accept that unchanged
deployment as an earlier render, from every layout the source lookup missed: a Kiro
rule authored at the package root, a Kiro rule with a link in its description, an
agent at the package root or in a nested folder, a subpath or aliased package linking
a document outside ``.apm``, and one target linked twice with two spellings. The
proof reads no package source (source: issue 7906 record).
CONTROLS: the link names another file, the link text changed, an edit outside the
links (each with the lock hash edited to match) and a lock hash mismatch stay drift.
CELL: OP=install,audit SRC=git PRIM=instruction,agent,skill SCOPE=project
TGT=kiro|claude|copilot GATE=policy-on UPGRADE=1.0.1
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.services import ORG
from tests.lifecycle.upgrade.lane import producer_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

PREVIOUS = "1.0.1"
_MANUAL = "# Manual\n"
_CONTEXT = ".apm/context/manual(v2).context.md"


def _said(result) -> str:
    return f"exit={result.returncode}\nstdout={result.stdout!r}\nstderr={result.stderr!r}"


def _rule(body: str, description: str = "A rule.") -> str:
    return f"---\napplyTo: '**'\ndescription: {description}\n---\n\n{body}\n"


def _agent(body: str) -> str:
    return f"---\ndescription: An agent.\n---\n\n{body}\n"


def _skill(name: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: A skill.\n---\n\n{body}\n"


# shape: (target, files under the repository, dependency entry, deployed file, old links)
def _shapes() -> dict[str, tuple]:
    manual = "[the manual]({})"
    return {
        "kiro-root-rule": (
            "kiro",
            {
                "p-rule.instructions.md": _rule("Read " + manual.format(_CONTEXT) + "."),
                _CONTEXT: _MANUAL,
            },
            None,
            ".kiro/steering/p-rule.md",
            [_CONTEXT],
        ),
        "description-link": (
            "kiro",
            {
                ".apm/instructions/p-desc.instructions.md": _rule(
                    "Read " + manual.format("../context/manual(v2).context.md") + ".",
                    description="'See [the guide](../context/guide.md).'",
                ),
                ".apm/context/guide.md": "# Guide\n",
                _CONTEXT: _MANUAL,
            },
            None,
            ".kiro/steering/p-desc.md",
            ["../context/manual(v2).context.md"],
        ),
        "root-agent": (
            "claude",
            {"p-agent.agent.md": _agent("Read " + manual.format(_CONTEXT) + "."), _CONTEXT: _MANUAL},
            None,
            ".claude/agents/p-agent.md",
            [_CONTEXT],
        ),
        "nested-agent": (
            "claude",
            {
                ".apm/agents/team/p-agent.agent.md": _agent(
                    "Read " + manual.format("../../context/manual(v2).context.md") + "."
                ),
                _CONTEXT: _MANUAL,
            },
            None,
            ".claude/agents/p-agent.md",
            ["../../context/manual(v2).context.md"],
        ),
        "subpath": (
            "copilot",
            {
                "packages/child/apm.yml": "name: child\nversion: 1.0.0\n",
                "packages/child/.apm/skills/child-skill/SKILL.md": _skill(
                    "child-skill", "Read [the guide](../../../docs/guide(v2).md)."
                ),
                "packages/child/docs/guide(v2).md": "# Guide\n",
            },
            {"path": "packages/child"},
            ".agents/skills/child-skill/SKILL.md",
            ["../../../docs/guide(v2).md"],
        ),
        "alias": (
            "copilot",
            {
                ".apm/skills/al-skill/SKILL.md": _skill(
                    "al-skill", "Read [the guide](../../../docs/guide(v2).md)."
                ),
                "docs/guide(v2).md": "# Guide\n",
            },
            {"alias": "manual-kit"},
            ".agents/skills/al-skill/SKILL.md",
            ["../../../docs/guide(v2).md"],
        ),
        "two-spellings": (
            "copilot",
            {
                ".apm/skills/two-skill/SKILL.md": _skill(
                    "two-skill",
                    "Read [a](../../context/manual(v2).context.md) and "
                    "[b](../../../.apm/context/manual(v2).context.md).",
                ),
                _CONTEXT: _MANUAL,
            },
            None,
            ".agents/skills/two-skill/SKILL.md",
            ["../../context/manual(v2).context.md", "../../../.apm/context/manual(v2).context.md"],
        ),
    }


def _deploy_with_previous(world, shape: str) -> tuple[Path, list[str]]:
    """Publish *shape*'s package and install it with apm 1.0.1; the deployed file and
    the links 1.0.1 left in it."""
    target, files, extra, deployed_rel, olds = _shapes()[shape]
    slug = f"{ORG}/p-7906-{shape}"
    source = world.root / "src-7906" / shape
    for rel, text in {"apm.yml": f"name: p-7906-{shape}\nversion: 1.0.0\n", **files}.items():
        (source / rel).parent.mkdir(parents=True, exist_ok=True)
        (source / rel).write_text(text, encoding="ascii")
    world.services.publish(slug, source)
    dependency: object = f"{slug}#v1.0.0"
    if extra is not None:
        dependency = {"git": slug, "ref": "v1.0.0", **extra}
    (world.project / "apm.yml").write_text(
        yaml.safe_dump(
            {
                "name": "proj",
                "version": "1.0.0",
                "targets": [target],
                "dependencies": {"apm": [dependency]},
            }
        ),
        encoding="ascii",
    )
    previous = producer_engine(PREVIOUS)
    first = driver.run(world, ("install",), scope="project", entry_point=previous.command)
    assert first.returncode == 0, f"{shape}: {_said(first)}"
    deployed = world.project / deployed_rel
    text = deployed.read_text(encoding="ascii")
    for old in olds:
        assert f"]({old})" in text, f"{shape}: 1.0.1 rewrote {old}: {text!r}"
    return deployed, olds


def _verify(world) -> tuple:
    frozen = driver.run(world, ("install", "--frozen"), scope="project")
    audited = driver.run(world, ("audit", "--ci"), scope="project")
    return frozen, audited


@pytest.mark.parametrize("shape", sorted(_shapes()))
def test_an_unchanged_1_0_1_parenthesised_link_verifies_after_upgrade(
    lifecycle_world, shape
) -> None:
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    deployed, _olds = _deploy_with_previous(world, shape)
    lock = world.project / "apm.lock.yaml"
    written = (lock.read_bytes(), deployed.read_bytes())

    frozen, audited = _verify(world)

    assert frozen.returncode == 0, f"{shape}: {_said(frozen)}"
    assert audited.returncode == 0, f"{shape}: {_said(audited)}"
    assert (lock.read_bytes(), deployed.read_bytes()) == written


def _rehash(world, deployed: Path) -> None:
    """Edit the lock so its recorded hash is the edited file's (the edit is committed)."""
    from apm_cli.utils.content_hash import compute_file_hash

    lock = world.project / "apm.lock.yaml"
    rel = deployed.relative_to(world.project).as_posix()
    locked = lock.read_text(encoding="utf-8")
    hashed = re.search(rf"{re.escape(rel)}: (sha256:[0-9a-f]+)", locked)
    assert hashed, locked
    lock.write_text(locked.replace(hashed.group(1), compute_file_hash(deployed)), encoding="utf-8")


@pytest.mark.parametrize(
    "control", ["other-file", "link-text", "edit-outside-links", "lock-hash-mismatch"]
)
def test_a_changed_earlier_render_stays_drift_after_upgrade(lifecycle_world, control) -> None:
    """Controls: the link names another file of the package, the link text changed,
    or a line was added (each with the lock hash edited to match); or the lock's hash
    no longer matches. ``install --frozen`` and ``audit --ci`` both refuse."""
    world = lifecycle_world
    use_policy(world, "deny-pkg")
    deployed, olds = _deploy_with_previous(world, "nested-agent")
    text = deployed.read_text(encoding="ascii")
    lock = world.project / "apm.lock.yaml"
    if control == "lock-hash-mismatch":
        rel = deployed.relative_to(world.project).as_posix()
        locked = lock.read_text(encoding="utf-8")
        hashed = re.search(rf"{re.escape(rel)}: (sha256:[0-9a-f]+)", locked)
        assert hashed, locked
        lock.write_text(locked.replace(hashed.group(1), "sha256:" + "0" * 64), encoding="utf-8")
    else:
        edited = {
            "other-file": text.replace(olds[0], olds[0].replace("manual(v2)", "other(v2)")),
            "link-text": text.replace("[the manual]", "[the MANUAL]"),
            "edit-outside-links": text + "Edited.\n",
        }[control]
        assert edited != text
        deployed.write_text(edited, encoding="ascii")
        _rehash(world, deployed)

    frozen, audited = _verify(world)

    assert frozen.returncode == 1, f"{control}: {_said(frozen)}"
    assert audited.returncode == 1, f"{control}: {_said(audited)}"
