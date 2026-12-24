"""A Claude guard on every file edit runs on Cursor's Write tool (Cursor MultiEdit matcher).

PROMISE: P-LAW-hooks.translatable_guard_kept -- a ``PreToolUse`` guard on
``Edit|MultiEdit|Write`` covers every file change, as Cursor's ``Write`` tool
does, so it is written for Cursor as a ``preToolUse`` guard on ``Write`` and the
package's other primitives deploy with it.
PROMISE: P-LAW-hooks.untranslatable_fail_closed -- a matcher Cursor cannot
render without widening it (``MultiEdit`` alone, ``Edit|MultiEdit``) or with a
tool Cursor has no equivalent for is refused before any write, and the refusal
names the reason (for an unmapped tool, the tool and the Claude tool names Cursor can
translate).
CELL: OP=install SRC=local PRIM=hook|skill TARGET=cursor SCOPE=project

Every cell runs under an org policy with ``enforcement: block``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from tests.lifecycle import driver
from tests.lifecycle.world import World
from tests.utils.artifact_snapshot import ArtifactSnapshotSet, assert_snapshot_set_unchanged

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise(
        "P-LAW-hooks.translatable_guard_kept", "P-LAW-hooks.untranslatable_fail_closed"
    ),
]

_POLICY = (
    'name: org\nversion: "1.0"\nenforcement: block\n'
    "compilation:\n  target:\n    allow:\n      - cursor\n      - claude\n"
)
_SKILL = "---\nname: edit-notes\ndescription: Notes kept beside the edit guard\n---\n\nRead me.\n"


def _guard_package(world: World, matcher: str) -> Path:
    """A local package with one skill and one ``PreToolUse`` guard on *matcher*."""
    root = world.root / "cursor-matchers" / "t-cursor-guard"
    (root / ".apm" / "hooks").mkdir(parents=True)
    (root / ".apm" / "skills" / "edit-notes").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "apm.yml").write_text("name: t-cursor-guard\nversion: 1.0.0\n", encoding="ascii")
    (root / "scripts" / "check.sh").write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    entry = {"matcher": matcher, "hooks": [{"type": "command", "command": "./scripts/check.sh"}]}
    declared = {"hooks": {"PreToolUse": [entry]}}
    (root / ".apm" / "hooks" / "guard.json").write_text(json.dumps(declared), encoding="ascii")
    (root / ".apm" / "skills" / "edit-notes" / "SKILL.md").write_text(_SKILL, encoding="ascii")
    return root


def _declare(world: World, package: Path) -> None:
    policy = world.root / "org-policy.yml"
    policy.write_text(_POLICY, encoding="utf-8")
    world.env["APM_POLICY_SOURCE"] = str(policy)
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = ["cursor"]
    manifest.setdefault("dependencies", {})["apm"] = [str(package)]
    manifest_path.write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _approve(world: World, package: Path) -> None:
    """Install, then approve the package's hooks so the next install renders them."""
    for argv in (["install"], ["approve", str(package)]):
        result = driver.run(world, argv)
        assert result.returncode == 0, result.stdout + result.stderr


def test_an_every_edit_guard_is_written_as_cursor_write(lifecycle_world: World) -> None:
    world = lifecycle_world
    package = _guard_package(world, "Edit|MultiEdit|Write")
    _declare(world, package)
    _approve(world, package)

    install = driver.run(world, ["install"])

    assert install.returncode == 0, install.stdout + install.stderr
    hooks = json.loads((world.project / ".cursor" / "hooks.json").read_text("utf-8"))["hooks"]
    assert sorted(hooks) == ["preToolUse"], hooks
    assert [entry.get("matcher") for entry in hooks["preToolUse"]] == ["Write"]
    assert (world.project / ".agents" / "skills" / "edit-notes" / "SKILL.md").is_file()
    assert (install.stdout + install.stderr).isascii()
    roots = {"project": world.project, "home": world.home}
    before = ArtifactSnapshotSet.capture(roots)
    again = driver.run(world, ["install"])
    assert again.returncode == 0, again.stdout + again.stderr
    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))


@pytest.mark.parametrize(
    ("matcher", "reason"),
    [
        ("MultiEdit", "Cursor Write requires both Claude Edit and Write alternatives"),
        ("Edit|MultiEdit", "Cursor Write requires both Claude Edit and Write alternatives"),
        (
            "NotebookEdit|Bash",
            "no Cursor tool for 'NotebookEdit'; Claude tool names Cursor can translate: Bash, Read,"
            " Edit, MultiEdit, Write, Grep, Task, WebFetch, WebSearch",
        ),
        ("mcp__x__y", "server-qualified MCP translations are not supported"),
    ],
    ids=["multiedit-alone", "without-write", "unmapped-tool", "mcp-tool"],
)
def test_a_guard_cursor_cannot_render_is_refused_with_its_reason(
    lifecycle_world: World, matcher: str, reason: str
) -> None:
    world = lifecycle_world
    package = _guard_package(world, matcher)
    _declare(world, package)
    _approve(world, package)
    roots = {"project": world.project, "home": world.home}
    before = ArtifactSnapshotSet.capture(roots)

    install = driver.run(world, ["install"])

    assert_snapshot_set_unchanged(before, ArtifactSnapshotSet.capture(roots))
    text = " ".join(f"{install.stdout} {install.stderr}".split())
    assert install.returncode != 0, text
    assert reason in text, text
    assert ("regex, Glob" in text) == matcher.startswith("mcp__"), text
    assert text.isascii(), text
    assert not (world.project / ".cursor" / "hooks.json").exists()
