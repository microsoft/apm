"""Upgrade from 1.0.0 with ~/.claude linked to a dotfiles folder (#7597).

1.0.0 installs a package whose agent or command links its own guide, at user
scope, while ~/.claude is a link to a folder outside HOME (or, as controls, to a
folder under HOME or no link at all). The first ``apm install -g`` of the
candidate, or a move to the package's next version, rewrites those files in
place in ONE run: never cleaned as stale, never skipped as the user's, their lock
rows kept. Then ``--frozen`` and ``audit --ci`` agree and a rerun is a no-op.
"""

from __future__ import annotations

import os

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios.test_user_scope import (
    _DOTS_ROWS,
    ORG,
    _link_claude,
    _publish_dots_only,
    _said,
    _user_policy_on,
    use_policy,
)
from tests.lifecycle.upgrade.lane import producer_engine

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.upgrade_cell,
    pytest.mark.promise("P-LAW-upgrade.previous_release_state_accepted"),
]

PREVIOUS = "1.0.0"
# Windows keeps refusing writes through a user's linked harness folder
# (path_security.following_user_links), so the linked legs are POSIX-only.
_POSIX_LINKS = pytest.mark.skipif(os.name == "nt", reason="user links are followed on POSIX only")
_NEXT = "Read [the guide](../../docs/guide.md) twice.\n"


def _next_version(world, shape: str) -> str:
    """v1.1.0 of the package: the same files, each primitive saying something new."""
    files = {"apm.yml": "name: p-dots\nversion: 1.1.0\n"}
    if shape == "agents":
        files[".apm/agents/helper.agent.md"] = (
            f"---\nname: helper\ndescription: A helper.\n---\n\n{_NEXT}"
        )
    else:
        files[".apm/prompts/do-it.prompt.md"] = f"---\ndescription: Do it.\n---\n\n{_NEXT}"
    world.services.publish_revision(f"{ORG}/p-dots", files, tag="v1.1.0")
    return f"{ORG}/p-dots#v1.1.0"


@pytest.mark.parametrize("step", ("install", "version-move"))
@pytest.mark.parametrize("shape", ("agents", "commands"))
@pytest.mark.parametrize(
    "dotfiles",
    (
        pytest.param("outside-home", marks=_POSIX_LINKS),
        pytest.param("in-home", marks=_POSIX_LINKS),
        "plain",
    ),
)
def test_the_first_install_after_1_0_0_rewrites_a_linked_claude_in_place(
    lifecycle_world, monkeypatch, dotfiles, shape, step
) -> None:
    world = lifecycle_world
    monkeypatch.delitem(world.env, "CLAUDE_CONFIG_DIR", raising=False)
    use_policy(world, "allow")
    _user_policy_on(world)
    spec = _publish_dots_only(world, shape)
    manifest = world.apm_home / "apm.yml"
    manifest.write_text("name: user\nversion: 1.0.0\ntargets: [claude]\n", encoding="ascii")
    driver.seed_world_homes(world)
    if dotfiles == "plain":
        dots = world.home / ".claude"
    else:
        dots = (
            world.home / "dots" if dotfiles == "in-home" else world.root / "dotfiles"
        ) / "claude"
        _link_claude(world, dots)
    rel = _DOTS_ROWS[shape]
    deployed = world.home / rel

    previous = producer_engine(PREVIOUS)
    first = driver.run(world, ("install", spec), scope="user", entry_point=previous.command)
    assert first.returncode == 0, _said(first)
    assert "](" in deployed.read_text(encoding="ascii"), "1.0.0 deploys the linked file"
    mine = world.home / ".claude" / "mine.md"
    mine.write_bytes(b"# mine\n")

    argv = ("install",) if step == "install" else ("install", _next_version(world, shape))
    upgraded = driver.run(world, argv, scope="user")
    said = _said(upgraded)
    assert upgraded.returncode == 0, said
    assert "Cleaned" not in said and "skipped" not in said, said
    text = deployed.read_text(encoding="ascii")
    real_parent = dots / deployed.parent.name
    modules = os.path.relpath(world.apm_home / "apm_modules", real_parent).replace(os.sep, "/")
    assert f"]({modules}/" in text, text
    assert os.path.isdir(os.path.join(deployed.parent, modules)), modules
    assert ("twice" in text) == (step == "version-move"), text
    lock = world.apm_home / "apm.lock.yaml"
    assert f"{rel}: sha256:" in lock.read_text(encoding="utf-8")
    assert mine.read_bytes() == b"# mine\n"

    frozen = driver.run(world, ("install", "--frozen"), scope="user")
    audited = driver.run(world, ("audit", "--ci"), scope="apm-home")
    assert frozen.returncode == 0, _said(frozen)
    assert audited.returncode == 0, _said(audited)
    assert "kept unchanged" not in _said(frozen), _said(frozen)
    assert "rendered by an older apm" not in _said(audited), _said(audited)
    before = (deployed.read_bytes(), lock.read_bytes())
    rerun = driver.run(world, ("install",), scope="user")
    assert rerun.returncode == 0, _said(rerun)
    assert (deployed.read_bytes(), lock.read_bytes()) == before
