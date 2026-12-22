"""#5955 corpus classes on the per-developer harness axis, through the real CLI (Refs #5955).

Record 7778116911: "the #5955 corpus classes run as the per-developer harness
axis ... the reporter's #5955 scenarios that this scope covers, reproduced as
written, install without `--target` and deploy to the harnesses they use".

Each live developer-axis class of tests/fixtures/autodetect_corpus/corpus.yml
is one shared project: Ana commits the class's project tree (tracked, the
team's signal), a review skill and ``apm.yml`` (``targets:`` when the record's
team set is non-empty). A teammate whose HOME and environment are the class's
clones it and runs ``apm install`` with no ``--target``. After that command:

* the team lockfile and ``apm.yml`` keep their bytes (lock.team_stable);
* each of the record's personal harnesses can read the team skill
  (team.harness_receives) and its files stay out of git;
* a CI class writes nothing.

A class whose team set the record derives from the committed tree (no
``targets:``) needs the inferred team, which #6616 wires; on #6608 alone the
command is refused, so those rows are strict known cells on #5955.

Reporter scenarios (#5955 body): gap 2, a checkout with only AGENTS.md whose
developer has a harness in HOME, installs to that harness (inferred team, a
known cell until #6616); gap 3, a harness installed after the first run is
named once and never picked up silently, and ``apm targets add <h> --local``
adds it. Gap 1 (``-g`` with ``~/.agents/skills``) is S6's cell; gaps 4 and 5
are outside the record's scope.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.scenarios._autodetect_corpus import default_content, load_corpus
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_SKILL = "---\nname: review\ndescription: Review\n---\nReview the change.\n"
_AXIS = [c for c in load_corpus() if c.expected.personal is not None and not c.retired]


def _write_tree(root: Path, entries, content) -> None:
    for rel in entries:
        target = root.joinpath(*rel.rstrip("/").split("/"))
        if rel.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content.get(rel, default_content(rel)), encoding="utf-8")


def _team(world: TeamWorld, entry) -> Dev:
    team = entry.expected.team
    ana = world.dev("ana", harness=team or None)
    ana.write(".gitignore", "apm_modules/\n")
    for rel in entry.project:
        if rel.endswith("/"):
            ana.write(f"{rel}.keep", "")
        elif rel != "apm.yml":
            ana.write(rel, entry.content.get(rel, default_content(rel)))
    ana.write("packages/review/SKILL.md", _SKILL)
    targets = f"targets: [{', '.join(team)}]\n" if team else ""
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{targets}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    if team:
        setup = ana.apm("install")
        assert setup.returncode == 0, setup.stdout + setup.stderr
    ana.commit_push("team setup")
    return ana


def _teammate(world: TeamWorld, entry) -> Dev:
    dev = world.ci("dev") if entry.env.get("CI") else world.dev("dev")
    _write_tree(dev.home, entry.home, entry.content)
    for name, value in entry.env.items():
        dev.env[name] = value
    return dev


def _lock_is_the_teams(before: bytes | None, after: bytes | None, personal, args) -> None:
    """lock.team_stable, narrowed for a project with no committed lock (ruling on #6834):
    with a committed lock the teammate leaves its bytes unchanged; without one, the lock
    the teammate's first install creates records no deployment of a personal harness."""
    if before is not None or after is None:
        oracles.team_lock_stable(before, after, who="dev", args=args)
        return
    import yaml

    roots = oracles._roots(personal)  # the folders each harness owns, as the oracles judge them
    found: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            if node.get("target") in personal:
                found.append(f"target: {node['target']}")
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
        elif isinstance(node, str) and any(node.startswith(f"{r}/") for r in roots):
            found.append(node)

    walk(yaml.safe_load(after.decode("utf-8")))
    assert not found, f"lock.team_stable: the new lock records personal deployments {found}; {args}"


def _rows():
    for entry in _AXIS:
        yield pytest.param(entry, id=entry.id)


@pytest.mark.parametrize("entry", list(_rows()))
def test_each_developer_clone_installs_to_the_records_harnesses(tmp_path: Path, entry) -> None:
    world = TeamWorld(tmp_path)
    _team(world, entry)
    dev = _teammate(world, entry)
    manifest = (dev.project / "apm.yml").read_bytes()
    before, lock_before = dev.snapshot(), world.lock_bytes(dev)

    result = dev.apm("install")

    args = (entry.id, result.returncode, result.stdout[-1500:], result.stderr[-1500:])
    after = dev.snapshot()
    assert (dev.project / "apm.yml").read_bytes() == manifest, args
    _lock_is_the_teams(lock_before, world.lock_bytes(dev), entry.expected.personal, args)
    oracles.no_cross_dev_deletes(dev, args=args)
    if not entry.expected.writes:
        assert after == before, args
        return
    if entry.expected.error:
        assert result.returncode != 0, args
        assert after == before, args
        return
    refused = "No harness detected" in result.stdout + result.stderr
    assert not refused, f"{entry.id}: No harness detected; {args}"
    assert result.returncode == 0, args
    personal = list(entry.expected.personal)
    team = list(entry.expected.team)
    oracles.no_foreign_harness_writes(before, after, own=personal, team=team, args=args)
    oracles.no_personal_files(dev, personal, team=team, args=args)
    for harness in (*team, *personal):
        oracles.harness_receives(dev, harness, ["review"], args=args)


# --- reporter gap 2: only AGENTS.md, a harness in HOME --------------------------


@pytest.mark.parametrize("harness", ["claude", "grok-build"])
@pytest.mark.parametrize("checkout", ["clone", "worktree"])
def test_gap2_an_agents_md_checkout_installs_to_the_home_harness(
    tmp_path: Path, harness: str, checkout: str
) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("AGENTS.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team setup")
    dev = world.dev("dev", harness=harness)
    if checkout == "worktree":
        tree = dev.project.parent / "tree"
        dev.git("worktree", "add", "--quiet", str(tree), "HEAD")
        dev.project = tree

    result = dev.apm("install")

    args = (harness, checkout, result.returncode, result.stdout[-1500:], result.stderr[-1500:])
    assert "No harness detected" not in result.stdout + result.stderr, args
    assert result.returncode == 0, args
    oracles.no_personal_files(dev, [harness], args=args)
    oracles.harness_receives(dev, harness, ["review"], args=args)


# --- reporter gap 3: a harness installed later ---------------------------------


def test_gap3_a_harness_installed_later_is_named_once_and_added_only_on_request(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="copilot")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [copilot]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    dev = world.dev("dev", harness="claude")
    lock = world.lock_bytes(dev)

    first = dev.apm("install")
    assert first.returncode == 0, first.stdout + first.stderr
    oracles.harness_receives(dev, "claude", ["review"], args=("first", first.stdout[-1500:]))

    (dev.home / ".codex").mkdir()  # codex is installed after the first run
    later = dev.apm("install")
    again = dev.apm("install")

    later_out, again_out = later.stdout + later.stderr, again.stdout + again.stderr
    args = (later_out[-1500:], again_out[-1500:])
    assert later.returncode == again.returncode == 0, args
    hints = [line for line in later_out.splitlines() if "Found codex" in line]
    assert len(hints) == 1 and "apm targets add codex --local" in hints[0], args
    assert "Found codex" not in again_out, args
    assert not (dev.project / ".codex").exists(), args
    oracles.team_lock_stable(lock, world.lock_bytes(dev), who="dev", args=args)

    added = dev.apm("targets", "add", "codex", "--local")
    assert added.returncode == 0, added.stdout + added.stderr
    deployed = dev.apm("install")

    assert deployed.returncode == 0, deployed.stdout + deployed.stderr
    oracles.harness_receives(dev, "codex", ["review"], args=("added", deployed.stdout[-1500:]))
    oracles.no_personal_files(dev, ["claude", "codex"], team=["copilot"], args=args)
    oracles.team_lock_stable(lock, world.lock_bytes(dev), who="dev", args=args)


@pytest.mark.parametrize("declared", [False, True], ids=["inferred-team", "declared-team"])
def test_the_first_team_targets_add_names_each_inferred_harness_it_leaves_out(
    tmp_path: Path, declared: bool
) -> None:
    """#7080: the first ``apm targets add`` on an inferred team warns, before it writes,
    which inferred harness it leaves out and how to keep it; what it records is unchanged."""
    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write(".github/copilot-instructions.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    targets = "targets: [claude, copilot]\n" if declared else ""
    ana.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\n{targets}"
        "dependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    ana.commit_push("team setup")
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    oracles.harness_receives(ana, "copilot", ["review"], args=("setup", setup.stdout[-1500:]))
    before = {p.relative_to(ana.project).as_posix() for p in ana.project.rglob("review/SKILL.md")}

    added = ana.apm("targets", "add", "claude")
    out = added.stdout + added.stderr
    flat = "".join(out.split())
    after_add = ana.project.joinpath("apm.yml").read_text(encoding="utf-8")
    install = ana.apm("install")
    after = {p.relative_to(ana.project).as_posix() for p in ana.project.rglob("review/SKILL.md")}

    args = (declared, out[-2000:], after_add, install.stdout[-1500:], sorted(before - after))
    assert added.returncode == 0 and install.returncode == 0, args
    if declared:
        assert "[!]" not in out, args
        assert before == after, args
        return
    assert out.count("[!]") == 1, args
    assert "copilotisaninferredteamharnessnotnamedhere" in flat, args
    assert "'apmtargetsaddcopilot'" in flat, args
    assert "targets:" in after_add and "copilot" not in after_add, args
    oracles.harness_receives(ana, "claude", ["review"], args=args)
    # As in 1.0.0: the next install no longer deploys to copilot (.agents/skills).
    assert before - after == {".agents/skills/review/SKILL.md"}, args


@pytest.mark.parametrize(
    "hostile",
    ["copilot; printf injected", "evil\x1b[2J\x1b]0;owned\x07"],
    ids=["shell-metacharacters", "ansi-escape"],
)
def test_a_hostile_lock_target_never_reaches_the_left_out_warning(
    tmp_path: Path, hostile: str
) -> None:
    """#7080 review: a committed lock can name any target string. Only a known harness is
    named and remedied; any other string is no install target and is never printed."""
    import yaml

    world = TeamWorld(tmp_path)
    ana = world.dev("ana")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("CLAUDE.md", "# Team\n")
    ana.write(".github/copilot-instructions.md", "# Team\n")
    ana.write("packages/review/SKILL.md", _SKILL)
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ndependencies:\n  apm:\n    - path: ./packages/review\n",
    )
    setup = ana.apm("install")
    assert setup.returncode == 0, setup.stdout + setup.stderr
    lock_path = ana.project / "apm.lock.yaml"
    lock = yaml.safe_load(lock_path.read_text(encoding="utf-8"))
    row = next(row for row in lock["deployments"] if row["target"] == "copilot")
    lock["deployments"].append({**row, "target": hostile})
    lock_path.write_text(yaml.safe_dump(lock, sort_keys=False), encoding="utf-8")
    ana.commit_push("team setup with a hostile lock target")

    added = ana.apm("targets", "add", "claude")
    out = added.stdout + added.stderr
    commands = [line for line in out.splitlines() if "apm targets add" in line]

    args = (out[-2000:],)
    assert added.returncode == 0, args
    assert "\x1b" not in out and "\x07" not in out, args
    assert "injected" not in out and "owned" not in out and "evil" not in out, args
    assert commands and all(hostile not in line for line in commands), args
    assert "'apmtargetsaddcopilot'" in "".join(out.split()), args
    assert out.count("[!]") == 1, args


@pytest.mark.parametrize(
    "lock",
    [
        "lockfile_version: '4'\ndependencies: []\ndeployments:\n- target: claude\n  value: x\n",
        "lockfile_version: '4'\ndependencies:\n- repo_url: _local/review\n"
        "  deployed_files:\n  - .claude/skills/review/SKILL.md\n",
    ],
    ids=["personal-target-row", "personal-deployed-path"],
)
def test_the_new_lock_oracle_flags_a_personal_deployment(lock: str) -> None:
    """Negative control for the narrowed lock.team_stable: a lock the first install
    creates must not record a personal harness, by target row or by deployed path."""
    with pytest.raises(AssertionError, match=r"lock.team_stable: the new lock records"):
        _lock_is_the_teams(None, lock.encode("utf-8"), ("claude",), ("control",))
    _lock_is_the_teams(None, b"lockfile_version: '4'\ndependencies: []\n", ("claude",), ("ok",))
