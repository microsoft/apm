"""A refused ``--frozen`` install on a widened target set changes no file (#4638).

PROMISE: P-INV-I7 / P-LAW-transaction.failed_command_preserves_state -- when
apm.yml declares a target the lockfile does not record, ``apm install --frozen``
refuses, and the install transaction rolls back every path it deployed,
merged hook configuration (``.claude/settings.json``, ``apm-hooks.json`` and
the ``.gemini/`` pair) included (source: src/apm_cli/install/transaction.py).
A plain install afterwards deploys and records the new target.

CELL: OP=install SRC=local-path PRIM=hook SCOPE=project TGT=widened FROZEN=on

PROMISE: P-INV-I3 -- ``apm install --frozen`` and ``apm audit --ci`` agree on
whether apm.lock.yaml records everything the install deploys, with the same
remedy. With the row of a deployed skill folder missing (its SKILL.md row and the
files stay), ``--frozen`` refuses and changes nothing; ``audit --ci`` passes today
(#7381, 1.1.0), so that cell is a strict known failure.

CELL: OP={install --frozen, audit --ci} SRC=git PRIM=skill SCOPE=project
      LOCK=missing-folder-row
"""

from __future__ import annotations

import re
import shlex

import pytest
import yaml

from tests.lifecycle import driver, law_c
from tests.lifecycle.known import KnownFailure
from tests.lifecycle.scenarios._kit import Scenario, assert_changes
from tests.lifecycle.world import use_policy
from tests.lifecycle.world.services import ORG

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-INV-I7", "P-INV-I3", "P-LAW-transaction.failed_command_preserves_state"),
]

# The lock records neither the added target's files nor its native (MCP/LSP)
# ownership; whichever check runs first refuses.
_REFUSAL = re.compile(
    r"--frozen: apm\.lock\.yaml does not record everything this install deploys\."
    r"|--frozen cannot replay the selected native services\."
)
_PACKAGES = ("p-skill:git", "p-child", "p-exec")


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (("copilot",), ("copilot", "claude")),
        (("copilot", "claude"), ("copilot", "claude", "gemini")),
    ],
    ids=["single-widened", "multi-widened"],
)
def test_a_refused_frozen_widening_leaves_no_hook_config(
    lifecycle_world, before: tuple[str, ...], after: tuple[str, ...]
) -> None:
    use_policy(lifecycle_world, "allow")
    scenario = Scenario(lifecycle_world, _PACKAGES, targets=before, policy="allow")
    scenario.run(f"install {' '.join(_PACKAGES)}")
    scenario.run("approve p-exec")
    scenario.run("install")
    scenario.set_targets(*after)

    refused = scenario.run("install --frozen", exit=1)

    assert _REFUSAL.search(" ".join(refused.output.split())), refused.output
    assert_changes(refused.changed, (), label="refused frozen widening")

    scenario.run("install")
    scenario.assert_deployed()
    scenario.finish()


_FOLDER = ".agents/skills/a"
_FILE = ".agents/skills/a/SKILL.md"
_UNRECORDED = "apm.lock.yaml does not record everything this install deploys"
_I3_DISAGREES = KnownFailure(
    "#7381",
    "install --frozen (no-op and full path) and audit --ci disagree on a dropped lock row",
    r"frozen and audit disagree",
)


def _publish_pair(world) -> None:
    """Publish ``lifecycle/p-pair`` v1.0.0: a git package with skills ``a`` and ``b``."""
    source = world.root / "p-pair"
    for skill in ("a", "b"):
        path = source / ".apm" / "skills" / skill / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\nname: {skill}\ndescription: {skill}\n---\nUse {skill}.\n", "ascii")
    (source / "apm.yml").write_text("name: p-pair\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/p-pair", source)


