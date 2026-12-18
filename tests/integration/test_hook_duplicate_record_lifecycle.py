"""Duplicate hook ownership records never prove a user's byte-identical twin (#5681, R163).

PROMISE: P-LAW-ownership.preserve_unowned -- a record in ``apm-hooks.json``
proves exactly one merged entry. After the user edits an APM entry and the
same version is reinstalled (the edited entry's record equals the fresh
entry's), APM writes that record once. A hook entry the user then adds,
byte-identical to APM's, is the user's: a reinstall neither adopts nor removes
it, and an uninstall removes only APM's entry. A legacy sidecar that repeats a
record still proves one entry only: audit agrees, and the next merge writes it
once (source: #5681 apm-scope:v1 record).
CELL: OP={install(same version), uninstall, audit --ci} PRIM=hook(merged)
SCOPE={project,user} TGT=_MERGE_HOOK_TARGETS PROV={user-edited + user twin,
legacy duplicate record (2 or 3 copies), partial record (a twin no record covers is kept
and named), a package declaring one entry twice (deployed once, one record)}.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from tests.integration._install_audit_replay_kit import write
from tests.integration.test_hook_unproven_entry_notice_lifecycle import _USER_TARGETS, _Scoped

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned"),
]

_CELLS = [
    *((target, "project") for target in sorted(_MERGE_HOOK_TARGETS)),
    ("claude", "user"),
]


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _entries(cell: _Scoped) -> list[tuple[str, str]]:
    """Every merged entry as (event, canonical JSON), in file order."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    container = _MERGE_HOOK_TARGETS[cell.target].event_container_key
    return [
        (event, json.dumps(entry, sort_keys=True))
        for event, entries in doc[container].items()
        for entry in entries
    ]


def _deployed(cell: _Scoped) -> tuple[str, str]:
    """APM's unedited p.sh entry: exactly one."""
    found = [(e, j) for e, j in _entries(cell) if "p.sh" in j and " strict" not in j]
    assert len(found) == 1, found
    return found[0]


def _add_twin(cell: _Scoped, event: str, entry: str) -> None:
    """The user adds an entry byte-identical to APM's, at the end of the same event."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    container = _MERGE_HOOK_TARGETS[cell.target].event_container_key
    doc[container][event].append(json.loads(entry))
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _uninstall(cell: _Scoped):
    """``apm uninstall p`` in the cell's scope, whatever its exit code."""
    if cell.user:
        args = ("uninstall", "-g", cell.spec)
        return cell.world.apm(*args, cwd=cell.world.isolated.home, expect=None)
    return cell.world.apm("uninstall", cell.spec, expect=None)


