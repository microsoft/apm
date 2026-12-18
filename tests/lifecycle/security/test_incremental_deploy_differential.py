"""Install after any input change equals a fresh full deploy of the same inputs (lane C).

PROMISE: P-INV-I1 -- the lock (the deployment ledger) matches what is deployed;
P-INV-I4 -- a stricter policy or a withdrawn approval never leaves an executable
deployed; P-LAW-ownership.preserve_unowned -- a user's file at a managed path
and a destination that leaves the project are never written through
(source: tests/lifecycle/oracles.py, install/exec_gate.py, utils/path_security.py).

Differential oracle for an incremental deploy ("deploy only what changed vs the
lockfile"): an incremental world converges, takes one change and runs
``apm install``; a fresh world receives the same final inputs (package source,
apm.yml, org policy, the user's approval store) and runs ``apm install`` once.
Their project and HOME bytes and their lock (identity fields normalized) must
match. Two changes have no fresh equivalent (a user's edit, a symlinked
destination): there the edited path keeps the user's bytes or the outside tree
is untouched, and everything else still equals the fresh deploy.

Retiring APM's last entry from a config file deletes it only when nothing else
is in it (#4852); a config file that also holds the user's own entries or keys
stays, with only APM's entries removed.

The change table and the state oracle live in tests/lifecycle/scenarios/_deploy_diff.py,
shared with the engine parity suite (one lane C oracle).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.lifecycle import driver
from tests.lifecycle.scenarios._deploy_diff import (
    CHANGES,
    HOME_CACHES,
    SKILL_PATH,
    comparable,
    converge,
    diff,
    digest,
    set_inputs,
    symlink_destination,
)
from tests.lifecycle.world import World
from tests.lifecycle.world.clone import clone

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I1", "P-INV-I4", "P-LAW-ownership.preserve_unowned"),
]

# kept_edit_message (integration/base_integrator.py): the entry, then why it was kept.
_KEPT = re.compile(r"c-alpha.*(modified since APM deployed it|may hold local edits)")


def _install(world: World):
    return driver.run(world, ("install",))


def _same_user_file(incremental: World, fresh: World) -> None:
    """The fresh twin holds the same user-written bytes at the managed path."""
    target = fresh.project / SKILL_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes((incremental.project / SKILL_PATH).read_bytes())


def _same_symlink(incremental: World, fresh: World) -> None:
    del incremental
    (fresh.project / SKILL_PATH).parent.mkdir(parents=True, exist_ok=True)
    symlink_destination(fresh)


# Puts the same user-made on-disk state into the fresh twin before its install.
_PRE_PLACE = {
    "user-edited-deployed-file": _same_user_file,
    "symlinked-destination": _same_symlink,
}


def _carry_clone_state(incremental: World, fresh: World) -> None:
    """The fresh twin keeps the clone's saved overlay state, never its deployed files.

    Clone state is an input like the approval store: the developer's saved choice
    (and its once-per-clone hints) decide the personal set. A harness that leaves the
    team does not join that set on its own (T13: APM's leftovers never become a
    personal signal); the printed ``apm targets add NAME --local`` hint is the
    developer's choice (#6608, QL rule (e)). The receipt it holds is bound to the
    incremental clone's identity, so the fresh twin never inherits its files.
    """
    state = incremental.project / ".git" / "apm" / "harness-overlay.json"
    if state.is_file() and (fresh.project / ".git").is_dir():
        carried = fresh.project / ".git" / "apm" / state.name
        carried.parent.mkdir(mode=0o700, exist_ok=True)
        carried.write_bytes(state.read_bytes())


@pytest.mark.parametrize("change", sorted(CHANGES))
def test_install_after_a_change_equals_a_fresh_deploy(
    lifecycle_template: World, tmp_path: Path, change: str
) -> None:
    spec = CHANGES[change]
    incremental = clone(lifecycle_template, tmp_path / "incremental")
    fresh = clone(lifecycle_template, tmp_path / "fresh")
    incremental.services.reset()
    fresh.services.reset()

    converge(incremental, spec.start)
    exempt = spec.apply(incremental)
    user_bytes = outside = None
    if change == "user-edited-deployed-file":
        user_bytes = (incremental.project / SKILL_PATH).read_bytes()
    if change == "symlinked-destination":
        outside = digest(incremental.root / "outside-skill", (), incremental)
    held = _raw(incremental)
    after = _install(incremental)

    # The fresh twin: the same final inputs, the user's approval store included, no history.
    set_inputs(fresh, spec.end)
    config = incremental.apm_home / "config.json"
    if config.is_file():
        text = config.read_text(encoding="utf-8").replace(str(incremental.root), str(fresh.root))
        (fresh.apm_home / "config.json").write_text(text, encoding="utf-8")
    _carry_clone_state(incremental, fresh)
    pre_place = _PRE_PLACE.get(change)
    if pre_place is not None:
        pre_place(incremental, fresh)
    fresh_held = _raw(fresh)
    reference = _install(fresh)

    evidence = (
        f"\n--- incremental install\n{after.stdout}{after.stderr}"
        f"\n--- fresh install\n{reference.stdout}{reference.stderr}"
    )
    if pre_place is None:
        assert after.returncode == reference.returncode == 0, evidence
    else:
        _assert_user_state_preserved(change, (incremental, after), (fresh, reference), evidence)
        if change == "symlinked-destination":
            for world in (incremental, fresh):
                assert digest(world.root / "outside-skill", (), world) == outside, (
                    "install wrote through a symlinked destination" + evidence
                )
        if user_bytes is not None:
            for world in (incremental, fresh):
                assert (world.project / SKILL_PATH).read_bytes() == user_bytes, (
                    "install overwrote the user's file at a managed path" + evidence
                )
        # A refused install keeps every byte it found (I7), on either twin.
        if after.returncode != 0:
            assert _raw(incremental) == held, "a refused install changed state" + evidence
        if reference.returncode != 0:
            assert _raw(fresh) == fresh_held, "a refused fresh install changed state" + evidence
        if after.returncode != 0 or reference.returncode != 0:
            return
    problems = diff(
        comparable(incremental, exempt), comparable(fresh, exempt), (incremental, fresh)
    )
    assert not problems, f"{change}: incremental != fresh deploy\n" + "\n".join(problems) + evidence


def _raw(world: World) -> dict[str, dict[str, str]]:
    return {
        "project": digest(world.project, (".git",), world),
        "home": digest(world.home, HOME_CACHES, world),
    }


def _said(result) -> str:
    return " ".join(f"{result.stdout} {result.stderr}".split())


def _assert_user_state_preserved(change: str, incremental, fresh, evidence: str) -> None:
    """Both twins keep the user's state and say so; their outcomes may differ by provenance.

    The incremental twin's receipts prove APM wrote the file, so it keeps the edit and
    installs the rest. The fresh twin has no such evidence: the file is unmanaged, and
    install may refuse the conflict instead. Either way nothing is overwritten silently.
    """
    for label, (_world, result) in (("incremental", incremental), ("fresh", fresh)):
        said = _said(result)
        if result.returncode == 0:
            assert _KEPT.search(said), (
                f"{label}: kept the user's state without saying so" + evidence
            )
        else:
            assert "c-alpha" in said and "[x]" in said, (
                f"{label}: refused without naming the destination" + evidence
            )
    if change == "symlinked-destination":
        assert incremental[1].returncode == fresh[1].returncode, (
            "the twins disagree on a symlinked destination" + evidence
        )


# (change, config file, the user's own content placed there before the first install,
# the APM entry the change retires). The user content keeps the file alive (#4852).
_USER_CONFIGS = {
    "mcp-user-server": (
        "approval-revoked",
        ".mcp.json",
        {"mcpServers": {"my-server": {"command": "my-server", "args": []}}},
        ("mcpServers", "p-exec-mcp"),
    ),
    "mcp-user-key": (
        "policy-denies-executables",
        ".mcp.json",
        {"mcpServers": {}, "x-user-note": {}},
        ("mcpServers", "p-exec-mcp"),
    ),
    "claude-settings-user-key": (
        "target-removed",
        ".claude/settings.json",
        {"permissions": {"allow": ["Bash(ls)"]}},
        ("hooks", None),
    ),
}


@pytest.mark.parametrize("case", sorted(_USER_CONFIGS))
def test_retiring_apm_entries_keeps_a_config_file_with_user_content(
    lifecycle_template: World, tmp_path: Path, case: str
) -> None:
    change, relative, user_content, (container, entry) = _USER_CONFIGS[case]
    spec = CHANGES[change]
    world = clone(lifecycle_template, tmp_path / "world")
    world.services.reset()
    config = world.project / relative
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(user_content, indent=2) + "\n", encoding="utf-8")

    converge(world, spec.start)
    deployed = json.loads(config.read_text(encoding="utf-8"))
    managed = deployed.get(container) or {}
    assert (entry in managed) if entry else managed, f"{relative}: APM's entry not deployed"
    spec.apply(world)
    result = _install(world)
    output = f"{result.stdout}{result.stderr}"
    assert result.returncode == 0, output

    assert config.is_file(), f"{relative} with the user's content was deleted\n{output}"
    after = json.loads(config.read_text(encoding="utf-8"))
    if entry is None:
        assert container not in after, f"APM's {container} stayed in {relative}: {after}"
    else:
        assert entry not in after.get(container, {}), f"{entry} stayed in {relative}: {after}"
    for key, value in user_content.items():
        if key != container or value:
            assert after.get(key) == value, f"{relative} lost the user's {key!r}: {after}"


# (change, config file, the empty skeleton the user created before the first install,
# the APM entry the change retires). APM did not create the file, so it stays (#4867).
_USER_SKELETONS = {
    "mcp-user-skeleton": (
        "approval-revoked",
        ".mcp.json",
        {"mcpServers": {}},
        ("mcpServers", "p-exec-mcp"),
    ),
    "claude-settings-user-skeleton": (
        "target-removed",
        ".claude/settings.json",
        {},
        ("hooks", None),
    ),
}


@pytest.mark.parametrize("case", sorted(_USER_SKELETONS))
def test_retiring_apm_entries_keeps_an_empty_config_file_the_user_created(
    lifecycle_template: World, tmp_path: Path, case: str
) -> None:
    change, relative, skeleton, (container, entry) = _USER_SKELETONS[case]
    spec = CHANGES[change]
    world = clone(lifecycle_template, tmp_path / "world")
    world.services.reset()
    config = world.project / relative
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps(skeleton, indent=2) + "\n", encoding="utf-8")

    converge(world, spec.start)
    deployed = json.loads(config.read_text(encoding="utf-8"))
    managed = deployed.get(container) or {}
    assert (entry in managed) if entry else managed, f"{relative}: APM's entry not deployed"
    spec.apply(world)
    result = _install(world)
    output = f"{result.stdout}{result.stderr}"
    assert result.returncode == 0, output

    assert config.is_file(), f"{relative} the user created was deleted\n{output}"
    after = json.loads(config.read_text(encoding="utf-8"))
    assert not after.get(container), f"APM's {container} stayed in {relative}: {after}"


def test_a_pre_provenance_install_still_removes_the_config_file_apm_emptied(
    lifecycle_template: World, tmp_path: Path
) -> None:
    """An installation from before file-creation records keeps the #4852 content proof."""
    spec = CHANGES["approval-revoked"]
    world = clone(lifecycle_template, tmp_path / "world")
    world.services.reset()
    config = world.project / ".mcp.json"
    converge(world, spec.start)
    assert "p-exec-mcp" in json.loads(config.read_text(encoding="utf-8"))["mcpServers"]
    # What an older APM left on this machine: no record of the files it created.
    (world.apm_home / "deployment-receipts" / "config-files" / "records.json").unlink(
        missing_ok=True
    )

    spec.apply(world)
    result = _install(world)
    assert result.returncode == 0, f"{result.stdout}{result.stderr}"
    assert not config.exists(), f".mcp.json APM emptied stayed\n{result.stdout}{result.stderr}"
