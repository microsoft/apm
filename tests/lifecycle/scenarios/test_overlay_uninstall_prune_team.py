"""Personal overlay x uninstall and prune with a teammate pull, one HOME per developer (G4, G9).

TeamWorld companion of journeys J36 and J38 (tests/lifecycle/journeys/consumer/).
A yaml journey shares one HOME across its clones; here Ana, Bob and the CI
runner each have their own HOME and clone (Ana writes the team, Carol adds a
personal harness), so a teammate's commit reaches the
developer through a real ``git pull`` of a shared remote.

Promises (Law A, I1, I2, I5, I7):

* a teammate's dropped package retires my personal copies of it on my next
  install or prune, and an edited copy is kept and named once;
* ``apm uninstall`` retires only the named package's personal files;
* nothing git tracks is changed or deleted by a personal retire, also on a
  shared root (.agents/skills read by the team target and a personal one);
* ``apm prune --dry-run`` writes nothing; a converged install is a byte no-op;
* the team's committed state passes ``apm install`` and ``apm audit --ci`` in CI.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.lifecycle import team_oracles as oracles
from tests.lifecycle.team_world import Dev, TeamWorld

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.integration,
    pytest.mark.promise("P-INV-I5", "P-INV-I7"),
]

_BLOCK_START = "# >>> APM-managed personal harness files"
_BLOCK_END = "# <<< APM-managed personal harness files"
_POLICY = (
    'name: team-org\nversion: "1.0"\nenforcement: block\ndependencies:\n  deny: [acme/forbidden]\n'
)
_EDIT = "my personal edit\n"


def _args(dev: Dev, result) -> tuple:
    return (
        dev.name,
        result.command[-3:],
        result.returncode,
        result.stdout[-3000:],
        result.stderr[-3000:],
    )


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name.title()}\n---\n{name.title()} the change.\n"


def _governed(dev: Dev, tmp_path: Path) -> Dev:
    """Every developer runs under the org's enforcing policy (policy ON)."""
    source = tmp_path / "org-policy.yml"
    if not source.is_file():
        source.write_text(_POLICY, encoding="utf-8")
    dev.env["APM_POLICY_SOURCE"] = str(source)
    return dev


def _team(world: TeamWorld, tmp_path: Path, target: str) -> Dev:
    """Ana commits a team on *target* with two local packages and their deployed files."""
    author = _governed(world.dev("ana"), tmp_path)
    author.write(".gitignore", "apm_modules/\n")
    for name in ("review", "notes"):
        author.write(f"packages/{name}/apm.yml", f"name: {name}\nversion: 1.0.0\n")
        author.write(f"packages/{name}/.apm/skills/{name}/SKILL.md", _skill(name))
    author.write(
        "apm.yml",
        f"name: team\nversion: 1.0.0\ntargets: [{target}]\n"
        "dependencies:\n  apm:\n    - path: ./packages/review\n    - path: ./packages/notes\n",
    )
    setup = author.apm("install")
    assert setup.returncode == 0, _args(author, setup)
    author.commit_push("team setup")
    return author


def _personal(world: TeamWorld, tmp_path: Path, name: str, harness: str) -> Dev:
    """A developer who adds *harness* for themself only and installs."""
    dev = _governed(world.dev(name), tmp_path)
    added = dev.apm("targets", "add", harness, "--local")
    assert added.returncode == 0, _args(dev, added)
    installed = dev.apm("install")
    assert installed.returncode == 0, _args(dev, installed)
    assert not dev.status(), ("personal outputs must stay out of git status", dev.status())
    return dev


def _receipt(dev: Dev) -> dict:
    from apm_cli.install.harness_overlay import load_receipt

    return load_receipt(dev.project)


def _mine(dev: Dev, package: str) -> list[str]:
    """Receipt paths of *package*'s personal outputs (probed, never hardcoded)."""
    return sorted(p for p, entry in _receipt(dev).items() if entry.owner == f"./packages/{package}")


