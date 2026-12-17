"""O8a credits advice wherever a step prints it, not only on a failing step (#6510).

The journey runner's own O8a decisions on stub steps: a warning step that declares its
remedy, a step that runs an earlier step's printed advice (``hint``), and a step that
prints and runs its own advice (``advice_in_step``). The journeys that use them run in
tests/lifecycle/journeys/test_journeys.py.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.lifecycle.journeys.test_journeys import JourneyRun, _credited

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-OWN-remediation-advice")]


def test_o8a_credits_the_remedy_a_warning_step_prints() -> None:
    """#6510: a step that exits 0 but warns with 'apm ...' advice and declares the remedy
    earns O8a; a green step without a remedy earns none."""
    step = {
        "n": 3,
        "run": ["apm install"],
        "exit": 0,
        "remediate": [{"advice": "apm lifecycle trust"}],
        "rerun": ["apm install"],
    }

    assert _credited(step, "O8a")
    assert not _credited({**step, "remediate": None, "rerun": None}, "O8a")


_APPROVE = "Review each definition, then run 'apm approve <package>' to pin its executables."
# The same remedy in a reworded, recounted warning (#6746 review): still not cleared.
_RECOUNTED = "[!] 2 package(s) not approved: run 'apm approve <package>' for each."


@pytest.mark.parametrize(
    ("printed", "later", "expected"),
    [
        (True, "[+] Approved lifecycle/p-exec", []),
        (True, _APPROVE, ["the advice did not clear step 2's warning: " + repr(_APPROVE)]),
        (False, "[+] Approved lifecycle/p-exec", ["step 2 prints no line carrying the advice"]),
        (True, _RECOUNTED, ["the advice did not clear step 2's warning: " + repr(_RECOUNTED)]),
    ],
    ids=["cleared", "still-warns", "advice-not-printed", "recount"],
)
def test_o8a_on_a_hint_step_requires_the_printed_advice_to_clear_the_warning(
    tmp_path: Path, printed: bool, later: str, expected: list[str]
) -> None:
    """#6510: a step that runs the advice an earlier warning step printed earns O8a only
    when the advice was printed and the printing step's warning is gone from its output."""
    source = f"[!] 1 package(s) not approved.\n{_APPROVE}\n" if printed else "[+] Done.\n"
    stub = SimpleNamespace(
        world=SimpleNamespace(project=tmp_path),
        _hint=lambda hint: (hint["advice"], ""),
        _printed=lambda n: source,
    )
    stub._o8a_hint = lambda facts: JourneyRun._o8a_hint(stub, facts)
    hint = {"from": 2, "advice": "apm approve <package>", "values": {"<package>": "p"}}
    facts = SimpleNamespace(step={"n": 3, "hint": hint}, text=later, record=lambda *_a: None)

    assert JourneyRun._o8a(stub, facts) == expected


_PREVIEWED = "[i] Run 'apm audit --strip' to apply the previewed removals."


@pytest.mark.parametrize(("cleaned", "expected"), [(True, 0), (False, 1)])
def test_o8a_in_step_requires_a_read_only_rerun_without_the_advice(
    cleaned: bool, expected: int
) -> None:
    """#6510: a dry-run's advice run by a later command of the same step earns O8a only when
    a read-only rerun after the step no longer prints it (an incomplete strip still does)."""

    def command(line: str, stdout: str) -> SimpleNamespace:
        result = SimpleNamespace(returncode=0, stdout=stdout, stderr="")
        return SimpleNamespace(line=line, result=result, stdout=stdout, stderr="")

    rerun = command(
        "apm audit --strip --dry-run", "[+] Nothing to strip." if cleaned else _PREVIEWED
    )
    stub = SimpleNamespace(_execute=lambda line, world=None: rerun)
    stub._o8a_in_step = lambda facts: JourneyRun._o8a_in_step(stub, facts)
    step = {
        "n": 5,
        "advice_in_step": {"advice": "apm audit --strip", "rerun": ["apm audit --strip --dry-run"]},
    }
    commands = [
        command("apm audit --strip --dry-run", f"[i] 1 file(s) would be modified\n{_PREVIEWED}"),
        command("apm audit --strip", "[+]   Cleaned: SKILL.md"),
    ]
    facts = SimpleNamespace(step=step, commands=commands, record=lambda *_a: None)

    problems = JourneyRun._o8a(stub, facts)

    assert len(problems) == expected, problems
    assert all("still warns" in problem for problem in problems), problems


def _tree(root: Path) -> dict[str, tuple]:
    """Every entry under *root*: kind, bytes or link target, and mode."""
    entries: dict[str, tuple] = {}
    for path in sorted(root.rglob("*")):
        key = path.relative_to(root).as_posix()
        if path.is_symlink():
            entries[key] = ("link", os.readlink(path))
        elif path.is_dir():
            entries[key] = ("dir", path.stat().st_mode)
        else:
            entries[key] = ("file", path.read_bytes(), path.stat().st_mode)
    return entries


