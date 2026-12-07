"""clean_source_entries: a malformed record is refused by name; a code defect surfaces (B2b-2)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apm_cli.integration.hook_ownership import clean_source_entries

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-INV-I3")]

_MARKER = "pkg"


def _config(tmp_path: Path, source: object) -> tuple[Path, Path]:
    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir()
    entry = {"matcher": "*", "hooks": [{"type": "command", "command": "echo p"}]}
    config.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")
    sidecar = config.with_name("apm-hooks.json")
    sidecar.write_text(json.dumps({"PreToolUse": [{**entry, "_apm_source": source}]}), "utf-8")
    return config, sidecar


def _clean(config: Path, sidecar: Path, keep=None) -> dict:
    stats = {"files_removed": 0, "errors": 0}
    clean_source_entries(
        config,
        frozenset({_MARKER}),
        stats,
        container="hooks",
        sidecar_path=sidecar,
        root=config.parent.parent,
        user_scope=False,
        keep=keep,
    )
    return stats


def test_a_non_text_ownership_marker_is_refused_and_nothing_changes(tmp_path: Path) -> None:
    config, sidecar = _config(tmp_path, ["pkg"])
    before = config.read_bytes(), sidecar.read_bytes()

    stats = _clean(config, sidecar)

    assert stats["errors"] == 1
    assert stats["files_removed"] == 0
    assert (config.read_bytes(), sidecar.read_bytes()) == before


def test_a_keep_predicate_with_the_wrong_signature_fails_loudly(tmp_path: Path) -> None:
    """The retire loop's keep once took one argument while cleanup passed two (3bec7097)."""
    config, sidecar = _config(tmp_path, _MARKER)

    with pytest.raises(TypeError):
        _clean(config, sidecar, keep=lambda entry: False)