def _exclude_block(dev: Dev) -> list[str]:
    exclude = dev.project / ".git" / "info" / "exclude"
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.is_file() else []
    if _BLOCK_START not in "\n".join(lines):
        return []
    start = next(i for i, line in enumerate(lines) if line.startswith(_BLOCK_START))
    end = next(i for i in range(start, len(lines)) if lines[i].startswith(_BLOCK_END))
    return [line for line in lines[start + 1 : end] if line.strip()]


def _tracked_bytes(dev: Dev) -> dict[str, bytes]:
    listed = dev.git("ls-files", "-z").stdout.split("\0")
    return {p: (dev.project / p).read_bytes() for p in listed if p and (dev.project / p).is_file()}


def _bob_drops_notes(world: TeamWorld, tmp_path: Path, *, by_hand: bool) -> Dev:
    """Bob (his own HOME, no personal harness) drops the notes package and pushes."""
    bob = _governed(world.dev("bob"), tmp_path)
    if by_hand:
        manifest = (bob.project / "apm.yml").read_text(encoding="utf-8")
        bob.write("apm.yml", manifest.replace("    - path: ./packages/notes\n", ""))
        result = bob.apm("install")
    else:
        assert bob.apm("install").returncode == 0
        result = bob.apm("uninstall", "./packages/notes")
    assert result.returncode == 0, _args(bob, result)
    bob.commit_push("drop notes")
    return bob


def _edit(dev: Dev, relative: str) -> None:
    path = dev.project / relative
    path.write_text(path.read_text(encoding="utf-8") + _EDIT, encoding="utf-8")


# -- G4: overlay x uninstall -------------------------------------------------------


@pytest.mark.parametrize(
    "edited",
    [pytest.param(False, id="clean"), pytest.param(True, id="edited")],
)
def test_a_teammates_uninstall_retires_my_personal_copies_on_pull(
    tmp_path: Path, edited: bool
) -> None:
    world = TeamWorld(tmp_path)
    _team(world, tmp_path, "copilot")
    carol = _personal(world, tmp_path, "carol", "claude")
    review, notes = _mine(carol, "review"), _mine(carol, "notes")
    assert review and notes, _receipt(carol)
    if edited:
        _edit(carol, review[0])
    _bob_drops_notes(world, tmp_path, by_hand=False)
    carol.pull()
    tracked = _tracked_bytes(carol)

    result = carol.apm("install")

    args = _args(carol, result)
    assert result.returncode == 0, args
    left = [p for p in notes if (carol.project / p).exists()]
    assert not left, f"PERSONAL-ORPHAN a dropped package's personal copy stayed: {left} {args}"
    assert not [p for p in notes if f"/{p}" in _exclude_block(carol)], (
        _exclude_block(carol),
        args,
    )
    assert _tracked_bytes(carol) == tracked, ("Law A: install changed a tracked file", args)
    oracles.no_cross_dev_deletes(carol, args=args)
    if edited:
        output = result.stdout + result.stderr
        named = [line for line in output.splitlines() if review[0] in line]
        assert len(named) == 1, (
            f"PERSONAL-ORPHAN the edited file is named {len(named)} times: {args}"
        )
        assert "Not deploying your claude" not in output, (
            f"PERSONAL-ORPHAN harness withheld: {args}"
        )


