"""A non-text ``_apm_source`` in the hook sidecar is never APM's record (stabilization 1b).

PROMISE: P-LAW-ownership.preserve_unowned -- a sidecar record whose marker is not
text proves nothing APM wrote: every command names the sidecar ONCE and deletes
nothing (config and sidecar byte-identical, the hook script kept); uninstall
refuses before any change (exit 1), retire and install-drop keep and name (exit 0).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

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
