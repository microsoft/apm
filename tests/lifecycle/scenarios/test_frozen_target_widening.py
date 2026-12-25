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
remedy. With the row of a deployed skill folder, or of one of its files, missing
(the other rows and the files stay), the no-op path, the full path and ``audit --ci``
all refuse, name the row and print one remedy; run verbatim, it records the row and
all three pass (#7381). With the folder row missing and a file of the user's own
in that folder, install keeps the folder as the user's and writes no row for it:
all three pass and change nothing, as on v1.0.0. A plain install there keeps the
skill's own lock-recorded files its package still ships, never stale (#7697); a
second package shipping a skill of the same name never records them (#7990). A local package dropped from apm.yml with its lock row kept
still passes ``--frozen`` and fails ``audit --ci``: a strict known failure (#7670).

CELL: OP={install --frozen, audit --ci} SRC=git PRIM=skill SCOPE=project
      LOCK={missing-folder-row, missing-file-row, missing-folder-row+own-file}
"""

from __future__ import annotations

import re
import shlex
import shutil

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
_ORPHAN_DISAGREES = KnownFailure(
    "#7670",
    "install --frozen passes and audit --ci refuses a kept local package's lock row",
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


_TRACE = re.compile(r"^\[i\] install fast path: .*\n?", re.MULTILINE)
_ELAPSED = re.compile(r"\d+\.\d+s\b")


def _refusal(result) -> str:
    """The command's output without the fast path's trace line and timings."""
    return _ELAPSED.sub("Ns", _TRACE.sub("", result.stdout + result.stderr))


def test_frozen_refuses_a_lockfile_missing_a_file_row_on_either_path(lifecycle_world) -> None:
    """#7388: a deployed file the lock does not record fails ``install --frozen`` the
    same way whether the fast path or the full pipeline runs: the fast path declines on
    it, both print one refusal with one remedy and change nothing, and the remedy run
    verbatim records the file so the next frozen install passes on both paths."""
    world = lifecycle_world
    _installed_with_a_row_dropped(world, _FILE)
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    fast = _frozen(world, full=False)
    fast_said = " ".join((fast.stdout + fast.stderr).split())
    assert fast.returncode == 1, fast_said
    assert "install fast path: full run (deployed file not recorded)" in fast_said, fast_said
    assert law_c.capture(roots) == before, fast_said
    full = _frozen(world, full=True)
    full_said = " ".join((full.stdout + full.stderr).split())
    assert full.returncode == 1, full_said
    assert law_c.capture(roots) == before, full_said

    assert _refusal(fast) == _refusal(full), (fast_said, full_said)
    assert _UNRECORDED in full_said, full_said
    assert f"- {_FILE} is deployed by this install but not recorded" in full_said, full_said
    remedies = {
        name: re.findall(r"Run '(apm [^']+)'", said)
        for name, said in (("fast", fast_said), ("full", full_said))
    }
    assert remedies["fast"] == remedies["full"] and len(remedies["full"]) == 1, remedies
    (remedy,) = remedies["full"]
    repaired = _frozen(world, full=False, argv=tuple(shlex.split(remedy)[1:]))
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    assert _FILE in lock["dependencies"][0]["deployed_files"], lock
    for full_path in (False, True):
        again = _frozen(world, full=full_path)
        assert again.returncode == 0, again.stdout + again.stderr


def _orphaned_local_package(world) -> bytes:
    """#7255's state: a local package installed, then dropped from ``apm.yml`` and
    its ``apm_modules/_local`` copy deleted, its lock row kept. Returns the lock bytes."""
    use_policy(world, "allow")
    package = world.project / "pkgs" / "loc"
    skill = package / ".apm" / "skills" / "loc" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: loc\ndescription: loc\n---\nUse loc.\n", encoding="ascii")
    (package / "apm.yml").write_text("name: loc\nversion: 1.0.0\n", encoding="ascii")
    installed = driver.run(world, ("install", "./pkgs/loc"))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    (copy,) = (world.project / "apm_modules" / "_local").iterdir()
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    declared = manifest["dependencies"]["apm"]
    assert len(declared) == 1, manifest
    manifest["dependencies"]["apm"] = []
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    shutil.rmtree(copy)
    return (world.project / "apm.lock.yaml").read_bytes()


def test_a_prompt_named_skill_is_not_a_skill_folder_for_audit(lifecycle_world) -> None:
    """#7381's thread: a dependency prompt and agent named SKILL deploy for claude as
    ``.claude/commands/SKILL.md`` and ``.claude/agents/SKILL.md``. They are files, not
    skill folders: the lock install writes passes ``audit --ci`` and both frozen paths,
    as on v1.0.0. A real skill's folder row removed by hand is still refused by audit."""
    world = lifecycle_world
    use_policy(world, "allow")
    source = world.root / "p-named"
    for rel, body in (
        (".apm/skills/a/SKILL.md", "---\nname: a\ndescription: a\n---\nUse a.\n"),
        (".apm/prompts/SKILL.prompt.md", "---\ndescription: p\n---\nRun it.\n"),
        (".apm/agents/SKILL.agent.md", "---\ndescription: g\n---\nAct.\n"),
    ):
        (source / rel).parent.mkdir(parents=True, exist_ok=True)
        (source / rel).write_text(body, encoding="ascii")
    (source / "apm.yml").write_text("name: p-named\nversion: 1.0.0\n", encoding="ascii")
    world.services.publish(f"{ORG}/p-named", source)
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    installed = driver.run(world, ("install", f"{ORG}/p-named#v1.0.0"))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert (world.project / ".claude/commands/SKILL.md").is_file()
    assert (world.project / ".claude/agents/SKILL.md").is_file()
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    for name, result in _legs(world).items():
        said = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 0, (name, said)
        assert "[x]" not in said, (name, said)
    assert law_c.capture(roots) == before, "a passing leg changed the project"

    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dependency,) = lock["dependencies"]
    dependency["deployed_files"].remove(".claude/skills/a")
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    edited = lock_path.read_bytes()

    audited = driver.run(world, ("audit", "--ci"))

    said = " ".join((audited.stdout + audited.stderr).split())
    assert audited.returncode == 1, said
    assert ".claude/skills/a is deployed by apm install but not recorded" in said, said
    assert ".claude/commands is" not in said and ".claude/agents is" not in said, said
    assert lock_path.read_bytes() == edited, "audit --ci rewrote apm.lock.yaml"


def test_a_local_bundle_file_row_dropped_passes_every_leg(lifecycle_world) -> None:
    """#7678 limit (#7684): a local bundle's rows live in ``local_deployed_files``
    beside the project's own; audit does not judge them. With one bundle file row
    removed by hand, ``audit --ci`` and both ``--frozen`` paths exit 0, as on v1.0.0,
    where no reinstall but ``apm install <bundle>`` could restore the row."""
    world = lifecycle_world
    use_policy(world, "allow")
    installed = driver.run(world, ("install", str(world.packages["p-pack:bundle"].spec)))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    rows = [r for r in lock.get("local_deployed_files") or [] if not r.endswith("/")]
    hashed = set(lock.get("local_deployed_file_hashes") or {})
    dropped = next(r for r in rows if r in hashed and (world.project / r).is_file())
    lock["local_deployed_files"].remove(dropped)
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    for name, result in _legs(world).items():
        said = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 0, (name, dropped, said)
        assert f"{dropped} is deployed by apm install but not recorded" not in said, (name, said)
    assert law_c.capture(roots) == before, "a passing leg changed the project"


_EXTRA = ".agents/skills/a/notes.md"


def _folder_row_dropped_beside_an_extra_file(world) -> bytes:
    """The folder row dropped, and a file the lock does not list added to that folder."""
    edited = _installed_with_a_row_dropped(world, _FOLDER)
    (world.project / _EXTRA).write_text("my notes\n", encoding="ascii")
    return edited


# Each case: its setup, and the subject every refusal of that state must name.
_I3_CASES = {
    "folder-row": (lambda world: _installed_with_a_row_dropped(world, _FOLDER), _FOLDER),
    "file-row": (lambda world: _installed_with_a_row_dropped(world, _FILE), _FILE),
    "orphan-local": (_orphaned_local_package, "./pkgs/loc"),  # #7670
}
_I3_PARAMS = [
    pytest.param(case, marks=[_ORPHAN_DISAGREES.mark()] if case == "orphan-local" else [])
    for case in sorted(_I3_CASES)
]


def _verdict(result, subject: str) -> bool:
    """One leg's verdict: a refusal exits 1 naming *subject*; a pass exits 0 with no
    error line. Anything else (an unrelated failure) fails the cell outright."""
    said = result.stdout + result.stderr
    if result.returncode == 0:
        assert "[x]" not in said, said
        return False
    assert result.returncode == 1, said
    assert re.search(rf"- {re.escape(subject)}(\s|$)", said, re.MULTILINE), said
    return True


def _remedies(result) -> list[str]:
    return re.findall(r"Run '(apm [^']+)'", " ".join((result.stdout + result.stderr).split()))


def _legs(world) -> dict:
    """The no-op path, the full path and ``audit --ci`` on the project as it stands."""
    return {
        "frozen-noop": _frozen(world, full=False),
        "frozen-full": _frozen(world, full=True),
        "audit-ci": driver.run(world, ("audit", "--ci")),
    }


@pytest.mark.parametrize("case", _I3_PARAMS)
def test_frozen_and_audit_agree_on_one_lockfile(lifecycle_world, case: str) -> None:
    """I3 (#7381, #7670): both ``--frozen`` paths and ``audit --ci`` give one verdict
    on the same project state. A lock missing a row ``apm install`` writes is refused
    by all three with one remedy, which run verbatim converges."""
    world = lifecycle_world
    setup, subject = _I3_CASES[case]
    edited = setup(world)
    lock_path = world.project / "apm.lock.yaml"
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)
    verdicts, remedies, results = {}, set(), {}
    for name, full in (("frozen-noop", False), ("frozen-full", True)):
        results[name] = frozen = _frozen(world, full=full)
        lock_path.write_bytes(edited)
        verdicts[name] = _verdict(frozen, subject)
        if verdicts[name]:
            remedies.add(_refusal(frozen))
    assert len(remedies) <= 1, remedies

    results["audit-ci"] = audited = driver.run(world, ("audit", "--ci"))

    assert lock_path.read_bytes() == edited, "audit --ci rewrote apm.lock.yaml"
    verdicts["audit-ci"] = _verdict(audited, subject)
    assert len(set(verdicts.values())) == 1, f"frozen and audit disagree (refused?): {verdicts}"
    assert all(verdicts.values()), verdicts
    assert law_c.capture(roots) == before, "a refused leg changed the project"
    noop_said = " ".join((results["frozen-noop"].stdout + results["frozen-noop"].stderr).split())
    assert "install fast path: full run (deployed file not recorded)" in noop_said, noop_said
    found = {name: _remedies(result) for name, result in results.items()}
    assert all(len(r) == 1 for r in found.values()), found
    assert len({r[0] for r in found.values()}) == 1, found
    (remedy,) = found["audit-ci"]
    assert remedy == "apm install --no-frozen", found
    for result in results.values():
        assert (result.stdout + result.stderr).isascii(), result.stdout + result.stderr

    repaired = _frozen(world, full=False, argv=tuple(shlex.split(remedy)[1:]))
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    assert subject in lock["dependencies"][0]["deployed_files"], lock
    for name, result in _legs(world).items():
        assert result.returncode == 0, (name, result.stdout + result.stderr)
    settled = law_c.capture(roots)
    again = _frozen(world, full=False, argv=tuple(shlex.split(remedy)[1:]))
    assert again.returncode == 0, again.stdout + again.stderr
    assert law_c.capture(roots) == settled, "a repeated remedy changed the project"


def test_a_skill_folder_holding_a_file_of_your_own_passes_every_leg(lifecycle_world) -> None:
    """#7381's limit: with the folder row missing and a file the lock does not list in
    that folder, install keeps the folder as a local skill and writes no row for it, so
    the no-op path, the full path and ``audit --ci`` all pass, as on v1.0.0. Frozen says
    it skipped the folder; nothing changes a byte."""
    world = lifecycle_world
    edited = _folder_row_dropped_beside_an_extra_file(world)
    lock_path = world.project / "apm.lock.yaml"
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    legs = _legs(world)

    for name, result in legs.items():
        said = " ".join((result.stdout + result.stderr).split())
        assert result.returncode == 0, (name, said)
        assert "[x]" not in said, (name, said)
        assert result.stdout.isascii() and result.stderr.isascii(), (name, said)
        if name != "audit-ci":
            assert "1 file skipped -- local files exist, not managed by APM" in said, said
    assert lock_path.read_bytes() == edited, "a leg rewrote apm.lock.yaml"
    assert (world.project / _EXTRA).read_text(encoding="ascii") == "my notes\n"
    assert law_c.capture(roots) == before, "a leg changed the project"


def test_a_complete_lock_passes_every_leg_and_stays_byte_equal(lifecycle_world) -> None:
    """Control for #7381: a lock recording every row passes the no-op path, the full
    path and ``audit --ci``, and none of them changes a byte."""
    world = lifecycle_world
    use_policy(world, "allow")
    _publish_pair(world)
    installed = driver.run(world, ("install", f"{ORG}/p-pair#v1.0.0"))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    roots = law_c.world_roots(world)
    before = law_c.capture(roots)

    legs = _legs(world)

    for name, result in legs.items():
        said = result.stdout + result.stderr
        assert result.returncode == 0, (name, said)
        assert "[x]" not in said, (name, said)
    assert law_c.capture(roots) == before


def test_install_keeps_the_skill_whole_beside_a_file_of_your_own(lifecycle_world) -> None:
    """#7697: with the folder row missing and a file of the user's own in the folder,
    ``apm install --no-frozen`` keeps the files its package still ships (v1.0.0 and
    1.0.1 removed them as stale), keeps the user's file out of the lock, and a second
    install changes nothing; ``audit --ci`` passes."""
    world = lifecycle_world
    _folder_row_dropped_beside_an_extra_file(world)
    skill = world.project / _FILE
    shipped = skill.read_bytes()
    roots = law_c.world_roots(world)

    installed = driver.run(world, ("install", "--no-frozen"))

    said = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, said
    assert "stale deployed" not in said, said
    assert skill.read_bytes() == shipped, said
    assert (world.project / _EXTRA).read_text(encoding="ascii") == "my notes\n"
    assert "notes.md" not in (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    settled = law_c.capture(roots)
    again = driver.run(world, ("install", "--no-frozen"))
    assert again.returncode == 0, again.stdout + again.stderr
    assert law_c.capture(roots) == settled, "a second install changed the project"
    audited = driver.run(world, ("audit", "--ci"))
    assert audited.returncode == 0, audited.stdout + audited.stderr


_NOTES = "notes.md"


def _local_skill_installed(world, *, native: bool, rewritten: bool) -> tuple[str, dict]:
    """A local package's skill installed for claude: SKILL.md beside ref.md. *native*
    makes the package itself the skill; *rewritten* adds a reference to a package doc
    outside the skill, which APM rewrites at deploy. Returns the deployed folder and
    the bytes of each file it holds."""
    use_policy(world, "allow")
    name = "sk" if native else "s"
    skill = world.project / "pkgs" / name if native else world.project / "pkgs/pk/.apm/skills/s"
    docs = "../docs/guide.md" if native else "../../../docs/guide.md"
    extra = f" and [guide]({docs})" if rewritten else ""
    skill.mkdir(parents=True)
    body = f"---\nname: {name}\ndescription: {name}\n---\nSee [ref](ref.md){extra}.\n"
    (skill / "SKILL.md").write_text(body, encoding="ascii")
    (skill / "ref.md").write_text("ref\n", encoding="ascii")
    guide = (skill / docs).resolve()
    guide.parent.mkdir(parents=True, exist_ok=True)
    guide.write_text("guide\n", encoding="ascii")
    if not native:
        (world.project / "pkgs/pk/apm.yml").write_text("name: pk\nversion: 1.0.0\n", "ascii")
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    installed = driver.run(world, ("install", f"./pkgs/{'sk' if native else 'pk'}"))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    folder = f".claude/skills/{name}"
    shipped = {
        p.name: p.read_bytes() for p in sorted((world.project / folder).iterdir()) if p.is_file()
    }
    assert set(shipped) == {"SKILL.md", "ref.md"}, shipped
    return folder, shipped


def _rows_dropped(world, rows: list[str]) -> None:
    """Drop *rows* from the dependency's ``deployed_files``; the hashes, the
    ``deployments`` ledger and every deployed file stay (#7381's edit)."""
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dependency,) = lock["dependencies"]
    for row in rows:
        dependency["deployed_files"].remove(row)
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")


# Each case: (native, rewritten SKILL.md, rows dropped, a file of the user's own in the folder).
_KEPT_CASES = {
    "folder-row-own-file": (False, False, "folder", True),
    "folder-row-own-file-rewritten": (False, True, "folder", True),
    "folder-row-untouched-rewritten": (False, True, "folder", False),
    "all-rows-rewritten": (False, True, "all", False),
    "native-folder-row-own-file": (True, False, "folder", True),
    "native-folder-row-own-file-rewritten": (True, True, "folder", True),
}


@pytest.mark.parametrize("case", sorted(_KEPT_CASES))
def test_one_install_keeps_a_skill_whose_lock_rows_are_missing(lifecycle_world, case) -> None:
    """#7697: with lock rows of a deployed skill missing, ONE ``apm install --no-frozen``
    keeps every file its package ships, byte-equal (v1.0.0 and 1.0.1 removed them as
    stale, or left them unrecorded for the next install to remove); a file of the user's
    own stays byte-same, out of the lock, named once. A second install changes nothing;
    both ``--frozen`` paths and ``audit --ci`` pass."""
    world = lifecycle_world
    native, rewritten, dropped, own_file = _KEPT_CASES[case]
    folder, shipped = _local_skill_installed(world, native=native, rewritten=rewritten)
    rows = [folder] + ([f"{folder}/{n}" for n in shipped] if dropped == "all" else [])
    _rows_dropped(world, rows)
    if own_file:
        (world.project / folder / _NOTES).write_text("my notes\n", encoding="ascii")
    roots = law_c.world_roots(world)

    installed = driver.run(world, ("install", "--no-frozen"))

    said = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, said
    assert (installed.stdout + installed.stderr).isascii(), said
    assert "stale" not in said, said
    for name, data in shipped.items():
        assert (world.project / folder / name).read_bytes() == data, (name, said)
    lock_text = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    if own_file:
        assert (world.project / folder / _NOTES).read_text(encoding="ascii") == "my notes\n"
        assert _NOTES not in lock_text, lock_text
        assert said.count("not managed by APM") == 1, said
    else:
        (dependency,) = yaml.safe_load(lock_text)["dependencies"]
        assert set(rows) <= set(dependency["deployed_files"]), dependency
    settled = law_c.capture(roots)
    again = driver.run(world, ("install", "--no-frozen"))
    assert again.returncode == 0, again.stdout + again.stderr
    assert law_c.capture(roots) == settled, "a second install changed the project"
    for name, result in _legs(world).items():
        assert result.returncode == 0, (name, result.stdout + result.stderr)
    assert law_c.capture(roots) == settled, "a passing leg changed the project"


@pytest.mark.parametrize("edited", [False, True], ids=["unchanged", "edited"])
def test_a_file_its_package_no_longer_ships_is_cleaned_only_when_unchanged(
    lifecycle_world, edited: bool
) -> None:
    """Control for #7697: with the folder row missing and a file of the user's own in
    the folder, a member the package dropped upstream is removed when it is unchanged
    since deploy and kept, byte-same, when the user edited it; the shipped SKILL.md
    and the user's file stay. 1.0.1 removed SKILL.md as well."""
    world = lifecycle_world
    folder, shipped = _local_skill_installed(world, native=False, rewritten=False)
    _rows_dropped(world, [folder])
    (world.project / folder / _NOTES).write_text("my notes\n", encoding="ascii")
    dropped = world.project / folder / "ref.md"
    if edited:
        dropped.write_text("my ref\n", encoding="ascii")
    (world.project / "pkgs/pk/.apm/skills/s/ref.md").unlink()

    installed = driver.run(world, ("install", "--no-frozen"))

    said = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, said
    assert (world.project / folder / "SKILL.md").read_bytes() == shipped["SKILL.md"], said
    assert (world.project / folder / _NOTES).read_text(encoding="ascii") == "my notes\n"
    lock_text = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    if edited:  # as with every row present: kept, still recorded, named once
        assert dropped.read_text(encoding="ascii") == "my ref\n", said
        assert said.count(f"Kept {folder}/ref.md: edited since APM deployed it") == 1, said
    else:
        assert not dropped.exists(), said
        assert f"{folder}/ref.md" not in lock_text, lock_text


def test_a_skill_with_no_lock_rows_and_a_file_of_your_own_survives_two_installs(
    lifecycle_world,
) -> None:
    """#7697 review: every lock row of skill ``s`` is missing, its folder holds a file of
    the user's own, and a sibling skill of the same package keeps its rows. One install
    records each file ``s`` ships again, byte-equal, and leaves the user's file byte-same
    and unrecorded; a second install changes nothing; frozen and audit pass."""
    world = lifecycle_world
    sibling = world.project / "pkgs/pk/.apm/skills/t"
    sibling.mkdir(parents=True)
    (sibling / "SKILL.md").write_text("---\nname: t\ndescription: t\n---\nT.\n", "ascii")
    folder, shipped = _local_skill_installed(world, native=False, rewritten=False)
    members = [f"{folder}/{name}" for name in shipped]
    _rows_dropped(world, [folder, *members])
    (world.project / folder / _NOTES).write_text("my notes\n", encoding="ascii")
    roots = law_c.world_roots(world)

    installed = driver.run(world, ("install", "--no-frozen"))

    said = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, said
    assert "stale" not in said, said
    for name, data in shipped.items():
        assert (world.project / folder / name).read_bytes() == data, (name, said)
    assert (world.project / folder / _NOTES).read_text(encoding="ascii") == "my notes\n"
    lock_text = (world.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert _NOTES not in lock_text, lock_text
    (dependency,) = yaml.safe_load(lock_text)["dependencies"]
    assert set(members) <= set(dependency["deployed_files"]), dependency
    assert (world.project / ".claude/skills/t/SKILL.md").is_file(), said
    settled = law_c.capture(roots)
    again = driver.run(world, ("install", "--no-frozen"))
    assert again.returncode == 0, again.stdout + again.stderr
    assert law_c.capture(roots) == settled, "a second install changed the project"
    for name, result in _legs(world).items():
        assert result.returncode == 0, (name, result.stdout + result.stderr)
    assert law_c.capture(roots) == settled, "a passing leg changed the project"


@pytest.mark.parametrize("native", [False, True], ids=["package-skill", "native-skill"])
def test_a_skill_with_some_lock_rows_missing_and_no_install_record_is_kept(
    lifecycle_world, native: bool
) -> None:
    """#7697 review: the folder row and one file row are missing and this machine holds
    no record of the earlier install (a fresh clone). One install keeps every file the
    skill ships, byte-equal, with no error, and a second install changes nothing; a
    package that is itself the skill behaves the same."""
    world = lifecycle_world
    folder, shipped = _local_skill_installed(world, native=native, rewritten=True)
    _rows_dropped(world, [folder, f"{folder}/ref.md"])
    for records in (world.home / ".apm", world.apm_home):
        shutil.rmtree(records / "deployment-receipts", ignore_errors=True)
    roots = law_c.world_roots(world)

    installed = driver.run(world, ("install", "--no-frozen"))

    said = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, said
    assert (installed.stdout + installed.stderr).isascii(), said
    assert "stale" not in said, said
    for name, data in shipped.items():
        assert (world.project / folder / name).read_bytes() == data, (name, said)
    settled = law_c.capture(roots)
    again = driver.run(world, ("install", "--no-frozen"))
    assert again.returncode == 0, again.stdout + again.stderr
    assert law_c.capture(roots) == settled, "a second install changed the project"


def _records(world) -> list:
    return [world.home / ".apm" / "deployment-receipts", world.apm_home / "deployment-receipts"]


def test_a_skill_whose_install_record_predates_its_current_bytes_is_kept(
    lifecycle_world, tmp_path
) -> None:
    """#7697 review: SKILL.md already holds what this install writes, but this machine's
    record of the earlier install, still matching the lock, names older bytes, and the
    folder and ref.md rows are missing. One install keeps every file byte-equal with no
    error (1.0.1 refused SKILL.md as edited); the next install records the folder again
    without touching a deployed file, and a third changes nothing; frozen and audit pass."""
    world = lifecycle_world
    folder, _ = _local_skill_installed(world, native=False, rewritten=True)
    lock_path = world.project / "apm.lock.yaml"
    earlier_lock = lock_path.read_bytes()
    for index, records in enumerate(_records(world)):
        if records.is_dir():
            shutil.copytree(records, tmp_path / str(index))
    source = world.project / "pkgs/pk/.apm/skills/s/SKILL.md"
    source.write_text(source.read_text(encoding="ascii") + "More.\n", encoding="ascii")
    updated = driver.run(world, ("install", "--no-frozen"))
    assert updated.returncode == 0, updated.stdout + updated.stderr
    lock_path.write_bytes(earlier_lock)
    for index, records in enumerate(_records(world)):
        shutil.rmtree(records, ignore_errors=True)
        if (tmp_path / str(index)).is_dir():
            shutil.copytree(tmp_path / str(index), records)
    current = {p.name: p.read_bytes() for p in (world.project / folder).iterdir()}
    assert b"More." in current["SKILL.md"], current
    _rows_dropped(world, [folder, f"{folder}/ref.md"])
    roots = law_c.world_roots(world)

    installed = driver.run(world, ("install", "--no-frozen"))

    said = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, said
    assert (installed.stdout + installed.stderr).isascii(), said
    assert "stale" not in said, said
    for name, data in current.items():
        assert (world.project / folder / name).read_bytes() == data, (name, said)
    deployed = law_c.capture(roots)["project"]
    again = driver.run(world, ("install", "--no-frozen"))
    assert again.returncode == 0, again.stdout + again.stderr
    for name, data in current.items():
        assert (world.project / folder / name).read_bytes() == data, name
    recorded = law_c.capture(roots)
    changed = set(recorded["project"].entries) ^ set(deployed.entries)
    assert {e.relative_path for e in changed} == {"apm.lock.yaml"}, changed
    settled = driver.run(world, ("install", "--no-frozen"))
    assert settled.returncode == 0, settled.stdout + settled.stderr
    assert law_c.capture(roots) == recorded, "a third install changed the project"
    for name, result in _legs(world).items():
        assert result.returncode == 0, (name, result.stdout + result.stderr)
    assert law_c.capture(roots) == recorded, "a passing leg changed the project"


def test_a_cowork_skill_with_some_lock_rows_missing_and_no_install_record_is_kept(
    lifecycle_world,
) -> None:
    """#7697 review: the same partial rows at user scope, for a skill deployed to a
    Copilot Cowork skills folder outside HOME, whose lock rows carry ``cowork://``
    keys. One install keeps every file the skill ships, byte-equal, with no error, and
    a second install changes nothing."""
    world = lifecycle_world
    cowork = world.root / "onedrive-skills"
    cowork.mkdir()
    world.env["APM_COPILOT_COWORK_SKILLS_DIR"] = str(cowork)
    enabled = driver.run(world, ("experimental", "enable", "copilot-cowork"))
    assert enabled.returncode == 0, enabled.stdout + enabled.stderr
    package = world.root / "cowork-pk"
    skill = package / ".apm/skills/s"
    skill.mkdir(parents=True)
    body = "---\nname: s\ndescription: s\n---\nSee [ref](ref.md) and [guide](../../../docs/guide.md).\n"
    (skill / "SKILL.md").write_text(body, encoding="ascii")
    (skill / "ref.md").write_text("ref\n", encoding="ascii")
    (package / "docs").mkdir()
    (package / "docs/guide.md").write_text("guide\n", encoding="ascii")
    (package / "apm.yml").write_text("name: cowork-pk\nversion: 1.0.0\n", encoding="ascii")
    argv = ("install", "--target", "copilot-cowork", "--no-frozen")
    installed = driver.run(world, (*argv, str(package)), scope="user")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    shipped = {p.name: p.read_bytes() for p in sorted((cowork / "s").iterdir()) if p.is_file()}
    assert set(shipped) == {"SKILL.md", "ref.md"}, shipped
    assert shipped["SKILL.md"] != body.encode("ascii"), shipped
    lock_path = world.apm_home / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (dependency,) = lock["dependencies"]
    dropped = ["cowork://skills/s", "cowork://skills/s/ref.md"]
    assert set(dropped) < set(dependency["deployed_files"]), dependency
    dependency["deployed_files"] = [r for r in dependency["deployed_files"] if r not in dropped]
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    for records in _records(world):
        shutil.rmtree(records, ignore_errors=True)

    kept = driver.run(world, argv, scope="user")

    said = " ".join((kept.stdout + kept.stderr).split())
    assert kept.returncode == 0, said
    assert (kept.stdout + kept.stderr).isascii(), said
    assert "stale" not in said, said
    for name, data in shipped.items():
        assert (cowork / "s" / name).read_bytes() == data, (name, said)
    roots = law_c.world_roots(world)
    settled = law_c.capture(roots)
    again = driver.run(world, argv, scope="user")
    assert again.returncode == 0, again.stdout + again.stderr
    for name, data in shipped.items():
        assert (cowork / "s" / name).read_bytes() == data, name
    assert law_c.capture(roots) == settled, "a second install changed the user scope"


def _skill_package(world, name: str, description: str, skill_name: str = "s") -> None:
    """Local package *name* shipping skill *skill_name*: SKILL.md beside a ref.md."""
    skill = world.project / f"pkgs/{name}/.apm/skills/{skill_name}"
    skill.mkdir(parents=True)
    body = f"---\nname: {skill_name}\ndescription: {description}\n---\nSee [ref](ref.md).\n"
    (skill / "SKILL.md").write_text(body, encoding="ascii")
    (skill / "ref.md").write_text("ref\n", encoding="ascii")
    (world.project / f"pkgs/{name}/apm.yml").write_text(f"name: {name}\nversion: 1.0.0\n", "ascii")


def _lock_rows(world) -> dict[str, list[str] | None]:
    lock = yaml.safe_load((world.project / "apm.lock.yaml").read_text(encoding="utf-8"))
    return {dep["repo_url"]: dep.get("deployed_files") for dep in lock["dependencies"]}


# Each case: (lock rows of pa's skill dropped, pb listed before pa in apm.yml, the name
# of pb's skill). A different name is the control: pb records its own skill only.
_OVERLAP_CASES = {
    "folder-and-ref-rows-pb-first": (("", "/ref.md"), True, "s"),
    "folder-and-ref-rows-pa-first": (("", "/ref.md"), False, "s"),
    "folder-row-pb-first": (("",), True, "s"),
    "different-skill-name-pb-first": (("", "/ref.md"), True, "t"),
}


@pytest.mark.parametrize("case", sorted(_OVERLAP_CASES))
def test_a_skipped_skill_never_takes_another_packages_files(lifecycle_world, case) -> None:
    """#7990: pa's skill ``s`` is deployed; its folder row (and ref.md's) is missing and
    the folder holds a file of the user's own, so it is kept. pb ships a skill also
    named ``s``. ``apm install --no-frozen`` records none of pa's files under pb, in
    either order: pa's own receipt recovers its rows, another package's receipt never
    does. pa's files stay byte-equal, and ``apm uninstall pb`` leaves them in place.
    Control: a pb skill of another name is pb's alone, and its uninstall removes it."""
    world = lifecycle_world
    dropped, pb_first, pb_skill = _OVERLAP_CASES[case]
    use_policy(world, "allow")
    _skill_package(world, "pa", "A")
    _skill_package(world, "pb", "B", pb_skill)
    manifest_path = world.project / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = ["claude"]
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    installed = driver.run(world, ("install", "./pkgs/pa"))
    assert installed.returncode == 0, installed.stdout + installed.stderr
    folder = world.project / ".claude/skills/s"
    files = [f".claude/skills/s/{name}" for name in ("SKILL.md", "ref.md")]
    assert _lock_rows(world)["_local/pa"] == [".claude/skills/s", *files]
    lock_path = world.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    (pa,) = lock["dependencies"]
    for suffix in dropped:
        pa["deployed_files"].remove(f".claude/skills/s{suffix}")
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    (folder / _NOTES).write_text("my notes\n", encoding="ascii")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    declared = manifest["dependencies"]["apm"]
    manifest["dependencies"]["apm"] = (
        ["./pkgs/pb", *declared] if pb_first else [*declared, "./pkgs/pb"]
    )
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    shipped = {p.name: p.read_bytes() for p in sorted(folder.iterdir())}

    installed = driver.run(world, ("install", "--no-frozen"))

    said = " ".join((installed.stdout + installed.stderr).split())
    assert installed.returncode == 0, said
    rows = _lock_rows(world)
    own = f".claude/skills/{pb_skill}"
    expected = [own, f"{own}/SKILL.md", f"{own}/ref.md"] if pb_skill != "s" else None
    assert rows["_local/pb"] == expected, rows
    assert rows["_local/pa"] == files, rows
    assert {p.name: p.read_bytes() for p in sorted(folder.iterdir())} == shipped, said

    removed = driver.run(world, ("uninstall", "./pkgs/pb"))

    said = " ".join((removed.stdout + removed.stderr).split())
    assert removed.returncode == 0, said
    assert {p.name: p.read_bytes() for p in sorted(folder.iterdir())} == shipped, said
    assert _lock_rows(world) == {"_local/pa": files}, said
    if pb_skill != "s":
        assert not (world.project / own).exists(), said