def test_uninstall_keeps_my_edited_personal_file_names_it_once_and_shrinks_the_exclude_block(
    tmp_path: Path,
) -> None:
    world = TeamWorld(tmp_path)
    _team(world, tmp_path, "copilot")
    carol = _personal(world, tmp_path, "carol", "claude")
    review = _mine(carol, "review")
    edited = review[0]
    _edit(carol, edited)
    lock_rows_before = (carol.project / "apm.lock.yaml").read_text(encoding="utf-8")
    assert "./packages/review" in lock_rows_before
    untouched = {
        p: b
        for p, b in _tracked_bytes(carol).items()
        if "/review/" not in p and p not in {"apm.yml", "apm.lock.yaml", ".gitattributes"}
    }

    result = carol.apm("uninstall", "./packages/review")

    args = _args(carol, result)
    assert result.returncode == 0, args
    assert (carol.project / edited).read_text(encoding="utf-8").endswith(_EDIT), args
    kept = [line for line in result.stdout.splitlines() if edited in line]
    assert len(kept) == 1 and "Kept your edited personal file" in kept[0], (kept, args)
    assert _mine(carol, "review") == [edited], (_receipt(carol), args)
    block = _exclude_block(carol)
    assert f"/{edited}" in block, ("the kept edited file must stay out of git", block, args)
    assert not [p for p in _mine(carol, "notes") if f"/{p}" not in block], (block, args)
    assert "./packages/review" not in (carol.project / "apm.lock.yaml").read_text(encoding="utf-8")
    after = _tracked_bytes(carol)
    assert {p: after.get(p) for p in untouched} == untouched, ("Law A", args)
    # The uninstall is the team's change: committing everything never shares the kept file.
    carol.commit_push("drop review")
    assert not carol.git("ls-files", edited).stdout.strip(), args
    ci = _governed(world.ci(), tmp_path)
    for argv in (("install",), ("audit", "--ci")):
        gate = ci.apm(*argv)
        assert gate.returncode == 0, _args(ci, gate)
    assert not (ci.project / edited).exists(), "the personal file reached the team commit"


def test_uninstall_retires_only_the_named_packages_personal_files(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world, tmp_path, "copilot")
    carol = _personal(world, tmp_path, "carol", "claude")
    notes = _mine(carol, "notes")
    _bob_drops_notes(world, tmp_path, by_hand=False)
    carol.pull()  # no install: the notes copies are orphans in Ana's receipt

    result = carol.apm("uninstall", "./packages/review")

    args = _args(carol, result)
    assert result.returncode == 0, args
    # Only the named package's entries retire, announced or not (QL #6972 expectation).
    swept = [p for p in notes if not (carol.project / p).exists()]
    assert not swept, f"UNINSTALL-SWEEP removed another package's personal files: {swept} {args}"


def test_a_shared_root_uninstall_never_touches_a_team_file_my_personal_harness_reads(
    tmp_path: Path,
) -> None:
    """Team agent-skills and a personal pi both read .agents/skills: nothing there is
    personal, so uninstall removes only the named package's team copy (Law A)."""
    world = TeamWorld(tmp_path)
    _team(world, tmp_path, "agent-skills")
    carol = _personal(world, tmp_path, "carol", "pi")
    assert not _receipt(carol) and not _exclude_block(carol), (
        _receipt(carol),
        _exclude_block(carol),
    )
    review = sorted(p for p in _tracked_bytes(carol) if p.startswith(".agents/skills/review/"))
    assert review, _tracked_bytes(carol)
    before = _tracked_bytes(carol)

    result = carol.apm("uninstall", "./packages/notes")

    args = _args(carol, result)
    assert result.returncode == 0, args
    changed = sorted(p for p, b in before.items() if _tracked_bytes(carol).get(p) != b)
    allowed = {"apm.yml", "apm.lock.yaml", ".gitattributes"}
    stray = [p for p in changed if p not in allowed and not p.startswith(".agents/skills/notes/")]
    assert not stray, ("Law A: a team file outside the uninstalled package changed", stray, args)
    assert all((carol.project / p).read_bytes() == before[p] for p in review), args
    assert [p for p in changed if p.startswith(".agents/skills/notes/")], args


# -- G9: overlay x prune -------------------------------------------------------------


def test_prune_dry_run_after_a_pull_writes_nothing(tmp_path: Path) -> None:
    world = TeamWorld(tmp_path)
    _team(world, tmp_path, "claude")
    carol = _personal(world, tmp_path, "carol", "cursor")
    _bob_drops_notes(world, tmp_path, by_hand=True)
    carol.pull()
    before, receipt, block = carol.snapshot(), _receipt(carol), _exclude_block(carol)
    orphan = carol.project / "apm_modules" / "_local" / "notes"
    assert orphan.exists(), "precondition: the dropped package is an apm_modules orphan"

    result = carol.apm("prune", "--dry-run")

    args = _args(carol, result)
    assert result.returncode == 0, args
    assert carol.snapshot() == before and orphan.exists(), args
    assert _receipt(carol) == receipt and _exclude_block(carol) == block, args
    assert "(would be removed)" in result.stdout, args


