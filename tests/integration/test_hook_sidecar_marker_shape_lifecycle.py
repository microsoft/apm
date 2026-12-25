"""A non-text ``_apm_source`` in the hook sidecar is never APM's record (stabilization 1b).

PROMISE: P-LAW-ownership.preserve_unowned -- a sidecar record whose marker is not
text proves nothing APM wrote: every command names the sidecar ONCE and deletes
nothing (config and sidecar byte-identical, the hook script kept); uninstall
refuses before any change (exit 1), retire and install-drop keep and name (exit 0).
PROMISE: P-INV-I7 -- apm audit --ci names that record in one line and exits 1, as for a
record it cannot parse, and no command prints a raw Python error for it (#7890).
CELL: OP={audit --ci,audit,install --frozen,install} OWNER={list,object,number}
PACKAGES={1,2 shipping one identical hook} TGT=claude SCOPE=project
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.integration.test_hook_owner_multiplicity_lifecycle import _World
from tests.integration.test_hook_unproven_entry_notice_lifecycle import (
    _claimed_scripts,
    _drop_hooks,
    _Scoped,
    _text,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.e2e,
    pytest.mark.requires_apm_binary,
    pytest.mark.lifecycle_smoke,
    pytest.mark.promise("P-LAW-ownership.preserve_unowned", "P-INV-I7"),
]


def _non_text_marker(cell: _Scoped) -> None:
    doc = json.loads(cell.sidecar.read_text(encoding="utf-8"))
    for records in doc.values():
        for record in records:
            record["_apm_source"] = 5
    cell.sidecar.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("op", ["uninstall", "retire", "install-drop"])
def test_a_non_text_sidecar_marker_is_one_named_decision(
    tmp_path: Path, apm_binary_path: Path, op: str, scope: str
) -> None:
    cell = _Scoped.create(tmp_path, apm_binary_path, "claude", scope)
    _non_text_marker(cell)
    scripts = sorted(p for p in (cell.config.parent / "hooks").rglob("p.sh") if p.is_file())
    assert scripts, "the hook script was not deployed"
    before = (cell.config.read_bytes(), cell.sidecar.read_bytes())
    claimed = _claimed_scripts(cell)
    assert claimed, "the lock never claimed the hook script"
    lock = (cell.world.isolated.config_root if cell.user else cell.world.project) / "apm.lock.yaml"
    lock_before = lock.read_bytes()

    if op == "uninstall":
        args = ("uninstall", "-g", cell.spec) if cell.user else ("uninstall", cell.spec)
        cwd = cell.world.isolated.home if cell.user else None
        result = cell.world.apm(*args, cwd=cwd, expect=None)
    else:
        if op == "retire":
            _drop_hooks(cell.package)
        else:
            cell.manifest([])
        args = ("install", "-g") if cell.user else ("install",)
        cwd = cell.world.isolated.home if cell.user else None
        result = cell.world.apm(*args, cwd=cwd, expect=None)

    text = _text(result)
    assert "Traceback" not in text, text
    assert result.returncode == (1 if op == "uninstall" else 0), text
    lines = [line for line in re.split(r"\[[!x]\]", text)[1:] if "apm-hooks.json" in line]
    assert len(lines) == 1, text  # the sidecar named in ONE line, never twice (I9)
    assert (cell.config.read_bytes(), cell.sidecar.read_bytes()) == before, text
    assert all(path.is_file() for path in scripts), "a hook script was deleted"
    assert _claimed_scripts(cell) == claimed, text  # the lock rows for the kept script stay
    if op == "uninstall":
        assert lock.read_bytes() == lock_before, text  # refused before any change


_NAMED = (
    ".claude/settings.json: the hook config or its ownership record cannot be read "
    "(unreadable: .claude/apm-hooks.json)"
)


def _installed(tmp_path: Path, apm_binary_path: Path, owners: int) -> _World:
    cell = {"SCOPE": "project", "TGT": "claude", "OWNERS": str(owners)}
    world = _World(tmp_path, apm_binary_path, cell)
    result = world.apm("install")
    assert result.returncode == 0, _text(result)
    assert (world.entries(), world.records()) == (owners, owners), _text(result)
    return world


def _damage_first_owner(world: _World, owner: object) -> Path:
    sidecar = world.config.parent / "apm-hooks.json"
    doc = json.loads(sidecar.read_text(encoding="utf-8"))
    next(iter(doc.values()))[0]["_apm_source"] = owner
    sidecar.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return sidecar


@pytest.mark.parametrize("owners", [1, 2])
@pytest.mark.parametrize("owner", [["x"], {"a": 1}, 7], ids=["list", "object", "number"])
def test_audit_names_a_record_with_a_non_text_owner_once(
    tmp_path: Path, apm_binary_path: Path, owner: object, owners: int
) -> None:
    """#7890: two packages with one identical hook made audit look the owner up and crash."""
    world = _installed(tmp_path, apm_binary_path, owners)
    sidecar = world.config.parent / "apm-hooks.json"
    intact = sidecar.read_bytes()
    clean = world.apm("audit", "--ci")  # control: the intact record is not named
    assert clean.returncode == 0 and "cannot be read" not in _text(clean), _text(clean)
    _damage_first_owner(world, owner)
    before = (world.config.read_bytes(), sidecar.read_bytes())

    result = world.apm("audit", "--ci")

    text = _text(result)
    assert result.returncode == 1, text
    assert text.count(_NAMED) == 1 and text.count("cannot be read") == 1, text
    assert "unhashable" not in text and "Traceback" not in text, text
    assert (result.stdout + result.stderr).isascii(), text
    assert (world.config.read_bytes(), sidecar.read_bytes()) == before

    sidecar.write_bytes(intact)
    restored = world.apm("audit", "--ci")
    assert restored.returncode == 0, _text(restored)


