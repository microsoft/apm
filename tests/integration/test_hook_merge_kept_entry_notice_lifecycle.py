"""A hook entry kept on install or update without proof is named once (#5642).

PROMISE: P-LAW-ownership.preserve_unowned + P-LAW-outcome.status_matches_state --
when ``apm-hooks.json`` is missing or unreadable, or the user edited the
package's merged entry, a reinstall or update cannot prove the earlier entry
is APM's. It keeps the entry, names it once with a ``[!]`` line naming the
config file and the entry (never a raw logger WARNING) and commits the rest;
the exit code is unchanged (R132r). Rerunning the same operation changes no bytes and names it
once again (R106-3a I2). As on the drop path (R94 S4), only an entry running
the package's former script is named: a user's own entry or a sibling
package's in the same slot is not (source: #5642 apm-scope:v1 record).
CELL: OP={install,update} PRIM=hook(merged) SCOPE={project,user} TGT=_MERGE_HOOK_TARGETS
PROV={sidecar-missing,sidecar-corrupt,user-edited}, plus a recorded control,
a first install over the user's own entries, and a sibling package's entry.
Copilot hooks are one file per package, not merged: out of this record (PGM ruling).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_integrator import _MERGE_HOOK_TARGETS
from tests.integration._install_audit_replay_kit import ReplayWorld, write
from tests.integration.test_hook_unproven_entry_notice_lifecycle import (
    _USER_TARGETS,
    _hook_package,
    _Scoped,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise(
        "P-LAW-ownership.preserve_unowned",
        "P-LAW-outcome.status_matches_state",
    ),
]

_PROVS = ("missing", "corrupt", "edited")
_OPS = ("install", "update")
_CELLS = [
    *(
        (target, "project", prov, op)
        for target in sorted(_MERGE_HOOK_TARGETS)
        for prov in _PROVS
        for op in _OPS
    ),
    *((target, "user", "corrupt", "install") for target in _USER_TARGETS),
]
_REMEDY = "Remove any hook entry you no longer want from it yourself."


def _ship(root: Path, events: dict) -> None:
    write(root / ".apm" / "hooks" / "p.json", json.dumps({"hooks": events}))


def _bash(command: str) -> list:
    return [{"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}]


def _run(cell: _Scoped, op: str):
    return cell.apm("update", "--yes") if op == "update" else cell.apm(op)


def _text(result) -> str:
    return " ".join((result.stdout + result.stderr).split())


def _assert_kept_named_once(result, cell: _Scoped, state: str) -> str:
    """R133 class 3: exit 0, ONE file-level [!] naming the config, no package, a remedy."""
    text = _text(result)
    assert result.returncode == 0, text  # R132r: a housekeeping keep never changes the exit
    assert text.count(f"[!] Kept the hook entries in {cell.shown}: ") == 1, text
    assert (
        f"apm-hooks.json {state}, so APM cannot prove which hook entries APM wrote in "
        f"{cell.shown}; all kept. {_REMEDY}"
    ) in text, text
    assert "p's former" not in text, text  # no per-package attribution
    assert "WARNING" not in text and "Failed to read sidecar" not in text, text
    return text


def _break_record(cell: _Scoped, prov: str) -> None:
    if prov == "missing":
        cell.sidecar.unlink()
    elif prov == "corrupt":
        cell.sidecar.write_text("{not json", encoding="utf-8")
    else:
        cell.edit_entry()


@pytest.mark.parametrize(("target", "scope", "prov", "op"), _CELLS)
def test_kept_entry_without_proof_is_named_once(
    tmp_path: Path, apm_binary_path: Path, target: str, scope: str, prov: str, op: str
) -> None:
    """An entry still running the package's script (S4 evidence): kept and named once."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, scope)
    _break_record(cell, prov)
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})
    state = {"missing": "is missing", "corrupt": "is unreadable", "edited": "has no record of it"}

    _assert_kept_named_once(_run(cell, op), cell, state[prov])

    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("--v2") == 1, rendered
    assert rendered.count("p.sh") == 2, rendered  # the kept entry and the new one
    record = cell.sidecar.read_text(encoding="utf-8")
    assert record.count("p.sh") == 1 and "--v2" in record, record  # the kept entry gains no record

    # R106-3a I2 + R134: same bytes; the retained script claim names it once again.
    _assert_kept_named_once(_run(cell, op), cell, "has no record of it")
    assert cell.config.read_text(encoding="utf-8") == rendered