@pytest.mark.parametrize(
    "edited", [pytest.param(False, id="clean"), pytest.param(True, id="edited")]
)
def test_prune_after_a_pull_retires_my_personal_outputs_and_install_converges(
    tmp_path: Path, edited: bool
) -> None:
    world = TeamWorld(tmp_path)
    _team(world, tmp_path, "claude")
    carol = _personal(world, tmp_path, "carol", "cursor")
    notes = _mine(carol, "notes")
    assert notes, _receipt(carol)
    if edited:
        _edit(carol, notes[0])
    edited_bytes = (carol.project / notes[0]).read_bytes() if edited else None
    _bob_drops_notes(world, tmp_path, by_hand=True)
    carol.pull()
    tracked = _tracked_bytes(carol)

    preview = carol.apm("prune", "--dry-run")
    result = carol.apm("prune")

    args = (_args(carol, preview), _args(carol, result))
    assert preview.returncode == 0 and result.returncode == 0, args
    if edited:
        kept = carol.project / notes[0]
        assert kept.is_file() and kept.read_bytes() == edited_bytes, (
            f"DATA-LOSS prune deleted or changed the edited personal file {notes[0]}: {args}"
        )
    assert _tracked_bytes(carol) == tracked, ("Law A: prune changed a tracked file", args)
    unnamed = [p for p in notes if p not in preview.stdout]
    assert not unnamed, f"PRUNE-PERSONAL the preview does not name {unnamed}: {args}"
    retire = notes[1:] if edited else notes
    left = [p for p in retire if (carol.project / p).exists()]
    assert not left, f"PRUNE-PERSONAL prune left personal outputs {left}: {args}"
    if edited:
        named = [line for line in result.stdout.splitlines() if notes[0] in line]
        assert len(named) == 1 and "Kept" in named[0], (
            f"PRUNE-PERSONAL the edited output is not named once as kept: {named} {args}"
        )
    before = carol.snapshot()
    converged = carol.apm("install")
    assert converged.returncode == 0, _args(carol, converged)
    assert carol.snapshot() == before, (
        f"PRUNE-PERSONAL install after prune is no byte no-op: {args}"
    )


@pytest.mark.lifecycle_smoke
def test_install_names_a_kept_edit_once_after_prune_and_a_removed_personal_harness(
    tmp_path: Path,
) -> None:
    """The kept file's package is dropped and its harness removed: both retirements
    of one install keep it, and its line prints once (#7733)."""
    world = TeamWorld(tmp_path)
    _team(world, tmp_path, "claude")
    carol = _personal(world, tmp_path, "carol", "cursor")
    notes = _mine(carol, "notes")
    assert notes, _receipt(carol)
    edited = notes[0]
    _edit(carol, edited)
    edited_bytes = (carol.project / edited).read_bytes()
    _bob_drops_notes(world, tmp_path, by_hand=True)
    carol.pull()
    for argv in (("prune",), ("targets", "remove", "cursor", "--local")):
        step = carol.apm(*argv)
        assert step.returncode == 0, _args(carol, step)
    assert _mine(carol, "notes") == [edited], ("precondition: still receipted", _receipt(carol))

    result = carol.apm("install")

    args = _args(carol, result)
    assert result.returncode == 0, args
    output = result.stdout + result.stderr
    kept = [line for line in output.splitlines() if "Kept your edited personal file" in line]
    assert len(kept) == 1 and edited in kept[0], (
        f"PERSONAL-ORPHAN the kept edit is named {len(kept)} times: {args}"
    )
    assert (carol.project / edited).read_bytes() == edited_bytes, (
        f"DATA-LOSS install changed the edited personal file {edited}: {args}"
    )