@pytest.mark.parametrize(
    ("args", "code"),
    [(("audit",), 0), (("install", "--frozen"), 1)],
    ids=["audit", "frozen"],
)
def test_no_command_prints_a_raw_error_for_a_non_text_owner(
    tmp_path: Path, apm_binary_path: Path, args: tuple[str, ...], code: int
) -> None:
    """The exit codes are those of a record that is not JSON at all (#7890)."""
    world = _installed(tmp_path, apm_binary_path, 2)
    _damage_first_owner(world, ["x"])

    result = world.apm(*args)

    text = _text(result)
    assert "unhashable" not in text and "Traceback" not in text, text
    assert result.returncode == code, text
    assert world.entries() == 2, text  # no hook entry is removed or copied


@pytest.mark.parametrize("owners", [1, 2])
@pytest.mark.parametrize("owner", [["x"], 7], ids=["list", "number"])
def test_install_refuses_a_non_text_owner_by_name_and_changes_nothing(
    tmp_path: Path, apm_binary_path: Path, owner: object, owners: int
) -> None:
    """Merging past the record would write a second copy of the hook, which then runs twice."""
    world = _installed(tmp_path, apm_binary_path, owners)
    sidecar = world.config.parent / "apm-hooks.json"
    intact = sidecar.read_bytes()
    _damage_first_owner(world, owner)
    before = (world.config.read_bytes(), sidecar.read_bytes(), world.lock_text)

    result = world.apm("install")

    text = _text(result)
    assert result.returncode == 1, text
    # Once in the reason of each package that failed.
    assert text.count("Refusing to change .claude/apm-hooks.json") == owners, text
    assert "found a non-text _apm_source" in text and "unhashable" not in text, text
    assert (result.stdout + result.stderr).isascii(), text
    assert (world.config.read_bytes(), sidecar.read_bytes(), world.lock_text) == before

    sidecar.write_bytes(intact)  # the printed step: fix the file, then re-run
    assert world.apm("install").returncode == 0
    assert (world.entries(), world.records()) == (owners, owners)