@pytest.mark.parametrize("op", _OPS)
@pytest.mark.parametrize("prov", ("missing", "corrupt"))
@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_unattributed_entries_are_named_once_per_config(
    tmp_path: Path, apm_binary_path: Path, target: str, prov: str, op: str
) -> None:
    """R133 (1): with evidence APM wrote entries here but none per entry, one file-level line."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "project")
    _ship(cell.package, {"PreToolUse": _bash("echo p-v1")})
    assert cell.apm("install").returncode == 0
    _break_record(cell, prov)  # missing: this machine recorded APM writing the config
    _ship(cell.package, {"PreToolUse": _bash("echo p-v2")})

    state = "is missing" if prov == "missing" else "is unreadable"

    _assert_kept_named_once(_run(cell, op), cell, state)

    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("echo p-v1") == 1 and rendered.count("echo p-v2") == 1, rendered
    record = cell.sidecar.read_text(encoding="utf-8")
    assert "echo p-v2" in record and "echo p-v1" not in record, record  # no claim gained

    rerun = _run(cell, op)  # I2: the record was rewritten; same bytes, nothing new kept

    assert rerun.returncode == 0, _text(rerun)
    assert "Kept " not in _text(rerun), _text(rerun)
    assert cell.config.read_text(encoding="utf-8") == rendered


@pytest.mark.parametrize("target", sorted(_MERGE_HOOK_TARGETS))
def test_recorded_reinstall_names_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """Control: with a readable record the old entry is proven, replaced, and nothing is kept."""
    cell = _Scoped.create(tmp_path, apm_binary_path, target, "project")
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})

    result = cell.apm("install")

    assert result.returncode == 0, _text(result)
    assert "Kept " not in _text(result), _text(result)
    rendered = cell.config.read_text(encoding="utf-8")
    assert rendered.count("p.sh") == 1 and "--v2" in rendered, rendered


@pytest.mark.parametrize("target", ["claude", "codex"])
def test_first_install_over_user_entries_names_nothing(
    tmp_path: Path, apm_binary_path: Path, target: str
) -> None:
    """R133 (2): no record and no claim; the user's same-slot entries (matcherless too) stay silently."""
    world = ReplayWorld.create(tmp_path, apm_binary_path)
    package = world.project / "vendor" / "p"
    cell = _Scoped(world, target, False, package, "./vendor/p")
    _hook_package(package)
    _ship(
        package,
        {
            "PreToolUse": _bash("bash ./scripts/p.sh"),
            "Stop": [{"hooks": [{"type": "command", "command": "bash ./scripts/p.sh stop"}]}],
        },
    )
    mine = {
        "PreToolUse": _bash("echo mine"),
        "Stop": [{"hooks": [{"type": "command", "command": "echo stop-mine"}]}],
    }
    cell.config.parent.mkdir(parents=True, exist_ok=True)
    cell.config.write_text(json.dumps({"hooks": mine}, indent=2) + "\n", encoding="utf-8")
    cell.manifest([cell.spec])

    result = cell.apm("install")

    text = _text(result)
    assert result.returncode == 0, text
    assert "Kept " not in text and "WARNING" not in text, text
    rendered = cell.config.read_text(encoding="utf-8")
    assert "echo mine" in rendered and "echo stop-mine" in rendered, rendered
    rerun = cell.apm("install")
    assert rerun.returncode == 0 and "Kept " not in _text(rerun), _text(rerun)
    assert cell.config.read_text(encoding="utf-8") == rendered


def test_sibling_entry_is_not_named_as_this_package(tmp_path: Path, apm_binary_path: Path) -> None:
    """With an unreadable record, siblings' kept entries share ONE line, attributed to neither."""
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", "project")
    _hook_package(cell.world.project / "vendor" / "q", "q")
    cell.manifest([cell.spec, "./vendor/q"])
    assert cell.apm("install").returncode == 0
    cell.sidecar.write_text("{not json", encoding="utf-8")
    _ship(cell.package, {"PreToolUse": _bash("bash ./scripts/p.sh --v2")})

    text = _assert_kept_named_once(cell.apm("install"), cell, "is unreadable")

    assert "q's former" not in text, text
