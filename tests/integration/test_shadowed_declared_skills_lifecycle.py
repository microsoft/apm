"""APMLifecycle: a declared .apm/skills skill a root skills/ set keeps out is named (#5990 S6).

PROMISE: P-INV-I7, P-OWN-skill-layout -- nothing is skipped silently. A dependency with
an apm.yml, ``.apm/skills/declared`` and a root ``skills/other`` keeps the root set 0.40.1
deployed (``other``), and every real integration (a fresh install, a cold ``--frozen``
install, an applied ``apm update``) names ``declared`` once:
``[!] [<package>] declared: root skills/ takes precedence on install; pack publishes
.apm/skills``. A no-op replay stays silent; a shared name, a linked root ``skills/``, a
declared folder without ``SKILL.md``, a dependency whose targets exclude the consumer's
(nothing deployed) and a project's own ``.apm/skills`` print nothing
(source: issue #5990 record 7680285931).
CELL: OP=install|install --frozen|update SRC=git PRIM=skills SCOPE=project TGT=claude
LAYOUT=declared+root|shared-name|linked-root|no-marker|project-self|codex-only
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest

from tests.integration._marketplace_pack_kit import (
    MarketplacePackWorld,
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
    pytest.mark.promise("P-INV-I7", "P-OWN-skill-layout"),
]

_WHY = "root skills/ takes precedence on install; pack publishes .apm/skills"
_LINE = f"declared: {_WHY}"


def _s6_package(root: Path, layout: str = "declared+root") -> Path:
    targets = "targets: [codex]\n" if layout == "codex-only" else ""
    write(root / "apm.yml", f"name: s6pkg\nversion: 1.0.0\ndescription: s6\n{targets}")
    write(root / "skills" / "other" / "SKILL.md", skill_md("other"))
    write(root / "examples" / "demo" / "SKILL.md", skill_md("demo"))
    if layout == "shared-name":
        write(root / ".apm" / "skills" / "other" / "SKILL.md", skill_md("other", "declared copy"))
    elif layout == "no-marker":
        write(root / ".apm" / "skills" / "declared" / "README.md", "not a skill\n")
    else:
        write(root / ".apm" / "skills" / "declared" / "SKILL.md", skill_md("declared"))
    return root


def _consumer(world: MarketplacePackWorld, ref: str) -> Path:
    return world.consumer(
        "s6-consumer", targets=("claude",), deps=({"git": remote_url("s6pkg"), "ref": ref},)
    )


def test_every_real_integration_names_the_declared_skill_the_root_set_keeps_out(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    repository, _ = world.publish("s6pkg", _s6_package(world.isolated.package_root / "s6pkg"))
    consumer = _consumer(world, "main")
    skills = consumer / ".claude" / "skills"

    fresh = world.apm(consumer, "install", "--no-policy")

    text = output(fresh)
    assert text.count(_LINE) == 1, text
    assert re.search(rf"\[!\] \[[^\]]*s6pkg[^\]]*\] {re.escape(_LINE)}", text), text
    assert (skills / "other" / "SKILL.md").is_file(), text
    assert not (skills / "declared").exists(), text
    assert not (skills / "demo").exists(), text

    settled = tree_bytes(consumer)
    replay = world.apm(consumer, "install", "--no-policy")
    assert _WHY not in output(replay), output(replay)
    assert tree_bytes(consumer) == settled

    shutil.rmtree(consumer / "apm_modules")
    frozen = world.apm(consumer, "install", "--frozen", "--no-policy")
    assert output(frozen).count(_LINE) == 1, output(frozen)
    assert (skills / "other" / "SKILL.md").is_file(), output(frozen)
    assert not (skills / "declared").exists(), output(frozen)

    write(repository.worktree / "skills" / "other" / "SKILL.md", skill_md("other", "v2"))
    world.repos.commit(repository, message="bump other")
    updated = world.apm(consumer, "update", "--yes")
    assert output(updated).count(_LINE) == 1, output(updated)
    assert "v2" in (skills / "other" / "SKILL.md").read_text(encoding="utf-8"), output(updated)
    assert not (skills / "declared").exists(), output(updated)


@pytest.mark.parametrize("layout", ["shared-name", "no-marker"])
def test_no_line_when_no_declared_skill_is_kept_out(
    tmp_path: Path, apm_binary_path: Path, layout: str
) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    world.publish("s6pkg", _s6_package(world.isolated.package_root / "s6pkg", layout))
    consumer = _consumer(world, "main")

    installed = world.apm(consumer, "install", "--no-policy")

    assert _WHY not in output(installed), output(installed)
    assert (consumer / ".claude" / "skills" / "other" / "SKILL.md").is_file(), output(installed)


def test_no_line_when_the_root_set_deploys_nothing_for_the_consumers_targets(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """A dependency whose own targets exclude the consumer's deploys nothing: no line (v13)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    world.publish("s6pkg", _s6_package(world.isolated.package_root / "s6pkg", "codex-only"))
    consumer = _consumer(world, "main")

    installed = world.apm(consumer, "install", "--no-policy", expect=None)

    assert installed.returncode == 0, output(installed)
    assert _WHY not in output(installed), output(installed)
    assert not list(consumer.glob(".claude/skills/*/SKILL.md")), output(installed)


def test_a_linked_root_that_deploys_still_names_the_declared_skill(
    tmp_path: Path, apm_binary_path: Path
) -> None:
    """The line prints iff the root set deployed and a declared skill did not (record v13)."""
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    repository, _ = world.publish("s6pkg", _s6_package(world.isolated.package_root / "s6pkg"))
    # The fixture factory refuses a linked source tree; link the root in the repository.
    shutil.move(repository.worktree / "skills", repository.worktree / "real-skills")
    os.symlink("real-skills", repository.worktree / "skills")
    world.repos.commit(repository, message="link the root skills folder")
    consumer = _consumer(world, "main")

    installed = world.apm(consumer, "install", "--no-policy")

    skills = consumer / ".claude" / "skills"
    assert (skills / "other" / "SKILL.md").is_file(), output(installed)
    assert not (skills / "declared").exists(), output(installed)
    assert output(installed).count(_LINE) == 1, output(installed)


def test_a_projects_own_apm_skills_print_no_line(tmp_path: Path, apm_binary_path: Path) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    project = _s6_package(world.isolated.work_root / "self")
    (project / ".claude").mkdir()
    write(project / "apm.yml", "name: self\nversion: 1.0.0\ntargets: [claude]\n")

    installed = world.apm(project, "install", "--no-policy")

    assert _WHY not in output(installed), output(installed)
    assert (project / ".claude" / "skills" / "declared" / "SKILL.md").is_file(), output(installed)


def test_skill_declared_is_refused_without_a_hint(tmp_path: Path, apm_binary_path: Path) -> None:
    world = MarketplacePackWorld.create(tmp_path, apm_binary_path)
    world.publish("s6pkg", _s6_package(world.isolated.package_root / "s6pkg"))
    consumer = world.consumer("s6-consumer", targets=("claude",))

    refused = world.apm(
        consumer,
        "install",
        f"{remote_url('s6pkg')}#main",
        "--skill",
        "declared",
        "--no-policy",
        expect=None,
    )

    assert refused.returncode != 0, output(refused)
    assert _WHY not in output(refused), output(refused)
    assert not (consumer / ".claude" / "skills" / "declared").exists(), output(refused)
