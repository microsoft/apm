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
    from apm_cli.core.receipt_orphans import _force_added_personal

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
    assert _force_added_personal(bob.project, [_SOLO]) == {_SOLO}
    state = bob.project / ".git" / "apm" / "harness-overlay.json"
    data = json.loads(state.read_text(encoding="utf-8"))
    next(iter(data["receipt"]["files"].values())).pop("sha256")
    state.write_text(json.dumps(data), encoding="utf-8")

    kept = _force_added_personal(bob.project, [_SOLO])

    assert kept == {_SOLO}, kept


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("sha256", None),
        ("stamp", None),
        ("shared", None),
        ("verified_at", "invalid"),
    ],
    ids=["no-hash", "null-stamp", "null-shared", "text-verified-at"],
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
