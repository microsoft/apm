"""The install -g hint record: advisory, strict, keyed by content hash (#5838 slice 3d)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from apm_cli.cache.deploy_store import (
    DeployStore,
    commit_staged,
    instruction_record_key,
    stage_instruction_record,
)
from apm_cli.core.invocation_memo import invocation_scope

pytestmark = [pytest.mark.unit, pytest.mark.promise("P-PERF-count-budgets")]

_ENTRIES = [["style", True], ["py-only", False]]


def _hint(entries: list) -> dict:
    return {"v": 1, "kind": "instructions", "instructions": entries}


def _committed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, entries: list) -> None:
    monkeypatch.setenv("APM_CACHE_DIR", str(tmp_path / "cache"))
    with invocation_scope():
        stage_instruction_record(key, _hint(entries))
        commit_staged()


def test_a_package_that_deploys_nothing_still_gets_its_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Instruction-only packages deploy no files at -g; their hint record commits anyway."""
    key = instruction_record_key("owner/pkg", "sha256:" + "a" * 64)
    _committed(tmp_path, monkeypatch, key, _ENTRIES)
    store = DeployStore.open_default()
    assert store is not None
    assert store.instruction_record(key) == _ENTRIES


def test_a_record_for_another_content_hash_is_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stale: the package changed, so its hash and key changed; the old record is not read."""
    _committed(
        tmp_path, monkeypatch, instruction_record_key("owner/pkg", "sha256:" + "a" * 64), _ENTRIES
    )
    store = DeployStore.open_default()
    assert (
        store.instruction_record(instruction_record_key("owner/pkg", "sha256:" + "b" * 64)) is None
    )


def _record_path(store: DeployStore, key: str) -> Path:
    path = store._record_path(key)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        json.dumps({"v": 1, "kind": "instructions", "instructions": [["x", "true"]]}).encode(),
        json.dumps({"v": 1, "kind": "instructions", "instructions": [[1, True]]}).encode(),
        json.dumps({"v": 1, "kind": "instructions", "instructions": [["x", True, 1]]}).encode(),
        json.dumps({"v": 2, "kind": "instructions", "instructions": []}).encode(),
        json.dumps({"v": 1, "files": {}, "ascii_only": True}).encode(),
        json.dumps({"v": 1, "kind": "instructions", "instructions": [["x", 1]]}).encode(),
        json.dumps(
            {"v": 1, "kind": "instructions", "instructions": [["x", False]] * 10_001}
        ).encode(),
    ],
    ids=[
        "garbage",
        "flag-str",
        "name-int",
        "triple",
        "version",
        "render-shape",
        "flag-int",
        "oversize",
    ],
)
def test_a_malformed_record_is_a_miss(tmp_path: Path, body: bytes) -> None:
    """Any other shape or type is ignored, so finalize walks that package."""
    store = DeployStore(tmp_path / "cache")
    key = instruction_record_key("owner/pkg", "sha256:" + "a" * 64)
    _record_path(store, key).write_bytes(body)
    assert store.instruction_record(key) is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks")
def test_a_linked_record_is_a_miss(tmp_path: Path) -> None:
    store = DeployStore(tmp_path / "cache")
    key = instruction_record_key("owner/pkg", "sha256:" + "a" * 64)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(_hint(_ENTRIES)), encoding="ascii")
    os.symlink(outside, _record_path(store, key))
    assert store.instruction_record(key) is None


def test_a_hint_never_reads_as_a_render_record(tmp_path: Path) -> None:
    """The render reader validates its own shape: a hint record at a render key is no render."""
    from apm_cli.cache.deploy_store import _valid_record

    assert _valid_record(_hint(_ENTRIES)) is None