def test_restored_puts_the_world_back_byte_and_tree_equal(tmp_path: Path) -> None:
    """J10 (#6746): the O8a probe runs in place, then the world is exactly what it was:
    added entries gone, changed bytes back in the same inode, deleted entries re-created."""
    from tests.lifecycle.world.clone import restored

    root = tmp_path / "world"
    (root / "home" / ".apm" / "deployment-receipts").mkdir(parents=True)
    (root / "home" / ".apm" / "deployment-receipts" / "k.json").write_bytes(b'{"r": 1}\n')
    (root / "project" / "gone").mkdir(parents=True)
    (root / "project" / "gone" / "a.md").write_bytes(b"a\n")
    (root / "project" / "apm.yml").write_bytes(b"name: p\n")
    if hasattr(os, "symlink") and os.name != "nt":
        (root / "project" / "link").symlink_to("apm.yml")
    before = _tree(root)
    inodes = {p: p.stat().st_ino for p in (root, root / "project", root / "project" / "apm.yml")}

    with restored(root):
        (root / "project" / "apm.yml").write_bytes(b"name: changed\n")
        (root / "home" / ".apm" / "deployment-receipts" / "k.json").unlink()
        (root / "project" / "gone" / "a.md").unlink()
        (root / "project" / "gone").rmdir()
        (root / "home" / ".apm" / "scripts-trust.json").write_bytes(b"{}\n")
        (root / "added").mkdir()

    assert _tree(root) == before
    # Receipts bind a root's inode (J03): surviving entries keep theirs.
    assert {p: p.stat().st_ino for p in inodes} == inodes
    assert sorted(p.name for p in tmp_path.iterdir()) == ["world"], "no snapshot is left"


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_restored_never_changes_a_file_outside_the_world_through_a_link(tmp_path: Path) -> None:
    """QL on #6896 (clone.py:79): the snapshot cleanup never relaxes permissions through a
    link, so a no-op probe keeps a live executable outside the world at its mode, and a
    dangling link in the world completes cleanly."""
    from tests.lifecycle.world.clone import restored

    tool = tmp_path / "outside" / "tool"
    tool.parent.mkdir()
    tool.write_bytes(b"#!/bin/sh\n")
    tool.chmod(0o755)
    root = tmp_path / "world"
    (root / "home" / "bin").mkdir(parents=True)
    (root / "home" / "bin" / "tool").symlink_to(tool)  # absolute, outside the world
    (root / "home" / "bin" / "gone").symlink_to(tmp_path / "missing")  # dangling
    before = _tree(root)

    with restored(root):
        pass

    assert stat.S_IMODE(tool.stat().st_mode) == 0o755
    assert _tree(root) == before


def _cli_world(tmp_path: Path):
    from tests.lifecycle.world.contract import World

    root = tmp_path / "world"
    home, project = root / "home", root / "project"
    apm_home = home / ".apm"
    project.mkdir(parents=True)
    apm_home.mkdir(parents=True)
    env = {"HOME": str(home), "APM_HOME": str(apm_home)}
    return World(root, project, home, apm_home, env, {}, None)


def _user_state(world) -> Path:
    """The receipt state APM keys by a hash of the resolved user root ($HOME)."""
    from unittest import mock

    from apm_cli.core.deployment_ledger import materialization_evidence_paths
    from apm_cli.core.scope import InstallScope

    with mock.patch.dict(
        os.environ, {"HOME": world.env["HOME"], "APM_HOME": world.env["APM_HOME"]}
    ):
        return materialization_evidence_paths(Path(world.env["HOME"]), InstallScope.USER)[0]


@pytest.mark.parametrize("cli_writes", [True, False], ids=["record-rebuilt", "record-absent"])
def test_o8a_probe_keeps_the_user_state_keys_its_world_paths_derive(
    tmp_path: Path, cli_writes: bool
) -> None:
    """J10 step 11 (#6746): 'apm install -g' rebuilds the user released record from the
    receipt state keyed by a hash of $HOME. The probe runs at the world's own paths, so
    the record is rebuilt and the world restored. Negative control: when the record is
    genuinely absent and the CLI writes none, the probe still fails."""
    from types import SimpleNamespace

    from tests.lifecycle.journeys.test_journeys import _released_record

    world = _cli_world(tmp_path)
    state = _user_state(world)
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_bytes(b'{"receipts": {}}\n')
    record = _released_record(world, "user")
    record.parent.mkdir(parents=True, exist_ok=True)
    if cli_writes:
        record.write_bytes(b"{not json")  # step 11's corrupt record, rebuilt by the advice
    before = _tree(world.root)

    def execute(line, probe=None):
        # Like the CLI: evidence is found under the key of the root it runs at.
        if line == "apm install -g" and cli_writes and _user_state(probe).is_file():
            _released_record(probe, "user").write_bytes(b'{"released": [], "version": 1}\n')
        result = SimpleNamespace(returncode=0, stdout="", stderr="")
        return SimpleNamespace(result=result, stdout="", stderr="")

    stub = SimpleNamespace(world=world, journey={"id": "J10"}, _execute=execute)
    stub._remediate = lambda probe, actions, text: JourneyRun._remediate(stub, probe, actions, text)
    outcome = {"has": {"$RELEASED_RECORD/user": ['"released"']}}
    step = {
        "n": 11,
        "remediate": [{"advice": "apm install -g", "outcome": outcome}],
        "rerun": ["apm uninstall -g p-skill@lifecycle-market"],
    }
    red = SimpleNamespace(result=SimpleNamespace(returncode=1))
    text = "[!] could not be read; running 'apm install -g' rebuilds it conservatively."
    facts = SimpleNamespace(step=step, text=text, apm=[red], record=lambda *_a: None)

    problems = JourneyRun._o8a(stub, facts)

    if cli_writes:
        assert problems == []
    else:
        assert problems == ["after 'apm install -g' $RELEASED_RECORD/user is missing"]
    assert _tree(world.root) == before, "the probe leaves the world as it found it"