def _installed_with_a_row_dropped(world, row: str) -> bytes:
    """#7381's repro: a git package with skills ``a`` and ``b`` installed for copilot,
    then *row* dropped from the dependency's ``deployed_files`` (the lock re-serialised;
    its hash key, the ``deployments`` ledger and every deployed file stay). Returns the
    edited lock bytes."""
    use_policy(world, "allow")
    _publish_pair(world)
    installed = driver.run(world, ("install", f"{ORG}/p-pair#v1.0.0"))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (world.project / _FILE).is_file()
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dependency,) = lock["dependencies"]
    assert row in dependency["deployed_files"], lock
    dependency["deployed_files"].remove(row)
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    return lock_path.read_bytes()


def _frozen(world, *, full: bool, argv: tuple[str, ...] = ("install", "--frozen")):
    """*argv* on the full path (the fast paths off, as under CI) or with the fast paths
    on (no CI marker in the environment), tracing the fast path's one decision line."""
    from apm_cli.install.verdict_record import _NO_HIT_ENV

    saved = dict(world.env)
    for name in _NO_HIT_ENV:  # the CI markers only; the world's own routing stays
        if not name.startswith(("PROXY_", "ARTIFACTORY_", "APM_")):
            world.env.pop(name, None)
    world.env["APM_INSTALL_FAST_PATH"] = "0" if full else "trace"
    try:
        return driver.run(world, argv)
    finally:
        world.env.clear()
        world.env.update(saved)


def test_a_clean_frozen_reinstall_stays_the_fast_no_op(lifecycle_world) -> None:
    """Control for #7388: with every deployed file recorded, ``install --frozen`` is
    the fast path's no-op and changes nothing."""
    world = lifecycle_world
    use_policy(world, "allow")
    _publish_pair(world)
    installed = driver.run(world, ("install", f"{ORG}/p-pair#v1.0.0"))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    frozen = _frozen(world, full=False)

    said = " ".join((frozen.stdout + frozen.stderr).split())
    assert frozen.returncode == 0, said
    assert "install fast path: no-op" in said, said
    assert law_c.capture(roots) == before, said


@pytest.mark.parametrize("full", [False, True], ids=["fast-path", "full-path"])
def test_frozen_refuses_a_lockfile_missing_a_file_row_on_either_path(
    lifecycle_world, full: bool
) -> None:
    """#7388: a deployed file the lock does not record fails ``install --frozen`` the
    same way whether the fast path or the full pipeline runs: one message, nothing
    changed, and the printed remedy records it so the next frozen install passes."""
    world = lifecycle_world
    _installed_with_a_row_dropped(world, _FILE)
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    frozen = _frozen(world, full=full)

    said = " ".join((frozen.stdout + frozen.stderr).split())
    assert frozen.returncode == 1, said
    assert _UNRECORDED in said, said
    assert f"- {_FILE} is deployed by this install but not recorded" in said, said
    assert law_c.capture(roots) == before, said
    (remedy,) = set(re.findall(r"Run '(apm [^']+)'", said))
    repaired = _frozen(world, full=full, argv=tuple(shlex.split(remedy)[1:]))
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert _FILE in lock["dependencies"][0]["deployed_files"], lock
    again = _frozen(world, full=full)
    assert again.returncode == 0, again.stdout + again.stderr


@_I3_DISAGREES.mark()
@pytest.mark.parametrize("row", [_FOLDER, _FILE], ids=["folder-row", "file-row"])
def test_frozen_and_audit_agree_on_a_dropped_lock_row(lifecycle_world, row: str) -> None:
    """I3 (#7381): both ``--frozen`` paths and ``audit --ci`` give one verdict on the
    same lockfile. No direction is pinned: refusing it everywhere or accepting it
    everywhere both satisfy the promise."""
    world = lifecycle_world
    edited = _installed_with_a_row_dropped(world, row)
    lock_path = world.project / "apm.lock.yaml"
    verdicts = {}
    for name, full in (("frozen-noop", False), ("frozen-full", True)):
        verdicts[name] = _frozen(world, full=full).returncode != 0
        lock_path.write_bytes(edited)

    audited = driver.run(world, ("audit", "--ci"))

    verdicts["audit-ci"] = audited.returncode != 0
    assert len(set(verdicts.values())) == 1, f"frozen and audit disagree (refused?): {verdicts}"
