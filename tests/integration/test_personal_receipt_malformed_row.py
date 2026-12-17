"""A malformed personal receipt row never reads as an absent receipt (Copilot on #6923).

PROMISE: P-INV-I1 -- team orphan cleanup keeps a personal output force-added to
git while this clone's personal receipt claims it; a record with a malformed row
(a hash missing) is unreadable, so it may claim every candidate (fail closed),
never none. Component: the owner's answer is read in-process on a real clone.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.lifecycle.team_world import TeamWorld

pytestmark = [
    pytest.mark.component,
    pytest.mark.promise("P-INV-I1"),
]

_SOLO = ".agents/skills/solo/SKILL.md"


def _skill(name: str) -> str:
    return f"---\nname: {name}\ndescription: {name.title()}\n---\n{name.title()} the change.\n"


def test_a_malformed_receipt_row_keeps_every_force_added_claim(tmp_path: Path) -> None:
    from apm_cli.install.overlay_pull_risk import cleanup_keeps

    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _skill("solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/solo\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0 and (bob.project / _SOLO).is_file(), first.stderr
    bob.git("add", "-f", _SOLO)
    assert cleanup_keeps(bob.project, [_SOLO]) == {_SOLO}
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    next(iter(data["receipt"]["files"].values())).pop("sha256")
    state.write_text(json.dumps(data), encoding="utf-8")

    kept = cleanup_keeps(bob.project, [_SOLO])

    assert kept == {_SOLO}, kept


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sha256", None),
        ("stamp", None),
        ("shared", None),
        ("verified_at", "invalid"),
        ("project", None),
        ("root", None),
        ("root", "invalid"),
        ("roots", None),
    ],
    ids=[
        "no-hash",
        "null-stamp",
        "null-shared",
        "text-verified-at",
        "null-project",
        "null-root",
        "text-root",
        "no-roots",
    ],
)
def test_a_reinstall_never_publishes_a_receipt_over_a_malformed_row(
    tmp_path: Path, field: str, value: object
) -> None:
    # Copilot on #6934: with a personal harness active, publication retired the
    # personal layer through a non-strict read (a malformed row read as none) and saved
    # a receipt without the force-added claim, so a later cleanup could delete the file.
    # The record now keeps its bytes, the file stays, and the record is named once.
    world = TeamWorld(tmp_path)
    ana = world.dev("ana", harness="claude")
    ana.write(".gitignore", "apm_modules/\n")
    ana.write("packages/solo/apm.yml", "name: solo\nversion: 1.0.0\ntargets: [cursor]\n")
    ana.write("packages/solo/.apm/skills/solo/SKILL.md", _skill("solo"))
    ana.write(
        "apm.yml",
        "name: team\nversion: 1.0.0\ntargets: [claude]\n"
        "dependencies:\n  apm:\n    - path: ./packages/solo\n",
    )
    assert ana.apm("install").returncode == 0
    ana.commit_push("team setup")
    bob = world.dev("bob", harness="cursor")
    first = bob.apm("install")
    assert first.returncode == 0 and (bob.project / _SOLO).is_file(), first.stderr
    bob.git("add", "-f", _SOLO)
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    row = next(iter(data["receipt"]["files"].values()))
    if value is None and field == "sha256":
        row.pop(field)
    elif field == "roots":
        data["receipt"].pop("roots")  # rows with no identity map: read as none (Copilot)
    else:
        row[field] = value  # a field the receipt decoder reads, with the wrong type
    state.write_text(json.dumps(data), encoding="utf-8")
    corrupted = state.read_bytes()

    runs = [bob.apm("install"), bob.apm("install")]

    for run in runs:
        output = " ".join((run.stdout + run.stderr).split())
        assert run.returncode == 0, output
        assert output.count("a receipt row is malformed") == 1, output
    assert state.read_bytes() == corrupted
    assert (bob.project / _SOLO).is_file()


def test_an_orphan_row_missing_its_hash_makes_the_record_unreadable(tmp_path: Path) -> None:
    # Copilot on #6934 (overlay_state_file:171): a displaced project's orphan rows are
    # decoded too (owned_rows), so one missing its hash must make the record unreadable,
    # never read as none, or the next save drops that identity's orphan claim.
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, load_state

    state = tmp_path / "harness-overlay.json"
    good = {"harness": "cursor", "sha256": "a" * 64, "project": "."}
    orphan = {"path": _SOLO, "root": [1, 2], "harness": "cursor", "project": "."}
    record = {"receipt": {"files": {"x/SKILL.md": good}, "roots": {}, "orphans": [orphan]}}
    state.write_text(json.dumps(record), encoding="utf-8")
    before = state.read_bytes()

    with pytest.raises(OverlayStateUnreadable, match="malformed"):
        load_state(state)

    assert state.read_bytes() == before
    orphan["sha256"] = "b" * 64
    state.write_text(json.dumps(record), encoding="utf-8")
    assert load_state(state)[0]["receipt"]["orphans"][0]["path"] == _SOLO  # control


@pytest.mark.parametrize(
    ("root", "roots", "readable"),
    [
        (None, {}, False),
        ("invalid", {}, False),
        ([1, 2], None, False),
        ([9, 9, [9, 8], [9, 7]], {}, True),
        ("legacy", {}, True),
    ],
    ids=["null-root", "text-root", "no-roots", "foreign-identity", "legacy-row"],
)
def test_a_present_root_identity_and_the_roots_map_are_checked_on_read(
    tmp_path: Path, root: object, roots: object, readable: bool
) -> None:
    # Copilot on #6934 (overlay_state_file:175, :198): a row whose present root identity
    # is not a list of ints, or rows with no roots map, were read as none (even strictly),
    # dropping the force-added claim. They now make the record unreadable. Controls: a
    # valid foreign identity and a legacy row (no root, matched by offset) still load.
    from apm_cli.install.overlay_state_file import OverlayStateUnreadable, load_state

    state = tmp_path / "harness-overlay.json"
    row: dict = {"harness": "cursor", "sha256": "a" * 64, "project": "."}
    if root != "legacy":
        row["root"] = root
    receipt: dict = {"files": {_SOLO: row}}
    if roots is not None:
        receipt["roots"] = roots
    state.write_text(json.dumps({"receipt": receipt}), encoding="utf-8")
    before = state.read_bytes()

    if readable:
        assert load_state(state)[0]["receipt"]["files"][_SOLO]["sha256"] == "a" * 64
    else:
        with pytest.raises(OverlayStateUnreadable, match="malformed"):
            load_state(state)
    assert state.read_bytes() == before