def _remove_entries(cell: _Scoped, needle: str) -> None:
    """The user removes every merged entry whose JSON contains *needle*."""
    doc = json.loads(cell.config.read_text(encoding="utf-8"))
    container = _MERGE_HOOK_TARGETS[cell.target].event_container_key
    for event, entries in doc[container].items():
        doc[container][event] = [e for e in entries if needle not in json.dumps(e)]
    cell.config.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _records(cell: _Scoped, *, kept: bool = False) -> int:
    """p.sh records that prove an entry, or (*kept*) the tagged ones that only name it."""
    sidecar = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    return sum(
        "p.sh" in json.dumps(record) and ("_apm_kept" in record) == kept
        for records in sidecar.values()
        if isinstance(records, list)
        for record in records
    )


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_a_user_twin_survives_reinstall_and_uninstall(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """R163: one record proves one entry; the user's byte-identical twin is never APM's."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    cell.edit_entry()
    reinstall = cell.apm("install")  # same version: the edit is kept, the entry re-deployed
    assert reinstall.returncode == 0, _text(reinstall)
    sidecar = cell.sidecar.read_text(encoding="utf-8")
    assert (_records(cell), _records(cell, kept=True)) == (1, 1), sidecar  # one proves
    event, entry = _deployed(cell)
    _add_twin(cell, event, entry)
    edited = [j for _, j in _entries(cell) if " strict" in j]
    assert len(edited) == 1, _entries(cell)

    again = cell.apm("install")

    assert again.returncode == 0, _text(again)
    after = _entries(cell)
    assert after.count((event, entry)) == 2, after  # APM's entry and the user's twin
    assert [j for _, j in after if " strict" in j] == edited, after
    sidecar = cell.sidecar.read_text(encoding="utf-8")
    assert (_records(cell), _records(cell, kept=True)) == (1, 1), sidecar
    # R134: only the edited APM entry is named; the user's twin gives 0 lines (R94 S5).
    assert _text(again).count("Kept ") == 1, _text(again)
    assert _text(again).count("Kept an edited hook entry") == 1, _text(again)

    # #5602's R94b preflight owns what an uninstall leaves (R126): p's own edited
    # entry is p's candidate, so the uninstall refuses before any change.
    before = cell.config.read_bytes()
    refused = _uninstall(cell)

    text = _text(refused)
    assert refused.returncode == 1, text
    assert text.count("Cannot remove") == 1, text
    if cell.user:  # an absolute user-scope script path: #6280 masks it, nothing leaks
        notice = text.split("Cannot remove", 1)[1].split("): ", 1)[0] + ")"
        assert notice.endswith("(command: bash [REDACTED])"), text
        assert " strict" not in notice and "/p.sh" not in notice, text
        assert str(cell.world.isolated.home) not in notice, text
    else:
        assert text.count(" strict") == 1, text
    assert cell.config.read_bytes() == before

    # The refusal's remedy: remove the edited entry, then rerun. Only APM's proven copy
    # goes; the user's twin stays byte-identical and is named once (rule F).
    _remove_entries(cell, " strict")
    removed = _uninstall(cell)

    text = _text(removed)
    assert removed.returncode == 0, text
    assert "Cannot remove" not in text, text
    assert text.count("that runs a script of the removed package") == 1, text  # rule F
    left = _entries(cell)
    assert [pair for pair in left if "p.sh" in pair[1]] == [(event, entry)], left  # the twin
    assert not cell.sidecar.exists() or _records(cell) + _records(cell, kept=True) == 0


@pytest.mark.parametrize("copies", [2, 3])
def test_a_legacy_duplicate_record_proves_one_entry(
    tmp_path: Path, apm_binary_path: Path, copies: int
) -> None:
    """A sidecar repeating a record still audits clean, and the next merge writes it once."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    sidecar = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    for event, records in sidecar.items():
        sidecar[event] = records * copies
    cell.sidecar.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")
    assert _records(cell) == copies
    config = cell.config.read_bytes()

    audit = cell.apm("audit", "--ci", "--no-policy")

    assert audit.returncode == 0, _text(audit)
    assert cell.config.read_bytes() == config

    install = cell.apm("install")

    assert install.returncode == 0, _text(install)
    assert "Kept " not in _text(install), _text(install)
    assert cell.config.read_bytes() == config  # one entry, re-deployed in place
    sidecar = cell.sidecar.read_text(encoding="utf-8")
    assert (_records(cell), _records(cell, kept=True)) == (1, 0), sidecar


def test_a_twin_no_record_covers_is_kept_and_named(tmp_path: Path, apm_binary_path: Path) -> None:
    """Partial record: the sidecar proves some of p's entries, so nothing is adopted;
    a twin of a fresh entry that no record covers is kept and named once (R163, R133)."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    stop = {"hooks": [{"type": "command", "command": "bash ./scripts/p.sh stop"}]}
    hooks = json.loads((cell.package / ".apm" / "hooks" / "p.json").read_text(encoding="utf-8"))
    hooks["hooks"]["Stop"] = [stop]
    write(cell.package / ".apm" / "hooks" / "p.json", json.dumps(hooks))
    cell.apm("install")
    stop_entry = [j for e, j in _entries(cell) if e == "Stop"]
    assert len(stop_entry) == 1, _entries(cell)
    sidecar = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    sidecar.pop("Stop")  # the record of p's PreToolUse entry stays, Stop's is gone
    cell.sidecar.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")

    result = cell.apm("install")

    text = _text(result)
    assert result.returncode == 0, text
    assert text.count(f"[!] Kept the hook entries in {cell.shown}: ") == 1, text
    assert "apm-hooks.json has no record of it" in text, text
    after = _entries(cell)
    assert after.count(("Stop", stop_entry[0])) == 2, after  # kept beside the fresh one
    assert len([j for e, j in after if e == "PreToolUse"]) == 1, after  # proven, once
    settled = cell.config.read_bytes()

    rerun = cell.apm("install")  # the record now covers the twin's content: the user's copy

    assert rerun.returncode == 0 and "Kept " not in _text(rerun), _text(rerun)
    assert cell.config.read_bytes() == settled


_OTHER = [
    *(
        (target, "project", op)
        for target in ("claude", "cursor", "gemini")
        for op in ("prune", "uninstall")
    ),
    *(
        (target, "user", "uninstall")
        for target in ("claude", "cursor", "gemini")
        if target in _USER_TARGETS
    ),
]


def _foreign_copy(cell: _Scoped) -> None:
    """Add a record identical to p's, carrying another package's marker (RT-HK other_pkg)."""
    sidecar = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    for records in sidecar.values():
        records += [{**r, "_apm_source": "other-pkg"} for r in records if "p.sh" in json.dumps(r)]
    cell.sidecar.write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize(("target", "scope", "op"), _OTHER)
def test_another_packages_identical_record_never_proves_the_user_twin(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str, op: str
) -> None:
    """R163: one content proves ONE entry; a second identical record, even another
    package's, never authorises retiring the user's byte-identical twin."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    event, entry = _deployed(cell)
    _foreign_copy(cell)
    _add_twin(cell, event, entry)
    assert _entries(cell).count((event, entry)) == 2

    if op == "prune":
        cell.manifest([])
        result = cell.apm("prune")
    else:
        result = cell.apm("uninstall", cell.spec)

    assert result.returncode == 0, _text(result)
    left = [pair for pair in _entries(cell) if "p.sh" in pair[1]]
    assert left == [(event, entry)], left  # exactly the user twin, byte-identical


@pytest.mark.parametrize("target", ["claude", "cursor"])
def test_a_repeated_record_collapses_beside_a_user_twin(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """A repeated record beside a user twin is not an edit's record: install writes it once."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "project")
    event, entry = _deployed(cell)
    sidecar = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    cell.sidecar.write_text(
        json.dumps({e: rs + rs for e, rs in sidecar.items()}, indent=2) + "\n", encoding="utf-8"
    )
    _add_twin(cell, event, entry)

    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert _entries(cell).count((event, entry)) == 2, _entries(cell)  # APM's and the twin
    assert (_records(cell), _records(cell, kept=True)) == (1, 0), cell.sidecar.read_text(
        encoding="utf-8"
    )

    removed = cell.apm("uninstall", cell.spec)

    assert removed.returncode == 0, _text(removed)
    assert _entries(cell).count((event, entry)) == 1, _entries(cell)  # the user's copy stays


def _declare_twice(cell: _Scoped) -> None:
    """The package's own hooks.json lists its PreToolUse entry twice, byte-identical."""
    path = cell.package / ".apm" / "hooks" / "p.json"
    hooks = json.loads(path.read_text(encoding="utf-8"))
    hooks["hooks"]["PreToolUse"] = hooks["hooks"]["PreToolUse"] * 2
    write(path, json.dumps(hooks))


@pytest.mark.parametrize(("target", "scope"), _CELLS)
def test_a_package_declaring_identical_entries_stays_proven(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str
) -> None:
    """R163 x legit duplicates: a package that declares one entry twice deploys it once,
    with one record, so every entry it deploys is proven; reinstall and uninstall stay
    clean, and a user's identical third copy is the user's (QL, #5684 thread)."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    _declare_twice(cell)

    first = cell.apm("install")

    assert first.returncode == 0, _text(first)
    event, entry = _deployed(cell)  # the merge keeps one entry per (package, content)
    assert _records(cell) == 1, cell.sidecar.read_text(encoding="utf-8")
    settled = cell.config.read_bytes()

    again = cell.apm("install")

    assert again.returncode == 0, _text(again)
    assert "Kept " not in _text(again), _text(again)
    assert cell.config.read_bytes() == settled
    assert (_records(cell), _records(cell, kept=True)) == (1, 0)

    _add_twin(cell, event, entry)  # the user's own identical copy
    twin = cell.apm("install")

    assert twin.returncode == 0, _text(twin)
    assert "Kept " not in _text(twin), _text(twin)  # R172 (a): the twin is silent
    assert _entries(cell).count((event, entry)) == 2, _entries(cell)
    assert (_records(cell), _records(cell, kept=True)) == (1, 0)

    removed = cell.apm("uninstall", cell.spec)

    assert removed.returncode == 0, _text(removed)
    assert "[x]" not in _text(removed), _text(removed)
    assert _entries(cell).count((event, entry)) == 1, _entries(cell)  # only the user's copy


@pytest.mark.parametrize("seq", ["same", "reinstalled"])
@pytest.mark.parametrize("target", ["claude", "cursor"])
@pytest.mark.parametrize("shape", ["dup2", "other_pkg"])
def test_uninstall_names_a_user_twin_of_the_removed_entry_once(
    tmp_path: Path, apm_binary_path: Path, target: str, shape: str, seq: str
) -> None:
    """R189c: an unmarked entry no live record claims that runs the removed package's
    script is the user's, also when it copies a former version's entry (reinstalled).
    Uninstall keeps it, names it once, and keeps the script it runs (exit 0)."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "project")
    event, entry = _deployed(cell)
    if shape == "dup2":
        sidecar = json.loads(cell.sidecar.read_text(encoding="utf-8"))
        cell.sidecar.write_text(
            json.dumps({e: rs + rs for e, rs in sidecar.items()}, indent=2) + "\n",
            encoding="utf-8",
        )
    else:
        _foreign_copy(cell)
    _add_twin(cell, event, entry)
    if seq == "reinstalled":  # the package's entry moves on; the twin copies the former one
        source = cell.package / ".apm" / "hooks" / "p.json"
        write(source, source.read_text(encoding="utf-8").replace("p.sh", "p.sh --v2"))
        reinstall = cell.apm("install")
        assert reinstall.returncode == 0, _text(reinstall)
    (script,) = (cell.config.parent / "hooks").rglob("p.sh")
    script_bytes = script.read_bytes()

    removed = cell.apm("uninstall", cell.spec)

    text = _text(removed)
    assert removed.returncode == 0, text
    assert [pair for pair in _entries(cell) if "p.sh" in pair[1]] == [(event, entry)]
    assert text.count(f"hook entry in {cell.shown} that runs a script of the removed") == 1, text
    assert "no ownership record claims it" in text, text
    assert script.is_file() and script.read_bytes() == script_bytes, "the twin's script went"
